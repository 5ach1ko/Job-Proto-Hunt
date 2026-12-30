const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const nodeCrypto = require("node:crypto");
const {extractJob,transfer} = require("./jd_extension/popup.js");
const url = "https://www.linkedin.com/jobs/view/123/";
global.location={href:url};
global.getComputedStyle=()=>({visibility:"visible"});
const visible={getClientRects:()=>[1]};
const more={...visible,innerText:"See more",closest:()=>null};
const body="Analyse data for the graduate programme. ".repeat(6);
const node={...visible, id:"job-details",innerText:"About the job\n"+body,closest:()=>null,querySelectorAll:()=>[]};
const heading={...visible,innerText:"About the job",closest:()=>null};
let heads=[heading],nodes=[node];
global.document={querySelectorAll:s=>s.startsWith("h1")?heads:nodes,querySelector:()=>null,createElement:()=>({get outerHTML(){return "<pre>"+this.textContent+"</pre>";}})};

function simpleSelectorMatch(el, raw) {
  const part = raw.trim();
  if (!part) return false;
  if (part === "*") return true;
  let rest = part;
  const tag = rest.match(/^[a-zA-Z][\w-]*/);
  if (tag) {
    if (el.tagName !== tag[0].toUpperCase()) return false;
    rest = rest.slice(tag[0].length);
  }
  while (rest) {
    if (rest.startsWith("#")) {
      const match = rest.match(/^#([\w-]+)/);
      if (!match || el.id !== match[1]) return false;
      rest = rest.slice(match[0].length);
    } else if (rest.startsWith(".")) {
      const match = rest.match(/^\.([\w-]+)/);
      if (!match || !(el.className || "").split(/\s+/).includes(match[1])) return false;
      rest = rest.slice(match[0].length);
    } else if (rest.startsWith("[")) {
      const match = rest.match(/^\[([\w-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]]+)))?\]/);
      if (!match) return false;
      const value = match[2] ?? match[3] ?? match[4];
      const got = el.getAttribute(match[1]);
      if (value === undefined ? got === null : got !== value) return false;
      rest = rest.slice(match[0].length);
    } else {
      return false;
    }
  }
  return true;
}

function selectorMatch(el, selector) {
  return selector.split(",").some(raw => {
    const sel = raw.trim();
    if (!sel) return false;
    const parts = [];
    let current = "", brackets = 0, quote = null;
    for (const ch of sel) {
      if (quote) {
        current += ch;
        if (ch === quote) quote = null;
      } else if (ch === '"' || ch === "'") {
        quote = ch;
        current += ch;
      } else if (ch === "[") {
        brackets++;
        current += ch;
      } else if (ch === "]") {
        brackets = Math.max(0, brackets - 1);
        current += ch;
      } else if (/\s/.test(ch) && brackets === 0) {
        if (current) {
          parts.push(current);
          current = "";
        }
      } else {
        current += ch;
      }
    }
    if (current) parts.push(current);
    if (!simpleSelectorMatch(el, parts[parts.length - 1])) return false;
    let parent = el.parentElement;
    for (let i = parts.length - 2; i >= 0; i--) {
      while (parent && !simpleSelectorMatch(parent, parts[i])) parent = parent.parentElement;
      if (!parent) return false;
      parent = parent.parentElement;
    }
    return true;
  });
}

