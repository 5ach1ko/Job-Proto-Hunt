"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const popup = require("./jd_extension/popup.js");

const EXT = path.join(__dirname, "jd_extension");
const read = name => fs.readFileSync(path.join(EXT, name), "utf8");
const plain = value => value === undefined ? undefined : JSON.parse(JSON.stringify(value));

const RUNTIME_ID = "a".repeat(32);
const TOKEN = "b".repeat(64);
const SEARCH_URL = "https://www.linkedin.com/jobs/search-results/?keywords=data";
const SEARCH_URL_ALT = "https://www.linkedin.com/jobs/search/?currentJobId=123";
const VALID_ITEM = {
  id: "123",
  title: "Data Analyst",
  company: "Example Co",
  location: "Sydney",
  body: "Build reliable data workflows.",
  closed: false,
  easyApply: false
};

function makeSender(url = SEARCH_URL, tabUrl = url) {
  const sender = {
    id: RUNTIME_ID,
    tab: tabUrl === null ? {id: 7} : {id: 7, url: tabUrl},
    frameId: 0,
    url
  };
  return sender;
}

function makeElement(tag) {
  const el = {
    tagName: String(tag).toUpperCase(),
    id: "",
    _text: "",
    children: [],
    parentNode: null,
    style: {},
    attributes: {},
    listeners: {},
    disabled: false,
    hidden: false,
    type: "",
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name === "id") this.id = String(value);
    },
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
    },
    removeAttribute(name) {
      delete this.attributes[name];
    },
    addEventListener(type, fn) {
      this.listeners[type] = fn;
    },
    appendChild(child) {
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      this.children.push(child);
      return child;
    },
    removeChild(child) {
      const index = this.children.indexOf(child);
      if (index >= 0) this.children.splice(index, 1);
      child.parentNode = null;
      return child;
    },
    remove() {
      if (this.parentNode) this.parentNode.removeChild(this);
    },
    click() {
      if (typeof this.listeners.click === "function") return this.listeners.click({type: "click", target: this});
    },
    contains(node) {
      for (let current = node; current; current = current.parentNode) {
        if (current === this) return true;
      }
      return false;
    }
  };
  Object.defineProperty(el, "textContent", {
    get() {
      return this._text + this.children.map(child => child.textContent).join("");
    },
    set(value) {
      this._text = String(value);
      this.children = [];
    }
  });
  return el;
}

function createDom() {
  const documentElement = makeElement("html");
  const body = makeElement("body");
  documentElement.appendChild(body);
  const document = {
    documentElement,
    body,
    createElement(tag) {
      return makeElement(tag);
    },
    getElementById(id) {
      const stack = [documentElement];
      while (stack.length) {
        const el = stack.pop();
        if (el.id === id) return el;
        for (const child of el.children) stack.push(child);
      }
      return null;
    }
  };
  return {document, body};
}

function findButton(root, label) {
  for (const child of root.children) {
    if (child.tagName === "BUTTON" && child.textContent.trim() === label) return child;
    const found = findButton(child, label);
    if (found) return found;
  }
  return null;
}

function findButtonMatching(root, predicate) {
  for (const child of root.children) {
    if (child.tagName === "BUTTON" && predicate(child.textContent.trim())) return child;
    const found = findButtonMatching(child, predicate);
    if (found) return found;
  }
  return null;
}

function findRetryButton(root) {
  return findButtonMatching(root, text => text.startsWith("Retry all failures"));
}

function testStaticFiles() {
  const manifest = JSON.parse(read("manifest.json"));
  assert.equal(manifest.version, "1.3.20");
  assert.equal(manifest.background.service_worker, "worker1320.js");
  assert.deepEqual(manifest.permissions, ["activeTab", "scripting", "clipboardWrite"]);
  assert.deepEqual(manifest.host_permissions, ["https://www.linkedin.com/*", "http://127.0.0.1/*"]);
  assert.equal(manifest.content_scripts.length, 2);
  assert.equal(read("worker1320.js").trim(), 'importScripts("worker.js", "search_worker.js");');

  const connect = read("connect.js");
  assert.ok(connect.includes("start desktop version " + manifest.version), `Wrong version in connect.js ${manifest.version}`);
  assert.doesNotMatch(connect, /1\.3\.10/);

  const html = read("popup.html");
  for (const text of [manifest.version, "Import all jobs on this page", "Copy current job", "jph-import://open", "manually"]) {
    assert.ok(html.includes(text), text);
  }
  assert.ok(read("search_worker.js").includes("/search/start"));
  assert.ok(read("search_worker.js").includes("/search/event"));
  assert.ok(read("search_start.js").includes("scanSearchPage"));
}

async function testPopup() {
  assert.equal(popup.isSearchPage(SEARCH_URL), true);
  assert.equal(popup.isSearchPage("https://www.linkedin.com/jobs/search/?currentJobId=123"), true);
  const badUrls = [
    "http://www.linkedin.com/jobs/search/?keywords=data",
    "https://linkedin.com/jobs/search/?keywords=data",
    "https://www.linkedin.com/jobs/search",
    "https://www.linkedin.com/jobs/search-results",
    "https://www.linkedin.com/jobs/search-results-evil/",
    "https://www.linkedin.com/jobs/view/123/",
    "https://evil.example/jobs/search/",
    "https://www.linkedin.com:8443/jobs/search/",
    "https://user@www.linkedin.com/jobs/search/"
  ];
  for (const href of badUrls) assert.equal(popup.isSearchPage(href), false, href);
  assert.equal(popup.isSearchPage(undefined), false);
  assert.equal(typeof popup.transfer, "function");
  assert.equal(typeof popup.startSearchImport, "function");

  const dom = createDom();
  const status = makeElement("p");
  status.id = "status";
  status.textContent = "Reading the job description…";
  const panel = makeElement("div");
  panel.id = "search-panel";
  panel.hidden = true;
  const importBtn = makeElement("button");
  importBtn.id = "import-search";
  importBtn.textContent = "Import all jobs on this page";
  const copyBtn = makeElement("button");
  copyBtn.id = "copy-current";
  copyBtn.textContent = "Copy current job";
  const wake = makeElement("a");
  wake.id = "wake-main";
  panel.appendChild(importBtn);
  panel.appendChild(copyBtn);
  panel.appendChild(wake);
  dom.body.appendChild(status);
  dom.body.appendChild(panel);

  const calls = [];
  global.document = dom.document;
  global.chrome = {
    tabs: {query: async () => [{id: 42, url: SEARCH_URL}]},
    scripting: {executeScript: async options => { calls.push(options); return [{result: undefined}]; }}
  };
  await popup.initPopup();
  assert.equal(panel.hidden, false);
  assert.equal(wake.getAttribute("href"), "jph-import://open");
  assert.equal(typeof importBtn.listeners.click, "function");
  assert.equal(typeof copyBtn.listeners.click, "function");
  await importBtn.click();
  assert.equal(calls.length, 1);
  assert.deepEqual(plain(calls[0].target), {tabId: 42});
  assert.equal(calls[0].world, "ISOLATED");
  assert.deepEqual(plain(calls[0].files), ["search_cards.js", "search_start.js"]);
  assert.match(status.textContent, /Import started/);

  global.chrome = {
    tabs: {query: async () => [{id: 3, url: "https://example.org/"}]},
    scripting: {executeScript: async () => { throw new Error("should not inject"); }}
  };
  await popup.initPopup();
  assert.equal(panel.hidden, true);
  assert.match(status.textContent, /Open a LinkedIn job first/);
}

function responseJson(data, extras = {}) {
  return {ok: true, redirected: false, json: async () => data, ...extras};
}

function createWorker(fetchImpl) {
  const listeners = {
    message: [],
    connect: [],
    startup: [],
    installed: [],
    created: [],
    updated: []
  };
  const chrome = {
    runtime: {
      id: RUNTIME_ID,
      getManifest: () => ({version: "1.3.20"}),
      onMessage: {addListener(fn) { listeners.message.push(fn); }},
      onConnect: {addListener(fn) { listeners.connect.push(fn); }},
      onStartup: {addListener(fn) { listeners.startup.push(fn); }},
      onInstalled: {addListener(fn) { listeners.installed.push(fn); }}
    },
    tabs: {
      query: async () => [],
      get: async id => ({id}),
      update: async () => ({}),
      onCreated: {addListener(fn) { listeners.created.push(fn); }},
      onUpdated: {addListener(fn) { listeners.updated.push(fn); }}
    },
    windows: {},
    scripting: {executeScript: async () => [{result: null}]}
  };
  const timeouts = [];
  const sandbox = {
    console,
    URL,
    TextEncoder,
    AbortSignal: {timeout(ms) { timeouts.push(ms); return {timeoutMs: ms}; }},
    setTimeout,
    clearTimeout,
    crypto: {subtle: {digest: async () => new Uint8Array(32)}},
    chrome,
    fetch: fetchImpl
  };
  let context;
  sandbox.importScripts = (...names) => {
    for (const name of names) {
      vm.runInContext(read(name), context, {filename: "jd_extension/" + name});
    }
  };
  context = vm.createContext(sandbox);
  const entry = JSON.parse(read("manifest.json")).background.service_worker;
  vm.runInContext(read(entry), context, {filename: "jd_extension/" + entry});
  return {context, chrome, listeners, timeouts};
}

async function dispatchMessage(worker, message, sender) {
  let responded = false;
  let value;
  let pending = false;
  for (const listener of worker.listeners.message) {
    const ret = listener(message, sender, response => {
      responded = true;
      value = response;
    });
    if (ret === true) pending = true;
  }
  if (pending) {
    for (let i = 0; i < 300 && !responded; i++) await new Promise(resolve => setImmediate(resolve));
  }
  return {responded, value};
}

async function sendWorker(worker, message, sender) {
  const result = await dispatchMessage(worker, message, sender);
  return {
    responded: result.responded,
    value: result.value === undefined ? undefined : plain(result.value)
  };
}

async function testAustralianBoards() {
  const seek = "https://au.seek.com/Graduate-jobs?jobId=71000508&type=standard";
  const indeed = "https://au.indeed.com/jobs?q=Graduate&l=Melbourne+VIC&vjk=ff00ee000000000a";
  const calls = [];
  const worker = createWorker(async (url, options) => {
    calls.push(options);
    return responseJson({ok:true, token:TOKEN, status:"added"});
  });
  for (const [url, site, id] of [[seek, "seek", "71000508"], [indeed, "indeed", "ff00ee000000000a"]]) {
    assert.equal(popup.searchSource(url), site);
    const sender = {...makeSender(url), origin:new URL(url).origin};
    for (const msg of [
      {action:"jph-search-start"},
      {action:"jph-search-event", token:TOKEN, event:{page:1,index:1,id,code:"stale_body"}},
      {action:"jph-search-item", token:TOKEN, item:{...VALID_ITEM, id, source:"linkedin"}},
      {action:"jph-search-end", token:TOKEN}
    ]) {
      const response = await sendWorker(worker, msg, sender);
      assert.equal(response.value.ok, true);
      assert.equal(calls.at(-1).headers["X-JPH-Search"], "1-" + site);
      assert.equal(JSON.parse(calls.at(-1).body).source, undefined);
    }
    const bad = await sendWorker(worker,{action:"jph-search-item", token:TOKEN,
      item:{...VALID_ITEM,id:site === "seek" ? "ff00ee000000000a" : "71000508"}},sender);
    assert.equal(bad.value.ok,false);
  }
  for (const sender of [makeSender(seek,indeed),makeSender(indeed,SEARCH_URL),
    makeSender(seek.replace(".com/",".com.fake/")),makeSender("https://au.seek.com/job/71000508"),
    makeSender("https://au.indeed.com/viewjob?jk=ff00ee000000000a"),{...makeSender(seek),origin:"https://au.indeed.com"}]) {
    assert.equal((await sendWorker(worker,{action:"jph-search-start"},sender)).value.ok,false);
  }
  assert.equal(calls.length,8);
}

