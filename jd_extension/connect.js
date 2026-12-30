(async()=>{
  const out=document.getElementById("jph-check");
  const version=chrome.runtime.getManifest().version;
  const token=document.querySelector('meta[name="jph-session"]')?.content;
  if(!out || document.title!=="JPH · Edge") return;
  if(!token){out.textContent="Close the old job library and start desktop version 1.3.20.";return;}
  const status=text=>{out.textContent="Extension "+version+" · "+text;};
  async function post(path,data) {
    const r=await fetch(path,{method:"POST",credentials:"omit",cache:"no-store",redirect:"error",
      headers:{"Content-Type":"application/json","X-JPH":token},body:JSON.stringify(data),
      signal:AbortSignal.timeout(5000)});
    if(!r.ok) throw Error(r.status===409?"version":"local");
    return r.json();
  }
  let port;
  const reasons={local:"No response from the library. Restart the batch.",
    worker:"Background worker unavailable. Go to edge://extensions and reload the extension.",
    link:"Cannot reach this computer. Check local access permissions.",
    version:"Version mismatch. Restart the desktop app and reload the extension.",
    navigate:"Connected, but navigation failed. Restart the batch."};
  function exchange(expected,packet,timeout=5000){
    return new Promise((resolve,reject)=>{
      const fail=()=>{clean();reject(Error(expected==="hello"?"worker":"link"));};
      const receive=msg=>{
        if(msg?.state==="error") return fail();
        if(msg?.state===expected){clean();resolve(msg);}
      };
      const timer=setTimeout(fail,timeout);
      function clean(){
        clearTimeout(timer);
        port.onMessage.removeListener(receive);
        port.onDisconnect.removeListener(fail);
      }
      port.onMessage.addListener(receive);
      port.onDisconnect.addListener(fail);
      try {port.postMessage(packet);} catch {fail();}
    });
  }
  try {
    status("Connecting to the job library…");
    await post("/ready",{version});
    status("Library connected. Starting the worker…");
    for(let i=0;i<2;i++){
      try {
        port=chrome.runtime.connect({name:"jph-launch"});
        await exchange("hello",{action:"hello"},3500);
        break;
      } catch {
        port?.disconnect();
        if(i) throw Error("worker");
        status("Reconnecting to the worker…");
      }
    }
    status("Worker online. Checking connection…");
    const job=await post("/attach",{extension:chrome.runtime.id});
    if(!job.ticket || !job.sessionKey) throw Error("version");
    const ready=await exchange("go",{action:"start",job},9000);
    if(ready.id!==job.id || !/^\d{1,32}$/.test(job.id)) throw Error("navigate");
    status("Connected. Opening the first job…");
    setTimeout(()=>{status(reasons.navigate);post("/fault",{code:"navigate"}).catch(()=>{});},12000);
    location.replace("https://www.linkedin.com/jobs/view/"+job.id+"/");
  } catch(e) {
    const code=Object.hasOwn(reasons,e.message)?e.message:"local";
    status(reasons[code]);
    port?.disconnect();
    await post("/fault",{code}).catch(()=>{});
  }
})();
