async function extractJob(expected, options={}) {
  const url = new URL(location.href);
  const match = url.pathname.match(/^\/(?:comm\/)?jobs\/view\/(?:[^/]+-)?(\d+)\/?$/);
  const ids = new Set([...url.searchParams.getAll("currentJobId"), ...url.searchParams.getAll("jobId")]);
  if (match) ids.add(match[1]);
  const [id] = ids;
  if (expected && expected!==id) return {error:"Job ID changed",mismatch:true};
  if (url.protocol !== "https:" || !/^(?:[a-z0-9-]+\.)*linkedin\.com$/.test(url.hostname)
      || !url.pathname.startsWith("/jobs/") && !url.pathname.startsWith("/comm/jobs/")
      || ids.size !== 1 || !/^\d+$/.test(id)) {
    return {code:"mismatch",error:"Open a single LinkedIn job and check the ID in the URL."};
  }
  const original = location.href;
  const manual = !!(options && options.manual);
  const visible = (el, allowAriaHidden) => {
    if (!el || typeof el.getClientRects !== "function" || !el.getClientRects().length) return false;
    for (let p = el; p && p !== document.body; p = p.parentElement) {
      if (p.hidden) return false;
      if (p.style && (p.style.display === "none" || p.style.visibility === "hidden" || p.style.opacity === "0")) return false;
      if (typeof getComputedStyle === "function") {
        let style;
        try { style = getComputedStyle(p); } catch {}
        if (style && (style.visibility === "hidden" || style.display === "none" || style.opacity === "0")) return false;
      }
      if (p.getAttribute && (p.getAttribute("hidden") !== null ||
          (p.getAttribute("aria-hidden") === "true" && !(allowAriaHidden === true && p === el)))) return false;
    }
    return true;
  };
  const heading = /^(?:about (?:the|this) job|关于此职位|职位简介|职位描述)[:：]?$/i;
  const closedLine = /^(?:not currently accepting applications|no longer accepting applications)$/i;
  const stop = /^(?:benefits found in job post|set alert for (?:similar jobs|this job).*|about the company|(?:more jobs|similar jobs|recommended jobs)(?: for you)?(?:\s*\(\d+\))?|jobs you may be interested in|see how you compare.*|put your best foot forward.*|meet the hiring team|seniority level|关于公司|相似职位|职位福利)[:：]?$/i;
  const benefits = /^(?:benefits found in job post|职位福利)[:：]?$/i;
  const more = /^(?:…|\.{3})?\s*(?:(?:see|show|read)\s+)?more$|^(?:…|\.{3})?\s*(?:展开|显示更多|查看更多)$/i;
  const less = /^(?:…|\.{3})?\s*(?:(?:see|show|read)\s+)?less$|^收起$/i;
  const fold = /(?:…|\.{3})\s*(?:more|see more|show more|read more|展开|显示更多|查看更多)?$/i;
  const explicitMore = /(?:…|\.{3})\s*(?:more|see\s+more|show\s+more|read\s+more|展开|显示更多|查看更多)$/i;
  const clickMore = /^click\s+(?:on\s+)?(?:show|see|read)\s+more\b/i;
  const split = text => text.split(/\r?\n/).map(s => s.replace(/\s+/g," ").trim()).filter(Boolean);
  const endsEllipsis = s => /(?:…|\.{3})\s*$/.test(s);
  const hasMoreMarker = lines => lines.some(s => more.test(s) || clickMore.test(s)) ||
    lines.length > 0 && (fold.test(lines[lines.length - 1]) ||
      lines.slice(0, -1).some(s => explicitMore.test(s)));
  const endsWithEllipsis = lines => lines.length > 0 && endsEllipsis(lines[lines.length - 1]);
  const contains = (a,b) => {
    if (!a || !b || a === b) return false;
    if (typeof a.contains === "function") {
      try { return !!a.contains(b); } catch {}
    }
    for (let p = b.parentElement; p; p = p.parentElement) if (p === a) return true;
    return false;
  };
  const inMain = (el,main) => {
    if (!el || !main || el === main) return false;
    if (contains(main,el)) return true;
    for (let p = el; p; p = p.parentElement) if (p === main) return true;
    return false;
  };
  const precedes = (a,b) => {
    if (!b) return true;
    if (a === b || contains(b,a)) return false;
    if (typeof a.compareDocumentPosition === "function") {
      try {
        const pos = a.compareDocumentPosition(b);
        if (pos & 4) return true;
        if (pos & 2) return false;
      } catch {}
    }
    try {
      const all = [...document.querySelectorAll("*")];
      const i = all.indexOf(a), j = all.indexOf(b);
      if (i >= 0 && j >= 0) return i < j;
    } catch {}
    return false;
  };
  function excludedFromTop(el, main) {
    for (let p = el; p && p !== main; p = p.parentElement) {
      if (p.tagName && /^(?:ASIDE|NAV|FOOTER)$/i.test(p.tagName)) return true;
      const role = p.getAttribute ? p.getAttribute("role") || "" : p.role || "";
      if (/^(?:complementary|navigation)$/i.test(role)) return true;
      const id = p.id || (p.getAttribute && p.getAttribute("id")) || "";
      const cls = typeof p.className === "string" ? p.className : (p.getAttribute && p.getAttribute("class")) || "";
      const aria = (p.getAttribute && p.getAttribute("aria-label")) || "";
      const testid = (p.getAttribute && p.getAttribute("data-testid")) || "";
      if (id === "job-details" || /(?:^|\s)(?:jobs-description__content|show-more-less-html__markup)(?:\s|$)/.test(cls)) return true;
      const meta = [id,cls,aria,testid].join(" ");
      if (/(?:jobs-description__content|show-more-less-html__markup|similar|recommend|related|more-jobs|more_jobs|jobs-you-may|sidebar|side-panel|sidepanel|aside|right-rail|rightrail|complementary)/i.test(meta)) return true;
    }
    if (el.closest) {
      try {
        if (el.closest("aside,nav,footer,[role='complementary'],[role='navigation'],#job-details,.jobs-description__content,.show-more-less-html__markup")) return true;
      } catch {}
    }
    return false;
  }
  function closedCard() {
    const main = document.querySelector ? document.querySelector("main") : null;
    if (!main) return false;
    const textOf = el => ((el.innerText ?? el.textContent ?? "") + "").replace(/\s+/g," ").trim();
    const allHeads = [...document.querySelectorAll('h1,h2,h3,h4,[role="heading"]')];
    const about = allHeads.find(el => visible(el) && heading.test((el.innerText || "").trim()) && inMain(el,main));
    let descs = [];
    try {
      descs = [...document.querySelectorAll("#job-details,.jobs-description__content,.show-more-less-html__markup")]
        .filter(el => inMain(el,main));
    } catch {}
    const bounds = [about, ...descs].filter(Boolean);
    // Fast path for the current LinkedIn layout: one shared Primary content
    // section, classless top wrapper divs, a plain p title/company link card
    // (no h1 or Verified badge), Remote/Full-time tag links, and the closed
    // notice as a nested div>div>div>p. Fall back to the generic scan below.
    try {
      const primary = main.querySelector ? main.querySelector('section[aria-label="Primary content"]') : null;
      if (primary && inMain(primary, main)) {
        const companyOf = a => {
          const raw = (a && ((a.getAttribute && a.getAttribute("href")) || a.href)) || "";
          let href = raw;
          try { href = new URL(raw, location.href).pathname; } catch {}
          const m = href.match(/\/company\/([^/?#]+)/i);
          return m ? m[1].toLowerCase() : null;
        };
        const firstCompany = [...primary.querySelectorAll('a[href*="/company/"]')]
          .find(a => visible(a) && !excludedFromTop(a, main) && companyOf(a));
        if (firstCompany) {
          const firstCompanyKey = companyOf(firstCompany);
          const inRecommended = el => {
            for (let p = el; p && p !== primary && p !== main; p = p.parentElement) {
              if (p.tagName && /^(?:ASIDE|NAV|FOOTER)$/i.test(p.tagName)) return true;
              const meta = [
                p.id || "",
                typeof p.className === "string" ? p.className : (p.getAttribute && p.getAttribute("class")) || "",
                (p.getAttribute && (p.getAttribute("aria-label") || "")) || "",
                (p.getAttribute && (p.getAttribute("data-testid") || "")) || ""
              ].join(" ");
              if (/(?:similar|recommend|related|more[-_]jobs|jobs[-_]you[-_]may|people[-_]also|other[-_]jobs|jobs[-_]for[-_]you|suggested)/i.test(meta)) return true;
            }
            return false;
          };
          const aiHeads = [...primary.querySelectorAll('h1,h2,h3,h4,[role="heading"]')]
            .filter(el => visible(el) && /^use ai to assess how you fit\b/i.test(textOf(el)));
          const tagPattern = /^(?:full[\s-]?time|part[\s-]?time|contract(?:or)?|temporary|intern(?:ship)?|volunteer|freelance|permanent|casual|remote|on[\s-]?site|in[\s-]?person|hybrid|work from home|wfh|全职|兼职|合同工?|临时|实习生?|志愿者|自由职业|正式|远程|混合办公|现场办公|居家办公)$/i;
          const isOtherJobLink = a => {
            const raw = (a.getAttribute && a.getAttribute("href")) || "";
            if (!raw || raw === "#") return false;
            let path = raw, search = "";
            try {
              const u = new URL(raw, location.href);
              path = u.pathname; search = u.search;
            } catch {}
            if (!/\/jobs\/(?:view|collections|search)/i.test(path) && !/currentJobId=/i.test(search)) return false;
            const m = raw.match(/(?:jobs\/view\/(?:[^/?#]+-)?(\d+)|currentJobId=(\d+))/i);
            const jid = m ? (m[1] || m[2]) : null;
            return !jid || jid !== id;
          };
          const ps = primary.querySelectorAll ? [...primary.querySelectorAll("p")] : [];
          for (const p of ps) {
            if (!visible(p)) continue;
            const text = ((p.innerText ?? p.textContent ?? "") + "").replace(/\s+/g," ").trim();
            if (!closedLine.test(text)) continue;
            if (excludedFromTop(p, main) || inRecommended(p)) continue;
            if (p.closest && p.closest("#job-details,.jobs-description__content,.show-more-less-html__markup")) continue;
            if (bounds.some(b => b === p || contains(b, p) || precedes(b, p))) continue;
            if (aiHeads.some(h => contains(h, p) || precedes(h, p))) continue;
            let card = null;
            for (let d = p.parentElement; d && d !== primary && d !== main; d = d.parentElement) {
              if (!inMain(d, main)) break;
              if (d.tagName && /^DIV$/i.test(d.tagName) && contains(d, firstCompany)) { card = d; break; }
            }
            if (!card) continue;
            if (bounds.some(b => b === card || contains(card, b))) continue;
            if (card.querySelector && card.querySelector("#job-details,.jobs-description__content,.show-more-less-html__markup")) continue;
            const cardText = ((card.innerText ?? card.textContent ?? "") + "").replace(/\s+/g," ").trim();
            if (/use ai to assess how you fit|about (?:the|this) job|关于此职位|职位简介|职位描述/i.test(cardText)) continue;
            if (aiHeads.some(h => contains(card, h))) continue;
            const companies = [...card.querySelectorAll('a[href*="/company/"]')].map(companyOf).filter(Boolean);
            if (companies.some(k => k !== firstCompanyKey)) continue;
            const links = [...card.querySelectorAll("a[href]")];
            if (links.some(isOtherJobLink)) continue;
            const tagEls = [...card.querySelectorAll('a,button,[role="button"],li,span')];
            let hasTag = false;
            for (const el of tagEls) {
              if (!visible(el)) continue;
              if (el.closest && el.closest("p, a[href*='/company/']")) continue;
              const raw = (el.getAttribute && el.getAttribute("href")) || "";
              if (/\/jobs\/|\/company\//i.test(raw)) continue;
              const t = ((el.innerText ?? el.textContent ?? "") + "").replace(/\s+/g," ").trim();
              if (t && t.length <= 30 && tagPattern.test(t)) { hasTag = true; break; }
            }
            if (!hasTag) continue;
            return true;
          }
        }
      }
    } catch {}
    let titleHeads = [];
    try {
      titleHeads = main.querySelectorAll ? [...main.querySelectorAll("h1,h2")] : [];
    } catch {}
    if (!titleHeads.length) titleHeads = allHeads.filter(el => inMain(el,main) && /^H[12]$/i.test(el.tagName || ""));
    const title = titleHeads.find(el => visible(el) && !heading.test(textOf(el)) && !excludedFromTop(el,main));
    if (!title) return false;
    const semantic = el => {
      if (!el || el === main) return false;
      if (/^(?:SECTION|ARTICLE|LI)$/i.test(el.tagName || "")) return true;
      const role = (el.getAttribute && el.getAttribute("role")) || el.role || "";
      if (/^(?:article|listitem|region)$/i.test(role)) return true;
      const id = el.id || (el.getAttribute && el.getAttribute("id")) || "";
      const cls = typeof el.className === "string" ? el.className : (el.getAttribute && el.getAttribute("class")) || "";
      const testid = (el.getAttribute && el.getAttribute("data-testid")) || "";
      return /(?:^|[\s_-])(?:card|job-card|jobcard|top-card|details-card|job-details-card)(?:$|[\s_-])/i
        .test([id,cls,testid].join(" "));
    };
    let card = null;
    for (let p = title.parentElement; p && p !== main && inMain(p,main); p = p.parentElement) {
      if (semantic(p)) { card = p; break; }
    }
    const scope = card || main;
    const inOtherSection = el => {
      for (let p = el; p && p !== main; p = p.parentElement) {
        if (!inMain(p,main)) break;
        if (semantic(p) && p !== card && !contains(p,title)) return true;
      }
      return false;
    };
    let candidates = [];
    try { candidates = scope.querySelectorAll ? [...scope.querySelectorAll("*")] : []; } catch {}
    if (!candidates.length) {
      try {
        candidates = [...document.querySelectorAll("*")].filter(el =>
          inMain(el,main) && (scope === main || contains(scope,el)));
      } catch {}
    }
    for (const el of candidates) {
      if (!visible(el) || el === main || !inMain(el,main)) continue;
      if (bounds.length && !bounds.every(b => !contains(b,el) && precedes(el,b))) continue;
      const text = ((el.innerText ?? el.textContent ?? "") + "").replace(/\s+/g," ").trim();
      if (!closedLine.test(text)) continue;
      if (excludedFromTop(el,main)) continue;
      if (inOtherSection(el)) continue;
      if (!card && !precedes(title,el)) continue;
      return true;
    }
    return false;
  }
  const retry = {code:"folded",error:"Click … more under About the job and try again."};
  function inspect() {
    if (location.href !== original) return {code:"mismatch",error:"The page changed. Read the job again."};
    if (!manual && closedCard()) return {id,closed:true};
    const heads = [...document.querySelectorAll('h1,h2,h3,h4,[role="heading"]')]
      .filter(el => visible(el) && heading.test(el.innerText.trim()));
    if (heads.length > 1) return {code:"ambiguous",error:"Multiple descriptions found. Select and copy one manually."};
    const headingEl = heads[0];
    const limitSection = headingEl?.closest ? headingEl.closest("section,article") : null;
    let isolated = null;
    if (headingEl) {
      const mainEl = document.querySelector ? document.querySelector("main") : null;
      const limit = limitSection || mainEl;
      const textOf = el => ((el.innerText ?? el.textContent ?? "") + "").trim();
      const isOtherJobLink = a => {
        const raw = (a.getAttribute && a.getAttribute("href")) || "";
        if (!raw || raw === "#") return false;
        let path = raw, search = "";
        try {
          const u = new URL(raw, location.href);
          path = u.pathname; search = u.search;
        } catch {}
        if (!/\/jobs\/(?:view|collections|search)/i.test(path) && !/currentJobId=/i.test(search)) return false;
        const m = raw.match(/(?:jobs\/view\/(?:[^/?#]+-)?(\d+)|currentJobId=(\d+))/i);
        const jid = m ? (m[1] || m[2]) : null;
        return !jid || jid !== id;
      };
      const recommend = /^(?:similar jobs|recommended jobs|more jobs|jobs you may be interested in|about the company|meet the hiring team|people also viewed|other jobs|jobs for you|相似职位|相关职位|其他职位|推荐职位)[:：]?$/i;
      const isolatedCandidate = el => {
        if (!el || !/^DIV$/i.test(el.tagName || "") || !visible(el)) return false;
        if (limit && !contains(limit, el)) return false;
        if (!contains(el, headingEl)) return false;
        const lines = split(textOf(el));
        if (!lines.length || !heading.test(lines[0])) return false;
        const tail = lines.slice(1);
        const stopAt = tail.findIndex(s => stop.test(s) || recommend.test(s));
        let jdLines = tail;
        if (stopAt >= 0) {
          if (!benefits.test(tail[stopAt])) return false;
          if (tail.slice(stopAt + 1).some(s => stop.test(s) || recommend.test(s))) return false;
          jdLines = tail.slice(0, stopAt);
        }
        if (!jdLines.length || jdLines.join("\n").length < 120) return false;
        const normText = c => ((c.innerText ?? c.textContent ?? "") + "").replace(/\s+/g," ").trim();
        let allowedBenefitsH2 = null;
        const otherH2 = [...el.querySelectorAll('h2,[role="heading"]')].filter(c => {
          if (c === headingEl || !visible(c)) return false;
          const isH2 = /^H2$/i.test(c.tagName || "") ||
            ((c.getAttribute && c.getAttribute("aria-level")) === "2");
          if (!isH2) return false;
          if (!allowedBenefitsH2 && benefits.test(normText(c)) && precedes(headingEl, c)) {
            allowedBenefitsH2 = c;
            return false;
          }
          return true;
        });
        if (otherH2.length) return false;
        const otherAbout = [...el.querySelectorAll('h1,h2,h3,h4,[role="heading"]')]
          .filter(c => c !== headingEl && visible(c) && heading.test(textOf(c)));
        if (otherAbout.length) return false;
        const links = [...el.querySelectorAll('a[href]')].filter(visible);
        if (links.some(isOtherJobLink)) return false;
        return true;
      };
      for (let p = headingEl.parentElement; p && p !== limit && p !== document.body; p = p.parentElement) {
        if (!/^DIV$/i.test(p.tagName || "") || !visible(p)) continue;
        if (isolatedCandidate(p)) { isolated = p; break; }
      }
    }
    const benefitsHeadingEl = isolated ? (() => {
      try {
        for (const c of isolated.querySelectorAll("*")) {
          if (!visible(c) || c === headingEl || contains(c, headingEl)) continue;
          const t = ((c.innerText ?? c.textContent ?? "") + "").replace(/\s+/g," ").trim();
          if (!benefits.test(t) || !precedes(headingEl, c)) continue;
          return c;
        }
      } catch {}
      return null;
    })() : null;
    const outsideJobControl = control => {
      if (!control) return true;
      if (benefitsHeadingEl && (control === benefitsHeadingEl ||
          contains(benefitsHeadingEl, control) || precedes(benefitsHeadingEl, control))) return true;
      try {
        if (control.closest && control.closest('h1,h2,h3,h4,[role="heading"]')) return true;
      } catch {}
      return false;
    };
    const section = limitSection;
    let nodes = isolated ? [] : [...document.querySelectorAll("#job-details,.jobs-description__content,.show-more-less-html__markup")]
      .filter(el => visible(el) && (!section || section.contains(el))
        && (el.id === "job-details" || el.matches(".jobs-description__content") ||
            el.closest("#job-details,.jobs-description__content") || section && section.innerText.trim().match(/^about (the|this) job\b/i)));
    nodes = nodes.filter(el => !nodes.some(other => other !== el && el.contains(other)));
    if (nodes.length > 1) return {code:"ambiguous",error:"Cannot isolate the description. Select and copy it manually."};
    const node = isolated || nodes[0] || section || document.querySelector("main");
    if (!node) return {code:"missing",error:"About the job not found. Copy the text manually."};
    const lines = split(node.innerText);
    const starts = lines.map((s,i)=>heading.test(s)?i:-1).filter(i=>i>=0);
    if (starts.length > 1) return {code:"ambiguous",error:"Multiple descriptions found. Select and copy one manually."};
    if (!starts.length && !nodes.length) return {code:"missing",error:"Job description heading not found."};
    const start = starts[0] ?? -1;
    const tail = lines.slice(start+1);
    const end = tail.findIndex(s=>stop.test(s) || less.test(s));
    const content = end < 0 ? tail : tail.slice(0,end);
    const body = content.join("\n").replace(/(?:…|\.{3})\s*(?:less|收起)$/i,"").trim();
    if (/^(?:loading|加载中|正在加载)[. …]*$/i.test(body)) return {code:"unstable",error:"The description is loading. Try again shortly."};
    // Only a control between the real heading and the end of this description is eligible.
    const scope = isolated || section || node.closest("section,article") || node;
    if (isolated) {
      const quick = [...isolated.querySelectorAll("button")].filter(el => {
        if (!/^BUTTON$/i.test(el.tagName || "") || el.disabled) return false;
        if (el.closest && el.closest("a,form")) return false;
        if (outsideJobControl(el)) return false;
        const label = ((el.innerText ?? el.textContent ?? "") + "").trim();
        if (!label || label.length > 30 || !more.test(label)) return false;
        return visible(el, true);
      });
      if (quick.length === 1) return {button: quick[0]};
    }
    const targets = new Set();
    for (const el of scope.querySelectorAll('button,[role="button"],span')) {
      if (!visible(el) || el.closest("a,form")) continue;
      const label = el.innerText.trim();
      if (label.length>30 || !more.test(label)) continue;
      const own = el.closest('button,[role="button"]');
      if (!own && el.tagName==="SPAN") {
        const nested = [...el.querySelectorAll('button,[role="button"],span')]
          .filter(c => c !== el && visible(c) && more.test((c.innerText||"").trim()));
        if (nested.length) continue;
      }
      const control = own || el;
      if (!more.test(control.innerText.trim()) || control.disabled) continue;
      if (outsideJobControl(control)) continue;
      if (control.tagName==="SPAN" && control.getAttribute("role")!=="button" &&
          getComputedStyle(control).cursor!=="pointer" && !control.onclick) continue;
      const range = document.createRange();
      range.selectNodeContents(scope);
      range.setEndBefore(control);
      const prior = range.toString().replace(/\s+/g," ");
      const marker = [...prior.matchAll(/about (?:the|this) job|关于此职位|职位简介|职位描述/ig)].pop();
      if (!marker && (!nodes.length || !node.contains(control))) continue;
      const preceding = prior.slice(marker?.index ?? 0);
      if (/benefits found in job post|set alert for similar jobs|about the company|see how you compare|more jobs|similar jobs|关于公司|相似职位/i.test(preceding)) continue;
      if (!node.contains(control) && !(node.compareDocumentPosition(control)&4)) continue;
      if (!node.contains(control) && !/description|job.details/i.test(control.getAttribute("aria-label")||"") &&
          control.parentElement!==node.parentElement && !fold.test(body)) continue;
      targets.add(control);
    }
    if (isolated) {
      const buttonTargets = [...targets].filter(c =>
        /^BUTTON$/i.test(c.tagName || "") ||
        (c.getAttribute && c.getAttribute("role") === "button"));
      if (buttonTargets.length === 1) return {button: buttonTargets[0]};
      if (buttonTargets.length > 1) return retry;
    }
    if (targets.size>1) return retry;
    if (targets.size) return {button:[...targets][0]};
    if (hasMoreMarker(content) || endsWithEllipsis(content) ||
        node.scrollHeight > node.clientHeight + 4 && ["hidden","clip"].includes(getComputedStyle(node).overflowY)) return retry;
    if (!nodes.length && end<0 && (start>0 || node.tagName==="MAIN")) return {code:"boundary",error:"Cannot find the end of the description. Copy it manually."};
    if (body.length < 120 || body.length > 150000 ||
        /^(?:sign in to view|security verification|upload resume|first name|submit application|show match details|tailor my resume|candidates who clicked apply)/im.test(body)) {
      return {code:"short",error:"The description may be incomplete. Check the page and copy it manually."};
    }
    return {id,body};
  }
  let initial = inspect();
  if (initial.closed) {
    let stable = 1;
    for (let i = 0; i < 3 && stable < 2; i++) {
      await new Promise(resolve => setTimeout(resolve,160));
      const next = inspect();
      if (next.closed) stable++;
      else { initial = next; break; }
    }
    if (stable >= 2) return {id,closed:true};
  }
  if (!initial.button) return initial;
  initial.button.click();
  let previous;
  for (let i=0;i<15;i++) {
    await new Promise(resolve=>setTimeout(resolve,160));
    const next = inspect();
    if (next.body && next.body===previous && i>=2) return next;
    previous=next.body;
  }
  return retry;
}

async function transfer(currentTab) {
  const tab = currentTab || (await chrome.tabs.query({active:true,currentWindow:true}))[0];
  const url = new URL(tab.url);
  if (url.protocol !== "https:" || !/(^|\.)linkedin\.com$/.test(url.hostname))
    return "Open a LinkedIn job first.";
  const [{result}] = await chrome.scripting.executeScript({target:{tabId:tab.id},func:extractJob,args:[null,{manual:true}]});
  if (result.error) return result.error;
  const text = "JPH-LINKEDIN-V1 " + result.id + "\nAbout the job\n" + result.body;
  const pre = document.createElement("pre");
  pre.textContent = text;
  await navigator.clipboard.write([new ClipboardItem({
    "text/plain":new Blob([text],{type:"text/plain"}),
    "text/html":new Blob([pre.outerHTML],{type:"text/html"})
  })]);
  return "Copied job " + result.id + ", Total " + result.body.length + " characters. Check the description and location in the library before saving.";
}
// A same-document navigation can leave the original URL in MessageSender.
// Recognizing its site alone never authorizes a search import.
function searchSite(href) {
  if (typeof href !== "string" || href !== href.trim()) return null;
  let url;
  try { url = new URL(href); } catch { return null; }
  if (url.protocol !== "https:" || url.port || url.username || url.password) return null;
  const host = url.hostname;
  if (host === "www.linkedin.com") return "linkedin";
  if (host === "au.indeed.com") return "indeed";
  if (["au.seek.com", "www.seek.com.au", "seek.com.au"].includes(host)) return "seek";
  return null;
}

function searchSource(href) {
  const site = searchSite(href);
  if (!site) return null;
  const path = new URL(href).pathname;
  if (site === "linkedin" && /^\/jobs\/(?:search-results|search)\//.test(path)) return site;
  if (site === "indeed" && /^\/jobs\/?$/.test(path)) return site;
  if (site === "seek" && /^\/(?:[^/]+-)?jobs(?:-in-[^/]+)?(?:\/in-[^/]+)?\/?$/i.test(path)) return site;
  return null;
}

function isSearchPage(href) {
  return searchSource(href) !== null;
}

async function startSearchImport(tabId, source = "linkedin") {
  if (!["linkedin", "seek", "indeed"].includes(source)) throw new Error("Invalid source");
  if (!Number.isInteger(tabId) || tabId < 0) throw new Error("Invalid tab");
  await chrome.scripting.executeScript({
    target: {tabId},
    world: "ISOLATED",
    files: source === "linkedin" ? ["search_cards.js", "search_start.js"]
      : ["search_" + source + ".js", "search_board.js", "search_start.js"]
  });
}

async function initPopup() {
  const statusEl = document.getElementById("status");
  const panel = document.getElementById("search-panel");
  let tab = null;
  try {
    [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  } catch {}
  if (tab && isSearchPage(tab.url)) {
    const source = searchSource(tab.url);
    if (statusEl) statusEl.textContent = source === "linkedin"
      ? "Import all jobs on this page or copy the selected job."
      : (source === "seek" ? "SEEK" : "Indeed") + " · Keep both panes visible to import jobs with full descriptions.";
    if (panel) {
      panel.hidden = false;
      if (panel.removeAttribute) panel.removeAttribute("hidden");
    }
    const wake = document.getElementById("wake-main");
    if (wake && wake.setAttribute) wake.setAttribute("href", "jph-import://open");
    const copyBtn = document.getElementById("copy-current");
    const importBtn = document.getElementById("import-search");
    if (copyBtn) copyBtn.hidden = source !== "linkedin";
    if (copyBtn && source === "linkedin") copyBtn.addEventListener("click", async () => {
      if (copyBtn.disabled) return;
      copyBtn.disabled = true;
      if (statusEl) statusEl.textContent = "Copying current job…";
      try {
        const message = await transfer();
        if (statusEl) statusEl.textContent = message;
      } catch {
        if (statusEl) statusEl.textContent = "Could not extract the description. Refresh and retry, or use Ctrl+C.";
      } finally {
        copyBtn.disabled = false;
      }
    });
    if (importBtn) importBtn.addEventListener("click", async () => {
      if (importBtn.disabled) return;
      importBtn.disabled = true;
      if (statusEl) statusEl.textContent = "Starting import…";
      try {
        const [active] = await chrome.tabs.query({active:true,currentWindow:true});
        if (!active || active.id !== tab.id || searchSource(active.url) !== source || !Number.isInteger(active.id))
          throw new Error("not-search");
        await startSearchImport(active.id, source);
        if (statusEl) statusEl.textContent = "Import started. Follow progress on the page. You can close this popup.";
      } catch {
        if (statusEl) statusEl.textContent = "Could not start import. Refresh the results and try again. Open the desktop app if needed.";
      } finally {
        importBtn.disabled = false;
      }
    });
    return;
  }
  if (panel) panel.hidden = true;
  if (tab && /^https:\/\/(?:au\.indeed\.com|au\.seek\.com|(?:www\.)?seek\.com\.au)\//.test(tab.url)) {
    if (statusEl) statusEl.textContent = "Start on a results page. Select a job and check that its full description appears on the right.";
    return;
  }
  try {
    const message = await transfer(tab);
    if (statusEl) statusEl.textContent = message;
  } catch {
    if (statusEl) statusEl.textContent = "Could not extract the description. Refresh and retry, or use Ctrl+C.";
  }
}

if (typeof module !== "undefined") module.exports = {extractJob,transfer,searchSource,isSearchPage,startSearchImport,initPopup};
else if (typeof document!=="undefined") initPopup().catch(() => {});
