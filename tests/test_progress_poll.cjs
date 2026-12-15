// Run with node tests/test_progress_poll.cjs. The clock and local HTTP replies are simulated.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");
const source = fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8");
const settle = () => new Promise(resolve => setImmediate(resolve));
const ok = body => ({ok:true, json:async () => body});
const snapshot = (status="rendering", id="p") => ({id, title:id, status, phase:"第 1/2 镜", messages:[]});

async function page(status="rendering", accepted=true, version="b".repeat(64)) {
  const elements = new Map(), timers = new Map(), requests = [], handlers = {};
  let serial = 0;
  const element = tag => ({
    tag, value:"", hidden:true, dataset:{}, classList:{toggle(){}}, children:[],
    setAttribute(){}, addEventListener(event, fn){ this[event] = fn; }, close(){}, focus(){},
    hasAttribute(attr){ return attr in this; }, removeAttribute(attr){ delete this[attr]; },
    get firstElementChild(){ return this.children[0]; },
    get lastElementChild(){ return this.children.at(-1); },
    querySelectorAll(tag) {
      return this.children.flatMap(c => [...(c.tag === tag ? [c] : []),...c.querySelectorAll(tag)]);
    },
    querySelector(tag){ return this.querySelectorAll(tag)[0]; },
    pause(){ this.paused = true; }, load(){ this.loads = (this.loads || 0) + 1; },
    append(...nodes){ for (const child of nodes) { child.parent=this; this.children.push(child); } },
    replaceChildren(...nodes){ this.children = []; this.append(...nodes); },
    replaceWith(child){ child.parent=this.parent; this.parent.children[this.parent.children.indexOf(this)] = child; },
    remove(){ this.parent.children.splice(this.parent.children.indexOf(this),1); },
  });
  function el(key) {
    if (!elements.has(key)) elements.set(key,element());
    return elements.get(key);
  }
  const ctx = vm.createContext({
    window:{addEventListener(name,fn){ handlers[name]=fn; }},document:{getElementById:el,createElement:element},
    File:class {}, ResizeObserver:class {observe(){}}, crypto, URLSearchParams, AbortController, AbortSignal,
    location:{hash:"#p",search:"",pathname:"/"}, history:{replaceState(){}},localStorage:{setItem(){},getItem(){}},
    setTimeout(fn,delay){ timers.set(++serial,{fn,delay}); return serial; },
    clearTimeout(id){ timers.delete(id); },
    fetch:async (url, options) => {
      requests.push([url,options.method]);
      if (url === "/api/release") return ok({current:true});
      if (url === "/api/profiles") return ok({active:ctx.userId,profiles:[],terms:ctx.terms});
      if (url === "/api/terms") {
        assert.equal(options.headers["X-VE-Profile"],ctx.userId);
        const data = ctx.lastTerms = JSON.parse(options.body);
        ctx.terms = {accepted:data.accept,version:data.version};
        return ok(ctx.terms);
      }
      if (url === "/api/projects") return ctx.list(options.signal);
      if (options.method === "POST") return ctx.submit();
      return ctx.read(url,options.signal,options.headers?.["If-None-Match"]);
    },
    terms:{accepted,version},
    userId:"user", read:() => ok(snapshot(status)), list:() => ok([{id:"p", title:"p"}]), submit:() => ok({id:"p"}),
  });
  const run = code => vm.runInContext(code,ctx);
  run(source);
  await settle();
  assert.equal(run("project?.id"),accepted && version ? "p" : undefined);
  async function tick(delay) {
    assert.equal(timers.size,1,"only one wakeup or one in-flight timeout");
    const [key,event] = [...timers][0];
    if (delay !== undefined) assert.equal(event.delay,delay);
    timers.delete(key);
    event.fn();
    await settle();
  }
  return {ctx,run,el,requests,timers,tick,handlers};
}