function makeEl(tag, options = {}) {
  const el = {
    tagName: tag.toUpperCase(),
    id: options.id || "",
    className: options.className || "",
    role: options.role || "",
    attrs: {...(options.attrs || {})},
    innerText: options.text || "",
    textContent: options.text || "",
    style: {visibility:"visible", display:"block", opacity:"1", cursor:"auto", overflowY:"visible", ...(options.style || {})},
    hidden: !!options.hidden,
    children: [],
    parentElement: null,
    disabled: false,
    onclick: null,
    click() {
      if (typeof this.onclick === "function") this.onclick();
    },
    _rects: options.rects === undefined ? true : options.rects,
    getClientRects() { return this._rects ? [1] : []; },
    getAttribute(name) {
      if (name === "id") return this.id || null;
      if (name === "class") return this.className || null;
      if (name === "role") return this.role || null;
      if (Object.prototype.hasOwnProperty.call(this.attrs,name)) return this.attrs[name];
      if (name === "hidden") return this.hidden ? "" : null;
      return null;
    },
    matches(selector) { return selectorMatch(this, selector); },
    closest(selector) {
      for (let p = this; p; p = p.parentElement) if (selectorMatch(p, selector)) return p;
      return null;
    },
    contains(other) {
      for (let p = other; p; p = p.parentElement) if (p === this) return true;
      return false;
    },
    compareDocumentPosition(other) {
      const all = [];
      (function walk(el) {
        all.push(el);
        for (const child of el.children) walk(child);
      })(this.root());
      const i = all.indexOf(this), j = all.indexOf(other);
      if (i < 0 || j < 0) return 1;
      return i < j ? 4 : 2;
    },
    root() {
      let p = this;
      while (p.parentElement) p = p.parentElement;
      return p;
    },
    querySelectorAll(selector) {
      const found = [];
      (function walk(el) {
        for (const child of el.children) {
          if (selectorMatch(child, selector)) found.push(child);
          walk(child);
        }
      })(this);
      return found;
    },
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; },
    scrollIntoView() {},
    get scrollHeight() { return 100; },
    get clientHeight() { return 100; }
  };
  for (const child of options.children || []) {
    child.parentElement = el;
    el.children.push(child);
  }
  return el;
}

function makeDoc(main) {
  const bodyEl = makeEl("body", {children:[main]});
  const all = () => [bodyEl, ...bodyEl.querySelectorAll("*")];
  return {
    body: bodyEl,
    title: "",
    querySelectorAll(selector) { return all().filter(el => selectorMatch(el, selector)); },
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; },
    createElement(tag) {
      return {tagName:tag.toUpperCase(), textContent:"", get outerHTML(){return "<"+tag+">"+this.textContent+"</"+tag+">";}};
    }
  };
}

function buildGateDoc(text, extraEls = [], primaryEls = []) {
  const primary = makeEl("section", {attrs:{"aria-label":"Primary content"}, text, children:primaryEls});
  const main = makeEl("main", {children:[primary, ...extraEls]});
  const doc = makeDoc(main);
  doc.body.innerText = text;
  return doc;
}

function fakeStyle(el) {
  return {
    visibility: el?.style?.visibility || "visible",
    display: el?.style?.display || "block",
    opacity: el?.style?.opacity ?? "1",
    cursor: el?.style?.cursor || "auto",
    overflowY: el?.style?.overflowY || "visible"
  };
}

const defaultBody = "Build reliable graduate data workflows and dashboards for the team. ".repeat(4).trim();

function buildJobPage({status=null, statusStyle={}, statusRects=true, applyStyle={}, includeAbout=true, includeDescription=true, bodyText=null, extra=[]}={}) {
  const applyChildren = [makeEl("button", {text:"Apply"})];
  if (status !== null) applyChildren.push(makeEl("span", {text:status, style:statusStyle, rects:statusRects}));
  const top = makeEl("section", {className:"top-card", children:[
    makeEl("h1", {text:"Data Analyst"}),
    makeEl("h2", {text:"Example Co"}),
    makeEl("div", {className:"apply-area", style:applyStyle, children:applyChildren})
  ]});
  const mainChildren = [top, ...extra];
  if (includeDescription) {
    const descChildren = [];
    if (includeAbout) descChildren.push(makeEl("h2", {text:"About the job"}));
    descChildren.push(makeEl("div", {id:"job-details", text:bodyText ?? defaultBody}));
    mainChildren.push(makeEl("section", {className:"description", children:descChildren}));
  }
  const main = makeEl("main", {children:mainChildren});
  return makeDoc(main);
}

