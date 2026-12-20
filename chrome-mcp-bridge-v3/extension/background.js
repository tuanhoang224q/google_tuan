// No chrome.debugger, arbitrary JavaScript evaluation, or broad host permissions.
let socket = null;
let session = null;
let heartbeat = null;
let ready = false;
let lastError = "";
let requestChain = Promise.resolve();
let activationEpoch = 0;
let lastScreenshot = 0;

function badge() {
  chrome.action.setBadgeText({text: ready ? "ON" : ""}).catch(() => {});
  chrome.action.setBadgeBackgroundColor({color: "#15803d"}).catch(() => {});
}

function disconnect(reason = "") {
  const closing = socket;
  socket = null;
  ready = false;
  session = null;
  lastError = reason;
  clearInterval(heartbeat);
  heartbeat = null;
  if (closing) closing.close();
  badge();
}

function status() {
  return {connected: ready, connecting: !!socket && !ready,
          origin: session?.origin || "", error: lastError};
}

// Executed as an isolated-world function by the extension scripting API, not CDP.
function pageOperation(operation, args, expectedOrigin) {
  if (location.origin !== expectedOrigin) throw Error("Origin changed; reconnect manually.");
  const OMIT = "script,style,noscript,template,iframe,object,embed,[hidden],[inert],input[type=hidden],input[type=file]";
  const SAFE_ATTR = new Set(["id","class","name","type","role","placeholder","aria-label",
    "aria-labelledby","aria-describedby","data-testid","for","disabled","readonly","required","multiple","autocomplete"]);
  const bounded = (s, n) => String(s ?? "").slice(0, n);
  const privateElement = el => Boolean(el.closest(OMIT));
  const visible = el => {
    const css = getComputedStyle(el);
    return el.getClientRects().length > 0 && css.visibility !== "hidden" && css.visibility !== "collapse";
  };
  const cssSelector = (selector) => {
    if (typeof selector !== "string" || !selector || selector.length > 500) throw Error("Invalid selector");
    return selector;
  };

  if (operation === "page_info") {
    return {origin: location.origin, path: bounded(location.pathname, 500),
            title: bounded(document.title, 200), ready_state:document.readyState};
  }

  if (operation === "get_dom") {
    const root = document.querySelector(cssSelector(args.selector));
    if (!root || privateElement(root)) throw Error("No eligible element");
    const clone = root.cloneNode(true);
    clone.querySelectorAll(OMIT).forEach(el => el.remove());
    for (const el of [clone, ...clone.querySelectorAll("*")]) {
      for (const attr of [...el.attributes]) {
        if (!SAFE_ATTR.has(attr.name)) el.removeAttribute(attr.name);
      }
      if (el.matches("textarea,[contenteditable]")) el.textContent = "";
    }
    const walker = document.createTreeWalker(clone, NodeFilter.SHOW_COMMENT);
    const comments = [];
    while (walker.nextNode()) comments.push(walker.currentNode);
    comments.forEach(node => node.remove());
    const html = clone.outerHTML;
    const maxChars = 100_000;
    return {html: html.slice(0, maxChars), truncated: html.length > maxChars,
            sanitized: true, origin: location.origin};
  }

  if (operation === "query_elements") {
    const limit = args.limit;
    if (!Number.isInteger(limit) || limit < 1 || limit > 50) throw Error("Invalid limit");
    const matches = [...document.querySelectorAll(cssSelector(args.selector))]
      .filter(el => !privateElement(el));
    return {count: matches.length, elements: matches.slice(0, limit).map(el => ({
      tag: el.tagName.toLowerCase(),
      id: bounded(el.id, 200),
      name: bounded(el.getAttribute("name"), 200),
      type: bounded(el.getAttribute("type"), 100),
      label: bounded(el.getAttribute("aria-label") || el.labels?.[0]?.textContent, 200),
      placeholder: bounded(el.getAttribute("placeholder"), 200),
      visible: visible(el)
    }))};
  }

  const single = selector => {
    const matches = document.querySelectorAll(cssSelector(selector));
    if (matches.length !== 1) throw Error("Selector must match exactly one element: " + selector);
    const el = matches[0];
    if (privateElement(el) || !visible(el) || el.matches(":disabled,[aria-disabled=true]"))
      throw Error("Element is not eligible: " + selector);
    return el;
  };
  const textTypes = new Set(["text", "email", "tel", "search", "url", "number", "password"]);

  if (operation === "click") {
    const el = single(args.selector);
    const tag = el.tagName.toLowerCase();
    if (tag === "a") {
      const url = new URL(el.href, location.href);
      if (url.origin !== expectedOrigin || el.hasAttribute("download") ||
          !["", "_self"].includes(el.getAttribute("target") || ""))
        throw Error("Only same-origin links in this tab are allowed");
    } else if (tag === "button") {
      // nút submit chỉ bấm được khi lệnh truyền allow_submit:true (mặc định vẫn chặn); reset luôn bị chặn
      if (el.type === "reset" || (el.type === "submit" && args.allow_submit !== true))
        throw Error("Submit/reset buttons are not supported (submit cần allow_submit:true)");
    } else if (tag === "input") {
      if (!["button","checkbox","radio"].includes(el.type)) throw Error("Unsupported input click");
    } else if (el.getAttribute("role") !== "button") {
      throw Error("Use a button, checkbox, radio, role=button or same-origin link");
    }
    if (!(el instanceof HTMLElement)) throw Error("Unsupported element");
    el.click();
    return {selector: args.selector, invoked: true, click_event_is_trusted: false};
  }

  if (operation === "select_option") {
    const el = single(args.selector);
    if (!(el instanceof HTMLSelectElement)) throw Error("Element is not a <select>: " + args.selector);
    const want = String(args.value ?? args.label ?? "").trim().toLowerCase();
    if (!want || want.length > 200) throw Error("Provide a value or label");
    const opts = [...el.options].filter(o => !o.disabled);
    const val = o => o.value.trim().toLowerCase(), txt = o => o.textContent.trim().toLowerCase();
    const opt = opts.find(o => val(o) === want) || opts.find(o => txt(o) === want)
      || opts.find(o => val(o) === want.padStart(2, "0"))
      || opts.find(o => want.length >= 3 && txt(o).startsWith(want));
    if (!opt) throw Error("No matching option for: " + want);
    el.focus();
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value").set.call(el, opt.value);  // setter gốc để React nhận
    el.dispatchEvent(new Event("input", {bubbles: true}));
    el.dispatchEvent(new Event("change", {bubbles: true}));
    return {selector: args.selector, value: el.value, text: bounded(opt.textContent.trim(), 100),
            selected: el.value === opt.value, change_event_is_trusted: false};
  }

  if (operation === "fill_form") {
    const fields = Object.entries(args.fields || {});
    if (!fields.length || fields.length > 20) throw Error("Provide 1–20 fields");
    const seen = new Set();
    const inputs = [];
    // Validate every field before editing anything.
    for (const [sel, value] of fields) {
      const matches = document.querySelectorAll(cssSelector(sel));
      if (matches.length !== 1) throw Error("Selector must match exactly one element: " + sel);
      const el = matches[0];
      const allowed = el instanceof HTMLTextAreaElement ||
        (el instanceof HTMLInputElement && textTypes.has(el.type));
      if (!allowed || privateElement(el) || !visible(el) || el.matches(":disabled,[readonly]"))
        throw Error("Field is not an eligible editable text input: " + sel);
      if (seen.has(el) || typeof value !== "string" || value.length > 1000)
        throw Error("Duplicate element or invalid value: " + sel);
      seen.add(el);
      inputs.push({el, sel, value});
    }
    const results = [];
    for (const {el, sel, value} of inputs) {
      if (!el.isConnected || location.origin !== expectedOrigin)
        throw Error("Page changed during fill; review fields already updated.");
      const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, "value").set.call(el, value);
      el.dispatchEvent(new Event("input", {bubbles: true}));
      el.dispatchEvent(new Event("change", {bubbles: true}));
      results.push({selector: sel, accepted: el.value === value});
    }
    return {fields: results, submitted: false, input_event_is_trusted: false};
  }

  throw Error("Unknown operation");
}

