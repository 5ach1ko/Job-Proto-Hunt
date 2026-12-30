// The safety notice and employer questions are siblings of jobAdDetails.
(() => {
  const idPattern = /^\d{1,32}$/;
  const q = name => '[data-automation="' + name + '"]';
  function cards() {
    const results = document.querySelector(q("search-result-job-list")) || document;
    return Array.from(results.querySelectorAll("article[data-job-id]"), card => {
      const link = card.querySelector("a" + q("jobTitle"));
      const id = card.dataset.jobId;
      const url = link && new URL(link.href, location.href);
      return {
        id, link: url && url.origin === location.origin && url.pathname.replace(/\/$/, "") === "/job/" + id ? link : null,
        title: link?.innerText.trim(),
        company: card.querySelector(q("jobCompany"))?.innerText.trim() || "",
        location: card.querySelector(q("jobCardLocation") + "," + q("jobLocation"))?.innerText.trim() || ""
      };
    });
  }
  function detail() {
    const panel = document.querySelector(q("splitViewJobDetailsWrapper")) || document.querySelector(q("jobDetailsPage"));
    if (!panel) return null;
    const link = panel.querySelector(q("job-detail-apply"))?.getAttribute("href");
    const id = link?.match(/(?:^|\/)job\/(\d+)\/apply(?:[/?#]|$)/)?.[1];
    const node = panel.querySelector(q("jobAdDetails"));
    const text = node?.innerText || "";
    return {
      id, node, title: panel.querySelector(q("job-detail-title"))?.innerText,
      body: text.split(/(?:^|\n)\s*Be careful[,.!]?\s+Don['’]t provide your bank or credit card details when applying for jobs\.?/i)[0].trim()
    };
  }
  globalThis.jphBoard = {
    name: "SEEK", idPattern, cards, detail, selected: "jobId",
    canSelectFirst: () => {
      const panel = document.querySelector(q("splitViewJobDetailsWrapper"));
      return !!panel?.getClientRects().length && getComputedStyle(panel).visibility === "visible";
    },
    page: url => Number(url.searchParams.get("page")) || 1,
    filters: ["page", "sortmode", "daterange", "distance", "worktype", "workarrangement",
      "salaryrange", "salarytype", "classification", "subclassification", "where", "keywords"]
  };
})();
