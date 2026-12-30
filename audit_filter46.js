"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const sourcePath = path.resolve(process.argv[2] || path.join(__dirname, "jd_extension", "search_cards.js"));
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function searchUrl(jobId, withSalary, start, keywords) {
  const url = new URL("https://www.linkedin.com/jobs/search-results/");
  url.searchParams.set("currentJobId", jobId);
  url.searchParams.set("keywords", keywords || "Analyst");
  url.searchParams.set("origin", "JOB_SEARCH_PAGE_JOB_FILTER");
  if (withSalary) url.searchParams.set("f_SAL", "f_SA_id_227001:276001");
  if (start !== undefined && start !== null && start !== "") url.searchParams.set("start", start);
  return url.href;
}

async function loadPageProblem(initialUrl) {
  const source = fs.readFileSync(sourcePath, "utf8");
  const marker = "  const startProblem = await pageProblem();";
  assert.ok(source.includes(marker), "scanSearchPage entry marker not found");
  const instrumented = source.replace(marker, "  return {pageProblem, pin(ids,id) { pageIds=new Set(ids); clickedId=id; }, replaceCards(ids) { readPageIds=()=>new Set(ids); }};\n" + marker);
  const location = {href: initialUrl};
  let stopped = false;
  const context = vm.createContext({
    URL,
    location,
    document: {
      title: "",
      body: {innerText: ""},
      querySelector: () => null,
      querySelectorAll: () => [],
      documentElement: null
    },
    setTimeout,
    clearTimeout,
    Date,
    console
  });
  vm.runInContext(instrumented, context, {filename: sourcePath});
  const scanSearchPage = vm.runInContext("scanSearchPage", context);
  const api = await scanSearchPage(() => {}, () => {}, () => stopped, () => {});
  return {
    pageProblem: api.pageProblem,
    pin: api.pin,
    replaceCards: api.replaceCards,
    setUrl: url => { location.href = url; },
    stop: () => { stopped = true; }
  };
}

async function replayTemporaryOmission(from, to, delayMs) {
  const page = await loadPageProblem(searchUrl(from, true));
  page.setUrl(searchUrl(from, true));
  assert.equal(await page.pageProblem(), "");
  page.setUrl(searchUrl(to, false));
  let early;
  const pending = page.pageProblem();
  pending.then(value => { early = value; });
  await sleep(delayMs);
  assert.equal(early, undefined, `early return after ${delayMs}ms without f_SAL (${to})`);
  page.setUrl(searchUrl(to, true));
  assert.equal(await pending, "");
}

async function testSnapshot() {
  const a="9100000355",b="9100000168";
  const page=await loadPageProblem(searchUrl(a,true,25));
  page.pin([a,b],b);
  page.replaceCards([a,b]);
  page.setUrl(searchUrl(b,true));
  const pending=page.pageProblem(true);
  await sleep(1561);
  page.setUrl(searchUrl(b,true,25));
  assert.equal(await pending,"");
  page.setUrl(searchUrl(b,false));
  const start1=Date.now();
  let elapsed1;
  const p1=page.pageProblem(true).then((r)=>{elapsed1=Date.now()-start1;return r;});
  await sleep(900);
  page.setUrl(searchUrl(b,true));
  const res1=await p1;
  assert.equal(res1,"");
  assert.ok(elapsed1>=850);
  page.replaceCards(["100003","100004"]);
  page.setUrl(searchUrl(b,true,25));
  assert.equal(await page.pageProblem(true),"filter");
  page.replaceCards([a,b]);
  for (const u of [searchUrl(b,true,0),searchUrl(a,true),searchUrl(b,true,25,"other")]) {
    page.setUrl(u);
    assert.equal(await page.pageProblem(true),"filter");
  }
  page.replaceCards([]);
  const start2=Date.now();
  let elapsed2;
  const p2=page.pageProblem(true).then((r)=>{elapsed2=Date.now()-start2;return r;});
  await sleep(120);
  page.stop();
  assert.equal(await p2,"stopped");
  assert.ok(elapsed2<1000);
}

async function testTemporaryOmission() {
  const failures = [];
  for (const [from, to, delayMs] of [
    ["9100000286", "9100000066", 911],
    ["9100000022", "9100000206", 1216]
  ]) {
    try {
      await replayTemporaryOmission(from, to, delayMs);
      console.log(`replay ${from} -> ${to}: ok`);
    } catch (error) {
      failures.push(error);
      console.log(`replay ${from} -> ${to}: FAIL ${error && error.message ? error.message : error}`);
    }
  }
  if (failures.length) throw failures[0];
}

async function testPersistentRemovalStops() {
  const page = await loadPageProblem(searchUrl("9100000286", true));
  page.setUrl(searchUrl("9100000066", false));
  const started = Date.now();
  let early;
  const pending = page.pageProblem();
  pending.then(value => { early = value; });
  await sleep(1200);
  assert.equal(early, undefined, "persistent f_SAL removal returned during grace");
  assert.equal(await pending, "filter");
  const elapsed = Date.now() - started;
  assert.ok(elapsed >= 3800 && elapsed < 6000, `unexpected grace duration ${elapsed}ms`);
}

async function testRealPageStart25AndFilterSettle() {
  const page = await loadPageProblem(searchUrl("9100000286", true));
  const pageChange = searchUrl("9100000286", true, "25");
  for (const changed of [pageChange, searchUrl("9100000286", true, undefined, "Data Analyst")]) {
    page.setUrl(changed);
    const started = Date.now();
    assert.equal(await page.pageProblem(), "filter");
    const elapsed = Date.now() - started;
    assert.ok(elapsed >= 650 && elapsed < 2000, `filter change settled in ${elapsed}ms`);
  }
}

async function testStopInterrupts() {
  const page = await loadPageProblem(searchUrl("9100000286", true));
  page.setUrl(searchUrl("9100000066", false));
  const started = Date.now();
  const pending = page.pageProblem();
  await sleep(150);
  page.stop();
  assert.equal(await pending, "stopped");
  assert.ok(Date.now() - started < 1000, "stop did not interrupt pending grace promptly");
}

(async () => {
  let failed = false;
  for (const [name, run] of [
    ["temporary omission", testTemporaryOmission],
    ["snapshot", testSnapshot],
    ["persistent removal", testPersistentRemovalStops],
    ["real page start and filter", testRealPageStart25AndFilterSettle],
    ["stop interrupt", testStopInterrupts]
  ]) {
    try {
      await run();
      console.log(`${name}: ok`);
    } catch (error) {
      failed = true;
      console.error(`${name}: FAIL ${error && error.message ? error.message : error}`);
    }
  }
  if (failed) {
    process.exitCode = 1;
    return;
  }
  console.log("audit_filter46 ok:", path.basename(sourcePath));
})().catch(error => {
  console.error(error && error.message ? error.message : error);
  process.exitCode = 1;
});