async function testWorkerProtocol() {
  const calls = [];
  const routes = {
    "/search/start": {ok: true, token: TOKEN},
    "/search/item": {ok: true, status: "added"},
    "/search/event": {ok: true},
    "/search/end": {ok: true, status: "partial"}
  };
  const worker = createWorker(async (url, options) => {
    const pathname = new URL(url).pathname;
    calls.push({url, options, rawBody: options.body, data: JSON.parse(options.body)});
    return responseJson(routes[pathname]);
  });
  assert.equal(worker.listeners.message.length, 2);
  assert.equal(worker.listeners.connect.length, 1);

  const sender = makeSender();
  const unrelated = await sendWorker(worker, {action: "not-search"}, sender);
  assert.equal(unrelated.responded, false);

  let result = await sendWorker(worker, {action: "jph-search-start"}, sender);
  assert.deepEqual(result, {responded: true, value: {ok: true, token: TOKEN}});
  assert.equal(calls[0].url, "http://127.0.0.1:47631/search/start");
  assert.equal(calls[0].options.method, "POST");
  assert.equal(calls[0].options.redirect, "error");
  assert.equal(calls[0].rawBody, "{}");
  assert.equal(calls[0].options.headers["Content-Type"], "application/json");
  assert.equal(calls[0].options.headers["X-JPH-Search"], "1");
  assert.equal(calls[0].options.headers["X-JPH-Session"], undefined);
  assert.equal(Object.hasOwn(calls[0].options.headers, "Origin"), false);
  assert.equal(worker.timeouts[0], 20000);

  const item = {...VALID_ITEM, easyApply: true};
  result = await sendWorker(worker, {
    action: "jph-search-item",
    token: TOKEN,
    item: {...item, extra: "ignored"}
  }, sender);
  assert.deepEqual(result, {responded: true, value: {ok: true, status: "added"}});
  assert.equal(calls[1].url, "http://127.0.0.1:47631/search/item");
  assert.equal(calls[1].options.headers["X-JPH-Session"], TOKEN);
  assert.equal(calls[1].options.headers["Content-Type"], "application/json");
  assert.equal(calls[1].options.headers["X-JPH-Search"], "1");
  assert.deepEqual(calls[1].data, item);
  assert.equal(worker.timeouts[1], 8000);

  const event = {page: 2, index: 3, id: "123", code: "card_missing"};
  result = await sendWorker(worker, {action: "jph-search-event", token: TOKEN, event}, sender);
  assert.deepEqual(result, {responded: true, value: {ok: true}});
  assert.equal(calls[2].url, "http://127.0.0.1:47631/search/event");
  assert.equal(calls[2].rawBody, JSON.stringify(event));
  assert.deepEqual(calls[2].data, event);
  assert.equal(calls[2].options.headers["X-JPH-Session"], TOKEN);
  assert.equal(calls[2].options.headers["Content-Type"], "application/json");
  assert.equal(calls[2].options.headers["X-JPH-Search"], "1");
  assert.equal(worker.timeouts[2], 8000);

  result = await sendWorker(worker, {action: "jph-search-end", token: TOKEN}, sender);
  assert.deepEqual(result, {responded: true, value: {ok: true, status: "partial"}});
  assert.equal(calls[3].url, "http://127.0.0.1:47631/search/end");
  assert.equal(calls[3].rawBody, "{}");
  assert.equal(calls[3].options.headers["X-JPH-Session"], TOKEN);
  assert.equal(worker.timeouts[3], 8000);

  for (const call of calls) {
    assert.equal(call.options.headers["Content-Type"], "application/json");
    assert.equal(call.options.headers["X-JPH-Search"], "1");
    assert.equal(call.options.redirect, "error");
    assert.equal(Object.hasOwn(call.options.headers, "Origin"), false);
  }
}

async function testWorkerSenderValidation() {
  let fetched = 0;
  const worker = createWorker(async () => {
    fetched++;
    return responseJson({ok: true, token: TOKEN});
  });
  const base = makeSender();
  const badSenders = [
    {...base, id: "b".repeat(32)},
    {...base, tab: null},
    {...base, tab: {id: 7.5, url: SEARCH_URL}},
    {...base, frameId: 1},
    {...base, frameId: undefined},
    makeSender("http://www.linkedin.com/jobs/search/"),
    makeSender("https://linkedin.com/jobs/search/"),
    makeSender("https://www.linkedin.com/jobs/search"),
    makeSender("https://www.linkedin.com/jobs/search-results"),
    makeSender("https://www.linkedin.com/jobs/search-results-evil/"),
    makeSender("https://www.linkedin.com/jobs/view/123/"),
    makeSender("https://evil.example/jobs/search/"),
    makeSender("https://www.linkedin.com.evil.example/jobs/search/"),
    makeSender("https://www.linkedin.com/jobs/search/", "https://evil.example/"),
    makeSender("https://www.linkedin.com:8443/jobs/search/"),
    makeSender("https://user:pass@www.linkedin.com/jobs/search/")
  ];
  const messages = [
    {action: "jph-search-start"},
    {action: "jph-search-item", token: TOKEN, item: VALID_ITEM},
    {action: "jph-search-event", token: TOKEN, event: {page: 1, index: 0, id: "", code: "begin"}},
    {action: "jph-search-end", token: TOKEN}
  ];
  for (const sender of badSenders) {
    for (const message of messages) {
      const result = await sendWorker(worker, message, sender);
      assert.equal(result.responded, true);
      assert.equal(result.value.ok, false);
      assert.match(result.value.error, /[A-Za-z]{3,}/);
    }
  }
  assert.equal(fetched, 0);

  const acceptingWorker = createWorker(async () => responseJson({ok: true, token: TOKEN}));
  let result = await sendWorker(acceptingWorker, {action: "jph-search-start"}, makeSender(SEARCH_URL_ALT));
  assert.deepEqual(result, {responded: true, value: {ok: true, token: TOKEN}});
  result = await sendWorker(acceptingWorker, {action: "jph-search-start"}, makeSender(SEARCH_URL, null));
  assert.deepEqual(result, {responded: true, value: {ok: true, token: TOKEN}});
}

async function testWorkerSpaSenderValidation() {
  const analystId = "9100000327";
  const exactUrl = "https://www.linkedin.com/jobs/search-results/?currentJobId=" + analystId +
    "&keywords=Analyst&origin=SEMANTIC_SEARCH_HISTORY&geoId=106798330" +
    "&distance=25.000251224498847&f_SAL=f_SA_id_227001%3A276001";
  const analystUrl = "https://www.linkedin.com/jobs/search-results/?currentJobId=" + analystId +
    "&keywords=Data%20Analyst&origin=JOB_SEARCH_PAGE&trackingId=" + "a".repeat(3000);
  const analystAltUrl = "https://www.linkedin.com/jobs/search/?currentJobId=" + analystId +
    "&keywords=Data%20Analyst&trackingId=" + "b".repeat(2600);
  const detailUrl = "https://www.linkedin.com/jobs/view/" + analystId + "/";
  assert.ok(analystUrl.length > 2048);
  assert.equal(popup.isSearchPage(analystUrl), true);
  assert.equal(popup.isSearchPage(analystAltUrl), true);
  assert.equal(popup.isSearchPage(exactUrl), true);
  assert.equal(popup.isSearchPage(detailUrl), false);

  function scriptedWorker(executeImpl) {
    let fetched = 0;
    const scriptCalls = [];
    const worker = createWorker(async () => {
      fetched++;
      return responseJson({ok: true, token: TOKEN});
    });
    worker.chrome.scripting.executeScript = async options => {
      scriptCalls.push(options);
      return executeImpl(options);
    };
    return {worker, scriptCalls, fetched: () => fetched};
  }

  const fast = scriptedWorker(async () => {
    throw new Error("should not inject");
  });
  let result = await sendWorker(fast.worker, {action: "jph-search-start"}, makeSender(analystUrl, analystUrl));
  assert.deepEqual(result, {responded: true, value: {ok: true, token: TOKEN}});
  result = await sendWorker(fast.worker, {action: "jph-search-start"}, makeSender(analystAltUrl, null));
  assert.deepEqual(result, {responded: true, value: {ok: true, token: TOKEN}});
  assert.equal(fast.scriptCalls.length, 0);
  assert.equal(fast.fetched(), 2);

  const staleSender = scriptedWorker(async () => [{result: true, frameId: 0, documentId: "doc-analyst"}]);
  result = await sendWorker(staleSender.worker, {action: "jph-search-start"},
    {...makeSender(detailUrl, analystUrl), documentId: "doc-analyst"});
  assert.deepEqual(result, {responded: true, value: {ok: true, token: TOKEN}});
  assert.equal(staleSender.scriptCalls.length, 1);
  assert.equal(staleSender.fetched(), 1);
  const injected = staleSender.scriptCalls[0];
  assert.deepEqual(plain(injected.target), {tabId: 7, frameIds: [0]});
  assert.equal(injected.world, "ISOLATED");
  assert.equal(typeof injected.func, "function");
  const runInjected = (href) => vm.runInNewContext("(" + injected.func.toString() + ")()", {
    URL,
    location: {href}
  });
  assert.equal(runInjected(analystUrl), true);
  assert.equal(runInjected(analystAltUrl), true);
  assert.equal(runInjected(exactUrl), true);
  assert.equal(runInjected(detailUrl), false);
  assert.equal(runInjected("https://www.linkedin.com.evil.example/jobs/search/"), false);
  assert.equal(runInjected("https://www.linkedin.com:8443/jobs/search/"), false);
  assert.equal(runInjected("http://www.linkedin.com/jobs/search/"), false);

  const staleTab = scriptedWorker(async () => [{result: true, frameId: 0, documentId: "doc-tab"}]);
  result = await sendWorker(staleTab.worker, {action: "jph-search-start"},
    {...makeSender(analystUrl, detailUrl), documentId: "doc-tab"});
  assert.deepEqual(result, {responded: true, value: {ok: true, token: TOKEN}});
  assert.equal(staleTab.scriptCalls.length, 1);
  assert.equal(staleTab.fetched(), 1);

  const emptyTab = scriptedWorker(async () => [{result: true, frameId: 0}]);
  result = await sendWorker(emptyTab.worker, {action: "jph-search-start"}, makeSender(analystUrl, ""));
  assert.deepEqual(result, {responded: true, value: {ok: true, token: TOKEN}});
  assert.equal(emptyTab.scriptCalls.length, 1);
  assert.equal(emptyTab.fetched(), 1);

  const foreign = scriptedWorker(async () => {
    throw new Error("should not inject");
  });
  const foreignSenders = [
    {...makeSender(analystUrl, analystUrl), origin: "https://evil.example"},
    {...makeSender(analystUrl, analystUrl), origin: "null"},
    makeSender("https://evil.example/jobs/search/", analystUrl),
    makeSender(analystUrl, "https://evil.example/"),
    makeSender(analystUrl, "http://www.linkedin.com/jobs/search/"),
    makeSender(analystUrl, "https://www.linkedin.com:8443/jobs/search/"),
    makeSender(analystUrl, "https://user@www.linkedin.com/jobs/search/")
  ];
  const foreignErrors = new Set();
  for (const sender of foreignSenders) {
    result = await sendWorker(foreign.worker, {action: "jph-search-start"}, sender);
    assert.equal(result.responded, true);
    assert.equal(result.value.ok, false);
    assert.match(result.value.error, /[A-Za-z]{3,}/);
    assert.ok(result.value.error.length <= 40);
    foreignErrors.add(result.value.error);
  }
  assert.ok(foreignErrors.size >= 3);
  assert.equal(foreignErrors.has("Invalid source"), false);
  assert.equal(foreign.scriptCalls.length, 0);
  assert.equal(foreign.fetched(), 0);

  const mismatchDoc = scriptedWorker(async () => [{result: true, frameId: 0, documentId: "doc-b"}]);
  result = await sendWorker(mismatchDoc.worker, {action: "jph-search-start"},
    {...makeSender(detailUrl, analystUrl), documentId: "doc-a"});
  assert.equal(result.responded, true);
  assert.equal(result.value.ok, false);
  assert.match(result.value.error, /Refresh/);
  assert.equal(mismatchDoc.scriptCalls.length, 1);
  assert.equal(mismatchDoc.fetched(), 0);

  const detailOnly = scriptedWorker(async () => [{result: false, frameId: 0, documentId: "doc-detail"}]);
  result = await sendWorker(detailOnly.worker, {action: "jph-search-start"},
    {...makeSender(detailUrl, detailUrl), documentId: "doc-detail"});
  assert.equal(result.responded, true);
  assert.equal(result.value.ok, false);
  assert.match(result.value.error, /Refresh/);
  assert.equal(detailOnly.scriptCalls.length, 1);
  assert.equal(detailOnly.fetched(), 0);

  const missingFrame = scriptedWorker(async () => [{result: true}]);
  result = await sendWorker(missingFrame.worker, {action: "jph-search-start"}, makeSender(analystUrl, ""));
  assert.equal(result.responded, true);
  assert.equal(result.value.ok, false);
  assert.match(result.value.error, /Refresh/);
  assert.equal(missingFrame.scriptCalls.length, 1);
  assert.equal(missingFrame.fetched(), 0);
}