test("a transient GET failure clears on recovery without losing a draft or a separate error", async () => {
  const {ctx,el,run,tick,timers,requests} = await page();
  el("prompt").value = "修改第 2 镜";
  run('error("另一项操作失败")');
  ctx.read = () => { throw new TypeError("Failed to fetch"); };
  await tick();
  assert.match(el("sync-note").textContent,/重连/);
  ctx.read = () => ok(snapshot());
  await tick(2000);
  assert.equal(el("sync-note").hidden,true);
  assert.equal(el("error").textContent,"另一项操作失败");
  ctx.read = () => ok(snapshot("completed"));
  await tick(3000);
  assert.equal(el("prompt").value,"修改第 2 镜");
  assert.equal(timers.size,0);
  assert.ok(requests.every(([,method]) => method === "GET"));
});

test("a hanging read times out, backs off and never overlaps another progress read", async () => {
  const {ctx,run,tick,timers,requests} = await page();
  ctx.read = (_,signal) => new Promise((_,reject) => signal.addEventListener("abort",() => reject(signal.reason)));
  await tick(3000);
  const count = requests.length;
  run("draw(); poll(); poll()");
  assert.equal(requests.length,count);
  await tick(12000);
  ctx.read = () => ({ok:false,status:503,text:async () => "busy"});
  for (const delay of [2000,4000,8000,15000,15000]) await tick(delay);
  ctx.read = () => ok({...snapshot("failed"),resume:{total:2,completed:[1],next_shot:2}});
  await tick(15000);
  assert.equal(timers.size,0);
  assert.match(run("document.getElementById('live').children[1].textContent"),/继续制作/);
});

test("a minute of unchanged video progress does not accumulate sidebar requests", async () => {
  const {ctx,tick,requests,timers} = await page();
  let count = 0;
  ctx.list = signal => { count++; return stalled(signal); };
  const before = requests.length;
  for (let i=0;i<20;i++) await tick(3000);
  assert.equal(count,0);
  assert.equal(requests.length-before,20);
  ctx.document.hidden = true;
  await tick(3000);
  await tick(10000);
  ctx.read = () => ok(snapshot("completed"));
  await tick(10000);
  assert.equal(count,1);
  await tick(12000);
  assert.equal(timers.size,0);
});

function stalled(signal) {
  return new Promise((_,reject) => signal.addEventListener("abort", () => reject(signal.reason)));
}

test("a successful POST followed by a lost first GET retries only the read, even from idle", async () => {
  const {ctx,run,tick,requests,timers} = await page("awaiting");
  ctx.read = () => { throw new TypeError("Failed to fetch"); };
  await run('send("按这个拍")');
  ctx.read = () => ok(snapshot("completed"));
  await tick(2000);
  assert.equal(run("project.status"),"completed");
  assert.equal(timers.size,0);
  assert.equal(requests.filter(([,method]) => method === "POST").length,1);
});

test("switching project aborts the old GET and ignores a late result", async () => {
  const {ctx,run,tick,timers} = await page();
  let finish,signal;
  ctx.read = (_,s) => { signal = s; return new Promise(resolve => { finish=resolve; }); };
  await tick();
  ctx.read = () => ok(snapshot("completed","other"));
  await run('openProject("other")');
  assert.equal(signal.aborted,true);
  finish(ok(snapshot()));
  await settle();
  assert.equal(run("project.id"),"other");
  assert.equal(timers.size,0);
});

test("an inaccessible project stops retries and keeps the server explanation", async () => {
  const {ctx,el,tick,timers} = await page();
  ctx.read = () => ({ok:false,status:404,text:async () => "当前用户中找不到项目。"});
  await tick();
  assert.equal(timers.size,0);
  assert.match(el("error").textContent,/找不到项目/);
  assert.equal(el("sync-note").hidden,true);
});

test("lost POST acknowledgement preserves input and reads the project without replaying", async () => {
  const {ctx,run,requests,el,tick,timers} = await page("awaiting");
  el("prompt").value = "按这个拍";
  ctx.submit = () => { throw new TypeError("Failed to fetch"); };
  ctx.read = () => ok(snapshot());
  await run('send("按这个拍")');
  assert.equal(run("project.status"),"rendering");
  assert.match(el("error").textContent,/没有收到提交回执/);
  assert.equal(el("prompt").value,"按这个拍");
  ctx.read = () => ok(snapshot("completed"));
  await tick();
  assert.equal(timers.size,0);
  assert.equal(requests.filter(([,method]) => method === "POST").length,1);
});

