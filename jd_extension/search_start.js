(() => {
  "use strict";

  const GUARD_KEY = "__jphSearchImportState";
  const OVERLAY_ID = "jph-search-overlay";
  const root = typeof globalThis !== "undefined" ? globalThis : window;
  const EVENT_CODES = new Set([
    "begin", "done", "stop", "filter", "left", "login", "empty", "no_detail", "exception",
    "card_missing", "card_invalid", "url_mismatch", "link_missing", "title_mismatch",
    "stale_body", "more_timeout", "detail_timeout", "send_failed", "send_timeout",
    "session_invalid", "desktop_error", "missing_body"
  ]);
  const ABORT_CODES = new Set(["filter", "left", "login", "empty", "no_detail", "exception"]);
  const ABORT_REASONS = {
    filter: "Filters changed",
    left: "Left page",
    login: "Sign-in verification",
    empty: "No jobs found",
    no_detail: "Select a job and open the details pane before trying again",
    exception: "Scan error"
  };
  const FAILURE_IGNORED_CODES = new Set([
    "begin", "done", "stop", "filter", "left", "login", "empty", "no_detail", "exception", "missing_body"
  ]);
  const board = root.jphBoard;
  const JOB_ID = board ? board.idPattern : /^\d{1,32}$/;
  const RETRY_PAGE_CHANGED = "Page or filters changed. Return to the original page and retry.";

  function isSourceFailure(text) {
    return typeof text === "string" &&
      /(source|extension ID|tab URL|page|refresh|site does not match)/i.test(text);
  }

  function isUsableOverlay(el) {
    return !!el && (!!el.parentNode || el.isConnected === true);
  }

  function removeElement(el) {
    if (!el) return;
    if (el.parentNode) el.parentNode.removeChild(el);
    else if (typeof el.remove === "function") el.remove();
  }

  function readLocationSearch() {
    const readLocation = loc => {
      if (!loc) return null;
      try {
        if (typeof loc.search === "string") return loc.search;
        if (typeof loc.href === "string") {
          const raw = loc.href;
          const hashIndex = raw.indexOf("#");
          const href = hashIndex >= 0 ? raw.slice(0, hashIndex) : raw;
          const query = href.indexOf("?");
          return query >= 0 ? href.slice(query + 1) : "";
        }
      } catch {}
      return null;
    };
    let search = null;
    try {
      search = readLocation(root.location);
    } catch {}
    if (search === null) {
      try {
        if (typeof location !== "undefined") search = readLocation(location);
      } catch {}
    }
    if (search === null) {
      try {
        if (typeof window !== "undefined") search = readLocation(window.location);
      } catch {}
    }
    return search;
  }

  function readLocationPage() {
    if (board) return board.page(new URL(location.href));
    const search = readLocationSearch();
    if (search === null) return null;
    const query = search.startsWith("?") ? search : "?" + search;
    const match = /(?:^|[?&])start=([^&#]*)/.exec(query);
    let start = 0;
    if (match && /^\d+$/.test(match[1])) {
      const value = Number(match[1]);
      if (Number.isSafeInteger(value) && value >= 0) start = value;
    }
    const page = 1 + Math.floor(start / 25);
    if (Number.isInteger(page) && page >= 1 && page <= 100000) return page;
    return null;
  }

  function normalizeDistance(raw) {
    const text = typeof raw === "string" ? raw.trim() : "";
    if (!text) return "";
    const value = Number(text);
    if (!Number.isFinite(value)) return text;
    return value.toFixed(2);
  }

  function isTrackedSignatureKey(key) {
    return key === "start" || key === "keywords" || key === "geoId" ||
      key === "location" || key === "distance" || key === "sortBy" ||
      key.startsWith("f_");
  }

  function canonicalPageSignature(search) {
    if (typeof search !== "string") return null;
    let query = search;
    const hashIndex = query.indexOf("#");
    if (hashIndex >= 0) query = query.slice(0, hashIndex);
    if (query.startsWith("?")) query = query.slice(1);
    if (!query) return "[]";
    const entries = [];
    for (const part of query.split("&")) {
      if (!part) continue;
      const eq = part.indexOf("=");
      const rawKey = eq >= 0 ? part.slice(0, eq) : part;
      const rawValue = eq >= 0 ? part.slice(eq + 1) : "";
      let key = rawKey;
      let value = rawValue;
      try { key = decodeURIComponent(rawKey.replace(/\+/g, " ")); } catch {}
      try { value = decodeURIComponent(rawValue.replace(/\+/g, " ")); } catch {}
      if (!isTrackedSignatureKey(key)) continue;
      if (key === "distance") value = normalizeDistance(value);
      entries.push([key, value]);
    }
    entries.sort((a, b) => {
      if (a[0] !== b[0]) return a[0] < b[0] ? -1 : 1;
      if (a[1] !== b[1]) return a[1] < b[1] ? -1 : 1;
      return 0;
    });
    return JSON.stringify(entries);
  }

  function readPageSignature() {
    if (board) return board.signature(new URL(location.href));
    return canonicalPageSignature(readLocationSearch());
  }

  function signatureChanged(initialSignature, currentSignature) {
    if (initialSignature === null || initialSignature === undefined) return false;
    if (currentSignature === null || currentSignature === undefined) return false;
    return initialSignature !== currentSignature;
  }

  function isValidJobId(id) {
    return typeof id === "string" && JOB_ID.test(id);
  }

  function startSearchTask(retryIds, storedSignature) {
    const isRetry = Array.isArray(retryIds);
    const injectedPage = readLocationPage();
    const retrySnapshot = isRetry
      ? Array.from(new Set(retryIds.filter(id => isValidJobId(id))))
      : null;
    const retryScope = retrySnapshot ? new Set(retrySnapshot) : null;
    const initialSignature = storedSignature !== undefined
      ? storedSignature
      : readPageSignature();

    const previous = root[GUARD_KEY];
    const existingOverlay = document.getElementById(OVERLAY_ID);
    if (previous && previous.running) {
      const sameOverlay = previous.overlay === existingOverlay && isUsableOverlay(existingOverlay);
      if (!isRetry && sameOverlay && previous.page === injectedPage) return;
      previous.running = false;
      try { if (typeof previous.cancel === "function") previous.cancel(); } catch {}
    }
    if (existingOverlay) removeElement(existingOverlay);

    const host = document.body || document.documentElement;
    if (!host) return;

    let stoppedFlag = false;
    let abortedFlag = false;
    let abortCode = "";
    let abortReason = "";
    let closed = false;
    let uiSettled = false;
    let retryTriggered = false;
    let sessionToken = "";
    let sessionEnded = false;
    let beginPromise = null;
    let endPromise = null;
    const failedIds = new Set(retrySnapshot || []);

    const overlay = document.createElement("div");
    overlay.id = OVERLAY_ID;
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-label", "Job Proto Hunt Import search results");
    overlay.style.cssText = "position:fixed;right:16px;bottom:16px;z-index:2147483647;width:380px;max-width:calc(100vw - 32px);box-sizing:border-box;padding:14px 16px;border-radius:10px;background:#fff;color:#143247;box-shadow:0 6px 24px rgba(0,0,0,.22);font:14px/1.55 'Segoe UI',sans-serif;";

    const title = document.createElement("div");
    title.textContent = "Job Proto Hunt · " + (board ? board.name + " · " : "") + "Import search results";
    title.style.cssText = "font-weight:700;margin-bottom:6px;";

    const progressLine = document.createElement("div");
    progressLine.setAttribute("role", "status");
    progressLine.setAttribute("aria-live", "polite");
    progressLine.textContent = "Preparing import…";
    progressLine.style.cssText = "word-break:break-word;";

    const actions = document.createElement("div");
    actions.style.cssText = "display:flex;flex-wrap:wrap;gap:8px;margin-top:10px;justify-content:flex-end;";

    const stopBtn = document.createElement("button");
    stopBtn.type = "button";
    stopBtn.textContent = "Stop";
    stopBtn.disabled = false;
    stopBtn.hidden = false;
    stopBtn.style.cssText = "padding:5px 12px;border:1px solid #a61b1b;border-radius:6px;background:#fff;color:#a61b1b;font:inherit;cursor:pointer;";

    const retryBtn = document.createElement("button");
    retryBtn.type = "button";
    retryBtn.textContent = "";
    retryBtn.disabled = true;
    retryBtn.hidden = true;
    retryBtn.style.cssText = "padding:5px 12px;border:1px solid #0b5cad;border-radius:6px;background:#0b5cad;color:#fff;font:inherit;cursor:pointer;";

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.textContent = "Close";
    closeBtn.style.cssText = "padding:5px 12px;border:1px solid #007666;border-radius:6px;background:#007666;color:#fff;font:inherit;cursor:pointer;";

    actions.appendChild(stopBtn);
    actions.appendChild(closeBtn);
    overlay.appendChild(title);
    overlay.appendChild(progressLine);
    overlay.appendChild(actions);
    host.appendChild(overlay);

    const state = {running: true, stopped: false, overlay, page: injectedPage, cancel: stopTask};
    root[GUARD_KEY] = state;

    function updateProgress(text) {
      if (typeof text === "string" && text) progressLine.textContent = text;
    }

    function hideRetryButton() {
      retryBtn.hidden = true;
      retryBtn.disabled = true;
      try { retryBtn.style.display = "none"; } catch {}
      retryBtn.textContent = "";
      if (retryBtn.parentNode) retryBtn.parentNode.removeChild(retryBtn);
    }

    function syncRetryButton() {
      if (closed || !uiSettled || retryTriggered || failedIds.size <= 0) {
        hideRetryButton();
        return;
      }
      retryBtn.textContent = "Retry all failures (" + failedIds.size + ")";
      retryBtn.hidden = false;
      retryBtn.disabled = false;
      try { retryBtn.style.display = ""; } catch {}
      if (!retryBtn.parentNode) actions.appendChild(retryBtn);
    }

    function recordFailure(event) {
      if (!event || !isValidJobId(event.id)) return;
      if (FAILURE_IGNORED_CODES.has(event.code)) return;
      failedIds.add(event.id);
    }

    function removeFailure(id) {
      if (isValidJobId(id)) failedIds.delete(id);
    }

    function abortText() {
      const reason = abortReason || "Scan cancelled";
      const suffix = abortCode ? "(" + abortCode + ")" : "";
      return "Import aborted: " + reason + suffix + ".";
    }

    function markAborted(code) {
      if (abortedFlag) return;
      abortedFlag = true;
      abortCode = code;
      abortReason = ABORT_REASONS[code] || "Scan cancelled";
      if (!closed && !stoppedFlag && !uiSettled) updateProgress(abortText());
    }

    function settleStopButton() {
      stopBtn.disabled = true;
      stopBtn.hidden = true;
      try { stopBtn.style.display = "none"; } catch {}
    }

    function removeOverlay() {
      removeElement(overlay);
    }

    function releaseGuard() {
      if (root[GUARD_KEY] === state) {
        try { delete root[GUARD_KEY]; } catch { root[GUARD_KEY] = undefined; }
      }
    }

    function finish(message, isError) {
      if (uiSettled) return;
      uiSettled = true;
      state.running = false;
      state.stopped = stoppedFlag;
      releaseGuard();
      settleStopButton();
      if (closed) return;
      syncRetryButton();
      closeBtn.disabled = false;
      closeBtn.textContent = "Close";
      if (typeof message === "string" && message) progressLine.textContent = message;
      progressLine.style.color = isError ? "#a61b1b" : "#143247";
    }

    function showStopped(message) {
      if (uiSettled || closed) return;
      uiSettled = true;
      state.running = false;
      state.stopped = true;
      releaseGuard();
      settleStopButton();
      syncRetryButton();
      closeBtn.disabled = false;
      closeBtn.textContent = "Close";
      progressLine.textContent = typeof message === "string" && message ? message : "Import stopped.";
      progressLine.style.color = "#143247";
    }

    function stopSession(token, withBegin) {
      if (sessionEnded) return endPromise || Promise.resolve({ok: true});
      sessionEnded = true;
      sessionToken = "";
      const pendingBegin = withBegin ? null : beginPromise;
      endPromise = (async () => {
        try {
          if (pendingBegin) await pendingBegin;
          else if (withBegin) await sendEventWithToken(token, "begin");
        } catch {}
        try { await sendEventWithToken(token, "stop"); } catch {}
        try {
          return await messageWorker({action: "jph-search-end", token});
        } catch {
          return {ok: false, error: "Desktop app not responding"};
        }
      })();
      return endPromise;
    }

    function finishStoppedStart(token) {
      return stopSession(token, true);
    }

    function stopTask() {
      if (stoppedFlag || uiSettled) return;
      stoppedFlag = true;
      state.stopped = true;
      state.running = false;
      releaseGuard();
      stopBtn.disabled = true;
      const stoppedMessage = abortedFlag ? "Import stopped." + abortText() : "Import stopped.";
      if (!closed) updateProgress(abortedFlag ? "Stopping import… " + abortText() : "Stopping import…");
      const token = sessionToken;
      if (token && !sessionEnded) stopSession(token);
      Promise.resolve().then(() => showStopped(stoppedMessage));
    }

    function closeOverlay() {
      if (closed) return;
      closed = true;
      if (state.running && !stoppedFlag) stopTask();
      removeOverlay();
      releaseGuard();
    }

    function isStopTarget(event) {
      const target = event ? event.target : null;
      if (!target) return false;
      if (target === stopBtn) return true;
      try {
        return typeof stopBtn.contains === "function" && stopBtn.contains(target);
      } catch {
        return false;
      }
    }

    function onStopGesture(event) {
      if (!isStopTarget(event)) return;
      try { if (typeof event.preventDefault === "function") event.preventDefault(); } catch {}
      try { if (typeof event.stopPropagation === "function") event.stopPropagation(); } catch {}
      stopTask();
    }

    function onRetryClick(event) {
      try { if (event && typeof event.preventDefault === "function") event.preventDefault(); } catch {}
      try { if (event && typeof event.stopPropagation === "function") event.stopPropagation(); } catch {}
      if (retryTriggered || closed || !uiSettled || !isUsableOverlay(overlay)) return;
      if (failedIds.size <= 0) {
        syncRetryButton();
        return;
      }
      let currentSignature = null;
      try { currentSignature = readPageSignature(); } catch {}
      if (signatureChanged(initialSignature, currentSignature)) {
        if (!closed) {
          progressLine.textContent = RETRY_PAGE_CHANGED;
          progressLine.style.color = "#a61b1b";
        }
        return;
      }
      const snapshot = Array.from(failedIds);
      const pageSignature = initialSignature;
      retryTriggered = true;
      retryBtn.disabled = true;
      retryBtn.hidden = true;
      try { retryBtn.style.display = "none"; } catch {}
      startSearchTask(snapshot, pageSignature);
    }

    try { stopBtn.addEventListener("click", onStopGesture, true); } catch {}
    for (const type of ["pointerdown", "mousedown", "touchstart"]) {
      try { stopBtn.addEventListener(type, onStopGesture, true); } catch {}
    }
    const captureTargets = [];
    try {
      if (typeof document !== "undefined" && document &&
          typeof document.addEventListener === "function") captureTargets.push(document);
    } catch {}
    try {
      if (root && root !== document && typeof root.addEventListener === "function") {
        captureTargets.push(root);
      }
    } catch {}
    for (const target of captureTargets) {
      for (const type of ["click", "pointerdown", "mousedown", "touchstart"]) {
        try { target.addEventListener(type, onStopGesture, true); } catch {}
      }
    }
    closeBtn.addEventListener("click", closeOverlay);
    try { retryBtn.addEventListener("click", onRetryClick); } catch {}

    function stopped() {
      return stoppedFlag || abortedFlag;
    }

    function progress(text) {
      if (closed || stoppedFlag || abortedFlag || !state.running) return;
      updateProgress(text);
    }

    function sendRuntime(message) {
      return new Promise(resolve => {
        let settled = false;
        const done = value => {
          if (!settled) {
            settled = true;
            resolve(value);
          }
        };
        const fail = () => {
          if (!settled) {
            settled = true;
            resolve(null);
          }
        };
        try {
          const maybe = chrome.runtime.sendMessage(message, value => {
            try {
              if (chrome.runtime.lastError) {
                fail();
                return;
              }
            } catch {}
            done(value);
          });
          if (maybe && typeof maybe.then === "function") maybe.then(done, fail);
        } catch {
          fail();
        }
      });
    }

    async function messageWorker(message) {
      const response = await sendRuntime(message);
      if (!response || typeof response !== "object") return {ok: false, error: "Worker not responding"};
      if (response.ok === true) return response;
      const error = typeof response.error === "string" && response.error.trim() ? response.error.trim() : "Import failed";
      return {ok: false, error};
    }

    function resolvePage(fallback) {
      if (injectedPage !== null) return injectedPage;
      if (Number.isInteger(fallback) && fallback >= 1 && fallback <= 100000) return fallback;
      return 1;
    }

    function normalizeEvent(raw, forcedCode) {
      let source;
      if (typeof raw === "string") source = {code: raw};
      else if (raw && typeof raw === "object" && !Array.isArray(raw)) source = raw;
      else return null;
      const code = forcedCode !== undefined ? forcedCode : source.code;
      if (typeof code !== "string" || !EVENT_CODES.has(code)) return null;
      const index = source.index === undefined ? 0 : source.index;
      if (!Number.isInteger(index) || index < 0 || index > 1000) return null;
      const id = source.id === undefined ? "" : source.id;
      if (typeof id !== "string" || !(id === "" || JOB_ID.test(id))) return null;
      return {page: resolvePage(source.page), index, id, code};
    }

    async function sendEventWithToken(token, rawEvent) {
      try {
        const event = normalizeEvent(rawEvent);
        if (!event) return {ok: false, error: "Invalid diagnostics"};
        return await messageWorker({action: "jph-search-event", token, event});
      } catch {
        return {ok: false, error: "Could not send diagnostics"};
      }
    }

    async function diagnose(event) {
      try {
        if (stoppedFlag) return {ok: false, error: "Import stopped"};
        if (!sessionToken) return {ok: false, error: "Import session has not started"};
        const normalized = normalizeEvent(event);
        if (!normalized) return {ok: false, error: "Invalid diagnostics"};
        recordFailure(normalized);
        if (ABORT_CODES.has(normalized.code)) markAborted(normalized.code);
        return await sendEventWithToken(sessionToken, normalized);
      } catch {
        return {ok: false, error: "Could not send diagnostics"};
      }
    }

    async function send(item) {
      if (stoppedFlag) return {ok: false, error: "Import stopped"};
      if (abortedFlag) return {ok: false, error: "Import aborted"};
      if (!sessionToken) return {ok: false, error: "Import session has not started"};
      const itemId = item ? item.id : undefined;
      if (retryScope && !retryScope.has(itemId)) {
        return {ok: false, error: "Not eligible for retry"};
      }
      const token = sessionToken;
      const response = await messageWorker({action: "jph-search-item", token, item});
      if (response.ok) removeFailure(itemId);
      if (stoppedFlag) return {ok: false, error: "Import stopped"};
      if (abortedFlag) return {ok: false, error: "Import aborted"};
      if (!response.ok) return {ok: false, error: response.error || "Import failed"};
      return typeof response.status === "string" ? {ok: true, status: response.status} : {ok: true};
    }

    function endNormally(code) {
      if (sessionEnded) return endPromise || Promise.resolve({ok: true});
      const token = sessionToken;
      if (!token) {
        sessionEnded = true;
        endPromise = Promise.resolve({ok: true});
        return endPromise;
      }
      sessionEnded = true;
      sessionToken = "";
      endPromise = (async () => {
        try { await sendEventWithToken(token, code); } catch {}
        try {
          return await messageWorker({action: "jph-search-end", token});
        } catch {
          return {ok: false, error: "Desktop app not responding"};
        }
      })();
      return endPromise;
    }

    function endAborted() {
      if (sessionEnded) return endPromise || Promise.resolve({ok: true});
      const token = sessionToken;
      sessionEnded = true;
      sessionToken = "";
      if (!token) {
        endPromise = Promise.resolve({ok: true});
        return endPromise;
      }
      endPromise = (async () => {
        try {
          return await messageWorker({action: "jph-search-end", token});
        } catch {
          return {ok: false, error: "Desktop app not responding"};
        }
      })();
      return endPromise;
    }

    function findScanner() {
      if (root && typeof root.scanSearchPage === "function") return root.scanSearchPage;
      try {
        if (typeof window !== "undefined" && window && typeof window.scanSearchPage === "function") {
          return window.scanSearchPage;
        }
      } catch {}
      try {
        if (typeof scanSearchPage === "function") return scanSearchPage;
      } catch {}
      return null;
    }

    (async () => {
      let scanResult = "";
      try {
        const scan = findScanner();
        if (!scan) {
          finish("Scanner unavailable. Refresh the page and retry.", true);
          return;
        }
        if (board) {
          const ready = await sendRuntime({action: "jph-search-ready"});
          if (stoppedFlag) return;
          if (!ready || ready.build !== chrome.runtime.getManifest().version) {
            const error = ready?.error ? ready.error + ", Refresh the results and retry."
              : "Worker out of sync. Go to edge://extensions and reload Job Proto Hunt, then refresh the results.";
            finish("Cannot start import: " + error, true);
            return;
          }
          if (!ready.ok || ready.site !== board.name.toLowerCase()) {
            finish("Site mismatch. Refresh the results.", true);
            return;
          }
        }
        updateProgress("Connecting. Approve the request in the desktop app…");
        const start = await messageWorker({action: "jph-search-start"});
        if (stoppedFlag) {
          if (start.ok && typeof start.token === "string" && /^[a-f0-9]{64}$/.test(start.token)) {
            sessionToken = start.token;
            finishStoppedStart(start.token);
          }
          return;
        }
        if (!start.ok || typeof start.token !== "string" || !/^[a-f0-9]{64}$/.test(start.token)) {
          const reason = !start.ok && start.error ? start.error : "Invalid session returned by desktop app";
          if (isSourceFailure(reason)) {
            finish("Cannot start import: " + reason + (reason.includes("Refresh") ? "." : ". Refresh the results and retry."), true);
          } else {
            finish("Cannot start import: " + reason + ". Open the desktop app and retry.", true);
          }
          return;
        }
        sessionToken = start.token;
        beginPromise = sendEventWithToken(sessionToken, "begin");
        await beginPromise;
        if (stoppedFlag) {
          if (!sessionEnded && sessionToken) stopSession(sessionToken);
          return;
        }
        updateProgress(retrySnapshot ? "Retrying failed jobs…" : "Scanning jobs on this page…");
        let scanError = false;
        try {
          const result = retrySnapshot !== null
            ? await scan(send, progress, stopped, diagnose, retrySnapshot.slice())
            : await scan(send, progress, stopped, diagnose);
          scanResult = typeof result === "string" && result.trim() ? result.trim() : "Import complete.";
        } catch {
          scanError = true;
          scanResult = "Scan failed. Refresh and retry.";
        }
        if (stoppedFlag) {
          if (!sessionEnded && sessionToken) stopSession(sessionToken);
          return;
        }
        if (abortedFlag) {
          const endResult = await endAborted();
          if (stoppedFlag) return;
          let finalMessage = abortText();
          if (!endResult.ok) finalMessage += " Could not end session: " + (endResult.error || "Desktop app not responding") + ".";
          finish(finalMessage, true);
          return;
        }
        const endResult = await endNormally(scanError ? "exception" : "done");
        if (stoppedFlag) return;
        let finalMessage = scanError
          ? "Import aborted due to a scan error."
          : (scanResult || "Import complete.");
        if (!endResult.ok) finalMessage += " Could not end session: " + (endResult.error || "Desktop app not responding") + ".";
        finish(finalMessage, !endResult.ok);
      } catch {
        if (stoppedFlag) {
          if (!sessionEnded && sessionToken) stopSession(sessionToken);
          return;
        }
        let endResult = {ok: true};
        try {
          if (abortedFlag && sessionToken && !sessionEnded) endResult = await endAborted();
          else if (sessionToken && !sessionEnded) endResult = await endNormally("exception");
          else if (endPromise) endResult = await endPromise;
        } catch {}
        if (stoppedFlag) return;
        let finalMessage = abortedFlag
          ? abortText()
          : (scanResult || "Import interrupted. Refresh and retry.");
        if (!endResult.ok) finalMessage += " Could not end session: " + (endResult.error || "Desktop app not responding") + ".";
        finish(finalMessage, !endResult.ok);
      }
    })();
  }

  startSearchTask();
})();