async function testWorkerRequestValidation() {
  let fetched = 0;
  const worker = createWorker(async () => {
    fetched++;
    return responseJson({ok: true});
  });
  const sender = makeSender();
  const token = "a".repeat(64);
  async function expectError(message, expected) {
    const result = await sendWorker(worker, message, sender);
    assert.equal(result.responded, true);
    assert.equal(result.value.ok, false);
    if (expected) assert.equal(result.value.error, expected);
    else assert.match(result.value.error, /[A-Za-z]{3,}/);
  }
  await expectError({action: "jph-search-item", token: "A".repeat(64), item: VALID_ITEM}, "Invalid import session");
  await expectError({action: "jph-search-item", token: "a".repeat(63), item: VALID_ITEM}, "Invalid import session");
  await expectError({action: "jph-search-end", token: "zz"}, "Invalid import session");
  await expectError({action: "jph-search-item", token, item: {...VALID_ITEM, id: "abc"}}, "Invalid job data");
  await expectError({action: "jph-search-item", token, item: {...VALID_ITEM, id: 123}}, "Invalid job data");
  await expectError({action: "jph-search-item", token, item: {...VALID_ITEM, title: 7}}, "Invalid job data");
  await expectError({action: "jph-search-item", token, item: {...VALID_ITEM, closed: "false"}}, "Invalid job data");
  await expectError({action: "jph-search-item", token, item: {...VALID_ITEM, easyApply: 0}}, "Invalid job data");
  await expectError({action: "jph-search-item", token, item: {...VALID_ITEM, body: undefined}}, "Invalid job data");
  await expectError({action: "jph-search-item", token, item: null}, "Invalid job data");
  const validEvent = {page: 1, index: 0, id: "", code: "begin"};
  await expectError({action: "jph-search-event", token: "A".repeat(64), event: validEvent}, "Invalid import session");
  await expectError({action: "jph-search-event", token, event: null}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: []}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {page: 1, index: 0, id: ""}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, extra: "x"}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, page: 0}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, page: 100001}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, page: 1.5}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, page: "1"}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, index: -1}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, index: 1001}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, index: 0.5}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, index: "0"}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, id: 123}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, id: "abc"}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, id: "1".repeat(33)}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, code: "other"}}, "Invalid diagnostics");
  await expectError({action: "jph-search-event", token, event: {...validEvent, code: 7}}, "Invalid diagnostics");
  assert.equal(fetched, 0);

  const validEvents = [
    {page: 1, index: 0, id: "", code: "begin"},
    {page: 100000, index: 1000, id: "9".repeat(32), code: "missing_body"}
  ];
  let validFetched = 0;
  const validWorker = createWorker(async (url, options) => {
    const pathname = new URL(url).pathname;
    assert.equal(pathname, "/search/event");
    assert.deepEqual(JSON.parse(options.body), validEvents[validFetched]);
    validFetched++;
    return responseJson({ok: true});
  });
  for (const event of validEvents) {
    const result = await sendWorker(validWorker, {action: "jph-search-event", token, event}, sender);
    assert.deepEqual(result, {responded: true, value: {ok: true}});
  }
  assert.equal(validFetched, 2);
}

async function testWorkerErrors() {
  async function once(fetchImpl, message, sender = makeSender()) {
    const worker = createWorker(fetchImpl);
    return sendWorker(worker, message, sender);
  }
  const startMsg = {action: "jph-search-start"};
  const token = "a".repeat(64);
  const itemMsg = {action: "jph-search-item", token, item: VALID_ITEM};
  const eventMsg = {
    action: "jph-search-event",
    token,
    event: {page: 1, index: 0, id: "", code: "begin"}
  };
  const endMsg = {action: "jph-search-end", token};
  const timeoutError = () => {
    const error = new Error("timeout");
    error.name = "TimeoutError";
    return error;
  };
  let result = await once(async () => responseJson({ok: true, token: "A".repeat(64)}), startMsg);
  assert.deepEqual(result.value, {ok: false, error: "Invalid session returned by desktop app"});
  result = await once(async () => responseJson({ok: true, token: TOKEN.slice(0, 63)}), startMsg);
  assert.deepEqual(result.value, {ok: false, error: "Invalid session returned by desktop app"});
  result = await once(async () => responseJson({ok: false, error: "User declined"}), startMsg);
  assert.deepEqual(result.value, {ok: false, error: "User declined"});
  result = await once(async () => { throw new Error("connection refused"); }, startMsg);
  assert.deepEqual(result.value, {ok: false, error: "Desktop app closed"});
  result = await once(async () => { throw timeoutError(); }, startMsg);
  assert.deepEqual(result.value, {ok: false, error: "Desktop approval timed out"});

  result = await once(async () => { throw new Error("connection refused"); }, itemMsg);
  assert.deepEqual(result.value, {ok: false, error: "Desktop app not responding"});
  result = await once(async () => { throw timeoutError(); }, itemMsg);
  assert.deepEqual(result.value, {ok: false, error: "Desktop response timed out"});
  result = await once(async () => responseJson({ok: true, status: "added"}, {redirected: true}), itemMsg);
  assert.deepEqual(result.value, {ok: false, error: "Unexpected desktop response"});
  result = await once(async () => ({
    ok: true,
    redirected: false,
    json: async () => { throw new Error("bad json"); }
  }), itemMsg);
  assert.deepEqual(result.value, {ok: false, error: "Unexpected desktop response"});
  result = await once(async () => ({
    ok: false,
    status: 400,
    redirected: false,
    json: async () => ({ok: false, error: "Job archived"})
  }), itemMsg);
  assert.deepEqual(result.value, {ok: false, error: "Job archived"});
  result = await once(async () => responseJson({ok: true, status: "unknown"}), itemMsg);
  assert.deepEqual(result.value, {ok: false, error: "Unexpected desktop response"});
  result = await once(async () => responseJson({ok: true, status: "archived"}), itemMsg);
  assert.deepEqual(result.value, {ok: true, status: "archived"});
  result = await once(async () => responseJson({ok: false, error: "Session ended"}), endMsg);
  assert.deepEqual(result.value, {ok: false, error: "Session ended"});
  result = await once(async () => responseJson({ok: false, error: "Session expired"}), itemMsg);
  assert.deepEqual(result.value, {ok: false, error: "Desktop processing failed"});

  result = await once(async () => { throw new Error("connection refused"); }, eventMsg);
  assert.deepEqual(result.value, {ok: false, error: "Desktop app not responding"});
  result = await once(async () => { throw timeoutError(); }, eventMsg);
  assert.deepEqual(result.value, {ok: false, error: "Desktop response timed out"});
  result = await once(async () => responseJson({ok: true}, {redirected: true}), eventMsg);
  assert.deepEqual(result.value, {ok: false, error: "Unexpected desktop response"});
  result = await once(async () => ({
    ok: true,
    redirected: false,
    json: async () => { throw new Error("bad json"); }
  }), eventMsg);
  assert.deepEqual(result.value, {ok: false, error: "Unexpected desktop response"});
  result = await once(async () => responseJson({ok: false, error: "Session ended"}), eventMsg);
  assert.deepEqual(result.value, {ok: false, error: "Session ended"});
  result = await once(async () => responseJson({ok: false, error: "Session expired"}), eventMsg);
  assert.deepEqual(result.value, {ok: false, error: "Desktop processing failed"});
  result = await once(async () => responseJson({ok: true, status: "ignored"}), eventMsg);
  assert.deepEqual(result.value, {ok: true});
}

function makeSearchFetch({token = TOKEN, statuses = {}, endStatus = "partial", failStart = false, failEvent = false} = {}) {
  const calls = [];
  const handler = async (url, options) => {
    const pathname = new URL(url).pathname;
    const data = JSON.parse(options.body);
    calls.push({url, options, rawBody: options.body, data});
    if (failStart && pathname === "/search/start") throw new Error("connection refused");
    if (pathname === "/search/start") return responseJson({ok: true, token});
    if (pathname === "/search/item") return responseJson({ok: true, status: statuses[data.id] || "added"});
    if (pathname === "/search/event") {
      if (failEvent) throw new Error("connection refused");
      return responseJson({ok: true});
    }
    if (pathname === "/search/end") return responseJson({ok: true, status: endStatus});
    throw new Error("Unexpected endpoint " + pathname);
  };
  return {calls, handler, token};
}

function createSearchHarness({fetchHandler, scan, location}) {
  const worker = createWorker(fetchHandler);
  const dom = createDom();
  const runtimeMessages = [];
  const sender = makeSender();
  const chrome = {
    runtime: {
      sendMessage(message, callback) {
        runtimeMessages.push(message);
        dispatchMessage(worker, message, sender).then(result => {
          if (typeof callback === "function") callback(result.responded ? result.value : undefined);
        });
      }
    }
  };
  chrome.runtime.getManifest = () => JSON.parse(read("manifest.json"));
  const sandbox = {console, document: dom.document, chrome, setTimeout, clearTimeout, URL};
  if (location !== undefined) sandbox.location = location;
  if (scan !== undefined) sandbox.scanSearchPage = scan;
  const context = vm.createContext(sandbox);
  const run = () => vm.runInContext(read("search_start.js"), context, {filename: "jd_extension/search_start.js"});
  return {worker, dom, runtimeMessages, sender, sandbox, context, run};
}

async function waitFor(check, label) {
  for (let i = 0; i < 400; i++) {
    if (check()) return;
    await new Promise(resolve => setImmediate(resolve));
  }
  throw new Error("Timeout waiting for " + label);
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return {promise, resolve, reject};
}

function overlayText(harness) {
  const overlay = harness.dom.document.getElementById("jph-search-overlay");
  return overlay ? overlay.textContent : "";
}