test("manual re-open of a busy project recovers via the same read-only retry loop", async () => {
  const {ctx,run,el,tick,timers} = await page();
  ctx.read = () => { throw new TypeError("Failed to fetch"); };
  await run('openProject("p")');
  assert.match(el("sync-note").textContent,/重连/);
  ctx.read = () => ok(snapshot("completed"));
  await tick(2000);
  assert.equal(el("sync-note").hidden,true);
  assert.equal(timers.size,0);
});

test("only periodic reads of the same snapshot use its ETag, including after a disconnect", async () => {
  const {ctx,run,el,tick} = await page();
  const tags = [];
  ctx.read = (url, signal, tag) => {
    tags.push(tag);
    if (tags.length === 2) throw new TypeError("offline");
    if (tag) return {status:304,ok:false};
    return {...ok(snapshot("rendering",url.split("/").at(-1))), headers:{get:() => '"shot-1"'}};
  };
  await tick();
  const old = run("project");
  await tick();
  assert.equal(el("sync-note").hidden,false);
  await tick(2000);
  assert.equal(el("sync-note").hidden,true);
  assert.equal(run("project"),old);
  await run('openProject("p")');
  await run('send("测试消息")');
  await run('openProject("another")');
  assert.deepEqual(tags,[undefined,'"shot-1"','"shot-1"',undefined,undefined,undefined]);
});

test("one simulated hour of rendering keeps a single timer and never refetches the list", async () => {
  const {ctx,run,tick,requests,timers} = await page();
  let reused = 0;
  ctx.read = (_,signal,tag) => {
    if (tag === '"same"') {
      reused++;
      return {status:304,ok:false};
    }
    return {...ok(snapshot()),headers:{get:() => '"same"'}};
  };
  for (let i = 0; i < 1200; i++) await tick(3000);
  assert.equal(requests.filter(([url]) => url === "/api/projects").length,1);
  assert.equal(requests.filter(([url]) => url === "/api/projects/p").length,1201);
  assert.equal(reused,1199);
  assert.equal(run("reads.size"),0);
  ctx.read = () => ok(snapshot("completed"));
  await tick(3000);
  assert.equal(timers.size,0);
  assert.ok(requests.every(([,method]) => method === "GET"));
});

test("rapid navigation cancels both stale slots, coalesces double clicks and restores the draft", async () => {
  const {ctx,run,el,timers,requests} = await page();
  el("prompt").value = "保留第 2 镜";
  let detail,sidebar;
  ctx.read = (_,signal) => { detail = signal; return stalled(signal); };
  const first = run('openProject("a")');
  await run('openProject("a")');
  assert.equal(requests.filter(([url]) => url === "/api/projects/a").length,1);
  ctx.read = () => ok(snapshot("rendering","b"));
  ctx.list = signal => { sidebar = signal; return stalled(signal); };
  await run('openProject("b")');
  await first;
  assert.equal(detail.aborted,true);
  assert.equal(el("prompt").value,"");
  assert.equal(timers.size,2); // A progress wakeup and a list timeout.
  const oldSidebar = sidebar;
  run("refreshSidebar()");
  assert.equal(oldSidebar.aborted,true);
  assert.equal(timers.size,2);
  el("prompt").value = "项目 B";
  ctx.read = () => ok(snapshot("completed"));
  ctx.list = () => ok([{id:"p",title:"p"}]);
  await run('openProject("p")');
  await settle();
  assert.equal(sidebar.aborted,true);
  assert.equal(el("prompt").value,"保留第 2 镜");
  assert.equal(run("reads.size"),0);
  assert.equal(timers.size,0);
});

