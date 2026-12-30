importScripts("popup.js");
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
let busy=false;

function owns(state,session) {
  if (!state.url || state.pendingUrl || state.pinned || !state.url.startsWith("https://www.linkedin.com/jobs/")) return false;
  const page=new URL(state.url);
  const path=page.pathname.match(/^\/jobs\/view\/(?:[^/]+-)?(\d+)\/?$/);
  const ids=[...page.searchParams.getAll("currentJobId"),...page.searchParams.getAll("jobId")];
  return path?.[1]===session.id && ids.every(id=>id===session.id);
}
async function readJob(id,tab) {
  try {
    const end=Date.now()+28000;
    let error="timeout", attempts=0, polls=0, previous="", previousClosed=false, scrolled=false, applySeen=false;
    while(Date.now()<end && ++polls<=64){
      await delay(650);
      const state=await chrome.tabs.get(tab.id);
      if(state.pendingUrl || state.status!=="complete") continue;
      if(!state.url || !state.url.startsWith("https://www.linkedin.com/jobs/"))
        return {id,error:"access"};
      const [{result:gate}]=await chrome.scripting.executeScript({target:{tabId:tab.id},args:[!scrolled,id],func:(scroll,expected)=>{
        if(!location.href.startsWith("https://www.linkedin.com/jobs/")) return "mismatch";
        const page=new URL(location.href);
        const path=page.pathname.match(/^\/jobs\/view\/(?:[^/]+-)?(\d+)\/?$/);
        const ids=new Set([...page.searchParams.getAll("currentJobId"),...page.searchParams.getAll("jobId")]);
        if(path) ids.add(path[1]);
        if(ids.size!==1 || !ids.has(String(expected))) return "mismatch";
        if(document.querySelector('input[type=password],iframe[src*="captcha"],form[action*="checkpoint"]') ||
           /security verification|verify you are human|unusual activity/i.test(document.title)) return "stop";
        const heading=[...document.querySelectorAll('h1,h2,h3,h4,[role="heading"]')].find(el=>
          /^(about (the|this) job|关于此职位|职位简介|职位描述)[:：]?$/i.test(el.innerText.trim()));
        const box=document.querySelector("#job-details,.jobs-description__content") || heading;
        const primary=document.querySelector('main section[aria-label="Primary content"]');
        if(primary){
          const lines=(primary.innerText||"").replace(/\u00a0/g," ").split(/\r?\n/).map(line=>line.trim()).filter(Boolean);
          const closedLine=/^(?:not currently accepting applications|no longer accepting applications)$/i;
          const applyLine=/^(?:easy\s+)?apply$/i;
          const typeToken="(?:full[\\s-]?time|part[\\s-]?time|contract(?:or)?|temporary|internship|volunteer(?:ing)?|seasonal|permanent|freelance|fixed[\\s-]?term|remote|hybrid|on[\\s-]?site)";
          const jobType=new RegExp("^"+typeToken+"(?:(?:\\s*[·•|/,]\\s*|\\s+)"+typeToken+"){0,2}$","i");
          const stop=/^(?:use ai\b|people you can\b|about (?:the|this) job\b|recommend(?:ed|ations?)?\b|similar jobs\b|other jobs\b|more jobs\b|jobs you may\b|people also (?:viewed|seen)\b|related jobs\b|推荐|其他职位|相似职位|更多职位)/i;
          let previous="", checked=0, hasApply=false, hasClosed=false, closedConfirmed=false;
          for(const line of lines){
            if(stop.test(line)) break;
            if(++checked>25) break;
            if(applyLine.test(line)) hasApply=true;
            if(closedLine.test(line)){
              hasClosed=true;
              if(jobType.test(previous)) closedConfirmed=true;
            }
            previous=line;
          }
          if(!hasApply && typeof primary.querySelectorAll==="function"){
            for(const el of primary.querySelectorAll("button,a")){
              const label=(el.innerText||el.textContent||"").replace(/\u00a0/g," ").replace(/\s+/g," ").trim();
              if(!applyLine.test(label)) continue;
              if(box && el!==box && typeof box.compareDocumentPosition==="function" && (box.compareDocumentPosition(el)&4)) continue;
              hasApply=true;
              break;
            }
          }
          if(hasApply) return hasClosed ? "conflict" : "apply";
          if(closedConfirmed) return "closed";
        }
        if(scroll && box && !/(?:not currently accepting applications|no longer accepting applications)/i.test(document.body.innerText))
          box.scrollIntoView({block:"center",behavior:"instant"});
        if(!box && !/about (the|this) job|关于此职位|职位简介|职位描述/i.test(document.body.innerText) &&
           !/(?:^|\n)\s*(?:not currently accepting applications|no longer accepting applications)\s*(?:\n|$)/i.test(document.body.innerText)) return "wait";
        return "ready";
      }});
      if(gate==="conflict") return {id,error:"unstable"};
      if(gate==="apply"){applySeen=true;previousClosed=false;}
      if(gate==="closed"){
        previous="";
        if(applySeen){previousClosed=false;error="unstable";continue;}
        if(previousClosed) return {id,closed:true};
        previousClosed=true;
        error="unstable";
        continue;
      }
      if(gate==="stop") return {id,error:"access"};
      if(gate==="mismatch") return {id,error:"mismatch"};
      if(gate!=="ready" && gate!=="apply"){error="missing";previous="";previousClosed=false;continue;}
      if(!scrolled){scrolled=true;await delay(950);}
      const [{result}]=await chrome.scripting.executeScript({target:{tabId:tab.id},func:extractJob,args:[id]});
      if(!result) return {id,error:"script"};
      if(result.error){
        previousClosed=false;
        error=result.mismatch?"mismatch":result.code||"page";
        if(error==="mismatch") return {id,error};
        if(error==="folded" && ++attempts>=6) return {id,error};
        previous="";
        await delay(750);
        continue;
      }
      if(result.id!==id) return {id,error:"mismatch"};
      if(result.closed){
        previous="";
        if(applySeen) return {id,error:"unstable"};
        if(previousClosed) return {id,closed:true};
        previousClosed=true;
        error="unstable";
        continue;
      }
      previousClosed=false;
      if(result.body && result.body===previous) return {id,body:result.body};
      previous=result.body;
      error="unstable";
    }
    return {id,error};
  } catch {

    try {await chrome.tabs.get(tab.id);} catch {return {id,error:"tab"};}
    return {id,error:"script"};
  }
}