async function testBoardStartup() {
  for (const [site, href, id] of [
    ["seek", "https://au.seek.com/graduate-jobs/in-Melbourne?jobId=71000508&type=standard", "71000508"],
    ["indeed", "https://au.indeed.com/jobs?q=Graduate&l=Melbourne+VIC&vjk=ff00ee000000000a", "ff00ee000000000a"]
  ]) {
    const location = new URL(href);
    const {origin} = location;
    const fetch = makeSearchFetch();
    const harness = createSearchHarness({fetchHandler:fetch.handler, location});
    // Reproduce a document opened on the home page and then routed to a split search view.
    Object.assign(harness.sender, makeSender(origin + "/", href), {origin, documentId:"active"});
    let live = location, doc = "active";
    harness.worker.chrome.scripting.executeScript = async ({func, target}) => {
      assert.deepEqual(plain(target), {tabId:7,frameIds:[0]});
      const result = vm.runInNewContext("(" + func.toString() + ")()", {location:live,URL});
      assert.equal(result, live.origin + live.pathname);
      return [{frameId:0, documentId:doc, result}];
    };
    vm.runInContext(read("search_" + site + ".js"),harness.context);
    vm.runInContext(read("search_board.js"),harness.context);
    harness.sandbox.scanSearchPage = async send => {
      const response = await send({...VALID_ITEM, id});
      return response.ok && response.status === "added" ? "Import succeeded" : "Import failed";
    };
    harness.run();
    await waitFor(()=>overlayText(harness).includes("Import succeeded"),site+" from homepage");
    assert.deepEqual(harness.runtimeMessages.map(m=>m.action),
      ["jph-search-ready","jph-search-start","jph-search-event","jph-search-item","jph-search-event","jph-search-end"]);
    assert.equal(fetch.calls.length,5);
    assert.ok(fetch.calls.every(c=>c.options.headers["X-JPH-Search"] === "1-" + site));
    assert.equal(fetch.calls[2].data.id,id);
    const ready = () => sendWorker(harness.worker, {action:"jph-search-ready"}, harness.sender);
    Object.assign(harness.sender,makeSender(href,origin+"/"));
    assert.deepEqual((await ready()).value,{ok:true,site,build:JSON.parse(read("manifest.json")).version});
    for (const bad of [origin+"/", "https://evil.example/jobs", site==="seek" ?
        "https://www.seek.com.au/Graduate-jobs" : "https://au.seek.com/Graduate-jobs"]) {
      live = new URL(bad);
      assert.equal((await ready()).value.ok,false);
    }
    live = location;
    doc = "replaced";
    assert.equal((await ready()).value.ok,false);
    assert.equal(fetch.calls.length,5);
    doc = "active";
    harness.sandbox.chrome.runtime.getManifest = () => ({version:"different"});
    harness.run();
    await waitFor(()=>overlayText(harness).includes("Worker out of sync"),site+" stale worker");
    assert.equal(fetch.calls.length,5);
  }
}

async function testSearchStartFlow() {
  const fetchState = makeSearchFetch({token: "c".repeat(64), statuses: {"123": "added", "456": "existing"}});
  const item1 = {...VALID_ITEM, id: "123"};
  const item2 = {...VALID_ITEM, id: "456", title: "Second Role", closed: true, easyApply: true};
  let scanArgs = null;
  let scanCalls = 0;
  const sentResults = [];
  const scan = async (send, progress, stopped, diagnose) => {
    scanCalls++;
    scanArgs = {send, progress, stopped, diagnose};
    progress("Reading This page: Job…");
    sentResults.push(await send(item1));
    progress("Processed one job. Continuing…");
    sentResults.push(await send(item2));
    progress("Preparing results…");
    return "This page: 2 jobs, added 1, existing 1.";
  };
  const harness = createSearchHarness({fetchHandler: fetchState.handler, scan});
  harness.run();
  await waitFor(() => overlayText(harness).includes("This page: 2 jobs"), "Import complete");

  assert.equal(scanCalls, 1);
  assert.equal(typeof scanArgs.send, "function");
  assert.equal(typeof scanArgs.progress, "function");
  assert.equal(typeof scanArgs.stopped, "function");
  assert.equal(typeof scanArgs.diagnose, "function");
  assert.equal(scanArgs.stopped(), false);
  assert.deepEqual(plain(sentResults), [
    {ok: true, status: "added"},
    {ok: true, status: "existing"}
  ]);
  assert.deepEqual(harness.runtimeMessages.map(message => message.action), [
    "jph-search-start",
    "jph-search-event",
    "jph-search-item",
    "jph-search-item",
    "jph-search-event",
    "jph-search-end"
  ]);
  assert.deepEqual(plain(harness.runtimeMessages[0]), {action: "jph-search-start"});
  assert.equal(harness.runtimeMessages[1].token, fetchState.token);
  assert.deepEqual(plain(harness.runtimeMessages[1].event), {page: 1, index: 0, id: "", code: "begin"});
  assert.equal(harness.runtimeMessages[2].token, fetchState.token);
  assert.deepEqual(plain(harness.runtimeMessages[2].item), item1);
  assert.equal(harness.runtimeMessages[3].token, fetchState.token);
  assert.deepEqual(plain(harness.runtimeMessages[3].item), item2);
  assert.equal(harness.runtimeMessages[4].token, fetchState.token);
  assert.deepEqual(plain(harness.runtimeMessages[4].event), {page: 1, index: 0, id: "", code: "done"});
  assert.equal(harness.runtimeMessages[5].token, fetchState.token);
  assert.deepEqual(Object.keys(harness.runtimeMessages[5]).sort(), ["action", "token"]);

  assert.equal(fetchState.calls.length, 6);
  assert.equal(fetchState.calls[0].url, "http://127.0.0.1:47631/search/start");
  assert.equal(fetchState.calls[0].rawBody, "{}");
  assert.equal(fetchState.calls[0].options.headers["X-JPH-Session"], undefined);
  assert.equal(fetchState.calls[1].url, "http://127.0.0.1:47631/search/event");
  assert.equal(fetchState.calls[1].options.headers["X-JPH-Session"], fetchState.token);
  assert.deepEqual(fetchState.calls[1].data, {page: 1, index: 0, id: "", code: "begin"});
  assert.equal(fetchState.calls[2].url, "http://127.0.0.1:47631/search/item");
  assert.equal(fetchState.calls[2].options.headers["X-JPH-Session"], fetchState.token);
  assert.deepEqual(fetchState.calls[2].data, item1);
  assert.equal(fetchState.calls[3].url, "http://127.0.0.1:47631/search/item");
  assert.equal(fetchState.calls[3].options.headers["X-JPH-Session"], fetchState.token);
  assert.deepEqual(fetchState.calls[3].data, item2);
  assert.equal(fetchState.calls[4].url, "http://127.0.0.1:47631/search/event");
  assert.deepEqual(fetchState.calls[4].data, {page: 1, index: 0, id: "", code: "done"});
  assert.equal(fetchState.calls[5].url, "http://127.0.0.1:47631/search/end");
  assert.equal(fetchState.calls[5].rawBody, "{}");
  assert.equal(fetchState.calls[5].options.headers["X-JPH-Session"], fetchState.token);
  assert.deepEqual(plain(harness.worker.timeouts), [20000, 8000, 8000, 8000, 8000, 8000]);

  const overlay = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(overlay);
  assert.match(overlay.textContent, /This page: 2 jobs/);
  assert.equal(overlay.textContent.includes(fetchState.token), false);
  const stopBtn = findButton(overlay, "Stop");
  const closeBtn = findButton(overlay, "Close");
  assert.ok(stopBtn);
  assert.ok(closeBtn);
  assert.equal(stopBtn.disabled, true);
  assert.equal(closeBtn.disabled, false);
  closeBtn.click();
  assert.equal(harness.dom.document.getElementById("jph-search-overlay"), null);
}

async function testSearchDuplicateGuard() {
  const fetchState = makeSearchFetch({statuses: {"123": "added"}});
  let scanCalls = 0;
  let release = null;
  const scan = () => {
    scanCalls++;
    return new Promise(resolve => {
      release = () => resolve("Import complete, Total 1  jobs.");
    });
  };
  const harness = createSearchHarness({fetchHandler: fetchState.handler, scan});
  harness.run();
  await waitFor(() => scanCalls === 1 && typeof release === "function", "first scan started");
  assert.ok(harness.dom.document.getElementById("jph-search-overlay"));

  harness.run();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(scanCalls, 1);
  assert.equal(harness.dom.body.children.filter(el => el.id === "jph-search-overlay").length, 1);
  assert.equal(harness.runtimeMessages.filter(message => message.action === "jph-search-start").length, 1);
  assert.equal(harness.runtimeMessages.filter(message => message.action === "jph-search-event").length, 1);
  assert.equal(fetchState.calls.filter(call => call.url.endsWith("/search/start")).length, 1);

  release();
  await waitFor(() => overlayText(harness).includes("Import complete"), "scan ended");
  assert.equal(harness.runtimeMessages.filter(message => message.action === "jph-search-end").length, 1);
  assert.equal(harness.runtimeMessages.filter(message =>
    message.action === "jph-search-event" && message.event.code === "done").length, 1);
}

async function testSearchStopStillEnds() {
  const fetchState = makeSearchFetch({});
  let stoppedFn = null;
  let scanStarted = false;
  let resolveScan = null;
  const scan = (send, progress, stopped) => {
    scanStarted = true;
    stoppedFn = stopped;
    progress("Reading This page: Job…");
    return new Promise(resolve => {
      resolveScan = () => resolve(stopped() ? "Import stopped, processed jobs kept." : "Not stopped.");
    });
  };
  const harness = createSearchHarness({fetchHandler: fetchState.handler, scan});
  harness.run();
  await waitFor(() => scanStarted && typeof resolveScan === "function", "scan started");
  assert.equal(stoppedFn(), false);

  const overlay = harness.dom.document.getElementById("jph-search-overlay");
  const stopBtn = findButton(overlay, "Stop");
  stopBtn.click();
  assert.equal(stoppedFn(), true);
  assert.equal(stopBtn.disabled, true);
  assert.match(overlay.textContent, /Stopping import/);
  resolveScan();
  await waitFor(() => overlayText(harness).includes("Import stopped"), "StopDone");
  await waitFor(() => fetchState.calls.some(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === fetchState.token), "final session end");
  await new Promise(resolve => setImmediate(resolve));

  assert.deepEqual(harness.runtimeMessages.map(message => message.action), [
    "jph-search-start",
    "jph-search-event",
    "jph-search-event",
    "jph-search-end"
  ]);
  assert.deepEqual(plain(harness.runtimeMessages[1].event), {page: 1, index: 0, id: "", code: "begin"});
  assert.deepEqual(plain(harness.runtimeMessages[2].event), {page: 1, index: 0, id: "", code: "stop"});
  assert.equal(harness.runtimeMessages[2].token, fetchState.token);
  assert.equal(harness.runtimeMessages[3].token, fetchState.token);
  assert.equal(fetchState.calls.length, 4);
  assert.deepEqual(fetchState.calls.map(call => new URL(call.url).pathname), [
    "/search/start",
    "/search/event",
    "/search/event",
    "/search/end"
  ]);
  assert.equal(fetchState.calls[3].url, "http://127.0.0.1:47631/search/end");
  assert.equal(fetchState.calls[3].options.headers["X-JPH-Session"], fetchState.token);
  const closeBtn = findButton(harness.dom.document.getElementById("jph-search-overlay"), "Close");
  closeBtn.click();
  assert.equal(harness.dom.document.getElementById("jph-search-overlay"), null);
}