async function runClosedFixtures() {
  global.location = {href:url};
  global.getComputedStyle = fakeStyle;
  for (const status of ["Not currently accepting applications", "No longer accepting applications"]) {
    global.document = buildJobPage({status});
    assert.deepEqual(await extractJob("123"), {id:"123",closed:true});
  }

  for (const status of ["Not currently accepting applications", "No longer accepting applications"]) {
    global.document = buildJobPage({status, includeDescription:false});
    assert.deepEqual(await extractJob("123"), {id:"123",closed:true});
  }

  global.document = buildJobPage({status:"No longer accepting applications"});
  const manualResult = await extractJob("123", {manual:true});
  assert.equal(manualResult.id, "123");
  assert.notEqual(manualResult.closed, true);
  assert.equal(manualResult.body, defaultBody);

  const bodyWithStatus = (defaultBody + "\nNo longer accepting applications\n" +
    "Own reporting quality checks and stakeholder updates. ".repeat(3)).trim();
  global.document = buildJobPage({bodyText:bodyWithStatus});
  let result = await extractJob("123");
  assert.notEqual(result.closed, true);
  assert.match(result.body || "", /No longer accepting applications/);

  const otherJob = makeEl("section", {className:"job-card", children:[
    makeEl("h2", {text:"Second Role"}),
    makeEl("span", {text:"No longer accepting applications"})
  ]});
  global.document = buildJobPage({extra:[otherJob]});
  result = await extractJob("123");
  assert.notEqual(result.closed, true);
  assert.equal(result.body, defaultBody);

  const recommendation = makeEl("section", {className:"recommended-jobs", children:[
    makeEl("h2", {text:"Recommended for you"}),
    makeEl("span", {text:"No longer accepting applications"})
  ]});
  global.document = buildJobPage({extra:[recommendation]});
  result = await extractJob();
  assert.notEqual(result.closed, true);

  const sidebar = makeEl("aside", {className:"right-rail", children:[
    makeEl("span", {text:"Not currently accepting applications"})
  ]});
  global.document = buildJobPage({extra:[sidebar]});
  result = await extractJob();
  assert.notEqual(result.closed, true);

  global.document = buildJobPage({status:"Not currently accepting applications", statusStyle:{display:"none"}});
  result = await extractJob();
  assert.notEqual(result.closed, true);

  global.document = buildJobPage({status:"No longer accepting applications", statusRects:false});
  result = await extractJob();
  assert.notEqual(result.closed, true);

  global.document = buildJobPage({status:"Status: No longer accepting applications"});
  result = await extractJob();
  assert.notEqual(result.closed, true);

  const manifest = JSON.parse(fs.readFileSync(path.join(__dirname,"jd_extension","manifest.json"),"utf8"));
  assert.equal(manifest.version, "1.3.20");
  console.log("Closed fixture checks OK");
}

async function runDescriptionTextFixtures() {
  global.location = {href:url};
  global.getComputedStyle = fakeStyle;
  const continued = defaultBody + "\nKey responsibilities…\nBuild dashboards and review data quality with the team.";
  global.document = buildJobPage({bodyText:continued});
  let result = await extractJob("123");
  assert.equal(result.body, continued);
  assert.equal(result.error, undefined);

  global.document = buildJobPage({bodyText:defaultBody + "\nKey responsibilities…"});
  result = await extractJob("123");
  assert.ok(result.error, "final bare ellipsis must be rejected");

  for (const marker of ["See more", "… more", "Click Show more for the full description."]) {
    global.document = buildJobPage({bodyText:defaultBody + "\n" + marker + "\nMore details continue here."});
    result = await extractJob("123");
    assert.ok(result.error, marker + " must be rejected anywhere in the description");
  }
  const inlineReadMore = defaultBody +
    "\nExplore our values and Read More\n" +
    "Subsequent paragraph with team details and role context.\n" +
    "Another paragraph describing the day to day work.";
  global.document = buildJobPage({bodyText:inlineReadMore});
  result = await extractJob("123");
  assert.equal(result.error, undefined, JSON.stringify(result));
  assert.equal(result.body, inlineReadMore);

  const companyReadMore = defaultBody +
    "\nRead more about our company\n" +
    "We build tools for analysts and operations teams.";
  global.document = buildJobPage({bodyText:companyReadMore});
  result = await extractJob("123");
  assert.equal(result.error, undefined, JSON.stringify(result));
  assert.equal(result.body, companyReadMore);
  console.log("Description text fixture checks OK");
}

