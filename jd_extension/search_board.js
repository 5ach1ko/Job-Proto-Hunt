// Injected only into a user-activated split search view, after its site adapter.
// The same page may be imported repeatedly, so keep state local to one scan.
(() => {
  const board = globalThis.jphBoard;
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const norm = text => (text || "").normalize("NFKC").replace(/\s+/g, " ").trim().toLowerCase();
  const selection = () => new URL(location.href).searchParams.get(board.selected);
  board.signature = url => JSON.stringify([url.origin, url.pathname,
    ...board.filters.map(key => url.searchParams.getAll(key).sort())]);
  const signature = () => board.signature(new URL(location.href));

  function snapshot() {
    const map = new Map();
    let invalid = 0;
    for (const card of board.cards()) {
      if (!board.idPattern.test(card.id || "")) { invalid++; continue; }
      if (!map.has(card.id) || !map.get(card.id).link) map.set(card.id, card);
    }
    return {map, invalid};
  }

  function blocked() {
    return document.querySelector('iframe[src*="challenges.cloudflare.com"], #challenge-form, #captcha-form') ||
      /^(?:just a moment|security check|verify you are human|sign in to continue)/i.test(document.title);
  }

  // A failed switch can leave the requested title above the previous body, even on retry.
  let pending = null;
  async function readCard(card, checkPage, stopped) {
    const {id, link, title} = card;
    if (!link?.isConnected || !title || (link.target && link.target !== "_self")) return {code: "card_invalid"};
    const before = board.detail();
    const switching = selection() !== id || (before?.id && before.id !== id);
    if (switching && before?.body) pending = {id, body: before.body};
    if (switching || !before?.body || norm(before.title) !== norm(title) || pending?.id === id) {
      link.scrollIntoView({block: "nearest", behavior: "instant"});
      link.click();
    }
    const deadline = Date.now() + 7000;
    let code = "detail_timeout", candidate = "", since = 0;
    while (!stopped() && Date.now() < deadline) {
      await wait(150);
      if (stopped()) return null;
      const problem = checkPage();
      if (problem) return {abort: problem};
      const detail = board.detail();
      if (selection() !== id || (detail?.id && detail.id !== id)) code = "url_mismatch";
      else if (!detail?.body || !detail.node.getClientRects().length) code = "detail_timeout";
      else if (norm(detail.title) !== norm(title)) code = "title_mismatch";
      else if (pending?.id === id && pending.body === detail.body) code = "stale_body";
      else if (detail.body.length > 150000) return {code: "card_invalid"};
      else {
        if (candidate !== detail.body) {
          candidate = detail.body;
          since = Date.now();
        } else if (Date.now() - since >= 450) {
          pending = null;
          return {body: candidate};
        }
        continue;
      }
      candidate = "";
    }
    return {code};
  }

  globalThis.scanSearchPage = async function(send, progress, stopped, diagnose, retryIds) {
    const initial = signature();
    const page = board.page(new URL(location.href));
    const report = (code, id = "", index = 0) => diagnose({code, id, index, page});
    const checkPage = () => blocked() ? "login" : signature() !== initial ? "filter" : "";
    let list = snapshot();
    for (let i = 0; i < 15 && (!list.map.size || !board.detail()?.body); i++) {
      if (stopped()) return;
      if (checkPage()) return report(checkPage());
      await wait(200);
      list = snapshot();
    }
    if (stopped()) return;
    if (checkPage()) return report(checkPage());
    if (!list.map.size) return report("empty");
    // SEEK pagination may start with an empty "Select a job" pane. Only let
    // readCard click through when the site actually exposes a split view.
    if (!board.detail()?.body && !board.canSelectFirst?.()) return report("no_detail");
    const ids = retryIds || [...list.map.keys()];
    const counts = {added: 0, updated: 0, existing: 0, archived: 0, deleted: 0};
    let failed = 0;
    let lastError = "";
    const invalid = retryIds ? 0 : list.invalid;
    for (let n = 0; n < invalid && !stopped(); n++) await report("card_invalid");
    for (const [i, id] of ids.entries()) {
      if (stopped()) return;
      if (checkPage()) return report(checkPage());
      const live = snapshot().map;
      if (live.size && ![...list.map.keys()].some(key => live.has(key))) return report("filter");
      const card = live.get(id);
      const index = i + 1;
      progress(board.name + " · " + index + "/" + ids.length + " · " + (card?.title || id));
      const result = !card ? {code: "card_missing"} : await readCard(card, checkPage, stopped);
      if (stopped() || !result) return;
      if (result.abort) return report(result.abort);
      let code = result.code;
      if (!code) {
        const current = snapshot().map.get(id);
        if (!current || norm(current.title) !== norm(card.title)) code = "card_missing";
        else {
          const reply = await send({id, title: card.title, company: card.company, location: card.location,
            body: result.body, closed: false, easyApply: false});
          if (stopped()) return;
          if (reply.ok && Object.hasOwn(counts, reply.status)) { counts[reply.status]++; continue; }
          lastError = reply.error || "Desktop app did not confirm the full JD";
          code = /session/i.test(lastError) ? "session_invalid" : /timeout|timed out/i.test(lastError) ? "send_timeout" : "send_failed";
        }
      }
      failed++;
      await report(code, id, index);
      if (code === "session_invalid") return "Session expired. Import this page again.";
    }
    return board.name + " · This page: " + ids.length + " jobs, added " + counts.added +
      ", Updated " + counts.updated + ", Existing " + counts.existing + ", Archived " + counts.archived +
      ", Deleted " + counts.deleted + ", Failed " + failed + "." +
      (invalid ? " Also " + invalid + " cards with invalid IDs." : "") + (lastError ? " " + lastError : "");
  };
})();
