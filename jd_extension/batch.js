// Ordinary LinkedIn visits never contact the desktop app.
if (/^#jph-\d{4,5}-[a-f0-9]{64}$/.test(location.hash)) {
  chrome.runtime.sendMessage({action:"batch"}).catch(()=>{});
}