async function testSearchFailures() {
  const failFetch = makeSearchFetch({failStart: true});
  let scanCalls = 0;
  const failed = createSearchHarness({
    fetchHandler: failFetch.handler,
    scan: async () => { scanCalls++; return "must not run"; }
  });
  failed.run();
  await waitFor(() => overlayText(failed).includes("Cannot start import"), "Showing Start failed");
  assert.equal(scanCalls, 0);
  assert.deepEqual(failed.runtimeMessages.map(message => message.action), ["jph-search-start"]);
  assert.equal(failFetch.calls.length, 1);
  assert.match(overlayText(failed), /Desktop app closed/);

  const missing = createSearchHarness({
    fetchHandler: async () => { throw new Error("should not fetch"); }
  });
  missing.run();
  await waitFor(() => overlayText(missing).includes("Scanner unavailable"), "missing scanner message");
  assert.equal(missing.runtimeMessages.length, 0);

  const scanErrorFetch = makeSearchFetch({});
  const broken = createSearchHarness({
    fetchHandler: scanErrorFetch.handler,
    scan: async () => { throw new Error("boom"); }
  });
  broken.run();
  await waitFor(() => overlayText(broken).includes("Import aborted"), "scan error");
  assert.deepEqual(broken.runtimeMessages.map(message => message.action), [
    "jph-search-start",
    "jph-search-event",
    "jph-search-event",
    "jph-search-end"
  ]);
  assert.deepEqual(plain(broken.runtimeMessages[1].event), {page: 1, index: 0, id: "", code: "begin"});
  assert.deepEqual(plain(broken.runtimeMessages[2].event), {page: 1, index: 0, id: "", code: "exception"});
  assert.equal(scanErrorFetch.calls.length, 4);
  assert.deepEqual(scanErrorFetch.calls.map(call => new URL(call.url).pathname), [
    "/search/start",
    "/search/event",
    "/search/event",
    "/search/end"
  ]);
  assert.match(overlayText(broken), /scan error/);
  assert.match(overlayText(broken), /aborted/);
}

async function testSearchSourceFailure() {
  const fetchState = makeSearchFetch({});
  let scanCalls = 0;
  const harness = createSearchHarness({
    fetchHandler: fetchState.handler,
    scan: async () => {
      scanCalls++;
      return "must not run";
    }
  });
  harness.sender.tab.url = "https://evil.example/";
  harness.run();
  await waitFor(() => overlayText(harness).includes("Cannot start import"), "Showing SourceFailed");
  const text = overlayText(harness);
  assert.match(text, /Invalid tab URL/);
  assert.equal(text.includes("Open desktop app"), false);
  assert.equal(text.includes("desktop app and retry"), false);
  assert.equal(scanCalls, 0);
  assert.equal(fetchState.calls.length, 0);
}

async function testSearchEventDiagnostics() {
  const token = "e".repeat(64);
  const fetchState = makeSearchFetch({token, statuses: {"123": "added"}});
  const location = {search: "?start=25&keywords=data"};
  const results = [];
  let sentItem = null;
  const scan = async (send, progress, stopped, diagnose) => {
    assert.equal(typeof diagnose, "function");
    results.push(await diagnose({
      code: "missing_body",
      index: 0,
      id: "",
      extra: "must not send",
      url: "https://www.linkedin.com/jobs/search/"
    }));
    results.push(await diagnose({code: "card_missing", index: 2, id: "123"}));
    results.push(await diagnose({code: "detail_timeout"}));
    results.push(await diagnose({code: "more_timeout"}));
    results.push(await diagnose({code: "send_timeout"}));
    sentItem = await send({...VALID_ITEM, id: "123"});
    results.push(sentItem);
    results.push(await diagnose({code: "send_failed", index: 4, id: "456"}));
    return "Diagnostic event sent.";
  };
  const harness = createSearchHarness({fetchHandler: fetchState.handler, scan, location});
  harness.run();
  await waitFor(() => overlayText(harness).includes("Diagnostic event sent"), "event import complete");

  assert.deepEqual(plain(results), [
    {ok: true},
    {ok: true},
    {ok: true},
    {ok: true},
    {ok: true},
    {ok: true, status: "added"},
    {ok: true}
  ]);
  assert.deepEqual(plain(sentItem), {ok: true, status: "added"});
  const events = harness.runtimeMessages.filter(message => message.action === "jph-search-event");
  assert.deepEqual(events.map(message => plain(message.event)), [
    {page: 2, index: 0, id: "", code: "begin"},
    {page: 2, index: 0, id: "", code: "missing_body"},
    {page: 2, index: 2, id: "123", code: "card_missing"},
    {page: 2, index: 0, id: "", code: "detail_timeout"},
    {page: 2, index: 0, id: "", code: "more_timeout"},
    {page: 2, index: 0, id: "", code: "send_timeout"},
    {page: 2, index: 4, id: "456", code: "send_failed"},
    {page: 2, index: 0, id: "", code: "done"}
  ]);
  for (const message of events) {
    assert.equal(message.token, token);
    assert.deepEqual(Object.keys(message.event).sort(), ["code", "id", "index", "page"]);
  }
  const eventCalls = fetchState.calls.filter(call => new URL(call.url).pathname === "/search/event");
  assert.equal(eventCalls.length, 8);
  for (const call of eventCalls) {
    assert.equal(call.options.headers["X-JPH-Session"], token);
    assert.equal(call.options.headers["Content-Type"], "application/json");
    assert.equal(call.options.headers["X-JPH-Search"], "1");
    assert.deepEqual(Object.keys(call.data).sort(), ["code", "id", "index", "page"]);
    assert.equal(call.rawBody, JSON.stringify(call.data));
  }
  assert.ok(fetchState.calls.some(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token));

  const failFetch = makeSearchFetch({token, failEvent: true, statuses: {"123": "added"}});
  const failedResults = [];
  const scanWithFailedDiagnostics = async (send, progress, stopped, diagnose) => {
    failedResults.push(await diagnose({index: 1, id: "123", code: "card_invalid"}));
    failedResults.push(await send({...VALID_ITEM, id: "123"}));
    return "Diagnostics failed but import finished.";
  };
  const failed = createSearchHarness({
    fetchHandler: failFetch.handler,
    scan: scanWithFailedDiagnostics
  });
  failed.run();
  await waitFor(() => overlayText(failed).includes("Diagnostics failed but import finished"), "continue after diagnostic failure");
  assert.deepEqual(plain(failedResults), [
    {ok: false, error: "Desktop app not responding"},
    {ok: true, status: "added"}
  ]);
  assert.ok(failFetch.calls.some(call => new URL(call.url).pathname === "/search/item"));
  assert.ok(failFetch.calls.some(call => new URL(call.url).pathname === "/search/end"));
  assert.equal(overlayText(failed).includes("Could not end session"), false);
}

async function testSearchOldOverlayPagination() {
  const location = {search: "?start=0"};
  const fetchState = makeSearchFetch({token: "f".repeat(64)});
  let scanCalls = 0;
  const scan = async () => {
    scanCalls++;
    return scanCalls === 1 ? "Page one complete." : "Page two complete.";
  };
  const harness = createSearchHarness({fetchHandler: fetchState.handler, scan, location});
  harness.run();
  await waitFor(() => overlayText(harness).includes("Page one complete"), "Page one complete");
  const oldOverlay = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(oldOverlay);
  assert.ok(oldOverlay.parentNode);

  location.search = "?start=25";
  harness.run();
  await waitFor(() => overlayText(harness).includes("Page two complete"), "Page two complete");
  const newOverlay = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(newOverlay);
  assert.notEqual(newOverlay, oldOverlay);
  assert.equal(oldOverlay.parentNode, null);
  assert.equal(harness.dom.body.children.filter(el => el.id === "jph-search-overlay").length, 1);
  assert.equal(scanCalls, 2);
  assert.equal(harness.runtimeMessages.filter(message => message.action === "jph-search-start").length, 2);
  assert.equal(harness.runtimeMessages.filter(message => message.action === "jph-search-end").length, 2);
  const events = harness.runtimeMessages
    .filter(message => message.action === "jph-search-event")
    .map(message => plain(message.event));
  assert.deepEqual(events, [
    {page: 1, index: 0, id: "", code: "begin"},
    {page: 1, index: 0, id: "", code: "done"},
    {page: 2, index: 0, id: "", code: "begin"},
    {page: 2, index: 0, id: "", code: "done"}
  ]);

  const staleHarness = createSearchHarness({
    fetchHandler: makeSearchFetch({}).handler,
    scan: async () => "Stale overlay removed."
  });
  const staleOverlay = makeElement("div");
  staleOverlay.id = "jph-search-overlay";
  staleHarness.dom.body.appendChild(staleOverlay);
  staleHarness.run();
  await waitFor(() => overlayText(staleHarness).includes("Stale overlay removed"), "remove stale overlay");
  assert.equal(staleOverlay.parentNode, null);
  assert.equal(staleHarness.dom.body.children.filter(el => el.id === "jph-search-overlay").length, 1);
}

function makeTokenSequenceFetch(tokens) {
  const calls = [];
  let startIndex = 0;
  const handler = async (url, options) => {
    const pathname = new URL(url).pathname;
    const data = JSON.parse(options.body);
    calls.push({url, options, rawBody: options.body, data});
    if (pathname === "/search/start") {
      const token = tokens[startIndex++];
      return responseJson({ok: true, token});
    }
    if (pathname === "/search/item") return responseJson({ok: true, status: "added"});
    if (pathname === "/search/event") return responseJson({ok: true});
    if (pathname === "/search/end") return responseJson({ok: true, status: "partial"});
    throw new Error("Unexpected endpoint " + pathname);
  };
  return {calls, handler};
}

async function testSearchStopAndRestart() {
  const token1 = "1".repeat(64);
  const token2 = "2".repeat(64);
  const fetchState = makeTokenSequenceFetch([token1, token2]);
  const item = {...VALID_ITEM, id: "123"};
  let scanCalls = 0;
  let oldStopped = null;
  let releaseOld = null;
  let oldLateResult = undefined;
  const scan = async (send, progress, stopped) => {
    scanCalls++;
    if (scanCalls === 1) {
      oldStopped = stopped;
      progress("Old task running");
      await new Promise(resolve => { releaseOld = resolve; });
      oldLateResult = await send(item);
      progress("old task must not overwrite");
      return "Old task complete.";
    }
    const result = await send(item);
    return result.ok ? "New task complete." : "New task failed.";
  };
  const harness = createSearchHarness({fetchHandler: fetchState.handler, scan});
  harness.run();
  await waitFor(() => scanCalls === 1 && typeof releaseOld === "function" &&
    overlayText(harness).includes("Old task running"), "old task started");
  const oldOverlay = harness.dom.document.getElementById("jph-search-overlay");
  assert.equal(oldStopped(), false);
  const stopBtn = findButton(oldOverlay, "Stop");
  stopBtn.click();
  assert.equal(oldStopped(), true);
  assert.equal(stopBtn.disabled, true);
  assert.match(oldOverlay.textContent, /Stopping import/);

  harness.run();
  await waitFor(() => overlayText(harness).includes("New task complete"), "New task complete");
  const newOverlay = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(newOverlay);
  assert.notEqual(newOverlay, oldOverlay);
  assert.equal(oldOverlay.parentNode, null);
  assert.equal(scanCalls, 2);
  assert.equal(overlayText(harness).includes("Old task"), false);
  await waitFor(() => fetchState.calls.some(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token1), "old session end");

  releaseOld();
  await waitFor(() => oldLateResult !== undefined, "old scan cleanup");
  assert.deepEqual(plain(oldLateResult), {ok: false, error: "Import stopped"});
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(overlayText(harness).includes("New task complete"), true);
  assert.equal(harness.dom.document.getElementById("jph-search-overlay"), newOverlay);

  const itemCalls = fetchState.calls.filter(call => new URL(call.url).pathname === "/search/item");
  assert.equal(itemCalls.some(call => call.options.headers["X-JPH-Session"] === token1), false);
  assert.equal(itemCalls.filter(call => call.options.headers["X-JPH-Session"] === token2).length, 1);
  const endCalls = fetchState.calls.filter(call => new URL(call.url).pathname === "/search/end");
  assert.equal(endCalls.filter(call => call.options.headers["X-JPH-Session"] === token1).length, 1);
  assert.equal(endCalls.filter(call => call.options.headers["X-JPH-Session"] === token2).length, 1);
  const eventMessages = harness.runtimeMessages.filter(message => message.action === "jph-search-event");
  assert.ok(eventMessages.some(message => message.token === token1 && message.event.code === "stop"));
  assert.ok(eventMessages.some(message => message.token === token2 && message.event.code === "done"));
  assert.equal(eventMessages.some(message => message.token === token1 && message.event.code === "done"), false);
}

