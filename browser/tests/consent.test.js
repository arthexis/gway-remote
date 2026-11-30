/* Hermetic extension consent/route and semantic action fixtures. */
"use strict";
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const root = path.join(__dirname, "../firefox");
function event() { return {addListener(fn) { this.fire = fn; }}; }
async function main() {
  const messages = [], badges = [], ports = [];
  let granted = false, allow = true, requests = 0, removals = 0, injections = 0;
  const tab = {id:4,active:true,url:"https://reports.example.test/"};
  let activeTab = tab;
  const browser = {
    browserAction:{onClicked:event(),setBadgeText:async ({text})=>badges.push(text)},
    permissions:{onRemoved:event(),contains:async()=>granted,remove:async()=>{removals++;granted=false;return true;},
      request:async({origins})=>{assert.equal(origins[0],"https://reports.example.test/*");requests++;granted=allow;return allow;}},
    runtime:{getManifest:()=>({optional_permissions:["https://reports.example.test/*"]}),connectNative(name){
      assert.equal(name,"com.arthexis.gway_browser");
      const port={onMessage:event(),onDisconnect:event(),closed:false,postMessage(v){messages.push(v);},disconnect(){this.closed=true;}};
      ports.push(port);return port;
    }},
    windows:{onFocusChanged:event()},
    tabs:{onRemoved:event(),onActivated:event(),onUpdated:event(),query:async()=>[activeTab],get:async()=>activeTab,
      executeScript:async(_,opts)=>{injections++;assert.equal(opts.file,"/reports.js");assert.equal(opts.frameId,0);},
      sendMessage:async()=>({ok:true,state:"ready"})}
  };
  const warnings=[];
  const context={browser,URL,console:{warn:(...args)=>warnings.push(args)},crypto:require("node:crypto").webcrypto,setTimeout:()=>1,clearTimeout:()=>{}};
  const boot=()=>vm.runInNewContext(fs.readFileSync(path.join(root,"background.js"),"utf8"),{...context});
  const settle=()=>new Promise(resolve=>setImmediate(resolve));
  const ready=async()=>{
    const p=ports.at(-1);
    await p.onMessage.fire({origin:"https://reports.example.test",authorization:"persistent_site_v1"});
    assert.equal(messages.at(-1).consent,true);
    assert.equal(badges.at(-1),"WAIT");
    await p.onMessage.fire({bridge_ready:true});
    assert.equal(badges.at(-1),"ON");return p;
  };
  boot();await settle();assert.equal(ports.length,0);assert.equal(requests,0);
  allow=false;await browser.browserAction.onClicked.fire(tab);assert.equal(granted,false);assert.equal(ports.length,0);
  allow=true;await browser.browserAction.onClicked.fire(tab);let p=await ready();
  await p.onMessage.fire({operation:"snapshot"});assert.equal(injections,1);
  activeTab={id:99,active:true,url:"https://other.example.test/"};
  await browser.tabs.onActivated.fire({tabId:99});assert.equal(p.closed,true);assert.equal(granted,true);
  await p.onMessage.fire({operation:"snapshot"});assert.equal(injections,1);
  activeTab=tab;await browser.tabs.onActivated.fire({tabId:4});p=await ready();assert.equal(requests,2);
  let resolveInjection,sent=0;
  browser.tabs.executeScript=async()=>new Promise(resolve=>{resolveInjection=resolve;});
  browser.tabs.sendMessage=async()=>{sent++;return {ok:true,state:"ready"};};
  const inFlight=p.onMessage.fire({operation:"click",ref:"a".repeat(32)});
  await settle();activeTab={id:99,active:true,url:"https://other.example.test/"};
  await browser.tabs.onActivated.fire({tabId:99});resolveInjection();await inFlight;assert.equal(sent,0);assert.equal(granted,true);
  activeTab=tab;await browser.tabs.onActivated.fire({tabId:4});p=await ready();
  await browser.browserAction.onClicked.fire(tab);assert.equal(granted,false);assert.equal(p.closed,true);assert.equal(removals,1);
  await browser.browserAction.onClicked.fire(tab);p=await ready();
  granted=false;browser.permissions.onRemoved.fire({origins:["https://reports.example.test/*"]});assert.equal(p.closed,true);
  // Restart with a previously approved exact origin, no extra permission prompt.
  granted=true;const before=requests;boot();await settle();p=await ready();assert.equal(requests,before);
  // Reject incompatible/foreign native handshake without expanding the grant.
  await browser.tabs.onActivated.fire({tabId:4});p=ports.at(-1);
  await p.onMessage.fire({origin:"https://other.example.test",authorization:"persistent_site_v1"});
  assert.equal(p.closed,true);assert.equal(granted,true);
  assert.ok(!JSON.stringify({messages,warnings}).includes("private fixture data"));
  // Adapter refuses login pages and unapproved origin without reading DOM.
  const listener = event();
  const doc = {querySelector(selector) { assert.equal(selector, 'input[type="password"]'); return {}; }};
  const isolated = {browser: {runtime: {onMessage: listener}}, document: doc,
    location: {origin: "https://reports.example.test"}, window: {}, top: null};
  isolated.top = isolated.window;
  vm.runInNewContext(fs.readFileSync(path.join(root, "reports.js"), "utf8"), isolated);
  assert.equal((await listener.fire({origin: "https://different.example.test", lease: "a".repeat(32), request: {operation: "snapshot"}})).state, "denied");
  assert.equal((await listener.fire({origin: isolated.location.origin, lease: "a".repeat(32), request: {operation: "snapshot"}})).state, "denied");
  // Synthetic dashboard adapter: no real customer data or browser.
  const listener2 = event();
  class Anchor {
    constructor(href) { this.href = href; this.isConnected = true; }
    hasAttribute() { return false; }
    getClientRects() { return [1]; }
    closest() { return null; }
  }
  const valid = new Anchor("https://reports.example.test/rfid?rfid=fixture&tz=UTC");
  const foreign = new Anchor("https://other.example.test/rfid?rfid=fixture");
  const wrongPath = new Anchor("https://reports.example.test/accounts");
  const invalidQuery = new Anchor("https://reports.example.test/rfid?rfid=fixture&unexpected=1");
  const panel = {querySelectorAll(sel) { return sel === "tbody tr" ? [1,2] : [valid,foreign,wrongPath,invalidQuery]; }};
  let navigated = null, now = 1000;
  const loc = {origin: "https://reports.example.test", pathname: "/", href: "https://reports.example.test/",
    assign(url) { navigated = url; }};
  const dom = {
    querySelector(sel) {
      if (sel === "#rfid-cards") return panel;
      if (sel === ".transactions-panel") return {};
      return null;
    },
    querySelectorAll(sel) { return sel === ".transactions-panel tbody tr" ? [1,2,3] : []; }
  };
  const ctx = {browser: {runtime: {onMessage: listener2}}, document: dom, location: loc,
    HTMLAnchorElement: Anchor, URL, window: {}, top: null,
    Date: {now: () => now}, crypto: require("node:crypto").webcrypto,
    getComputedStyle: () => ({visibility: "visible"}), setTimeout: fn => fn()};
  ctx.top = ctx.window;
  vm.runInNewContext(fs.readFileSync(path.join(root, "reports.js"), "utf8"), ctx);
  let lease = "a".repeat(32);
  const invoke = request => listener2.fire({origin: loc.origin, lease, request});
  let snap = await invoke({operation: "snapshot"});
  assert.equal(snap.controls.length, 1);
  assert.equal(snap.evidence.rfid_summary_rows, 2);
  assert.equal(snap.evidence.session_rows, 3);
  assert.equal(snap.controls[0].kind, "rfid_history");
  assert.ok(!JSON.stringify(snap).includes("fixture"));
  const ref = snap.controls[0].ref;
  assert.equal((await invoke({operation: "click", ref})).state, "navigation_started");
  assert.equal(navigated, valid.href);
  assert.equal((await invoke({operation: "click", ref})).state, "stale");
  snap = await invoke({operation: "snapshot"});
  now += 30001;
  assert.equal((await invoke({operation: "click", ref: snap.controls[0].ref})).state, "stale");
  snap = await invoke({operation: "snapshot"});
  lease = "b".repeat(32);
  assert.equal((await invoke({operation: "click", ref: snap.controls[0].ref})).state, "stale");
  snap = await invoke({operation: "snapshot"});
  valid.href = "https://other.example.test/rfid?rfid=fixture";
  assert.equal((await invoke({operation: "click", ref: snap.controls[0].ref})).state, "stale");
  assert.equal((await invoke({operation: "evaluate"})).state, "denied");
  dom.querySelector = () => { throw new Error("private adapter fixture"); };
  assert.equal((await invoke({operation: "snapshot"})).state, "adapter_execution_failed");
  assert.ok(!JSON.stringify(await invoke({operation: "snapshot"})).includes("private adapter fixture"));
}
main().catch(err => { console.error(err); process.exitCode = 1; });