async function runBatch(tab,port,challenge,firstId,channel=null,initial=null) {
  const base="http://127.0.0.1:"+port;
  let key=challenge;
  async function post(path,data) {
    const response=await fetch(base+path,{method:"POST",signal:AbortSignal.timeout(6500),cache:"no-store",credentials:"omit",redirect:"error",
      headers:{"Content-Type":"application/json","X-JPH":key},body:JSON.stringify(data)});
    if(!response.ok) throw Error("Desktop unavailable");
    return response.json();
  }
  let job=initial||await post("/claim",{start:true,id:firstId,version:chrome.runtime.getManifest().version});
  if(job.done) return;
  if(job.id!==firstId || !/^[a-f0-9]{64}$/.test(job.sessionKey)) throw Error("Wrong job");
  const bytes=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(job.sessionKey));
  if(Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,"0")).join("")!==challenge) throw Error("Wrong session");
  key=job.sessionKey;
  if(channel){
    const pulse=await post("/pulse",{ticket:job.ticket});
    if(!pulse.ok) throw Error("Desktop check failed");
    channel.postMessage({state:"go",id:firstId});
  }
  let previous=null;
  while(!job.done && /^\d{1,32}$/.test(job.id)){
    let result;
    try {
      if(previous){
        const state=await chrome.tabs.get(tab.id);
        if(!owns(state,previous) || state.windowId!==tab.windowId) result={id:job.id,error:"changed"};
        else await chrome.tabs.update(tab.id,{url:"https://www.linkedin.com/jobs/view/"+job.id+"/"});
      } else if(channel){
        for(let n=0;n<32;n++){
          const current=await chrome.tabs.get(tab.id);
          if(current.url!==tab.url && !current.pendingUrl) break;
          await delay(350);
        }
      }
      if(!result) result=await readJob(job.id,tab);
    } catch {result={id:job.id,error:"tab"};}
    previous={id:job.id};
    job=await post("/step",{...result,ticket:job.ticket});
  }
  // Leave the final job visible. The user can close it after review.
}


function startDirect(tab,href){
  if(busy || !tab?.id || !href?.startsWith("https://www.linkedin.com/jobs/view/")) return;
  const page=new URL(href);
  const match=page.hash.match(/^#jph-(\d{4,5})-([a-f0-9]{64})$/);
  const path=page.pathname.match(/^\/jobs\/view\/(?:[^/]+-)?(\d{1,32})\/?$/);
  if(!match || !path || Number(match[1])<1024 || Number(match[1])>65535) return;
  busy=true;
  runBatch(tab,match[1],match[2],path[1]).catch(()=>{}).finally(()=>{busy=false;});
}
// Catch the initial navigation even if LinkedIn replaces the fragment before document_start.
chrome.tabs.onCreated.addListener(tab=>startDirect(tab,tab.pendingUrl||tab.url));
chrome.tabs.onUpdated.addListener((_,change,tab)=>startDirect(tab,change.url||tab.pendingUrl||tab.url));
chrome.runtime.onMessage.addListener((msg,sender,respond)=>{
  if(sender.id!==chrome.runtime.id || !sender.tab || sender.frameId!==0 || !sender.url) return;
  if(msg?.action==="batch"){startDirect(sender.tab,sender.url);return;}
});

chrome.runtime.onConnect.addListener(channel=>{
  const sender=channel.sender;
  if(channel.name!=="jph-launch" || sender?.id!==chrome.runtime.id || !sender.tab ||
     sender.frameId!==0 || !sender.url) return;
  const page=new URL(sender.url);
  const check=page.pathname.match(/^\/connect\/(\d{1,32})\/([a-f0-9]{64})$/);
  if(!check || page.protocol!=="http:" || page.hostname!=="127.0.0.1" || Number(page.port)<1024) return;
  let started=false;
  channel.onMessage.addListener(msg=>{
    if(msg?.action==="hello"){channel.postMessage({state:"hello"});return;}
    if(started || msg?.action!=="start" || msg.job?.id!==check[1]) return;
    if(busy){channel.postMessage({state:"error"});return;}
    started=busy=true;
    runBatch({...sender.tab,url:sender.url},page.port,check[2],check[1],channel,msg.job)
      .catch(()=>{try {channel.postMessage({state:"error"});} catch {}})
      .finally(()=>{busy=false;});
  });
});

// Edge can restore or open the batch tab before the extension worker starts.
// Only tabs carrying a launch fragment are used; background tabs are never focused.
async function checkInitialTab(){
  if(busy) return;
  const tabs=await chrome.tabs.query({url:"https://www.linkedin.com/jobs/view/*"});
  for(const tab of tabs) startDirect(tab,tab.pendingUrl||tab.url);
}
chrome.runtime.onStartup.addListener(checkInitialTab);
chrome.runtime.onInstalled.addListener(checkInitialTab);
checkInitialTab().catch(()=>{});