async function testSearchStopDuringStart() {
  const token1 = "3".repeat(64);
  const token2 = "4".repeat(64);
  const calls = [];
  let startCalls = 0;
  let releaseFirstStart = null;
  const handler = async (url, options) => {
    const pathname = new URL(url).pathname;
    const data = JSON.parse(options.body);
    calls.push({url, options, rawBody: options.body, data});
    if (pathname === "/search/start") {
      startCalls++;
      if (startCalls === 1) {
        return new Promise(resolve => {
          releaseFirstStart = () => resolve(responseJson({ok: true, token: token1}));
        });
      }
      return responseJson({ok: true, token: token2});
    }
    if (pathname === "/search/item") return responseJson({ok: true, status: "added"});
    if (pathname === "/search/event") return responseJson({ok: true});
    if (pathname === "/search/end") return responseJson({ok: true, status: "partial"});
    throw new Error("Unexpected endpoint " + pathname);
  };
  let scanCalls = 0;
  const scan = async send => {
    scanCalls++;
    await send({...VALID_ITEM, id: "123"});
    return "New task complete.";
  };
  const harness = createSearchHarness({fetchHandler: handler, scan});
  harness.run();
  await waitFor(() => startCalls === 1 && typeof releaseFirstStart === "function" &&
    overlayText(harness).includes("Connecting. Approve"), "waiting for desktop approval");
  const oldOverlay = harness.dom.document.getElementById("jph-search-overlay");
  const stopBtn = findButton(oldOverlay, "Stop");
  stopBtn.click();
  assert.equal(stopBtn.disabled, true);
  assert.match(oldOverlay.textContent, /Stopping import/);
  await waitFor(() => oldOverlay.textContent.includes("Import stopped"), "immediate stop feedback");

  harness.run();
  await waitFor(() => overlayText(harness).includes("New task complete"), "restart after stop");
  const newOverlay = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(newOverlay);
  assert.notEqual(newOverlay, oldOverlay);
  assert.equal(oldOverlay.parentNode, null);
  assert.equal(scanCalls, 1);
  assert.equal(calls.some(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token2), true);
  assert.equal(calls.some(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token1), false);

  releaseFirstStart();
  await waitFor(() => calls.some(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token1), "end old authorization");
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(scanCalls, 1);
  assert.equal(overlayText(harness).includes("New task complete"), true);
  assert.equal(calls.some(call =>
    new URL(call.url).pathname === "/search/item" &&
    call.options.headers["X-JPH-Session"] === token1), false);
  const oldEvents = harness.runtimeMessages
    .filter(message => message.action === "jph-search-event" && message.token === token1)
    .map(message => message.event.code);
  assert.deepEqual(oldEvents, ["begin", "stop"]);
  const oldEndCalls = calls.filter(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token1);
  assert.equal(oldEndCalls.length, 1);
}

async function testSearchStopDuringBeginOrder() {
  const token1 = "5".repeat(64);
  const token2 = "6".repeat(64);
  const calls = [];
  const releaseFirstBegin = deferred();
  const releaseFirstStop = deferred();
  let startCalls = 0;
  const handler = async (url, options) => {
    const pathname = new URL(url).pathname;
    const data = JSON.parse(options.body);
    const token = options.headers["X-JPH-Session"] || "";
    calls.push({pathname, data, token});
    if (pathname === "/search/start") {
      return responseJson({ok: true, token: startCalls++ === 0 ? token1 : token2});
    }
    if (pathname === "/search/event") {
      if (token === token1 && data.code === "begin") await releaseFirstBegin.promise;
      else if (token === token1 && data.code === "stop") await releaseFirstStop.promise;
      return responseJson({ok: true});
    }
    if (pathname === "/search/item") {
      assert.equal(token, token2);
      return responseJson({ok: true, status: "added"});
    }
    if (pathname === "/search/end") return responseJson({ok: true, status: "partial"});
    throw new Error("Unexpected endpoint " + pathname);
  };
  let scanCalls = 0;
  const scan = async send => {
    scanCalls++;
    const result = await send({...VALID_ITEM, id: "123"});
    return result.ok ? "New task complete." : "New task failed.";
  };
  const harness = createSearchHarness({fetchHandler: handler, scan});
  harness.run();
  await waitFor(() => calls.some(call =>
    call.token === token1 && call.data.code === "begin"), "old session starting");
  const oldOverlay = harness.dom.document.getElementById("jph-search-overlay");
  const stopBtn = findButton(oldOverlay, "Stop");
  stopBtn.click();
  assert.equal(stopBtn.disabled, true);
  assert.match(oldOverlay.textContent, /Stopping import/);
  await waitFor(() => oldOverlay.textContent.includes("Import stopped"), "immediate stop feedback");
  assert.equal(calls.some(call =>
    call.token === token1 && (call.data.code === "stop" || call.pathname === "/search/end")), false);

  harness.run();
  await waitFor(() => overlayText(harness).includes("New task complete"), "restart during begin");
  const newOverlay = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(newOverlay);
  assert.notEqual(newOverlay, oldOverlay);
  assert.equal(oldOverlay.parentNode, null);
  assert.equal(scanCalls, 1);
  assert.equal(calls.some(call => call.token === token1 && call.pathname === "/search/end"), false);

  releaseFirstBegin.resolve();
  await waitFor(() => calls.some(call =>
    call.token === token1 && call.data.code === "stop"), "ordered stop event");
  assert.equal(calls.some(call => call.token === token1 && call.pathname === "/search/end"), false);
  releaseFirstStop.resolve();
  await waitFor(() => calls.some(call =>
    call.token === token1 && call.pathname === "/search/end"), "final old session end");
  await new Promise(resolve => setImmediate(resolve));

  const oldEvents = harness.runtimeMessages
    .filter(message => message.action === "jph-search-event" && message.token === token1)
    .map(message => message.event.code);
  assert.deepEqual(oldEvents, ["begin", "stop"]);
  const oldCalls = calls.filter(call => call.token === token1);
  assert.deepEqual(oldCalls.map(call =>
    call.pathname === "/search/event" ? call.data.code : call.pathname), ["begin", "stop", "/search/end"]);
  assert.equal(oldCalls.filter(call =>
    call.pathname === "/search/event" && call.data.code === "begin").length, 1);
  assert.equal(oldCalls.filter(call => call.pathname === "/search/end").length, 1);
  assert.equal(harness.runtimeMessages.filter(message => message.action === "jph-search-start").length, 2);
  const newEvents = harness.runtimeMessages
    .filter(message => message.action === "jph-search-event" && message.token === token2)
    .map(message => message.event.code);
  assert.deepEqual(newEvents, ["begin", "done"]);
}

async function testSearchPageFixedOnInjection() {
  const token = "7".repeat(64);
  const location = {search: "?start=0"};
  const fetchState = makeSearchFetch({token});
  let diagnoseResult = null;
  const scan = async (send, progress, stopped, diagnose) => {
    location.search = "?start=25";
    diagnoseResult = await diagnose({code: "card_missing", index: 0, id: ""});
    await send({...VALID_ITEM, id: "123"});
    return "fixed page Done.";
  };
  const harness = createSearchHarness({fetchHandler: fetchState.handler, scan, location});
  harness.run();
  await waitFor(() => overlayText(harness).includes("fixed page Done"), "fixed page import");
  await waitFor(() => fetchState.calls.some(call =>
    new URL(call.url).pathname === "/search/end"), "fixed page end");
  assert.deepEqual(plain(diagnoseResult), {ok: true});
  const events = harness.runtimeMessages
    .filter(message => message.action === "jph-search-event")
    .map(message => plain(message.event));
  assert.deepEqual(events, [
    {page: 1, index: 0, id: "", code: "begin"},
    {page: 1, index: 0, id: "", code: "card_missing"},
    {page: 1, index: 0, id: "", code: "done"}
  ]);

  const noLocation = createSearchHarness({
    fetchHandler: makeSearchFetch({token}).handler,
    scan: async (send, progress, stopped, diagnose) => {
      const result = await diagnose({code: "missing_body", index: 2, id: "123", page: 3});
      assert.deepEqual(plain(result), {ok: true});
      return "location fallback Done.";
    }
  });
  noLocation.run();
  await waitFor(() => overlayText(noLocation).includes("location fallback Done"), "location fallback ");
  await waitFor(() => noLocation.runtimeMessages.some(message =>
    message.action === "jph-search-end"), "location ended");
  const fallbackEvents = noLocation.runtimeMessages
    .filter(message => message.action === "jph-search-event")
    .map(message => plain(message.event));
  assert.deepEqual(fallbackEvents, [
    {page: 1, index: 0, id: "", code: "begin"},
    {page: 3, index: 2, id: "123", code: "missing_body"},
    {page: 1, index: 0, id: "", code: "done"}
  ]);
}

async function testSearchPaginationWhileRunning() {
  const token1 = "8".repeat(64);
  const token2 = "9".repeat(64);
  const location = {search: "?start=0"};
  const fetchState = makeTokenSequenceFetch([token1, token2]);
  let scanCalls = 0;
  let oldStopped = null;
  let releaseOld = null;
  let oldLateResult;
  const scan = async (send, progress, stopped) => {
    scanCalls++;
    if (scanCalls === 1) {
      oldStopped = stopped;
      progress("Previous page running");
      await new Promise(resolve => { releaseOld = resolve; });
      oldLateResult = await send({...VALID_ITEM, id: "123"});
      return "Previous page complete.";
    }
    const result = await send({...VALID_ITEM, id: "456"});
    return result.ok ? "Next page complete." : "Next page failed.";
  };
  const harness = createSearchHarness({fetchHandler: fetchState.handler, scan, location});
  harness.run();
  await waitFor(() => scanCalls === 1 && typeof releaseOld === "function" &&
    overlayText(harness).includes("Previous page running"), "previous page started");
  const oldOverlay = harness.dom.document.getElementById("jph-search-overlay");
  assert.equal(oldStopped(), false);
  harness.run();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(scanCalls, 1);
  assert.equal(overlayText(harness).includes("Previous page running"), true);
  assert.equal(harness.dom.body.children.filter(el => el.id === "jph-search-overlay").length, 1);
  assert.equal(harness.runtimeMessages.filter(message => message.action === "jph-search-start").length, 1);

  location.search = "?start=25";
  harness.run();
  await waitFor(() => overlayText(harness).includes("Next page complete"), "start on next page");
  const newOverlay = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(newOverlay);
  assert.notEqual(newOverlay, oldOverlay);
  assert.equal(oldOverlay.parentNode, null);
  assert.equal(oldStopped(), true);
  assert.equal(scanCalls, 2);
  assert.equal(harness.dom.body.children.filter(el => el.id === "jph-search-overlay").length, 1);
  await waitFor(() => fetchState.calls.some(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token1), "previous page ended");
  await waitFor(() => fetchState.calls.some(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token2), "next page ended");
  await new Promise(resolve => setImmediate(resolve));

  releaseOld();
  await waitFor(() => oldLateResult !== undefined, "previous page cleanup");
  assert.deepEqual(plain(oldLateResult), {ok: false, error: "Import stopped"});
  const events = harness.runtimeMessages
    .filter(message => message.action === "jph-search-event")
    .map(message => ({token: message.token, ...plain(message.event)}));
  assert.deepEqual(events, [
    {token: token1, page: 1, index: 0, id: "", code: "begin"},
    {token: token1, page: 1, index: 0, id: "", code: "stop"},
    {token: token2, page: 2, index: 0, id: "", code: "begin"},
    {token: token2, page: 2, index: 0, id: "", code: "done"}
  ]);
  const itemCalls = fetchState.calls.filter(call => new URL(call.url).pathname === "/search/item");
  assert.equal(itemCalls.some(call => call.options.headers["X-JPH-Session"] === token1), false);
  assert.equal(itemCalls.filter(call => call.options.headers["X-JPH-Session"] === token2).length, 1);
  assert.equal(fetchState.calls.filter(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token1).length, 1);
  assert.equal(fetchState.calls.filter(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token2).length, 1);
}

