(() => {
  "use strict";

  const SEARCH_BASE = "http://127.0.0.1:47631";
  const START_TIMEOUT = 20000;
  const ITEM_TIMEOUT = 8000;
  const EVENT_TIMEOUT = 8000;
  const END_TIMEOUT = 8000;
  const ACTIONS = new Set(["jph-search-ready", "jph-search-start", "jph-search-item", "jph-search-event", "jph-search-end"]);
  const STATUSES = new Set(["added", "updated", "existing", "archived", "deleted", "partial"]);
  const EVENT_CODES = new Set([
    "begin", "done", "stop", "filter", "left", "login", "empty", "no_detail", "exception",
    "card_missing", "card_invalid", "url_mismatch", "link_missing", "title_mismatch",
    "stale_body", "more_timeout", "detail_timeout", "send_failed", "send_timeout",
    "session_invalid", "desktop_error", "missing_body"
  ]);

  const ERR_ID = "Invalid extension ID";
  const ERR_FRAME = "Invalid source frame";
  const ERR_TAB = "Invalid source tab";
  const ERR_ORIGIN = "Site does not match this page";
  const ERR_URL = "Invalid source URL";
  const ERR_TAB_URL = "Invalid tab URL";
  const ERR_SCRIPT = "Page validation failed. Refresh and retry";
  const ERR_RESULT = "Invalid page state. Refresh and retry";
  const ERR_LIVE_FRAME = "Frame mismatch. Refresh and retry";
  const ERR_DOC = "Invalid page document. Refresh and retry";
  const ERR_DOC_CHANGED = "Document changed. Refresh and retry";
  const ERR_NOT_SEARCH = "Refresh a results page and retry";

  function liveSearchLocation() {
    try {
      const url = new URL(location.href);
      if (url.protocol !== "https:" || url.hostname !== "www.linkedin.com" || url.port !== "" ||
          url.username !== "" || url.password !== "") return false;
      return url.pathname.startsWith("/jobs/search-results/") ||
        url.pathname.startsWith("/jobs/search/");
    } catch {
      return false;
    }
  }

  function liveBoardLocation() {
    // Never pass query parameters, tracking IDs or the page content to the worker.
    return location.origin + location.pathname;
  }

  async function verifyLiveSearch(sender, site, origin) {
    if (!chrome.scripting || typeof chrome.scripting.executeScript !== "function") return ERR_SCRIPT;
    let results;
    try {
      results = await chrome.scripting.executeScript({
        target: {tabId: sender.tab.id, frameIds: [0]},
        world: "ISOLATED",
        func: site === "linkedin" ? liveSearchLocation : liveBoardLocation
      });
    } catch {
      return ERR_SCRIPT;
    }
    if (!Array.isArray(results) || results.length !== 1) return ERR_RESULT;
    const item = results[0];
    if (!item || typeof item !== "object" || Array.isArray(item)) return ERR_RESULT;
    if (item.frameId !== 0) return ERR_LIVE_FRAME;
    if (item.documentId !== undefined &&
        (typeof item.documentId !== "string" || !item.documentId)) return ERR_DOC;
    if (sender.documentId !== undefined) {
      if (typeof sender.documentId !== "string" || !sender.documentId) return ERR_DOC;
      if (typeof item.documentId !== "string" || !item.documentId) return ERR_DOC;
      if (item.documentId !== sender.documentId) return ERR_DOC_CHANGED;
    }
    if (site !== "linkedin") {
      if (searchSource(item.result) !== site) return ERR_NOT_SEARCH;
      return new URL(item.result).origin === origin ? null : ERR_ORIGIN;
    }
    if (item.result === false) return ERR_NOT_SEARCH;
    if (item.result !== true) return ERR_RESULT;
    return null;
  }

  async function senderError(sender) {
    if (!sender || typeof sender !== "object" || Array.isArray(sender)) return ERR_ID;
    if (sender.id !== chrome.runtime.id) return ERR_ID;
    if (sender.frameId !== 0) return ERR_FRAME;
    if (!sender.tab || typeof sender.tab !== "object" || Array.isArray(sender.tab) ||
        !Number.isInteger(sender.tab.id) || sender.tab.id < 0) return ERR_TAB;
    const site = searchSite(sender.url);
    if (!site) return ERR_URL;
    const origin = new URL(sender.url).origin;
    if (sender.origin !== undefined && sender.origin !== origin &&
        sender.origin !== "chrome-extension://" + chrome.runtime.id) return ERR_ORIGIN;
    const tabUrl = sender.tab.url;
    if (tabUrl !== undefined && tabUrl !== "" &&
        (searchSite(tabUrl) !== site || new URL(tabUrl).origin !== origin)) return ERR_TAB_URL;
    if (searchSource(sender.url) === site && (tabUrl === undefined || searchSource(tabUrl) === site)) return null;
    return verifyLiveSearch(sender, site, origin);
  }

  function isToken(value) {
    return typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
  }

  // Only display known desktop messages, never arbitrary server text.
  const desktopMessages = new Set([
    "Approval timed out",
    "Cannot read request",
    "Desktop timed out",
    "Endpoint not found",
    "Event field mismatch",
    "Import denied",
    "Internal error",
    "Invalid posting ID",
    "Invalid request data",
    "Invalid session",
    "Job archived",
    "Job field mismatch",
    "Job save failed",
    "Malformed request",
    "Method not allowed",
    "Open desktop app",
    "Request too large",
    "Service stopping",
    "Session ended",
    "Session mismatch",
    "Source check failed",
    "Source error",
    "Unexpected result",
    "User declined"
]);

  function shortError(value, fallback) {
    if (typeof value !== "string") return fallback;
    const text = value.trim();
    if (!text || text.length > 40 || /[\r\n]/.test(text) || !desktopMessages.has(text)) return fallback;
    return text;
  }

  function validId(id, source) {
    return typeof id === "string" && (source === "indeed" ? /^[0-9a-f]{16}$/ : /^\d{1,32}$/).test(id);
  }

  function normalizeItem(item, source) {
    if (!item || typeof item !== "object" || Array.isArray(item)) return null;
    if (!validId(item.id, source)) return null;
    const out = {id: item.id};
    for (const key of ["title", "company", "location", "body"]) {
      if (typeof item[key] !== "string") return null;
      out[key] = item[key];
    }
    if (typeof item.closed !== "boolean" || typeof item.easyApply !== "boolean") return null;
    out.closed = item.closed;
    out.easyApply = item.easyApply;
    return out;
  }

  function normalizeResult(data) {
    if (data.status === undefined) return {ok: true};
    if (typeof data.status !== "string" || !STATUSES.has(data.status)) {
      return {ok: false, error: "Unexpected desktop response"};
    }
    return {ok: true, status: data.status};
  }

  function normalizeEvent(event, source) {
    if (!event || typeof event !== "object" || Array.isArray(event)) return null;
    const keys = Object.keys(event);
    if (keys.length !== 4) return null;
    for (const key of ["page", "index", "id", "code"]) {
      if (!Object.prototype.hasOwnProperty.call(event, key)) return null;
    }
    if (!Number.isInteger(event.page) || event.page < 1 || event.page > 100000) return null;
    if (!Number.isInteger(event.index) || event.index < 0 || event.index > 1000) return null;
    if (event.id !== "" && !validId(event.id, source)) return null;
    if (typeof event.code !== "string" || !EVENT_CODES.has(event.code)) return null;
    return {page: event.page, index: event.index, id: event.id, code: event.code};
  }

  async function postSearch(source, path, token, payload, timeoutMs, messages) {
    const headers = {
      "Content-Type": "application/json",
      "X-JPH-Search": source === "linkedin" ? "1" : "1-" + source
    };
    if (token !== undefined) headers["X-JPH-Session"] = token;
    let response;
    try {
      // Origin is supplied by the browser as chrome-extension://<id>; never set it manually.
      response = await fetch(SEARCH_BASE + path, {
        method: "POST",
        headers,
        body: JSON.stringify(payload),
        cache: "no-store",
        credentials: "omit",
        redirect: "error",
        signal: AbortSignal.timeout(timeoutMs)
      });
    } catch (error) {
      const timedOut = !!error && (error.name === "TimeoutError" || error.name === "AbortError");
      return {ok: false, error: timedOut ? messages.timeout : messages.network};
    }
    if (response.redirected === true) return {ok: false, error: "Unexpected desktop response"};
    let data = null;
    try { data = await response.json(); } catch {}
    if (response.ok === false) {
      const detail = data && data.error !== undefined ? data.error : undefined;
      return {ok: false, error: shortError(detail, "Unexpected desktop response")};
    }
    if (!data || typeof data !== "object" || Array.isArray(data)) {
      return {ok: false, error: "Unexpected desktop response"};
    }
    if (data.ok === false) return {ok: false, error: shortError(data.error, "Desktop processing failed")};
    if (data.ok !== true) return {ok: false, error: "Unexpected desktop response"};
    return {ok: true, data};
  }

  async function startSession(source) {
    const result = await postSearch(source, "/search/start", undefined, {}, START_TIMEOUT, {
      network: "Desktop app closed",
      timeout: "Desktop approval timed out"
    });
    if (!result.ok) return result;
    if (!isToken(result.data.token)) return {ok: false, error: "Invalid session returned by desktop app"};
    return {ok: true, token: result.data.token};
  }

  async function sendItem(source, token, rawItem) {
    if (!isToken(token)) return {ok: false, error: "Invalid import session"};
    const item = normalizeItem(rawItem, source);
    if (!item) return {ok: false, error: "Invalid job data"};
    const result = await postSearch(source, "/search/item", token, item, ITEM_TIMEOUT, {
      network: "Desktop app not responding",
      timeout: "Desktop response timed out"
    });
    if (!result.ok) return result;
    return normalizeResult(result.data);
  }

  async function sendEvent(source, token, rawEvent) {
    if (!isToken(token)) return {ok: false, error: "Invalid import session"};
    const event = normalizeEvent(rawEvent, source);
    if (!event) return {ok: false, error: "Invalid diagnostics"};
    const result = await postSearch(source, "/search/event", token, event, EVENT_TIMEOUT, {
      network: "Desktop app not responding",
      timeout: "Desktop response timed out"
    });
    if (!result.ok) return result;
    return {ok: true};
  }

  async function endSession(source, token) {
    if (!isToken(token)) return {ok: false, error: "Invalid import session"};
    const result = await postSearch(source, "/search/end", token, {}, END_TIMEOUT, {
      network: "Desktop app not responding",
      timeout: "Desktop response timed out"
    });
    if (!result.ok) return result;
    return normalizeResult(result.data);
  }

  async function handleMessage(message, source) {
    if (message.action === "jph-search-start") return startSession(source);
    if (message.action === "jph-search-item") return sendItem(source, message.token, message.item);
    if (message.action === "jph-search-event") return sendEvent(source, message.token, message.event);
    if (message.action === "jph-search-end") return endSession(source, message.token);
    return {ok: false, error: "Unknown action"};
  }

  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (!message || typeof message !== "object" || !ACTIONS.has(message.action)) return;
    const respond = typeof sendResponse === "function" ? sendResponse : () => {};
    Promise.resolve()
      .then(() => senderError(sender))
      .then(error => {
        if (error) return {ok: false, error};
        const site = searchSite(sender.url);
        if (message.action === "jph-search-ready") {
          return {ok: true, site, build: "1.3.20"};
        }
        return handleMessage(message, site);
      })
      .then(result => respond(result))
      .catch(() => respond({ok: false, error: "Background processing failed"}));
    return true;
  });
})();
