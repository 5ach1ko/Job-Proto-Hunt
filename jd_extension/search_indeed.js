(() => {
  const idPattern = /^[0-9a-f]{16}$/;
  const q = name => '[data-testid="' + name + '"]';
  // A hidden duplicate can carry a distinct data-jk and a dead /viewjob link.
  // Test layout, not viewport intersection: off-screen results are still valid.
  function visible(link) {
    return !link.closest('[hidden],[aria-hidden="true"]') &&
      link.getClientRects().length > 0 && getComputedStyle(link).visibility === "visible";
  }
  function cards() {
    // Sponsored cards have sj_ IDs and tracking links. data-jk is the stable key for both kinds.
    return [...document.querySelectorAll("a.jcs-JobTitle[data-jk]")].filter(visible).map(link => {
      const card = link.closest(".job_seen_beacon, li, .resultContent");
      return {
        id: link.dataset.jk, link: link.matches('[role="button"],[aria-pressed]') ? link : null,
        title: link.innerText.trim(),
        company: card?.querySelector(q("company-name") + ", .companyName")?.innerText.trim() || "",
        location: card?.querySelector(q("text-location") + ", .companyLocation")?.innerText.trim() || ""
      };
    });
  }
  function detail() {
    const panel = document.querySelector(q("viewjob-main-content")) || document;
    const heading = panel.querySelector(q("vj-job-description-heading"));
    // Empty body during navigation must not fall through to Report job or a recommendation.
    const node = panel.querySelector("#jobDescriptionText") ||
      heading?.parentElement.querySelector(".simple-job-description-html");
    const title = panel.querySelector(q("vj-job-title") +
      ', [data-testid="jobsearch-JobInfoHeader-title"], .jobsearch-JobInfoHeader-title');
    if (!title && !heading && !node) return null;
    return {
      id: [...document.querySelectorAll('a.jcs-JobTitle[aria-pressed="true"]')].find(visible)?.dataset.jk,
      title: title?.innerText.replace(/\s*[-–]\s*job post\s*$/i, ""),
      node, body: node?.innerText.trim() || ""
    };
  }
  globalThis.jphBoard = {
    name: "Indeed", idPattern, cards, detail, selected: "vjk",
    page: url => 1 + Math.floor((Number(url.searchParams.get("start")) || 0) / 10),
    filters: ["start", "q", "l", "radius", "fromage", "sort", "sc", "jt", "salary", "rbl", "jlid", "vjkfilter", "filter"]
  };
})();