function stopButtonEnded(overlay) {
  const stopBtn = findButton(overlay, "Stop");
  if (!stopBtn) return true;
  if (stopBtn.disabled !== true) return false;
  return stopBtn.hidden === true ||
    stopBtn.style.display === "none" ||
    stopBtn.textContent.includes("Finished");
}

async function testSearchDiagnosticAbort() {
  const token = "d".repeat(64);
  const fatalCases = [
    ["filter", /Filters changed/],
    ["left", /Left page/],
    ["login", /Sign-in verification/],
    ["empty", /No jobs found/],
    ["no_detail", /open the details pane/],
    ["exception", /Scan error/]
  ];
  for (const [code, reason] of fatalCases) {
    const fetchState = makeSearchFetch({token});
    const diagResults = [];
    let itemResult = null;
    const scan = async (send, progress, stopped, diagnose) => {
      diagResults.push(await diagnose({code, index: 2, id: "123"}));
      progress("must not replace abort reason");
      itemResult = await send({...VALID_ITEM, id: "123"});
      return "Scan ended but should have aborted.";
    };
    const harness = createSearchHarness({fetchHandler: fetchState.handler, scan});
    harness.run();
    await waitFor(() => {
      const overlay = harness.dom.document.getElementById("jph-search-overlay");
      return overlay &&
        overlay.textContent.includes("aborted") &&
        harness.runtimeMessages.some(message => message.action === "jph-search-end") &&
        stopButtonEnded(overlay);
    }, "diagnostic abort " + code);

    assert.deepEqual(plain(diagResults), [{ok: true}], code);
    assert.deepEqual(plain(itemResult), {ok: false, error: "Import aborted"}, code);
    assert.deepEqual(harness.runtimeMessages.map(message => message.action), [
      "jph-search-start",
      "jph-search-event",
      "jph-search-event",
      "jph-search-end"
    ], code);
    const events = harness.runtimeMessages.filter(message => message.action === "jph-search-event");
    assert.deepEqual(events.map(message => plain(message.event)), [
      {page: 1, index: 0, id: "", code: "begin"},
      {page: 1, index: 2, id: "123", code}
    ], code);
    assert.equal(events.some(message => message.event.code === "done"), false, code);
    assert.match(overlayText(harness), reason, code);
    assert.match(overlayText(harness), /aborted/, code);
    assert.equal(overlayText(harness).includes("must not replace abort reason"), false, code);
    assert.deepEqual(fetchState.calls.map(call => new URL(call.url).pathname), [
      "/search/start",
      "/search/event",
      "/search/event",
      "/search/end"
    ], code);
    assert.equal(fetchState.calls[3].options.headers["X-JPH-Session"], token, code);
    const overlay = harness.dom.document.getElementById("jph-search-overlay");
    const closeBtn = findButton(overlay, "Close");
    assert.ok(closeBtn, code);
    assert.equal(closeBtn.disabled, false, code);
    closeBtn.click();
    assert.equal(harness.dom.document.getElementById("jph-search-overlay"), null, code);
  }
}

async function testSearchThirdPageAbortAndRepeat() {
  const token1 = "a".repeat(64);
  const token2 = "b".repeat(64);
  const location = {search: "?start=50&keywords=data"};
  const fetchState = makeTokenSequenceFetch([token1, token2]);
  let scanCalls = 0;
  const scan = async (send, progress, stopped, diagnose) => {
    scanCalls++;
    if (scanCalls === 1) {
      const result = await diagnose({code: "filter", index: 1, id: "123"});
      assert.deepEqual(plain(result), {ok: true});
      await new Promise(resolve => setImmediate(resolve));
      return "Page three Old task should abort.";
    }
    const result = await send({...VALID_ITEM, id: "123"});
    assert.equal(result.ok, true);
    return "Page three RetryDone.";
  };
  const harness = createSearchHarness({fetchHandler: fetchState.handler, scan, location});
  harness.run();
  await waitFor(() => {
    const overlay = harness.dom.document.getElementById("jph-search-overlay");
    return overlay &&
      overlay.textContent.includes("Filters changed") &&
      overlay.textContent.includes("aborted") &&
      stopButtonEnded(overlay);
  }, "Page three diagnostic abort");
  const oldOverlay = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(oldOverlay);
  assert.equal(scanCalls, 1);
  assert.equal(fetchState.calls.filter(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token1).length, 1);
  assert.equal(fetchState.calls.filter(call =>
    new URL(call.url).pathname === "/search/item").length, 0);
  const firstEvents = harness.runtimeMessages
    .filter(message => message.action === "jph-search-event")
    .map(message => ({token: message.token, ...plain(message.event)}));
  assert.deepEqual(firstEvents, [
    {token: token1, page: 3, index: 0, id: "", code: "begin"},
    {token: token1, page: 3, index: 1, id: "123", code: "filter"}
  ]);

  harness.run();
  await waitFor(() => overlayText(harness).includes("Page three RetryDone"), "same tab Page three Retry");
  const newOverlay = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(newOverlay);
  assert.notEqual(newOverlay, oldOverlay);
  assert.equal(oldOverlay.parentNode, null);
  assert.equal(harness.dom.body.children.filter(el => el.id === "jph-search-overlay").length, 1);
  assert.equal(overlayText(harness).includes("Filters changed"), false);
  assert.equal(overlayText(harness).includes("aborted"), false);
  assert.equal(stopButtonEnded(newOverlay), true);
  assert.equal(scanCalls, 2);
  const events = harness.runtimeMessages
    .filter(message => message.action === "jph-search-event")
    .map(message => ({token: message.token, ...plain(message.event)}));
  assert.deepEqual(events, [
    {token: token1, page: 3, index: 0, id: "", code: "begin"},
    {token: token1, page: 3, index: 1, id: "123", code: "filter"},
    {token: token2, page: 3, index: 0, id: "", code: "begin"},
    {token: token2, page: 3, index: 0, id: "", code: "done"}
  ]);
  assert.equal(events.some(event => event.token === token1 && event.code === "done"), false);
  assert.equal(harness.runtimeMessages.filter(message =>
    message.action === "jph-search-start").length, 2);
  assert.equal(fetchState.calls.filter(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token1).length, 1);
  assert.equal(fetchState.calls.filter(call =>
    new URL(call.url).pathname === "/search/end" &&
    call.options.headers["X-JPH-Session"] === token2).length, 1);
  assert.equal(fetchState.calls.filter(call =>
    new URL(call.url).pathname === "/search/item" &&
    call.options.headers["X-JPH-Session"] === token1).length, 0);
  assert.equal(fetchState.calls.filter(call =>
    new URL(call.url).pathname === "/search/item" &&
    call.options.headers["X-JPH-Session"] === token2).length, 1);
}

async function testSearchRetryPartialSuccessAndTwice() {
  const tokens = ["c".repeat(64), "d".repeat(64), "e".repeat(64)];
  const fetchState = makeTokenSequenceFetch(tokens);
  const item123 = {...VALID_ITEM, id: "123"};
  const item456 = {...VALID_ITEM, id: "456", title: "Second Role"};
  const item789 = {...VALID_ITEM, id: "789", title: "Third Role"};
  const scans = [];
  const scan = async function (send, progress, stopped, diagnose, retryIds) {
    const index = scans.length;
    scans.push({
      argc: arguments.length,
      retryIds: retryIds === undefined ? undefined : Array.from(retryIds)
    });
    if (index === 0) {
      assert.equal(arguments.length, 4);
      progress("Scanning jobs on this page…");
      assert.equal((await send(item123)).ok, true);
      await diagnose({code: "detail_timeout", index: 1, id: "456"});
      await diagnose({code: "send_timeout", index: 2, id: "789"});
      await diagnose({code: "missing_body", index: 3, id: "999"});
      await diagnose({code: "card_missing", index: 4, id: ""});
      return "Initial import complete: succeeded 1, failed 2.";
    }
    if (index === 1) {
      assert.equal(arguments.length, 5);
      assert.deepEqual(plain(retryIds), ["456", "789"]);
      assert.equal((await send(item123)).ok, false);
      assert.equal((await send(item456)).ok, true);
      await diagnose({code: "card_invalid", index: 1, id: "789"});
      return "No.  1  timesRetryDone.";
    }
    assert.equal(arguments.length, 5);
    assert.deepEqual(plain(retryIds), ["789"]);
    assert.equal((await send(item789)).ok, true);
    return "No.  2  timesRetryDone.";
  };
  const harness = createSearchHarness({fetchHandler: fetchState.handler, scan});
  harness.run();
  await waitFor(() => overlayText(harness).includes("Initial import complete"), "Initial import complete");

  const overlay1 = harness.dom.document.getElementById("jph-search-overlay");
  const retry1 = findRetryButton(overlay1);
  assert.ok(retry1);
  assert.equal(retry1.textContent.trim(), "Retry all failures (2)");
  assert.equal(retry1.hidden, false);
  assert.equal(retry1.disabled, false);
  assert.equal(scans.length, 1);
  assert.equal(scans[0].argc, 4);
  assert.equal(scans[0].retryIds, undefined);
  assert.deepEqual(fetchState.calls
    .filter(call => new URL(call.url).pathname === "/search/item")
    .map(call => ({id: call.data.id, token: call.options.headers["X-JPH-Session"]})), [
    {id: "123", token: tokens[0]}
  ]);

  retry1.click();
  retry1.click();
  await waitFor(() => overlayText(harness).includes("No.  1  timesRetryDone"), "No.  1  timesRetryDone");
  const overlay2 = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(overlay2);
  assert.notEqual(overlay2, overlay1);
  assert.equal(overlay1.parentNode, null);
  assert.equal(harness.dom.body.children.filter(el => el.id === "jph-search-overlay").length, 1);
  assert.equal(scans.length, 2);
  assert.equal(scans[1].argc, 5);
  assert.deepEqual(scans[1].retryIds, ["456", "789"]);
  assert.equal(harness.runtimeMessages.filter(message => message.action === "jph-search-start").length, 2);
  const retry2 = findRetryButton(overlay2);
  assert.ok(retry2);
  assert.equal(retry2.textContent.trim(), "Retry all failures (1)");
  assert.equal(retry2.hidden, false);
  assert.equal(retry2.disabled, false);
  assert.equal(overlay2.textContent.includes("Retry all failures (2)"), false);
  assert.deepEqual(fetchState.calls
    .filter(call => new URL(call.url).pathname === "/search/item" &&
      call.options.headers["X-JPH-Session"] === tokens[1])
    .map(call => call.data.id), ["456"]);

  retry2.click();
  await waitFor(() => overlayText(harness).includes("No.  2  timesRetryDone"), "No.  2  timesRetryDone");
  const overlay3 = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(overlay3);
  assert.notEqual(overlay3, overlay2);
  assert.equal(overlay2.parentNode, null);
  assert.equal(harness.dom.body.children.filter(el => el.id === "jph-search-overlay").length, 1);
  assert.equal(findRetryButton(overlay3), null);
  assert.equal(overlayText(harness).includes("Retry all failures"), false);
  assert.equal(scans.length, 3);
  assert.equal(scans[2].argc, 5);
  assert.deepEqual(scans[2].retryIds, ["789"]);
  assert.equal(harness.runtimeMessages.filter(message => message.action === "jph-search-start").length, 3);
  assert.equal(harness.runtimeMessages.filter(message => message.action === "jph-search-end").length, 3);
  assert.deepEqual(fetchState.calls
    .filter(call => new URL(call.url).pathname === "/search/item")
    .map(call => ({id: call.data.id, token: call.options.headers["X-JPH-Session"]})), [
    {id: "123", token: tokens[0]},
    {id: "456", token: tokens[1]},
    {id: "789", token: tokens[2]}
  ]);
  const ends = fetchState.calls.filter(call => new URL(call.url).pathname === "/search/end");
  assert.deepEqual(ends.map(call => call.options.headers["X-JPH-Session"]), tokens);
  const eventsByToken = tokens.map(token => harness.runtimeMessages
    .filter(message => message.action === "jph-search-event" && message.token === token)
    .map(message => message.event.code));
  assert.deepEqual(eventsByToken, [
    ["begin", "detail_timeout", "send_timeout", "missing_body", "card_missing", "done"],
    ["begin", "card_invalid", "done"],
    ["begin", "done"]
  ]);
}