async function runIsolatedBenefitsFixtures() {
  global.location = {href:url};
  global.getComputedStyle = fakeStyle;
  const bodyText = defaultBody;
  const benefitsText = "Health insurance, dental cover and an annual wellness allowance for all staff.";
  const heading = makeEl("h2", {text:"About the job"});
  const bodyEl = makeEl("p", {text:bodyText});
  const more = makeEl("button", {className:"expandable-text-button",
    attrs:{"aria-hidden":"true"}, text:"… see more"});
  const benefitHeading = makeEl("h3", {text:"Benefits found in job post"});
  const benefits = makeEl("p", {text:benefitsText});
  const benefitMore = makeEl("button", {text:"See more"});
  let jdClicks = 0, benefitClicks = 0;
  benefitMore.onclick = () => { benefitClicks++; };
  const initialText = ["About the job", bodyText, "… see more",
    "Benefits found in job post", benefitsText].join("\n");
  const isolated = makeEl("div", {text:initialText, children:[
    heading, bodyEl, more, benefitHeading, benefits, benefitMore
  ]});
  const main = makeEl("main", {children:[isolated]});
  const doc = makeDoc(main);
  doc.body.innerText = initialText;
  global.document = doc;
  more.onclick = () => {
    jdClicks++;
    more.innerText = "… see less";
    more.textContent = "… see less";
    const expanded = ["About the job", bodyText, "… see less",
      "Benefits found in job post", benefitsText].join("\n");
    isolated.innerText = expanded;
    doc.body.innerText = expanded;
  };
  const result = await extractJob("123");
  assert.equal(result.error, undefined, JSON.stringify(result));
  assert.equal(result.body, bodyText);
  assert.equal(jdClicks, 1);
  assert.equal(benefitClicks, 0, "must not click a control in the trailing benefits block");
  console.log("Isolated benefits fixture checks OK");
}