test("background polling slows down and returning to a visible page causes only one immediate read", async () => {
  const {ctx,handlers,tick,requests,timers} = await page();
  ctx.document.hidden = true;
  handlers.visibilitychange();
  handlers.visibilitychange();
  await tick(10000);
  const before = requests.length;
  ctx.document.hidden = false;
  handlers.visibilitychange();
  handlers.visibilitychange();
  await settle();
  assert.equal(requests.length,before+1);
  await tick(3000);
  assert.equal(timers.size,1);
});

test("pagehide aborts pending reads, pageshow restores the draft and resumes only once without writes", async () => {
  const {ctx,handlers,el,run,timers,tick,requests} = await page();
  let detail,sidebar;
  ctx.read = (_,signal) => { detail = signal; return stalled(signal); };
  ctx.list = signal => { sidebar = signal; return stalled(signal); };
  el("prompt").value = "待确认";
  await tick();
  run("refreshSidebar()");
  handlers.pagehide();
  await settle();
  assert.equal(detail.aborted,true);
  assert.equal(sidebar.aborted,true);
  assert.equal(timers.size,0);
  ctx.read = () => ok(snapshot());
  ctx.list = () => ok([{id:"p",title:"p"}]);
  const before = requests.length;
  handlers.pageshow();
  handlers.pageshow();
  await settle();
  assert.equal(el("prompt").value,"待确认");
  assert.equal(requests.length,before+4);
  assert.ok(requests.every(([,method]) => method === "GET"));
  await tick(3000);
});

test("profile switch detaches the old progress read and preserves separate project drafts", async () => {
  const {ctx,el,run,tick,timers} = await page();
  let detail;
  el("prompt").value = "用户一";
  ctx.read = (_,signal) => { detail = signal; return stalled(signal); };
  await tick();
  ctx.userId = "other";
  ctx.list = () => ok([{id:"q",title:"q"}]);
  ctx.read = () => ok(snapshot("completed","q"));
  await run('switchTo({id:"other"})');
  assert.equal(detail.aborted,true);
  assert.equal(timers.size,0);
  assert.equal(el("prompt").value,"");
  el("prompt").value = "另一位用户";
  ctx.userId = "user";
  ctx.list = () => ok([{id:"p",title:"p"}]);
  ctx.read = () => ok(snapshot());
  await run('switchTo({id:"user"})');
  assert.equal(el("prompt").value,"用户一");
  await tick(3000);
});

const film = id => ({
  id,kind:"video",role:"assistant",text:"已完成",
  payload:{job:id,video:{url:"/"+id+".mp4"},cover:{url:"/"+id+".jpg"},title:"成片",shots:[],cuts:[]},
});

test("new progress preserves playback, closing a comparison releases both sources, switching releases all", async () => {
  const {ctx,el,run,tick} = await page();
  const original = film("a");
  ctx.read = () => ok({...snapshot(),messages:[original],versions:[{job:"a",number:1,active:true}]});
  await tick();
  const thread = el("messages"), player = thread.querySelector("video");
  player.paused = false;
  player.currentTime = 3;
  ctx.read = () => ok({...snapshot("completed"),messages:[original,film("b")],versions:[
    {job:"a",number:1,active:false},
    {job:"b",number:2,active:true,source_job:"a",targeted_retake:true,changed_indices:[1]},
  ]});
  await tick();
  assert.equal(thread.querySelector("video"),player);
  assert.equal(player.paused,false);
  assert.equal(player.currentTime,3);
  assert.equal(player.loads,undefined);
  const compare = thread.querySelectorAll("details").find(d => d.firstElementChild.textContent === "与重拍前对比");
  compare.open = true;
  compare.toggle();
  const pair = compare.querySelectorAll("video");
  assert.equal(pair.length,2);
  compare.open = false;
  compare.toggle();
  assert.ok(pair.every(v => v.paused && !v.src && v.loads === 1));
  assert.equal(compare.children.length,1);
  assert.equal(player.paused,false);
  compare.open = true;
  compare.toggle();
  const retained = thread.querySelectorAll("video");
  assert.equal(retained.length,4);
  ctx.read = () => ok(snapshot("completed","q"));
  await run('openProject("q")');
  assert.ok(retained.every(v => v.paused && !v.src && !v.poster && v.loads === 1));
  assert.equal(thread.children.length,0);
});