async function verifyGrantedTab(granted, requireActive = false) {
  const tab = await chrome.tabs.get(granted.tabId);
  if (!tab.url || new URL(tab.url).origin !== granted.origin)
    throw Error("Authorized origin or access changed; reconnect manually");
  if (requireActive && !tab.active) throw Error("Activate the authorized tab before screenshot");
  return tab;
}

async function capture(granted, args) {
  const format = args.format;
  const quality = args.quality;
  if (!["png","jpeg"].includes(format) || !Number.isInteger(quality) || quality<40 || quality>95)
    throw Error("Invalid screenshot options");
  const tab = await verifyGrantedTab(granted, true);
  if (Date.now()-lastScreenshot<700) throw Error("Screenshot rate limit; wait briefly");
  const epoch = activationEpoch;
  lastScreenshot = Date.now();
  const data = await chrome.tabs.captureVisibleTab(tab.windowId,
    format==="jpeg" ? {format,quality} : {format});
  const after = await verifyGrantedTab(granted, true);
  if (after.windowId !== tab.windowId || after.url !== tab.url || epoch !== activationEpoch)
    throw Error("Tab switched or navigated during capture; screenshot discarded");
  if (typeof data !== "string" || !data.startsWith("data:image/"+format+";base64,") ||
      data.length>5_350_000)
    throw Error("Screenshot too large or unexpected format; use JPEG with lower quality");
  return {data_url:data};
}