async function runWorkerScenario({jobIds, closedIds=new Set(), bodies={}, primaryText=null, extraEls=[], primaryEls=[]}) {
  const sessionKey = "a".repeat(64);
  const challenge = nodeCrypto.createHash("sha256").update(sessionKey).digest("hex");
  const popupSource = fs.readFileSync(path.join(__dirname,"jd_extension","popup.js"),"utf8");
  const workerSource = fs.readFileSync(path.join(__dirname,"jd_extension","worker.js"),"utf8");
  const posts = [], steps = [], updates = [], focus = [], queries = [], targets = [];
  let gateCalls = 0, extractCalls = 0;
  let currentUrl = "https://www.linkedin.com/jobs/view/" + jobIds[0] + "/";
  let stepCount = 0;
  let context;
  const sandbox = {
    console,
    URL,
    TextEncoder,
    location:{href:currentUrl},
    AbortSignal:{timeout:()=>null},
    setTimeout:(fn) => setTimeout(fn, 0),
    clearTimeout,
    crypto:{subtle:{digest:async (algorithm, data) => {
      const hash = nodeCrypto.createHash("sha256");
      hash.update(Buffer.from(data));
      return hash.digest();
    }}},
    importScripts() { vm.runInContext(popupSource, context); },
    fetch:async (target, options) => {
      const pathname = new URL(target).pathname;
      const data = JSON.parse(options.body);
      posts.push({path:pathname, data, header:options.headers["X-JPH"]});
      if (pathname === "/claim") {
        return {ok:true, json:async () => ({id:jobIds[0], ticket:"ticket-"+jobIds[0], sessionKey})};
      }
      if (pathname === "/step") {
        steps.push(data);
        stepCount++;
        if (stepCount < jobIds.length) {
          return {ok:true, json:async () => ({id:jobIds[stepCount], ticket:"ticket-"+jobIds[stepCount]})};
        }
        return {ok:true, json:async () => ({done:true})};
      }
      throw Error("Unexpected endpoint " + pathname);
    },
    chrome:{
      runtime:{
        id:"jph-test",
        getManifest:() => ({version:"1.3.20"}),
        onMessage:{addListener(){}},
        onConnect:{addListener(){}},
        onStartup:{addListener(){}},
        onInstalled:{addListener(){}}
      },
      tabs:{
        query:async (filter) => { queries.push(filter); return []; },
        get:async (id) => ({id, windowId:5, url:currentUrl, status:"complete", pendingUrl:undefined, pinned:false, active:false}),
        update:async (id, patch) => {
          updates.push({id, patch});
          if (patch.url) currentUrl = patch.url;
          return {id, windowId:5, url:currentUrl, status:"complete", active:false};
        },
        onCreated:{addListener(){}},
        onUpdated:{addListener(){}}
      },
      windows:{
        get:async () => { focus.push("get"); return {state:"normal"}; },
        update:async () => { focus.push("update"); return {}; }
      },
      scripting:{
        executeScript:async ({target, func, args}) => {
          targets.push(target.tabId);
          if (func && func.name === "extractJob") {
            extractCalls++;
            const id = String(args[0]);
            if (closedIds.has(id)) return [{result:{id, closed:true}}];
            return [{result:{id, body:bodies[id]}}];
          }
          if (primaryText !== null) {
            gateCalls++;
            sandbox.location = {href:currentUrl};
            const gateText = Array.isArray(primaryText)
              ? primaryText[Math.min(gateCalls - 1, primaryText.length - 1)]
              : primaryText;
            sandbox.document = buildGateDoc(gateText, extraEls, primaryEls);
            return [{result:await func(...args)}];
          }
          return [{result:"ready"}];
        }
      }
    }
  };
  context = vm.createContext(sandbox);
  vm.runInContext(workerSource, context, {filename:"jd_extension/worker.js"});
  sandbox.document = buildGateDoc(typeof primaryText === "string" ? primaryText : "", extraEls, primaryEls);
  await context.runBatch({id:7, windowId:5, url:"https://www.linkedin.com/jobs/view/"+jobIds[0]+"/"}, 2345, challenge, jobIds[0]);
  return {posts, steps, updates, focus, queries, targets, gateCalls, extractCalls};
}

async function runBackgroundBatchFixtures() {
  const bodies = {
    "123":"First background job body. ".repeat(20),
    "456":"Second background job body. ".repeat(20)
  };
  const run = await runWorkerScenario({jobIds:["123","456"], bodies});
  assert.equal(run.posts[0].path, "/claim");
  assert.equal(run.posts[0].data.version, "1.3.20");
  assert.equal(run.steps.length, 2);
  assert.deepEqual(run.steps[0], {id:"123", body:bodies["123"], ticket:"ticket-123"});
  assert.deepEqual(run.steps[1], {id:"456", body:bodies["456"], ticket:"ticket-456"});
  assert.equal(run.focus.length, 0);
  assert.deepEqual(JSON.parse(JSON.stringify(run.updates)), [{id:7, patch:{url:"https://www.linkedin.com/jobs/view/456/"}}]);
  assert.ok(run.queries.every(filter => !filter.active && !filter.lastFocusedWindow));
  assert.ok(run.targets.every(tabId => tabId === 7));

  const closedRun = await runWorkerScenario({jobIds:["900"], closedIds:new Set(["900"])});
  assert.equal(closedRun.steps.length, 1);
  assert.deepEqual(closedRun.steps[0], {id:"900", closed:true, ticket:"ticket-900"});
  assert.equal(closedRun.focus.length, 0);
  assert.ok(closedRun.updates.every(update => !Object.hasOwn(update.patch, "active")));
  console.log("Background batch checks OK");
}

