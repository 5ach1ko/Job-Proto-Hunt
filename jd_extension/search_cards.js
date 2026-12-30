// Injected into a LinkedIn job search page. It is intentionally self-contained
// and does not run by itself; the caller invokes
// scanSearchPage(send, progress, stopped, diagnose, retryIds).
// When retryIds is an array, only its deduplicated valid numeric-string IDs are
// processed; otherwise the whole page is scanned as before.
async function scanSearchPage(send, progress, stopped, diagnose, retryIds) {
  const CARD_SELECTOR = 'div[role="button"][componentkey^="job-card-component-ref-"]';
  const ALLOWED_STATUS = new Set(["added", "updated", "existing", "archived", "deleted", "partial"]);
  const EVENT_CODES = new Set([
    "begin", "done", "stop", "filter", "left", "login", "empty", "exception",
    "card_missing", "card_invalid", "url_mismatch", "link_missing", "title_mismatch",
    "stale_body", "more_timeout", "detail_timeout", "send_failed", "send_timeout",
    "session_invalid", "desktop_error", "missing_body"
  ]);
  const CALLER_CODES = new Set(["begin", "done", "stop", "exception"]);
  const FAILURE_REASONS = {
    filter: "Filters changed",
    left: "Left page",
    login: "Sign-in verification",
    empty: "No jobs found",
    card_missing: "Missing job card",
    card_invalid: "Invalid job card",
    url_mismatch: "Job ID mismatch in details",
    link_missing: "Missing job link in details",
    title_mismatch: "Title mismatch in details",
    stale_body: "Previous description still visible",
    more_timeout: "Timed out expanding description",
    detail_timeout: "Timed out waiting for description",
    send_failed: "Send failed",
    send_timeout: "Send timed out",
    session_invalid: "Invalid import session",
    desktop_error: "Desktop processing failed",
    missing_body: "Missing description"
  };
  const CLOSED_RE = /^(?:No longer accepting applications|Not currently accepting applications)$/i;
  const POLL = 70;
  const DETAIL_TIMEOUT = 7000;
  const NO_JD_SETTLE = 2500;
  const CARD_REACQUIRE = 1800;
  const FILTER_SETTLE = 700;
  const FILTER_MISSING_GRACE = 4000;
  const MORE_SCROLL_WAIT = 120;
  const MORE_RETRY_INTERVAL = 950;
  const MORE_STABLE_WAIT = 900;
  const MORE_MAX_CLICKS = 3;
  const FILTER_KEYS = new Set(["start", "keywords", "geoId", "location", "distance", "sortBy"]);

  const stats = {
    scanned: 0,
    received: 0,
    added: 0,
    existing: 0,
    archived: 0,
    failed: 0,
    partial: 0,
    updated: 0,
    deleted: 0,
    retried: 0,
    recovered: 0
  };

  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const norm = value => String(value == null ? "" : value).replace(/\u00a0/g, " ").replace(/\s+/g, " ").trim();
  const textOf = el => el ? String(el.innerText != null ? el.innerText : (el.textContent || "")) : "";

  function report(message) {
    if (typeof progress !== "function") return;
    try { progress(String(message)); } catch {}
  }

  function summary() {
    return "Scanned " + stats.scanned +
      ", Received " + stats.received +
      ", Added " + stats.added +
      ", Existing " + stats.existing +
      ", Archived " + stats.archived +
      ", Failed " + stats.failed +
      ", Incomplete " + stats.partial +
      ", Updated " + stats.updated +
      ", Deleted " + stats.deleted +
      ", Retry " + stats.retried +
      ", Restore " + stats.recovered;
  }

  let lastFailure = null;

  function finalSummary() {
    let text = summary();
    if (lastFailure) {
      text += "; Last failed ID " + (lastFailure.id || "None") + ": " + lastFailure.reason;
    }
    return text;
  }

  async function diagnoseEvent(code, index, id) {
    if (!EVENT_CODES.has(code) || CALLER_CODES.has(code)) return;
    if (typeof diagnose !== "function") return;
    const safeIndex = Number.isInteger(index) ? Math.max(0, Math.min(1000, index)) : 0;
    const safeId = typeof id === "string" && /^\d{1,32}$/.test(id) ? id : "";
    const event = {
      page: PAGE_NUMBER,
      index: safeIndex,
      id: safeId,
      code: code
    };
    try { await diagnose(event); } catch {}
  }

  async function reportFailure(code, index, id) {
    if (!FAILURE_REASONS[code]) return;
    lastFailure = {
      id: typeof id === "string" && /^\d{1,32}$/.test(id) ? id : "",
      reason: FAILURE_REASONS[code]
    };
    await diagnoseEvent(code, index, id);
  }

  function isVisible(el, allowOwnAriaHidden) {
    if (!el || el.isConnected === false) return false;
    if (typeof el.getClientRects === "function") {
      try { if (!el.getClientRects().length) return false; } catch { return false; }
    }
    for (let p = el; p && p !== document.documentElement; p = p.parentElement) {
      if (p.hidden) return false;
      if (p.style && (p.style.display === "none" || p.style.visibility === "hidden" || p.style.opacity === "0")) return false;
      if (p.getAttribute) {
        if (p.getAttribute("hidden") !== null) return false;
        if (p.getAttribute("aria-hidden") === "true" && !(allowOwnAriaHidden === true && p === el)) return false;
      }
      let style = null;
      try { style = getComputedStyle(p); } catch {}
      if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return false;
    }
    return true;
  }

  function cleanTitle(raw) {
    const lines = String(raw == null ? "" : raw).replace(/\u00a0/g, " ").split(/\r?\n/);
    const cleaned = [];
    for (let line of lines) {
      line = line.replace(/\s+/g, " ").trim();
      let previous = null;
      while (line && line !== previous) {
        previous = line;
        line = line.replace(/\s*\(Verified job\)\s*/gi, " ").replace(/\s+/g, " ").trim();
        line = line.replace(/^Selected(?:\s*[·•|,-]+\s*|\s+|$)/i, "").trim();
        line = line.replace(/(?:^|\s*[·•|,-]+\s*|\s+)Selected$/i, "").trim();
      }
      if (line) cleaned.push(line);
    }
    return cleaned.length ? cleaned[cleaned.length - 1] : "";
  }

  function cardId(el) {
    const key = el && el.getAttribute ? (el.getAttribute("componentkey") || "") : "";
    const match = key.match(/^job-card-component-ref-(\d+)$/);
    return match ? match[1] : "";
  }

  function getCards() {
    let nodes = [];
    try { nodes = [...document.querySelectorAll(CARD_SELECTOR)]; } catch { return []; }
    const cards = [];
    for (const el of nodes) {
      if (!cardId(el)) continue;
      if (!isVisible(el, true)) continue;
      const parent = el.parentElement;
      if (parent && parent.closest && parent.closest(CARD_SELECTOR)) continue;
      cards.push(el);
    }
    return cards;
  }

  function findCard(id) {
    for (const card of getCards()) {
      if (cardId(card) === id) return card;
    }
    return null;
  }

  function cardInfo(card) {
    let ps = [];
    try { ps = [...card.querySelectorAll("p")]; } catch {}
    return {
      title: cleanTitle(textOf(ps[0])),
      company: norm(textOf(ps[1])),
      location: norm(textOf(ps[2]))
    };
  }

  function pageURL() {
    try { return new URL(location.href); } catch { return null; }
  }

  function currentJobId() {
    const url = pageURL();
    if (!url) return "";
    return url.searchParams.get("currentJobId") || "";
  }

  function currentJobIdExact(id) {
    const url = pageURL();
    if (!url) return false;
    const ids = url.searchParams.getAll("currentJobId");
    return ids.length > 0 && ids.every(value => value === id);
  }

  function normalizeFilterValue(key, raw) {
    const value = String(raw == null ? "" : raw);
    if (key === "start") {
      if (value === "") return "0";
      if (/^\d+$/.test(value)) {
        const number = Number(value);
        if (Number.isSafeInteger(number) && number >= 0) return String(number);
      }
      return value;
    }
    if (key === "distance") {
      const trimmed = value.trim();
      const number = Number(trimmed);
      if (trimmed !== "" && Number.isFinite(number)) {
        const scaled = number * 100;
        const rounded = Math.round(scaled + Math.sign(scaled) * Number.EPSILON * Math.abs(scaled)) / 100;
        return rounded.toFixed(2);
      }
      return value;
    }
    return value;
  }

  function filterSignature(restore = false) {
    const url = pageURL();
    if (!url) return "";
    const pairs = [];
    for (const pair of url.searchParams) {
      const key = pair[0];
      if (!FILTER_KEYS.has(key) && !key.startsWith("f_")) continue;
      pairs.push([key, normalizeFilterValue(key, pair[1])]);
    }
    if (!pairs.some(pair => pair[0] === "start")) pairs.push(["start", restore ? String(START_INDEX) : "0"]);
    pairs.sort((a, b) => {
      if (a[0] !== b[0]) return a[0] < b[0] ? -1 : 1;
      return a[1] < b[1] ? -1 : (a[1] > b[1] ? 1 : 0);
    });
    return url.origin + url.pathname + "?" + JSON.stringify(pairs);
  }

  function parseFilterSignature(signature) {
    const text = String(signature == null ? "" : signature);
    const marker = text.indexOf("?");
    if (marker < 0) return null;
    try {
      const pairs = JSON.parse(text.slice(marker + 1));
      return Array.isArray(pairs) ? pairs : null;
    } catch { return null; }
  }

  function isTemporaryFilterOmission(currentSignature) {
    if (!initialPage) return false;
    const current = parseFilterSignature(currentSignature);
    const initial = parseFilterSignature(initialPage.filter);
    if (!current || !initial) return false;
    const remaining = current.slice();
    let omitted = false;
    for (const pair of initial) {
      const index = remaining.findIndex(item => item[0] === pair[0] && item[1] === pair[1]);
      if (index >= 0) remaining.splice(index, 1);
      else if (String(pair[0]).startsWith("f_")) omitted = true;
      else return false;
    }
    return omitted && remaining.length === 0;
  }

  const initialUrl = pageURL();
  const initialPage = initialUrl ? {
    origin: initialUrl.origin,
    pathname: initialUrl.pathname,
    filter: filterSignature()
  } : null;
  const START_INDEX = (() => {
    if (!initialUrl) return 0;
    const raw = initialUrl.searchParams.get("start");
    if (raw === null || !/^\d+$/.test(raw)) return 0;
    const value = Number(raw);
    return Number.isSafeInteger(value) && value >= 0 ? value : 0;
  })();
  const PAGE_NUMBER = Math.max(1, Math.min(100000, 1 + Math.floor(START_INDEX / 25)));

  function isLoginGate() {
    const url = pageURL();
    if (url) {
      const path = url.pathname.toLowerCase();
      if (/^\/(?:checkpoint|login|authwall|uas|signup)(?:\/|$)/.test(path)) return true;
    }
    try {
      if (document.querySelector(
        'input[type="password"], iframe[src*="captcha" i], iframe[src*="checkpoint" i], ' +
        'form[action*="checkpoint" i], form[action*="login" i], [id*="captcha" i], ' +
        '[class*="captcha" i], [data-testid*="captcha" i]'
      )) return true;
    } catch {}
    const title = norm(document.title || "");
    if (/(?:security verification|verify you are human|unusual activity|sign in|log in|登录验证|安全验证|验证身份)/i.test(title)) return true;
    try {
      const bodyText = norm(document.body ? document.body.innerText : "");
      if (bodyText && bodyText.length < 12000 &&
          /(?:security verification|verify you are human|unusual activity|sign in(?: to view)?|log in to view|登录验证|安全验证)/i.test(bodyText)) {
        return true;
      }
    } catch {}
    return false;
  }

  function basicPageProblem() {
    try {
      if (typeof stopped === "function" && stopped()) return "stopped";
    } catch {
      return "stopped";
    }
    if (isLoginGate()) return "login";
    const url = pageURL();
    if (!url || !initialPage) return "left";
    if (url.origin !== initialPage.origin || url.pathname !== initialPage.pathname) return "left";
    return "";
  }

  let pageIds = null, clickedId = "";
  function readPageIds() {
    return new Set(getCards().map(cardId).filter(Boolean));
  }
  function listChanged(live) {
    if (live.size === 0) return true;
    let fresh = 0;
    for (const id of live) if (!pageIds.has(id)) fresh++;
    return fresh * 2 > live.size;
  }
  function canRestoreOffset(url, live) {
    if (!(START_INDEX > 0 && !url.searchParams.has("start") &&
        clickedId !== "" && currentJobIdExact(clickedId) &&
        pageIds.has(clickedId) && live.has(clickedId))) return false;
    let n = 0;
    for (const id of live) if (pageIds.has(id)) n++;
    return n >= Math.min(2, pageIds.size);
  }

  async function pageProblem(checkList = false) {
    const started = Date.now();
    let since = started, previous = null;
    while (true) {
      const basic = basicPageProblem();
      if (basic) return basic;
      const url = pageURL();
      if (!url) return "left";
      const live = pageIds && (checkList || (START_INDEX > 0 && !url.searchParams.has("start")))
        ? readPageIds() : null;
      const changed = live && listChanged(live);
      const current = filterSignature(live && !changed && canRestoreOffset(url, live));
      if (!changed && current === initialPage.filter) return "";
      const now = Date.now();
      const state = changed ? (live.size ? "replaced" : "loading") : current;
      if (state !== previous) { previous = state; since = now; }
      if (now - started >= FILTER_MISSING_GRACE) return "filter";
      if (state !== "loading" && (changed || !isTemporaryFilterOmission(current)) &&
          now - since >= FILTER_SETTLE) return "filter";
      await sleep(POLL);
    }
  }

  function reportHalt(code) {
    if (code === "stopped") report("Stopped by user");
    else if (code === "login") report("Stopped for sign-in verification");
    else if (code === "filter") report("Stopped because filters changed");
    else if (code === "left") report("Stopped after leaving the page");
  }

  async function handleHalt(code, index, id) {
    reportHalt(code);
    if (code !== "stopped") await reportFailure(code, index, id);
  }

  function dispatchScroll(el) {
    try { el.dispatchEvent(new Event("scroll", {bubbles: true})); }
    catch { try { el.dispatchEvent(new Event("scroll")); } catch {} }
  }

  function findLeftScroller(card) {
    for (let p = card ? card.parentElement : null; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      let style = null;
      try { style = getComputedStyle(p); } catch {}
      if (!style) continue;
      const overflow = (style.overflowY || "") + " " + (style.overflow || "");
      if (/(?:auto|scroll|overlay)/i.test(overflow) && p.scrollHeight > p.clientHeight + 2) return p;
    }
    let preferred = null;
    try {
      preferred = document.querySelector('.jobs-search-results-list, [class*="jobs-search-results-list"], [class*="scaffold-layout__list"]');
    } catch {}
    if (preferred && preferred.scrollHeight > preferred.clientHeight + 2) {
      let style = null;
      try { style = getComputedStyle(preferred); } catch {}
      if (!style || /(?:auto|scroll|overlay)/i.test((style.overflowY || "") + " " + (style.overflow || ""))) {
        return preferred;
      }
    }
    return null;
  }

  async function preScan() {
    report("Scanning job cards");
    const firstWait = Date.now();
    while (getCards().length === 0 && Date.now() - firstWait < 1800) {
      const problem = await pageProblem();
      if (problem) return problem;
      let guess = null;
      try {
        guess = document.querySelector('.jobs-search-results-list, [class*="jobs-search-results-list"], [class*="scaffold-layout__list"]');
      } catch {}
      if (guess && guess.scrollHeight > guess.clientHeight + 2) {
        const max = Math.max(0, guess.scrollHeight - guess.clientHeight);
        guess.scrollTop = Math.min(max, guess.scrollTop + Math.max(180, Math.floor((guess.clientHeight || 480) * 0.75)));
        dispatchScroll(guess);
      }
      await sleep(100);
    }
    if (getCards().length === 0) return await pageProblem();

    const seen = new Set();
    let lastCount = 0;
    let lastGrow = Date.now();
    for (let step = 0; step < 90; step++) {
      const problem = await pageProblem();
      if (problem) return problem;
      const cards = getCards();
      let grew = cards.length > lastCount;
      for (const card of cards) {
        const id = cardId(card);
        if (id && !seen.has(id)) { seen.add(id); grew = true; }
      }
      if (grew) { lastCount = cards.length; lastGrow = Date.now(); }

      const scroller = findLeftScroller(cards[0]);
      if (!scroller) {
        await sleep(120);
        const afterWait = await pageProblem();
        if (afterWait) return afterWait;
        if (!findLeftScroller(getCards()[0])) break;
        continue;
      }

      const max = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
      if (scroller.scrollTop < max - 2) {
        const stepSize = Math.max(180, Math.floor((scroller.clientHeight || 480) * 0.75));
        scroller.scrollTop = Math.min(max, scroller.scrollTop + stepSize);
      }
      dispatchScroll(scroller);
      await sleep(120);

      const afterProblem = await pageProblem();
      if (afterProblem) return afterProblem;
      const afterCards = getCards();
      let afterGrew = afterCards.length > lastCount;
      for (const card of afterCards) {
        const id = cardId(card);
        if (id && !seen.has(id)) { seen.add(id); afterGrew = true; }
      }
      if (afterGrew) {
        lastCount = afterCards.length;
        lastGrow = Date.now();
        continue;
      }
      const atBottom = scroller.scrollTop >= Math.max(0, scroller.scrollHeight - scroller.clientHeight) - 2;
      if (atBottom && Date.now() - lastGrow >= 1000) break;
    }
    await sleep(80);
    return await pageProblem();
  }

  function jobIdFromHref(anchor) {
    if (!anchor) return "";
    let raw = "";
    try { raw = anchor.getAttribute("href") || anchor.href || ""; } catch {}
    if (!raw || raw === "#" || /^javascript:/i.test(raw)) return "";
    let url = null;
    try { url = new URL(raw, location.href); } catch { return ""; }
    const match = url.pathname.match(/^\/(?:comm\/)?jobs\/view\/(?:[^/]+-)?(\d+)\/?$/);
    return match ? match[1] : "";
  }

  function jobLinksFor(id) {
    let anchors = [];
    try { anchors = [...document.querySelectorAll('a[href*="/jobs/view/"]')]; } catch { return []; }
    const links = [];
    for (const anchor of anchors) {
      if (jobIdFromHref(anchor) !== id) continue;
      if (anchor.closest && anchor.closest(CARD_SELECTOR)) continue;
      if (!isVisible(anchor)) continue;
      links.push(anchor);
    }
    return links;
  }

  function upFrom(el, levels) {
    let node = el;
    for (let i = 0; i < levels && node; i++) node = node.parentElement;
    return node || null;
  }

  function hasCompany(el, company) {
    if (!el) return false;
    const text = norm(textOf(el)).toLowerCase();
    const wanted = norm(company).toLowerCase();
    if (wanted && text) {
      if (text.includes(wanted)) return true;
      if (text.length >= 3 && wanted.includes(text)) return true;
    }
    try {
      const links = el.querySelectorAll ? el.querySelectorAll('a[href*="/company/"]') : [];
      for (const link of links) if (isVisible(link)) return true;
    } catch {}
    return false;
  }

  function linkMatchesTitle(anchor, title) {
    const target = cleanTitle(title).toLowerCase();
    if (!target) return false;
    const values = [];
    const add = value => {
      const cleaned = cleanTitle(value);
      if (cleaned) values.push(cleaned.toLowerCase());
    };
    add(textOf(anchor));
    try { add(anchor.getAttribute("aria-label") || ""); } catch {}
    let node = anchor;
    for (let depth = 0; depth < 4 && node; depth++, node = node.parentElement) {
      if (node.closest && node.closest(CARD_SELECTOR)) break;
      let headings = [];
      try {
        headings = node.querySelectorAll ? [...node.querySelectorAll('h1,h2,h3,h4,[role="heading"]')] : [];
      } catch {}
      for (const heading of headings) {
        const text = cleanTitle(textOf(heading));
        if (!text || /^about the job\b/i.test(text)) continue;
        values.push(text.toLowerCase());
      }
    }
    return values.includes(target);
  }

  function findJdContainers() {
    let headings = [];
    try { headings = [...document.querySelectorAll("h2")]; } catch { return []; }
    const found = [];
    const seen = new Set();
    for (const heading of headings) {
      if (!isVisible(heading)) continue;
      if (heading.closest && heading.closest(CARD_SELECTOR)) continue;
      if (!/^about the job\s*[:：]?$/i.test(norm(textOf(heading)))) continue;
      const parent = heading.parentElement;
      const container = parent ? parent.parentElement : null;
      if (!container || container === document.body || container === document.documentElement) continue;
      if (container.closest && container.closest(CARD_SELECTOR)) continue;
      if (container.querySelector && container.querySelector(CARD_SELECTOR)) continue;
      if (seen.has(container)) continue;
      seen.add(container);
      found.push({heading, container});
    }
    return found;
  }

  function pickJdContainer(containers, links) {
    if (!containers.length) return null;
    if (containers.length === 1) return containers[0].container;
    const independent = containers.find(item => !links.some(link => item.container.contains(link)));
    return (independent || containers[0]).container;
  }

  function readJdBody(container, id) {
    if (!container) return "";
    const BLOCK = /^(?:ADDRESS|ARTICLE|ASIDE|BLOCKQUOTE|DD|DIV|DL|DT|FIGCAPTION|FIGURE|FOOTER|H1|H2|H3|H4|H5|H6|HEADER|LI|MAIN|NAV|OL|P|PRE|SECTION|TABLE|TBODY|TD|TFOOT|TH|THEAD|TR|UL)$/;
    let text = "";
    const emit = value => { if (value) text += value; };
    const walk = node => {
      if (!node) return;
      if (node.nodeType === 3) {
        emit(String(node.nodeValue || "").replace(/\u00a0/g, " "));
        return;
      }
      if (node.nodeType !== 1) return;
      const el = node;
      const tag = (el.tagName || "").toUpperCase();
      if (tag === "SCRIPT" || tag === "STYLE" || tag === "NOSCRIPT" || tag === "TEMPLATE" || tag === "BUTTON") return;
      if (tag === "BR") { emit("\n"); return; }
      if (el.hidden) return;
      if (el.style && (el.style.display === "none" || el.style.visibility === "hidden" || el.style.opacity === "0")) return;
      if (el.getAttribute && el.getAttribute("aria-hidden") === "true") return;
      let style = null;
      try { style = getComputedStyle(el); } catch {}
      if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return;
      if (tag === "H2" && /^about the job\s*[:：]?$/i.test(norm(textOf(el)))) return;
      if (tag === "A" && id && jobIdFromHref(el) === id) return;
      const block = BLOCK.test(tag);
      if (block) emit("\n");
      for (let child = el.firstChild; child; child = child.nextSibling) walk(child);
      if (block) emit("\n");
    };
    try { walk(container); }
    catch { return norm(textOf(container)); }
    return String(text).replace(/\u00a0/g, " ").split(/\r?\n/)
      .map(line => line.replace(/[ \t]+/g, " ").trim())
      .filter(Boolean).join("\n");
  }

  function currentJdSnapshot() {
    const containers = findJdContainers();
    if (!containers.length) return {id: currentJobId(), body: "", container: null};
    const currentId = currentJobId();
    for (const item of containers) {
      const body = readJdBody(item.container, currentId);
      if (body) return {id: currentId, body, container: item.container};
    }
    return {id: currentId, body: "", container: containers[0].container};
  }

  function findMoreButton(container) {
    if (!container) return null;
    let buttons = [];
    try { buttons = [...container.querySelectorAll("button")]; } catch { return null; }
    for (const button of buttons) {
      const ariaHidden = button.getAttribute ? norm(button.getAttribute("aria-hidden")).toLowerCase() : "";
      if (ariaHidden !== "true") continue;
      const label = norm(textOf(button));
      if (!/^(?:(?:…|\.{3})\s*(?:see\s+|show\s+|read\s+)?more|展开|显示更多|查看更多)$/i.test(label)) continue;
      if (button.closest && button.closest(CARD_SELECTOR)) continue;
      if (!isVisible(button, true)) continue;
      return button;
    }
    return null;
  }

  function currentJdButtonFor(id, info) {
    const links = jobLinksFor(id);
    if (!links.length) return null;
    if (!links.filter(anchor => linkMatchesTitle(anchor, info.title)).length) return null;
    const jd = pickJdContainer(findJdContainers(), links);
    if (!jd) return null;
    const button = findMoreButton(jd);
    if (!button) return {jd: jd, button: null};
    if (button.isConnected === false || !isVisible(button, true)) return {jd: jd, button: null};
    return {jd: jd, button: button};
  }

  function linesHaveClosed(value) {
    const lines = String(value == null ? "" : value).replace(/\u00a0/g, " ").split(/\r?\n/);
    for (const raw of lines) {
      const line = raw.replace(/[ \t]+/g, " ").trim();
      if (CLOSED_RE.test(line)) return true;
    }
    return false;
  }

  function regionHasClosed(root, exclusions) {
    if (!root) return false;
    let nodes = [];
    try {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
      let node = null;
      while ((node = walker.nextNode())) nodes.push(node);
    } catch { return false; }
    for (const node of nodes) {
      const value = String(node.nodeValue || "");
      if (!/(?:accepting|applications|no longer|not currently)/i.test(value)) continue;
      const parent = node.parentElement;
      if (!parent) continue;
      let skip = false;
      for (const excluded of exclusions) {
        if (excluded && (excluded === parent || (excluded.contains && excluded.contains(parent)))) { skip = true; break; }
      }
      if (skip) continue;
      if (parent.closest && parent.closest(CARD_SELECTOR)) continue;
      if (parent.closest && parent.closest("script,style,noscript,template")) continue;
      if (!isVisible(parent)) continue;
      if (linesHaveClosed(value)) return true;

      let combinedOk = true;
      for (const excluded of exclusions) {
        if (excluded && parent.contains && parent.contains(excluded)) { combinedOk = false; break; }
      }
      if (combinedOk && parent.querySelector && parent.querySelector(CARD_SELECTOR)) combinedOk = false;
      if (combinedOk) {
        const parentText = textOf(parent);
        if (parentText.length <= 300 && linesHaveClosed(parentText)) return true;
      }
    }
    return false;
  }

  function companyContainerFor(link, company) {
    if (!link) return null;
    const a3 = upFrom(link, 3);
    if (a3 && hasCompany(a3, company)) return a3;
    const ancestors = [];
    let node = link.parentElement;
    for (let i = 0; node && i < 6; i++, node = node.parentElement) ancestors.push(node);
    for (const index of [2, 1, 3, 4]) {
      const candidate = ancestors[index];
      if (candidate && hasCompany(candidate, company)) return candidate;
    }
    return a3 || ancestors[ancestors.length - 1] || null;
  }

  function detectClosed(titleLink, info, jdContainer) {
    if (!titleLink) return false;
    const companyBox = companyContainerFor(titleLink, info.company);
    if (!companyBox) return false;
    const exclusions = jdContainer ? [jdContainer] : [];
    let node = companyBox;
    let steps = 0;
    while (node && node !== document.body && node !== document.documentElement && steps <= 6) {
      if (node.closest && node.closest(CARD_SELECTOR)) break;
      if (regionHasClosed(node, exclusions)) return true;
      node = node.parentElement;
      steps++;
    }
    return false;
  }

  function rightScope(titleLink) {
    if (!titleLink) return document.body;
    let scope = titleLink;
    let node = titleLink.parentElement;
    let guard = 0;
    while (node && node !== document.body && node !== document.documentElement && guard++ < 24) {
      if (node.querySelector && node.querySelector(CARD_SELECTOR)) break;
      scope = node;
      node = node.parentElement;
    }
    return scope;
  }

  function regionHasExactText(root, exclusions, pattern) {
    if (!root) return false;
    let nodes = [];
    try {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
      let node = null;
      while ((node = walker.nextNode())) nodes.push(node);
    } catch { return false; }
    for (const node of nodes) {
      const value = String(node.nodeValue || "");
      if (!/easy/i.test(value)) continue;
      const parent = node.parentElement;
      if (!parent) continue;
      let skip = false;
      for (const excluded of exclusions) {
        if (excluded && (excluded === parent || (excluded.contains && excluded.contains(parent)))) { skip = true; break; }
      }
      if (skip) continue;
      if (parent.closest && parent.closest(CARD_SELECTOR)) continue;
      if (parent.closest && parent.closest("script,style,noscript,template")) continue;
      if (!isVisible(parent)) continue;
      for (const raw of value.replace(/\u00a0/g, " ").split(/\r?\n/)) {
        if (pattern.test(raw.replace(/\s+/g, " ").trim())) return true;
      }
    }
    return false;
  }

  function hasEasyApply(titleLink, jdContainer) {
    const scope = rightScope(titleLink);
    if (!scope) return false;
    let nodes = [];
    try { nodes = [...scope.querySelectorAll('button,a,[role="button"]')]; } catch {}
    for (const el of nodes) {
      if (el.closest && el.closest(CARD_SELECTOR)) continue;
      if (jdContainer && (el === jdContainer || jdContainer.contains(el))) continue;
      if (!isVisible(el, true)) continue;
      if (el.disabled) continue;
      const label = norm(textOf(el));
      let aria = "";
      try { aria = norm((el.getAttribute("aria-label") || "") + " " + (el.getAttribute("title") || "")); } catch {}
      if (/^easy\s+apply$/i.test(label)) return true;
      if (/\beasy\s+apply\b/i.test(aria)) return true;
    }
    const exclusions = jdContainer ? [jdContainer] : [];
    return regionHasExactText(scope, exclusions, /^easy\s+apply$/i);
  }

  async function waitForCardDetail(id, info, baseline, needBodyChange) {
    const deadline = Date.now() + DETAIL_TIMEOUT;
    let stableBody = null;
    let stableCount = 0;
    let moreClicks = 0;
    let lastMoreClickAt = 0;
    let moreBlocking = false;
    let bodyBeforeMore = null;
    let noJdSince = 0;
    let sawId = false;
    let sawLinks = false;
    let sawTitle = false;
    let staleBody = false;
    let lastBodyNow = "";

    while (Date.now() < deadline) {
      const problem = await pageProblem();
      if (problem) return {halt: problem};
      if (!currentJobIdExact(id)) {
        await sleep(POLL);
        continue;
      }
      sawId = true;

      const links = jobLinksFor(id);
      if (!links.length) {
        await sleep(POLL);
        continue;
      }
      sawLinks = true;
      const jdContainer = pickJdContainer(findJdContainers(), links);
      let titleCandidates = links.filter(anchor => linkMatchesTitle(anchor, info.title));
      if (!titleCandidates.length) {
        await sleep(POLL);
        continue;
      }
      sawTitle = true;
      if (jdContainer) {
        const outsideJd = titleCandidates.filter(anchor => !jdContainer.contains(anchor));
        if (outsideJd.length) titleCandidates = outsideJd;
      }
      const titleLink = titleCandidates.find(anchor => hasCompany(upFrom(anchor, 3), info.company)) || titleCandidates[0];

      let hasJd = false;
      let bodyNow = "";
      if (jdContainer) {
        bodyNow = readJdBody(jdContainer, id);
        if (!bodyNow) {
          staleBody = false;
          await sleep(POLL);
          continue;
        }
        hasJd = true;
      }

      if (needBodyChange && hasJd && bodyNow === baseline.body) {
        staleBody = true;
        lastBodyNow = bodyNow;
        await sleep(POLL);
        continue;
      }
      if (hasJd) {
        staleBody = false;
        lastBodyNow = bodyNow;
      } else {
        staleBody = false;
      }

      if (!hasJd) {
        if (!noJdSince) noJdSince = Date.now();
        if (Date.now() - noJdSince >= NO_JD_SETTLE) {
          const closed = detectClosed(titleLink, info, null);
          const easyApply = !closed && hasEasyApply(titleLink, null);
          return {
            ok: true,
            item: {
              id: id,
              title: info.title,
              company: info.company,
              location: info.location,
              body: "",
              closed: closed,
              easyApply: easyApply
            }
          };
        }
        await sleep(POLL);
        continue;
      }
      noJdSince = 0;

      const moreButton = findMoreButton(jdContainer);
      if (moreButton) {
        moreBlocking = true;
        if (moreClicks >= MORE_MAX_CLICKS) {
          // Never report success while the expand button is still visible.
          await sleep(POLL);
          continue;
        }
        if (moreClicks > 0 && Date.now() - lastMoreClickAt < MORE_RETRY_INTERVAL) {
          await sleep(POLL);
          continue;
        }

        let targetButton = moreButton;
        if (moreClicks === 0) {
          try {
            if (typeof targetButton.scrollIntoView === "function") {
              targetButton.scrollIntoView({block: "center", inline: "nearest"});
            }
          } catch {}
          await sleep(MORE_SCROLL_WAIT);
          const scrollProblem = await pageProblem();
          if (scrollProblem) return {halt: scrollProblem};
          if (!currentJobIdExact(id)) {
            await sleep(POLL);
            continue;
          }
          const refreshed = currentJdButtonFor(id, info);
          if (!refreshed || !refreshed.button || refreshed.button.isConnected === false ||
              !isVisible(refreshed.button, true)) {
            await sleep(POLL);
            continue;
          }
          targetButton = refreshed.button;
        } else {
          const retryProblem = await pageProblem();
          if (retryProblem) return {halt: retryProblem};
          if (!currentJobIdExact(id)) {
            await sleep(POLL);
            continue;
          }
          const refreshed = currentJdButtonFor(id, info);
          if (!refreshed || !refreshed.button || refreshed.button.isConnected === false ||
              !isVisible(refreshed.button, true)) {
            await sleep(POLL);
            continue;
          }
          targetButton = refreshed.button;
        }
        if (targetButton.isConnected === false || !isVisible(targetButton, true)) {
          await sleep(POLL);
          continue;
        }
        if (moreClicks === 0) report("Expanding description");
        moreClicks++;
        lastMoreClickAt = Date.now();
        bodyBeforeMore = bodyNow;
        stableBody = null;
        stableCount = 0;
        try { targetButton.click(); } catch {}
        await sleep(POLL);
        continue;
      }
      moreBlocking = false;
      if (moreClicks > 0 && bodyNow === bodyBeforeMore) {
        if (Date.now() - lastMoreClickAt < MORE_STABLE_WAIT) {
          await sleep(POLL);
          continue;
        }
      }

      if (stableBody === bodyNow) stableCount++;
      else { stableBody = bodyNow; stableCount = 1; }

      if (stableCount >= 4) {
        const closed = detectClosed(titleLink, info, jdContainer);
        const easyApply = !closed && hasEasyApply(titleLink, jdContainer);
        return {
          ok: true,
          item: {
            id: id,
            title: info.title,
            company: info.company,
            location: info.location,
            body: bodyNow,
            closed: closed,
            easyApply: easyApply
          }
        };
      }
      await sleep(POLL);
    }
    let code = "detail_timeout";
    if (!sawId) code = "url_mismatch";
    else if (!sawLinks) code = "link_missing";
    else if (!sawTitle) code = "title_mismatch";
    else if (needBodyChange && staleBody) code = "stale_body";
    else if (moreClicks > 0 && (lastBodyNow === bodyBeforeMore || moreBlocking)) code = "more_timeout";
    return {ok: false, code: code};
  }

  function classifySendFailure(reply, thrownError) {
    if (thrownError) {
      const name = thrownError && typeof thrownError.name === "string" ? thrownError.name : "";
      if (name === "TimeoutError" || name === "AbortError") return "send_timeout";
      const message = thrownError && typeof thrownError.message === "string" ? thrownError.message : "";
      if (/(?:timed out|timeout)/i.test(message)) return "send_timeout";
      return "send_failed";
    }
    if (!reply || typeof reply !== "object") return "send_failed";
    const error = typeof reply.error === "string" ? reply.error : "";
    if (/(?:timed out|timeout)/i.test(error)) return "send_timeout";
    if (/session/i.test(error)) return "session_invalid";
    if (/desktop/i.test(error)) return "desktop_error";
    return "send_failed";
  }

  const retryMode = Array.isArray(retryIds);
  const targetedIds = [];
  if (retryMode) {
    const seenRetryIds = new Set();
    for (const raw of retryIds) {
      if (typeof raw !== "string" || !/^\d{1,32}$/.test(raw)) continue;
      if (seenRetryIds.has(raw)) continue;
      seenRetryIds.add(raw);
      targetedIds.push(raw);
    }
    if (!targetedIds.length) return finalSummary();
  }

  const startProblem = await pageProblem();
  if (startProblem) {
    await handleHalt(startProblem, 0, "");
    return finalSummary();
  }

  const preScanProblem = await preScan();
  if (preScanProblem) {
    await handleHalt(preScanProblem, 0, "");
    return finalSummary();
  }

  pageIds = readPageIds();
  const ids = retryMode ? targetedIds.slice() : [...pageIds];
  if (ids.length === 0) {
    report("No jobs found");
    await reportFailure("empty", 0, "");
    return finalSummary();
  }

  const retryQueue = [];

  async function processCard(index, id, announce) {
    const loopProblem = await pageProblem(true);
    if (loopProblem) return {halt: loopProblem};
    if (announce) report("Scanned " + (index + 1) + "/" + ids.length);

    let card = null;
    const cardDeadline = Date.now() + CARD_REACQUIRE;
    while (Date.now() < cardDeadline) {
      const problem = await pageProblem();
      if (problem) return {halt: problem};
      card = findCard(id);
      if (card) break;
      await sleep(POLL);
    }
    const afterCardWait = await pageProblem();
    if (afterCardWait) return {halt: afterCardWait};
    if (!card) return {error: "card_missing"};

    let info = cardInfo(card);
    if (!info.title) {
      const titleDeadline = Date.now() + 600;
      while (Date.now() < titleDeadline && !info.title) {
        const problem = await pageProblem();
        if (problem) return {halt: problem};
        await sleep(60);
        const fresh = findCard(id);
        if (fresh) {
          card = fresh;
          info = cardInfo(card);
        }
      }
    }
    if (!info.title) return {error: "card_invalid"};

    const beforeScroll = await pageProblem();
    if (beforeScroll) return {halt: beforeScroll};
    try {
      if (typeof card.scrollIntoView === "function") card.scrollIntoView({block: "center", inline: "nearest"});
    } catch {}
    await sleep(35);
    const afterScroll = await pageProblem();
    if (afterScroll) return {halt: afterScroll};

    const freshCard = findCard(id) || card;
    try {
      const freshInfo = cardInfo(freshCard);
      if (freshInfo.title) info = freshInfo;
    } catch {}

    const beforeId = currentJobId();
    const beforeSnapshot = currentJdSnapshot();
    let baselineIsTarget = false;
    if (beforeId === id) {
      baselineIsTarget = jobLinksFor(id).some(anchor => linkMatchesTitle(anchor, info.title));
    }
    const baseline = {body: beforeSnapshot.body};
    const needBodyChange = !baselineIsTarget && !!beforeSnapshot.body && beforeSnapshot.body.trim() !== "";

    const beforeClick = await pageProblem(true);
    if (beforeClick) return {halt: beforeClick};
    clickedId = id;
    try {
      if (typeof freshCard.click === "function") freshCard.click();
      else freshCard.dispatchEvent(new MouseEvent("click", {bubbles: true, cancelable: true, view: window}));
    } catch {}

    const detail = await waitForCardDetail(id, info, baseline, needBodyChange);
    if (detail.halt) return {halt: detail.halt};
    if (!detail.ok) return {error: detail.code || "detail_timeout"};
    return {item: detail.item};
  }

  async function deliverItem(index, id, item, isRetry) {
    const beforeSend = await pageProblem(true);
    if (beforeSend) return beforeSend;
    const links = jobLinksFor(id);
    const reason =
      item.id !== id || !currentJobIdExact(id) ? "url_mismatch" :
      !links.length ? "link_missing" :
      !links.some(anchor => linkMatchesTitle(anchor, item.title)) ? "title_mismatch" :
      "";

    if (reason) {
      stats.scanned++;
      stats.failed++;
      await reportFailure(reason, index, id);
      return "";
    }
    report("Sending job");

    let reply = null;
    let sendError = null;
    try { reply = await send(item); } catch (error) { sendError = error; reply = null; }
    const status = reply && typeof reply === "object" ? reply.status : "";
    if (reply && reply.ok === true && ALLOWED_STATUS.has(status)) {
      stats.scanned++;
      stats.received++;
      stats[status]++;
      if (isRetry) stats.recovered++;
      if (!item.body) await diagnoseEvent("missing_body", index, id);
    } else {
      stats.scanned++;
      stats.failed++;
      await reportFailure(classifySendFailure(reply, sendError), index, id);
    }
    return "";
  }

  for (let index = 0; index < ids.length; index++) {
    const id = ids[index];
    if (retryMode) {
      stats.retried++;
      report("Retry " + (index + 1) + "/" + ids.length);
    }
    const outcome = await processCard(index, id, !retryMode);
    if (outcome.halt) {
      await handleHalt(outcome.halt, index, id);
      return finalSummary();
    }
    if (outcome.error) {
      if (outcome.error === "more_timeout") {
        retryQueue.push({index: index, id: id});
        continue;
      }
      stats.scanned++;
      stats.failed++;
      await reportFailure(outcome.error, index, id);
      continue;
    }
    const halt = await deliverItem(index, id, outcome.item, retryMode);
    if (halt) {
      await handleHalt(halt, index, id);
      return finalSummary();
    }
  }

  for (let retryIndex = 0; retryIndex < retryQueue.length; retryIndex++) {
    const {index, id} = retryQueue[retryIndex];
    stats.retried++;
    report("Retry " + (retryIndex + 1) + "/" + retryQueue.length);
    const outcome = await processCard(index, id, false);
    if (outcome.halt) {
      await handleHalt(outcome.halt, index, id);
      return finalSummary();
    }
    if (outcome.error) {
      stats.scanned++;
      stats.failed++;
      await reportFailure(outcome.error, index, id);
      continue;
    }
    const halt = await deliverItem(index, id, outcome.item, true);
    if (halt) {
      await handleHalt(halt, index, id);
      return finalSummary();
    }
  }

  const endProblem = await pageProblem();
  if (endProblem) await handleHalt(endProblem, Math.min(1000, ids.length), "");
  else report("Scan complete");
  return finalSummary();
}