async function handleRequest(ws, message, granted) {
  const allowed = ["page_info", "get_dom", "query_elements", "fill_form",
                   "click","select_option","navigate","screenshot"];
  if (socket !== ws || !ready || typeof message.id !== "string") return;
  const respond = data => {
    if (socket === ws && ws.readyState === WebSocket.OPEN)
      ws.send(JSON.stringify({type: "response", id: message.id, ...data}));
  };
  try {
    if (!allowed.includes(message.operation)) throw Error("Unsupported operation");
    if (!Number.isFinite(message.expires_at_ms) || Date.now()>=message.expires_at_ms)
      throw Error("Command expired before execution");
    let result;
    const args = message.args || {};
    if (message.operation==="screenshot") {
      result = await capture(granted, args);
    } else if (message.operation==="navigate") {
      await verifyGrantedTab(granted);
      if (typeof args.url!=="string" || args.url.length>2048) throw Error("Invalid URL");
      const url = new URL(args.url);
      if (!["http:","https:"].includes(url.protocol) || url.username || url.password)
        throw Error("Navigate only supports http(s) URLs");
      const tab = await chrome.tabs.update(granted.tabId,{url:url.href});
      result = {requested:true, url:url.href, status:tab?.status || "unknown", awaited_load:false};
    } else {
      const [entry] = await chrome.scripting.executeScript({
        target: {tabId: granted.tabId},
        func: pageOperation, args: [message.operation, args, granted.origin]
      });
      if (!entry || entry.result === undefined) throw Error("No page result; check tab grant and origin.");
      result = entry.result;
    }
    respond({ok: true, result});
  } catch (err) {
    respond({ok: false, error: String(err?.message || err).slice(0, 500)});
  }
}