async function runGateFixtures() {
  const realCases = [
    {
      id:"1001",
      text:[
        "Example Co",
        "",
        "Data Analyst",
        "",
        "Victoria, Australia · 2 days ago",
        "",
        "Promoted by hirer · Responses managed off LinkedIn",
        "",
        "Remote",
        "Full-time",
        "",
        "Not currently accepting applications",
        "",
        "Use AI to assess how you fit",
        "",
        "About the job",
        "",
        "Build reliable graduate data workflows."
      ].join("\n")
    },
    {
      id:"1002",
      text:[
        "Example Co",
        "",
        "Senior Analyst",
        "",
        "Sydney, NSW · 1 day ago",
        "",
        "Promoted by hirer · Responses managed off LinkedIn",
        "",
        "Hybrid",
        "Full-time",
        "",
        "No longer accepting applications",
        "",
        "People you can contact",
        "",
        "About the job"
      ].join("\n")
    },
    {
      id:"1003",
      text:[
        "Example Co",
        "",
        "Operations Associate",
        "",
        "Melbourne, VIC · 3 days ago",
        "",
        "Hybrid Remote On-site",
        "",
        "No longer accepting applications",
        "",
        "Use AI to assess how you fit",
        "",
        "About the job"
      ].join("\n")
    }
  ];
  for (const item of realCases) {
    const run = await runWorkerScenario({jobIds:[item.id], primaryText:item.text});
    assert.equal(run.gateCalls, 2, "gate closed must be confirmed in two consecutive rounds");
    assert.equal(run.extractCalls, 0, "direct gate result must bypass scrolling/extraction");
    assert.deepEqual(run.steps, [{id:item.id, closed:true, ticket:"ticket-"+item.id}]);
  }

  const filler = Array.from({length:24}, (_, i) => "Detail line " + (i + 1));
  const falseCases = [
    {label:"partial line", text:"Remote\nFull-time\nStatus: No longer accepting applications\nAbout the job"},
    {label:"previous line not a job type", text:"Promoted by hirer\nNot currently accepting applications\nAbout the job"},
    {label:"after Use AI heading", text:"Remote\nFull-time\nUse AI to assess how you fit\nNot currently accepting applications\nAbout the job"},
    {label:"after About the job heading", text:"Remote\nFull-time\nAbout the job\nNo longer accepting applications"},
    {label:"after recommendation heading", text:"Remote\nFull-time\nRecommended for you\nNo longer accepting applications\nAbout the job"},
    {label:"after Chinese recommendation heading", text:"Remote\nFull-time\nRecommended\nNot currently accepting applications\nAbout the job"},
    {label:"after other jobs heading", text:"Remote\nFull-time\nOther jobs\nNo longer accepting applications\nAbout the job"},
    {label:"after first 25 non-empty lines", text:[...filler, "Full-time", "Not currently accepting applications", "About the job"].join("\n")}
  ];
  let falseId = 2100;
  for (const item of falseCases) {
    const id = String(++falseId);
    const run = await runWorkerScenario({
      jobIds:[id],
      primaryText:item.text,
      bodies:{[id]:defaultBody}
    });
    assert.equal(run.steps.length, 1, item.label);
    assert.notEqual(run.steps[0].closed, true, item.label);
    assert.equal(run.steps[0].body, defaultBody, item.label);
    assert.ok(run.extractCalls >= 1, item.label);
  }

  const sidebar = makeEl("aside", {className:"right-rail", children:[
    makeEl("span", {text:"Not currently accepting applications"})
  ]});
  const sidebarRun = await runWorkerScenario({
    jobIds:["2200"],
    primaryText:"Remote\nFull-time\nAbout the job",
    extraEls:[sidebar],
    bodies:{"2200":defaultBody}
  });
  assert.notEqual(sidebarRun.steps[0].closed, true);
  assert.equal(sidebarRun.steps[0].body, defaultBody);

  const unstableRun = await runWorkerScenario({
    jobIds:["3001"],
    primaryText:[
      "Remote\nFull-time\nNot currently accepting applications\nAbout the job",
      "Remote\nFull-time\nAbout the job"
    ],
    bodies:{"3001":defaultBody}
  });
  assert.notEqual(unstableRun.steps[0].closed, true, "a single closed round is not stable");
  assert.equal(unstableRun.steps[0].body, defaultBody);
  assert.ok(unstableRun.gateCalls >= 3);
  assert.ok(unstableRun.extractCalls >= 1);

  const securityRun = await runWorkerScenario({
    jobIds:["4001"],
    primaryText:"Remote\nFull-time\nNot currently accepting applications\nAbout the job",
    extraEls:[makeEl("input", {attrs:{type:"password"}})]
  });
  assert.equal(securityRun.gateCalls, 1);
  assert.deepEqual(securityRun.steps, [{id:"4001", error:"access", ticket:"ticket-4001"}]);
  console.log("Worker primary-content gate checks OK");
}