async function testSearchRetryZeroFailures() {
  const token = "f".repeat(64);
  const fetchState = makeSearchFetch({token});
  const scan = async function (send, progress, stopped, diagnose) {
    assert.equal(arguments.length, 4);
    assert.equal((await send({...VALID_ITEM, id: "123"})).ok, true);
    await diagnose({code: "card_invalid", index: 1, id: "789"});
    assert.equal((await send({...VALID_ITEM, id: "789", title: "Recovered"})).ok, true);
    await diagnose({code: "begin", index: 0, id: "456"});
    await diagnose({code: "done", index: 0, id: "457"});
    await diagnose({code: "missing_body", index: 2, id: "458"});
    await diagnose({code: "card_missing", index: 3, id: ""});
    return "Import complete without failures.";
  };
  const harness = createSearchHarness({fetchHandler: fetchState.handler, scan});
  harness.run();
  await waitFor(() => overlayText(harness).includes("Import complete without failures"), "Import complete without failures");
  const overlay = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(overlay);
  assert.equal(findRetryButton(overlay), null);
  assert.equal(overlayText(harness).includes("Retry all failures"), false);
  assert.ok(findButton(overlay, "Stop"));
  assert.ok(findButton(overlay, "Close"));
}

async function testSearchRetryPageSignature() {
  const token1 = "1".repeat(64);
  const token2 = "2".repeat(64);
  const baseSearch = "?start=0&keywords=data&geoId=103644278&location=Sydney&distance=25.0&f_TPR=r86400&f_E=4&sortBy=DD&utm_source=first";
  const location = {search: baseSearch};
  const fetchState = makeTokenSequenceFetch([token1, token2]);
  const scans = [];
  const scan = async function (send, progress, stopped, diagnose, retryIds) {
    const index = scans.length;
    scans.push({
      argc: arguments.length,
      retryIds: retryIds === undefined ? undefined : Array.from(retryIds)
    });
    if (index === 0) {
      assert.equal(arguments.length, 4);
      assert.equal((await send({...VALID_ITEM, id: "123"})).ok, true);
      await diagnose({code: "detail_timeout", index: 1, id: "456"});
      return "Initial signature scan complete.";
    }
    assert.equal(arguments.length, 5);
    assert.deepEqual(plain(retryIds), ["456"]);
    assert.equal((await send({...VALID_ITEM, id: "456", title: "Second Role"})).ok, true);
    return "Retry from original page complete.";
  };
  const harness = createSearchHarness({fetchHandler: fetchState.handler, scan, location});
  harness.run();
  await waitFor(() => overlayText(harness).includes("Initial signature scan complete"), "Initial signature scan complete");
  const overlay1 = harness.dom.document.getElementById("jph-search-overlay");
  const retry1 = findRetryButton(overlay1);
  assert.ok(retry1);
  assert.equal(retry1.textContent.trim(), "Retry all failures (1)");
  const changedSearches = [
    baseSearch.replace("start=0", "start=25"),
    baseSearch.replace("keywords=data", "keywords=analyst"),
    baseSearch.replace("geoId=103644278", "geoId=103644279"),
    baseSearch.replace("location=Sydney", "location=Melbourne"),
    baseSearch.replace("distance=25.0", "distance=30.0"),
    baseSearch.replace("f_TPR=r86400", "f_TPR=r604800"),
    baseSearch.replace("f_E=4", "f_E=3"),
    baseSearch.replace("sortBy=DD", "sortBy=DA")
  ];
  for (const search of changedSearches) {
    assert.notEqual(search, baseSearch);
    location.search = search;
    retry1.click();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(scans.length, 1, search);
    assert.equal(harness.runtimeMessages.filter(message => message.action === "jph-search-start").length, 1, search);
    assert.equal(harness.dom.document.getElementById("jph-search-overlay"), overlay1, search);
    assert.equal(retry1.parentNode !== null, true, search);
    assert.match(overlayText(harness), /Return to the original page/, search);
  }
  location.search = "?sortBy=DD&f_E=4&f_TPR=r86400&distance=25.00&location=Sydney&geoId=103644278&keywords=data&start=0&utm_source=second&currentJobId=999";
  retry1.click();
  await waitFor(() => overlayText(harness).includes("Retry from original page complete"), "Retry from original page complete");
  const overlay2 = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(overlay2);
  assert.notEqual(overlay2, overlay1);
  assert.equal(overlay1.parentNode, null);
  assert.equal(harness.dom.body.children.filter(el => el.id === "jph-search-overlay").length, 1);
  assert.equal(scans.length, 2);
  assert.equal(scans[1].argc, 5);
  assert.deepEqual(scans[1].retryIds, ["456"]);
  assert.equal(findRetryButton(overlay2), null);
  assert.equal(harness.runtimeMessages.filter(message => message.action === "jph-search-start").length, 2);
  const itemCalls = fetchState.calls.filter(call => new URL(call.url).pathname === "/search/item");
  assert.deepEqual(itemCalls.map(call => ({
    id: call.data.id,
    token: call.options.headers["X-JPH-Session"]
  })), [
    {id: "123", token: token1},
    {id: "456", token: token2}
  ]);
  const ends = fetchState.calls.filter(call => new URL(call.url).pathname === "/search/end");
  assert.deepEqual(ends.map(call => call.options.headers["X-JPH-Session"]), [token1, token2]);
}

async function testSearchRetryKeepsFailuresOnStopAndStartError() {
  const token1 = "a".repeat(64);
  const token2 = "b".repeat(64);
  const calls = [];
  let startCalls = 0;
  const handler = async (url, options) => {
    const pathname = new URL(url).pathname;
    const data = JSON.parse(options.body);
    calls.push({pathname, data, token: options.headers["X-JPH-Session"] || ""});
    if (pathname === "/search/start") {
      startCalls++;
      if (startCalls === 2) throw new Error("connection refused");
      return responseJson({ok: true, token: startCalls === 1 ? token1 : token2});
    }
    if (pathname === "/search/item") return responseJson({ok: true, status: "added"});
    if (pathname === "/search/event") return responseJson({ok: true});
    if (pathname === "/search/end") return responseJson({ok: true, status: "partial"});
    throw new Error("Unexpected endpoint " + pathname);
  };
  let scanCalls = 0;
  let releaseScan = null;
  const scan = async function (send, progress, stopped, diagnose, retryIds) {
    scanCalls++;
    if (scanCalls === 1) {
      await diagnose({code: "send_failed", index: 1, id: "456"});
      await new Promise(resolve => { releaseScan = resolve; });
      return "Import stopped, KeepFailed items.";
    }
    assert.equal(arguments.length, 5);
    assert.deepEqual(plain(retryIds), ["456"]);
    assert.equal((await send({...VALID_ITEM, id: "456", title: "Second Role"})).ok, true);
    return "Retry after stop complete.";
  };
  const harness = createSearchHarness({fetchHandler: handler, scan});
  harness.run();
  await waitFor(() => typeof releaseScan === "function", "initial failure recorded");
  const overlay1 = harness.dom.document.getElementById("jph-search-overlay");
  const stopBtn = findButton(overlay1, "Stop");
  assert.ok(stopBtn);
  stopBtn.click();
  releaseScan();
  await waitFor(() => overlayText(harness).includes("Import stopped") &&
    findRetryButton(overlay1), "keep retry after stop");
  assert.equal(stopButtonEnded(overlay1), true);
  const retry1 = findRetryButton(overlay1);
  assert.equal(retry1.textContent.trim(), "Retry all failures (1)");

  retry1.click();
  await waitFor(() => overlayText(harness).includes("Cannot start import"), "RetryStart failed");
  const overlay2 = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(overlay2);
  assert.notEqual(overlay2, overlay1);
  assert.equal(overlay1.parentNode, null);
  assert.equal(scanCalls, 1);
  assert.match(overlayText(harness), /Desktop app closed/);
  const retry2 = findRetryButton(overlay2);
  assert.ok(retry2);
  assert.equal(retry2.textContent.trim(), "Retry all failures (1)");
  assert.equal(retry2.hidden, false);
  assert.equal(retry2.disabled, false);

  retry2.click();
  await waitFor(() => overlayText(harness).includes("Retry after stop complete"), "Retry after start failure complete");
  const overlay3 = harness.dom.document.getElementById("jph-search-overlay");
  assert.ok(overlay3);
  assert.notEqual(overlay3, overlay2);
  assert.equal(findRetryButton(overlay3), null);
  assert.equal(scanCalls, 2);
  assert.equal(startCalls, 3);
  const itemCalls = calls.filter(call => call.pathname === "/search/item");
  assert.deepEqual(itemCalls.map(call => ({id: call.data.id, token: call.token})), [
    {id: "456", token: token2}
  ]);
  const endCalls = calls.filter(call => call.pathname === "/search/end");
  assert.deepEqual(endCalls.map(call => call.token), [token1, token2]);
}

(async () => {
  testStaticFiles();
  await testPopup();
  await testAustralianBoards();
  await testBoardStartup();
  await testWorkerProtocol();
  await testWorkerSenderValidation();
  await testWorkerSpaSenderValidation();
  await testWorkerRequestValidation();
  await testWorkerErrors();
  await testSearchStartFlow();
  await testSearchDuplicateGuard();
  await testSearchStopStillEnds();
  await testSearchFailures();
  await testSearchSourceFailure();
  await testSearchEventDiagnostics();
  await testSearchOldOverlayPagination();
  await testSearchStopAndRestart();
  await testSearchStopDuringStart();
  await testSearchStopDuringBeginOrder();
  await testSearchPageFixedOnInjection();
  await testSearchPaginationWhileRunning();
  await testSearchDiagnosticAbort();
  await testSearchThirdPageAbortAndRepeat();
  await testSearchRetryPartialSuccessAndTwice();
  await testSearchRetryZeroFailures();
  await testSearchRetryPageSignature();
  await testSearchRetryKeepsFailuresOnStopAndStartError();
  console.log("Search extension mock checks OK");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