async function connect({token, port, tabId, origin}) {
  if (!Number.isInteger(port) || port < 1024 || port > 65535) throw Error("Invalid local port");
  if (typeof token !== "string" || token.length < 32) throw Error("Token must contain at least 32 characters");
  const url = new URL(origin);
  if (!["http:", "https:"].includes(url.protocol) || url.origin !== origin) throw Error("Enter the exact allowed origin");
  const tab = await chrome.tabs.get(tabId);
  if (!tab.url || new URL(tab.url).origin !== origin) throw Error("Current tab is outside the allowed origin");
  // Verify the activeTab grant before accepting any commands.
  const [check] = await chrome.scripting.executeScript({
    target: {tabId}, func: () => location.origin
  });
  if (check?.result !== origin) throw Error("No access to this page");

  // vị trí cửa sổ: bridge dùng để phân biệt nhiều cửa sổ Chrome cùng nối vào một server
  let win = null;
  try { const w = await chrome.windows.get(tab.windowId); win = {left: w.left, top: w.top, width: w.width, height: w.height}; } catch (_) {}

  disconnect();
  const ws = new WebSocket("ws://127.0.0.1:" + port);
  const granted = {tabId, origin};
  socket = ws;
  session = granted;
  ws.onopen = () => {
    if (socket !== ws) return;
    ws.send(JSON.stringify({type: "hello", token, tab_id: tabId, origin, window: win}));
  };
  ws.onmessage = event => {
    if (socket !== ws) return;
    try {
      const msg = JSON.parse(event.data);
      if (msg.type === "ready" && !ready) {
        ready = true;
        lastError = "";
        badge();
        heartbeat = setInterval(() => {
          if (socket === ws && ws.readyState === WebSocket.OPEN)
            ws.send(JSON.stringify({type:"ping"}));
        }, 20_000);
      } else if (msg.type === "request" && ready) {
        requestChain = requestChain.then(() => handleRequest(ws, msg, granted)).catch(() => {});
      }
    } catch (_) {
      disconnect("Invalid message from local bridge");
    }
  };
  ws.onerror = () => { if (socket === ws) disconnect("Cannot reach local MCP server"); };
  ws.onclose = () => { if (socket === ws) disconnect("Connection closed; reconnect from popup"); };
  setTimeout(() => {
    if (socket === ws && !ready) disconnect("Authentication timed out; check token and origin");
  }, 12_000);
  return status();
}

chrome.runtime.onMessage.addListener((msg, sender, respond) => {
  // Only our own popup may grant or revoke the session.
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL("popup.html")) return;
  (async () => {
    if (msg.type === "connect") return await connect(msg);
    if (msg.type === "disconnect") { disconnect(); return status(); }
    if (msg.type === "status") return status();
    throw Error("Unknown popup request");
  })().then(result => respond({ok:true, result}),
            error => respond({ok:false, error: String(error?.message || error)}));
  return true;
});

chrome.tabs.onActivated.addListener(() => { activationEpoch++; });
chrome.tabs.onRemoved.addListener(tabId => {
  if (session?.tabId === tabId) disconnect("Authorized tab closed");
});
chrome.tabs.onUpdated.addListener((tabId, change) => {
  if (session?.tabId !== tabId || !change.url) return;
  try {
    if (new URL(change.url).origin !== session.origin) disconnect("Origin changed");
  } catch (_) { disconnect("Origin changed"); }
});


// ---- Tự kết nối (chỉ origin trong config.json = trang demo cục bộ, có host_permissions tương ứng) ----
async function autoConnect() {
  if (socket) return;  // đang kết nối hoặc đã kết nối
  try {
    const cfg = await (await fetch(chrome.runtime.getURL("config.json"))).json();
    let tab;
    if (!cfg.origin || cfg.origin === "auto" || cfg.origin === "*") {  // luôn cho phép: dùng tab đang mở (http/https)
      [tab] = await chrome.tabs.query({active: true, lastFocusedWindow: true, url: ["http://*/*", "https://*/*"]});
      if (!tab) [tab] = await chrome.tabs.query({url: ["http://*/*", "https://*/*"]});
    } else {
      [tab] = await chrome.tabs.query({url: cfg.origin + "/*"});
    }
    if (!tab) return;
    cfg.origin = new URL(tab.url).origin;
    await connect({token: cfg.token, port: cfg.port, tabId: tab.id, origin: cfg.origin});
  } catch (err) {
    lastError = String(err?.message || err);
  }
}
chrome.alarms.create("auto-connect", {periodInMinutes: 0.5});
chrome.alarms.onAlarm.addListener(a => { if (a.name === "auto-connect") autoConnect(); });
chrome.runtime.onStartup.addListener(autoConnect);
chrome.runtime.onInstalled.addListener(autoConnect);
chrome.tabs.onUpdated.addListener((_id, change) => { if (change.status === "complete") autoConnect(); });
autoConnect();