async function runApplyFixtures() {
  const noHrefEasyApply = makeEl("button", {text:"Easy Apply"});
  assert.equal(noHrefEasyApply.getAttribute("href"), null);
  let run = await runWorkerScenario({
    jobIds:["2301"],
    primaryText:"Example Co\nData Analyst\nRemote\nFull-time\nAbout the job",
    primaryEls:[noHrefEasyApply],
    bodies:{"2301":defaultBody}
  });
  assert.notEqual(run.steps[0].closed, true, "no-href Easy Apply must never be archived");
  assert.equal(run.steps[0].body, defaultBody);
  assert.ok(run.gateCalls >= 1);
  assert.ok(run.extractCalls >= 1);

  run = await runWorkerScenario({
    jobIds:["2302"],
    primaryText:"Example Co\nData Analyst\nRemote\nFull-time\nAbout the job",
    primaryEls:[makeEl("a", {text:"Apply", attrs:{href:"https://www.linkedin.com/jobs/apply"}})],
    bodies:{"2302":defaultBody}
  });
  assert.notEqual(run.steps[0].closed, true, "Apply anchor must never be archived");
  assert.equal(run.steps[0].body, defaultBody);

  run = await runWorkerScenario({
    jobIds:["2303"],
    primaryText:"Example Co\nData Analyst\nRemote\nFull-time\nApply\nAbout the job",
    bodies:{"2303":defaultBody}
  });
  assert.notEqual(run.steps[0].closed, true, "rendered Apply must never be archived");
  assert.equal(run.steps[0].body, defaultBody);

  run = await runWorkerScenario({
    jobIds:["2304"],
    primaryText:[
      "Example Co",
      "",
      "Senior Analyst",
      "",
      "Sydney, NSW · 1 day ago",
      "",
      "Hybrid",
      "Full-time",
      "",
      "Easy Apply",
      "",
      "No longer accepting applications",
      "",
      "People you can contact",
      "",
      "About the job"
    ].join("\n"),
    bodies:{"2304":defaultBody}
  });
  assert.deepEqual(run.steps, [{id:"2304", error:"unstable", ticket:"ticket-2304"}]);
  assert.equal(run.extractCalls, 0, "Apply plus closed text is an unstable conflict");

  run = await runWorkerScenario({
    jobIds:["2305"],
    primaryText:"Example Co\nData Analyst\nRemote\nFull-time\nAbout the job",
    bodies:{"2305":defaultBody}
  });
  assert.notEqual(run.steps[0].closed, true, "missing Apply alone must not archive");
  assert.equal(run.steps[0].body, defaultBody);
  assert.ok(run.extractCalls >= 1);

  run = await runWorkerScenario({
    jobIds:["2306"],
    primaryText:"",
    bodies:{"2306":defaultBody}
  });
  assert.notEqual(run.steps[0].closed, true, "loading without copy must not archive by missing Apply");
  assert.equal(run.steps[0].error, "missing");

  run = await runWorkerScenario({
    jobIds:["2307"],
    primaryText:[
      "Example Co\nData Analyst\nRemote\nFull-time\nEasy Apply\nAbout the job",
      "Example Co\nData Analyst\nRemote\nFull-time\nNo longer accepting applications\nAbout the job"
    ],
    bodies:{"2307":defaultBody}
  });
  assert.notEqual(run.steps[0].closed, true, "an earlier Apply round must block a later no-button closed verdict");
  assert.equal(run.steps[0].error, "unstable");

  run = await runWorkerScenario({
    jobIds:["2308"],
    primaryText:"Example Co\nData Analyst\nRemote\nFull-time\nApply\nAbout the job",
    closedIds:new Set(["2308"])
  });
  assert.deepEqual(run.steps, [{id:"2308", error:"unstable", ticket:"ticket-2308"}]);
  console.log("Worker Apply-protection checks OK");
}

