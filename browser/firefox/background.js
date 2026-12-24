/* Persistent, revocable exact-origin Firefox permission; no profile access. */
"use strict";
let bridge = null, epoch = 0, queue = Promise.resolve(), pending = false, siteApproved = null;
const patterns = browser.runtime.getManifest().optional_permissions || [];
const pattern = patterns.length === 1 && /^https:\/\/[a-z0-9][a-z0-9.-]+[a-z0-9]\/\*$/.test(patterns[0]) ? patterns[0] : null;
const origin = pattern ? new URL(pattern.slice(0, -1)).origin : null;
function permitted(url) {
  try {
    const u = new URL(url);
    return u.origin === origin && !u.username && !u.password &&
      (u.pathname === "/" || u.pathname === "/rfid" || /^\/chargers\/[^/]+\/[^/]+$/.test(u.pathname));
  } catch (_) { return false; }
}
function badge(text) { browser.browserAction.setBadgeText({text}).catch(() => {}); }
function detach() {
  epoch++;
  const old = bridge;
  bridge = null;
  if (old) {
    clearTimeout(old.timer);
    try { old.port.disconnect(); } catch (_) {}
  }
  badge("");
}
async function granted() {
  siteApproved = !!pattern && await browser.permissions.contains({origins: [pattern]});
  return siteApproved;
}
async function active() {
  const tabs = await browser.tabs.query({active: true, lastFocusedWindow: true});
  return tabs.length === 1 ? tabs[0] : null;
}
function denied(state = "denied") { return {ok:false,state}; }
async function stillEligible(current) {
  if (bridge !== current || !(await granted())) return false;
  const tab = await active();
  return bridge === current && tab && tab.id === current.tabId && permitted(tab.url);
}
function connect(tab) {
  const port = browser.runtime.connectNative("com.arthexis.gway_browser");
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), x => x.toString(16).padStart(2,"0")).join("");
  const current = {port, tabId:tab.id, id, hello:false, ready:false, busy:false, timer:null};
  bridge = current;
  const failed = () => { if (bridge === current) { detach(); badge("ERR"); } };
  current.timer = setTimeout(failed, 10000);
  badge("WAIT");
  port.onDisconnect.addListener(failed);
  port.onMessage.addListener(async request => {
    if (bridge !== current) return;
    if (current.busy) { failed(); return; }
    current.busy = true;
    let failure = "tab_recheck_failed";
    try {
      if (!(await stillEligible(current))) { if (bridge === current) detach(); return; }
      if (!current.hello) {
        if (request.origin !== origin || request.authorization !== "persistent_site_v1" ||
            Object.keys(request).length !== 2) { failed(); return; }
        current.hello = true;
        port.postMessage({consent:true});
        return;
      }
      if (!current.ready) {
        if (request.bridge_ready !== true || Object.keys(request).length !== 1) { failed(); return; }
        current.ready = true;
        clearTimeout(current.timer);
        badge("ON");
        return;
      }
      const live = await browser.tabs.get(current.tabId);
      if (!live.active || !permitted(live.url) || !(await stillEligible(current))) {
        if (bridge === current) detach();
        return;
      }
      if (live.status === "loading") { port.postMessage(denied("loading")); return; }
      if (request.operation === "status") { port.postMessage({ok:true,state:"ready"}); return; }
      failure = "script_injection_failed";
      await browser.tabs.executeScript(current.tabId,{file:"/reports.js",frameId:0});
      if (!(await stillEligible(current))) { if (bridge === current) detach(); return; }
      failure = "adapter_message_failed";
      const result = await browser.tabs.sendMessage(current.tabId,{origin,lease:current.id,request},{frameId:0});
      if (!(await stillEligible(current))) { if (bridge === current) detach(); return; }
      failure = "adapter_response_invalid";
      if (!result || typeof result.ok !== "boolean" || typeof result.state !== "string") throw new Error("invalid_adapter_response");
      failure = "response_post_failed";
      port.postMessage(result);
      if (result.state === "adapter_execution_failed") failed();
    } catch (_) {
      if (bridge === current) {
        console.warn("GWay Reports dispatch:",failure);
        try { port.postMessage(denied(failure)); } catch (_) {}
        failed();
      }
    } finally { current.busy = false; }
  });
}
function reconcile() {
  const token = epoch;
  queue = queue.catch(() => {}).then(async () => {
    if (token !== epoch || pending || bridge || !(await granted())) return;
    const tab = await active();
    if (token !== epoch || pending || bridge || !tab || !permitted(tab.url)) return;
    connect(tab);
  }).catch(() => { if (token === epoch) { detach(); badge("ERR"); } });
  return queue;
}
function changed() { detach(); return reconcile(); }
browser.browserAction.onClicked.addListener(async tab => {
  if (pending || !pattern || siteApproved === null) return;
  pending = true;
  detach();
  try {
    if (siteApproved) {
      await browser.permissions.remove({origins:[pattern]});
      if (await granted()) badge("ERR");
      return;
    }
    if (!tab.active || !permitted(tab.url)) return;
    // Only a direct Firefox user gesture can create the persistent grant.
    siteApproved = await browser.permissions.request({origins:[pattern]});
  } catch (_) { badge("ERR"); }
  finally { pending = false; }
  return reconcile();
});
browser.tabs.onActivated.addListener(changed);
browser.windows.onFocusChanged.addListener(changed);
browser.tabs.onRemoved.addListener(id => { if (bridge && bridge.tabId === id) return changed(); });
browser.tabs.onUpdated.addListener((id, change) => {
  if (change.url !== undefined || change.status === "complete") {
    if (bridge && bridge.tabId !== id) return;
    if (change.url !== undefined || !bridge) return changed();
  }
});
browser.permissions.onRemoved.addListener(removed => {
  if (removed.origins && removed.origins.includes(pattern)) { siteApproved = false; detach(); }
});
// Reuse a prior native Firefox grant after restart; never request one remotely.
reconcile();