test("no automatic agreement, project access or reporting while the territory or rights are unresolved", async () => {
  const {ctx,el,run,requests,timers,handlers} = await page("completed",false);
  assert.equal(el("terms-panel").hidden,false);
  assert.equal(el("terms-agree").checked,false);
  assert.equal(el("terms-rights").checked,false);
  assert.equal(el("terms-accept").disabled,true);
  handlers.hashchange();
  await run("newProject()");
  el("terms-region").value="allowed";
  await run("saveTerms(true)");
  el("terms-agree").checked=true;
  await run("saveTerms(true)");
  el("terms-rights").checked=true;
  for (const region of ["", "excluded", "unknown"]) {
    el("terms-region").value=region;
    el("terms-form").onchange();
    assert.equal(el("terms-accept").disabled,true);
    await run("saveTerms(true)");
  }
  el("terms-decline").onclick();
  assert.equal(el("terms-form").hidden,true);
  assert.equal(el("terms-agree").checked,false);
  assert.equal(el("terms-rights").checked,false);
  el("terms-reopen").onclick();
  assert.equal(el("terms-form").hidden,false);
  let destination;
  ctx.window.open=(...args)=>{destination=args};
  assert.equal(destination,undefined);
  el("report-open").onclick();
  assert.deepEqual(destination,["https://github.com/axajn01-glitch/videoenging-community/issues/new","_blank","noopener,noreferrer"]);
  assert.deepEqual(requests,[["/api/release","GET"],["/api/profiles","GET"]]);
  assert.equal(timers.size,0);
});

test("acceptance is bound to the current profile and version, withdrawal stops reads without losing drafts", async () => {
  const {ctx,el,run,requests,timers}=await page("rendering",false);
  const agree=async()=>{
    el("terms-region").value="allowed";
    el("terms-agree").checked=el("terms-rights").checked=true;
    el("terms-form").onchange();
    assert.equal(el("terms-accept").disabled,false);
    await Promise.all([run("saveTerms(true)"),run("saveTerms(true)")]);
  };
  await agree();
  assert.deepEqual(ctx.lastTerms,{profile:"user",version:"b".repeat(64),accept:true,territory:"allowed",rights:true});
  assert.equal(requests.filter(([url])=>url==="/api/terms").length,1);
  assert.equal(run("project.id"),"p");
  assert.equal(timers.size,1);
  el("prompt").value="保留草稿";
  el("terms-open").onclick();
  await el("terms-revoke").onclick();
  assert.equal(run("project"),null);
  assert.equal(el("prompt").value,"");
  assert.equal(timers.size,0);
  assert.deepEqual(ctx.lastTerms,{profile:"user",version:"b".repeat(64),accept:false});
  await agree();
  assert.equal(el("prompt").value,"保留草稿");
  ctx.terms={accepted:false,version:"b".repeat(64)};
  ctx.userId="other";
  await run('switchTo({id:"other"})');
  assert.equal(el("terms-panel").hidden,false);
  assert.equal(el("prompt").value,"");
  assert.equal(run("project"),null);
  assert.equal(timers.size,0);
});

test("a missing licence or a revoked receipt stops local playback, display and access", async () => {
  const blocked=await page("rendering",true,"");
  assert.equal(blocked.el("terms-panel").hidden,false);
  assert.equal(blocked.el("terms-accept").disabled,true);
  assert.equal(blocked.requests.length,2);
  const {ctx,el,run,tick,timers}=await page();
  ctx.read=()=>ok({...snapshot(),messages:[film("a")]});
  await tick();
  const player=el("messages").querySelector("video");
  ctx.read=()=>({ok:false,status:403,headers:{get:key=>key==="X-Videoengine-Terms"?"required":null},text:async()=>"请确认"});
  await tick();
  assert.ok(player.paused && !player.src);
  assert.equal(el("messages").children.length,0);
  assert.equal(el("terms-panel").hidden,false);
  assert.equal(run("project"),null);
  assert.equal(timers.size,0);
});