function buildObsText(letter) {
  const lines = [
    "Example Co",
    "",
    "Data Analyst",
    "",
    "Victoria, Australia · 2 days ago",
    "",
    "Promoted by hirer · Responses managed off LinkedIn",
    "",
    "Remote",
    "Full-time"
  ];
  if (letter === "A") lines.push("", "Apply");
  else if (letter === "E") lines.push("", "Easy Apply");
  else if (letter === "N") lines.push("", "Not currently accepting applications");
  else if (letter === "L") lines.push("", "No longer accepting applications");
  lines.push("", "Use AI to assess how you fit", "", "About the job", "", "Build reliable graduate data workflows.");
  return lines.join("\n");
}

async function runObsFixtures(obs) {
  let normal = 0, closed = 0;
  for (let i = 0; i < obs.length; i++) {
    const letter = obs[i];
    const id = String(5000 + i);
    const run = await runWorkerScenario({
      jobIds:[id],
      primaryText:buildObsText(letter),
      bodies:{[id]:defaultBody}
    });
    assert.equal(run.steps.length, 1, "JPH_OBS " + i + " " + letter);
    const step = run.steps[0];
    assert.equal(step.id, id, "JPH_OBS " + i + " " + letter);
    if (letter === "N" || letter === "L") {
      assert.equal(step.closed, true, "JPH_OBS " + i + " " + letter);
      assert.equal(run.gateCalls, 2, "JPH_OBS " + i + " closed confirmation");
      assert.equal(run.extractCalls, 0, "JPH_OBS " + i + " closed gate bypass");
      closed++;
    } else {
      assert.notEqual(step.closed, true, "JPH_OBS " + i + " " + letter);
      assert.equal(step.body, defaultBody, "JPH_OBS " + i + " " + letter);
      assert.ok(run.gateCalls >= 1, "JPH_OBS " + i + " " + letter);
      assert.ok(run.extractCalls >= 1, "JPH_OBS " + i + " " + letter);
      normal++;
    }
  }
  assert.equal(normal, 81);
  assert.equal(closed, 20);
  console.log("JPH_OBS rendered observation checks OK");
}

(async()=>{
assert.deepEqual(await extractJob(),{id:"123",body:body.trim()});
for(const bad of [url+"?currentJobId=321",url.replace("linkedin.com","linkedin.com.example"),url.replace("123/",""),"https://example.org/"]) {
  location.href=bad;
  assert.ok((await extractJob()).error);
}
location.href=url;
node.innerText=body+"\n… more";
assert.ok((await extractJob()).error);
node.innerText=body;
heads=[heading,heading];
assert.ok((await extractJob()).error);
heads=[heading];
nodes=[];
assert.ok((await extractJob()).error);
nodes=[node];
node.innerText="Short summary";
assert.ok((await extractJob()).error);
node.innerText=body;
global.chrome={tabs:{query:async()=>[{id:10,url}]},scripting:{executeScript:async({func})=>[{result:await func()}]}};
let data;
global.ClipboardItem=class {constructor(items){data=items;}};
Object.defineProperty(global,"navigator",{value:{clipboard:{write:async()=>{}}},configurable:true});
  assert.match(await transfer(),/123/);
  assert.equal(await data["text/plain"].text(),"JPH-LINKEDIN-V1 123\nAbout the job\n"+body.trim());
  assert.match(await data["text/html"].text(),/>JPH-LINKEDIN-V1 123/);
  console.log("Extension fixtures OK");
  await runClosedFixtures();
  await runDescriptionTextFixtures();
  await runIsolatedBenefitsFixtures();
  await runBackgroundBatchFixtures();
  await runGateFixtures();
  await runApplyFixtures();
  const obs = process.env.JPH_OBS;
  if (obs && /^[AENL]{101}$/.test(obs)) await runObsFixtures(obs);
})().catch(e=>{console.error(e);process.exitCode=1;});
