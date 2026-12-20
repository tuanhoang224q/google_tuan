const $ = id => document.getElementById(id);
let activeTab;

async function request(msg) {
  const reply = await chrome.runtime.sendMessage(msg);
  if (!reply?.ok) throw Error(reply?.error || "Extension unavailable");
  return reply.result;
}

async function refresh() {
  const state = await request({type:"status"});
  $("status").textContent = state.connected ? "Đã kết nối: " + state.origin :
    state.connecting ? "Đang xác thực…" : state.error || "Chưa kết nối";
  $("connect").disabled = state.connecting || state.connected;
  $("disconnect").disabled = !state.connecting && !state.connected;
}
async function init() {
  [activeTab] = await chrome.tabs.query({active:true, currentWindow:true});
  try {  // tự điền token + cổng từ config.json
    const cfg = await (await fetch(chrome.runtime.getURL("config.json"))).json();
    if (cfg.token) $("token").value = cfg.token;
    if (cfg.port) $("port").value = cfg.port;
  } catch (_) {}
  await refresh();
}
$("connect").addEventListener("click", async () => {
  try {
    await request({type:"connect", token:$("token").value, port:Number($("port").value),
                   tabId:activeTab.id, origin:new URL(activeTab.url).origin});
    await refresh();
  } catch (e) { $("status").textContent = e.message; }
});
$("disconnect").addEventListener("click", async () => {
  try { await request({type:"disconnect"}); await refresh(); }
  catch (e) { $("status").textContent = e.message; }
});
init().catch(e => $("status").textContent = e.message);
setInterval(() => refresh().catch(() => {}), 1000);
