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
    tag, value:"", hidden:true, dataset:{}, style:{}, classList:{toggle(){}}, children:[],
    setAttribute(key,value){ this[key] = value; }, getAttribute(key){ return this[key] ?? null; },
    addEventListener(event, fn){ this[event === "close" ? "onclose" : event] = fn; },
    removeEventListener(event, fn){ if(this[event]===fn)delete this[event]; },
    showModal(){ this.open = true; }, close(){ this.open = false; this.onclose?.(); },
    focus(){ ctx.document.activeElement = this; }, scrollIntoView(){},
    contains(other){ return this === other || this.children.some(child => child.contains(other)); },
    get parentElement(){ return this.parent; },
    hasAttribute(attr){ return attr in this; }, removeAttribute(attr){ delete this[attr]; },
    get firstElementChild(){ return this.children[0]; },
    get childElementCount(){ return this.children.length; },
    get lastElementChild(){ return this.children.at(-1); },
    querySelectorAll(tag) {
      const nodes = this.children.flatMap(c => [...(c.tag === tag ? [c] : []),...c.querySelectorAll(tag)]);
      // Browser NodeLists are indexable and iterable but do not implement Array.find().
      return {...nodes, length:nodes.length, [Symbol.iterator]:()=>nodes.values(),
        item:i=>nodes[i] ?? null, forEach:fn=>nodes.forEach(fn)};
    },
    querySelector(tag){ return this.querySelectorAll(tag)[0]; },
    pause(){ this.paused = true; }, load(){ this.loads = (this.loads || 0) + 1; },
    append(...nodes){ for (const child of nodes) { if (child.parent) child.remove(); child.parent=this; this.children.push(child); } },
    replaceChildren(...nodes){ for (const child of this.children) child.parent=null; this.children = []; this.append(...nodes); },
    replaceWith(child){ child.parent=this.parent; this.parent.children[this.parent.children.indexOf(this)] = child; },
    remove(){ this.parent.children.splice(this.parent.children.indexOf(this),1); this.parent = null; },
  });
  function el(key) {
    if (!elements.has(key)) elements.set(key,element());
    return elements.get(key);
  }
  Object.assign(el("plane"), {clientWidth:980,clientHeight:620,
    getBoundingClientRect(){return {left:16,top:24,height:this.clientHeight};}});
  el("info-dock").offsetHeight=120;
  const ctx = vm.createContext({
    window:{addEventListener(name,fn){ handlers[name]=fn; }},
    document:{getElementById:el, createElement:element, body:element("body"),
      addEventListener(name,fn){if(name==="keydown")handlers.keydown=fn;},
      querySelector(selector){
        if(selector==="dialog[open]")return [el("desk"),...this.body.querySelectorAll("dialog")].find(d=>d.open);
      },
      querySelectorAll(tag){return [...el("messages").querySelectorAll(tag), ...this.body.querySelectorAll(tag)];}},
    File:class {}, ResizeObserver:class {observe(){}}, crypto, URLSearchParams, AbortController, AbortSignal, queueMicrotask,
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
      if (options.method === "POST") return ctx.submit(options);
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

async function reviewPage() {
  const ui = await page("completed");
  const item = (id, kind, payload) => ({id, kind, payload, role:"assistant", text:"已完成"});
  const reference = {url:"/ref.jpg"}, first = {url:"/first.jpg"};
  const p = {...snapshot("completed"), active_version_job:"b", versions:[
    {job:"a",number:1,active:false}, {job:"b",number:2,active:true,source_job:"a",changed_indices:[2]}],
    first_frames:[{shot:1,version:1,selected:true}], messages:[
      item(1,"reference",reference),
      item(2,"frame_candidate",{job:"a",shot:1,version:1,image:first}),
      item(3,"frame_candidate",{job:"a",shot:1,version:2,image:{url:"/alt.jpg"}}),
      ...[1,2].map(index => item(3+index,"shot_ready",{job:"a",index,reference,first_frame:first,
        video:{url:"/take"+index+".mp4"}})),
      {...film("a"),id:6}, {...film("b"),id:7}, item(8,"saved_video",film("a").payload),
      item(9,"reference",{url:"/new-ref.jpg"}), item(10,"saved_reference",reference),
    ]};
  ui.ctx.read=()=>ok(p);
  await ui.run("poll(true)");
  return ui;
}
const button = (root,label) => Array.from(root.querySelectorAll("button")).find(b => (b.textContent || b["aria-label"]) === label);

async function directPage() {
  const ui = await reviewPage();
  const {ctx, run, requests} = ui;
  const p = run("project");
  // Film a used frame V2 even though the project now has V1 selected and film b active.
  p.versions[0].director_shots = [
    {index:1,token:"1".repeat(64),action:"她拿起杯子。",frame_version:2},
    {index:2,token:"2".repeat(64),action:"她望向窗外。"},
  ];
  p.messages.find(m=>m.id===6).payload.cuts = [
    {shot:1,timeline_start:2,timeline_end:6},
  ];
  const calls = [];
  ctx.submit = options => {
    const data = JSON.parse(options.body);
    calls.push(data);
    return data.director ? ok({}) : ok({suggestion:"她伸手，在杯柄前稍停。"});
  };
  run('openViewer("film","a",0)');
  const dialog = run("mediaViewer.dialog");
  const field = label => Array.from(dialog.querySelectorAll("textarea")).find(t=>t["aria-label"]===label);
  const input = (label, value) => {
    const t = field(label);
    assert.ok(t && !t.readOnly, label);
    t.value = value;
    t.oninput();
  };
  const posts = () => requests.filter(([,method])=>method==="POST").map(([url])=>url);
  const click = label => {
    const b=button(dialog,label);
    assert.ok(b && !b.disabled, label);
    return b.onclick();
  };
  return {...ui,dialog,field,input,click,posts,calls};
}

test("third shot on an inactive film works with pointer and keyboard, invalidation clears only review",async()=>{
  const {run,dialog,ctx,posts,click,field,input}=await directPage();
  const board=run("project.versions[0].director_shots");
  board.push({index:3,action:"她伸出右手。",token:"third",frame_version:null},
    {index:4,action:"她回头。",token:"fourth"});
  run("updateViewer()");
  await click("第 3 镜");
  assert.equal(button(dialog,"第 3 镜").getAttribute("aria-pressed"),"true");
  await click("第 2 镜");
  const e={key:"ArrowRight",target:ctx.document.activeElement,preventDefault(){this.defaultPrevented=true;}};
  e.target.onkeydown(e);
  dialog.onkeydown(e);
  assert.equal(ctx.document.activeElement, button(dialog,"第 3 镜"));
  assert.equal(dialog.querySelector("video").src,"/a.mp4");
  input("修改意见","犹豫一点");
  await click("手动填写");
  assert.equal(field("重拍动作（可编辑）").value,"她伸出右手。");
  const stale=button(dialog,"确认重拍第 3 镜");
  board[2].token="updated";
  run("updateViewer()");
  await stale.onclick();
  assert.equal(field("修改意见").value,"犹豫一点");
  assert.equal(field("重拍动作（可编辑）").value,"");
  assert.equal(run("project.active_version_job"),"b");
  assert.deepEqual(posts(),[]);
});

test("director returns to the inactive source shot, its original frame and the same draft", async () => {
  const {ctx,run,dialog,field,input,click,posts} = await directPage();
  assert.equal(dialog.querySelector("video").src,"/a.mp4");
  assert.equal(field("修改意见"),undefined);
  await click("第 1 镜");
  assert.equal(dialog.querySelector("video").currentTime,2);
  dialog.querySelector("video").currentTime=3.75;
  input("修改意见","拿杯子时再犹豫一点");
  await click("查看首帧 V2");
  assert.equal(dialog.querySelector("img").src,"/alt.jpg");
  await click("返回第 1 镜");
  assert.equal(dialog.querySelector("video").src,"/a.mp4");
  assert.equal(dialog.querySelector("video").currentTime,3.75);
  assert.equal(ctx.document.activeElement,button(dialog,"第 1 镜"));
  assert.equal(field("修改意见").value,"拿杯子时再犹豫一点");
  await click("第 2 镜");
  assert.equal(field("修改意见").value,"");
  assert.equal(dialog.querySelector("video").currentTime,3.75,"no invented cut time");
  assert.ok(Array.from(dialog.querySelectorAll("small")).some(s=>s.textContent?.includes("缺少剪辑区间")));
  await click("第 1 镜");
  assert.equal(field("修改意见").value,"拿杯子时再犹豫一点");
  assert.equal(run("project.active_version_job"),"b");
  assert.deepEqual(posts(),[]);
});

test("director suggestion and cancel cannot render; double confirmation submits just the edited source action", async () => {
  const {dialog,run,calls,click,input,field,posts} = await directPage();
  const target={job:"a",shot:1,token:"1".repeat(64)};
  await click("第 1 镜");
  assert.ok(button(dialog,"AI 建议").disabled);
  input("修改意见","再犹豫一点");
  await click("AI 建议");
  assert.deepEqual(calls,[{...target,text:"再犹豫一点"}]);
  assert.equal(field("重拍动作（可编辑）").value,"她伸手，在杯柄前稍停。");
  const scope=Array.from(dialog.querySelectorAll("p")).find(p=>p.className==="director-scope");
  assert.match(scope.textContent,/第 1 版.*重拍第 1 镜.*第 2 镜沿用.*候选/);
  await click("取消");
  assert.equal(field("修改意见").value,"再犹豫一点");
  assert.equal(field("重拍动作（可编辑）").value,"");
  assert.deepEqual(posts(),["/api/projects/p/director"]);
  await click("AI 建议");
  input("重拍动作（可编辑）","  ");
  const submit=button(dialog,"确认重拍第 1 镜");
  assert.equal(submit.disabled,true);
  const revised="她在碰到杯柄前停顿一下，再拿起杯子。";
  input("重拍动作（可编辑）",revised);
  await Promise.all([submit.onclick(),submit.onclick()]);
  assert.deepEqual(posts(),["/api/projects/p/director","/api/projects/p/director","/api/projects/p/messages"]);
  assert.deepEqual(calls.at(-1).director,target);
  assert.equal(calls.at(-1).text,revised);
  assert.ok(calls.at(-1).request_id);
  assert.equal(run("project.active_version_job"),"b");
  assert.equal(run("mediaViewer"),null);
});

test("changing shots or closing the viewer discards a late AI reply, including after reopening",async()=>{
  for (const close of [false,true]) {
    const {ctx,run,dialog,click,input,posts} = await directPage();
    let signal,reply;
    ctx.submit=opts=>{signal=opts.signal;return new Promise(resolve=>{reply=resolve;});};
    await click("第 1 镜");
    input("修改意见","稍慢一点");
    const pending=click("AI 建议");
    await settle();
    if (close) dialog.close();
    else await click("第 2 镜");
    assert.equal(signal.aborted,true);
    reply(ok({suggestion:"已失效的建议"}));
    await pending;
    if (close) run('openViewer("film","a",1)');
    else await click("第 1 镜");
    const [note,edit]=run('mediaViewer.dialog.querySelectorAll("textarea")');
    assert.equal(note.value,"稍慢一点");
    assert.equal(note.readOnly,false);
    assert.equal(edit.value,"");
    assert.deepEqual(posts(),["/api/projects/p/director"]);
  }
});

test("director preserves the note on model failure and accepts manual editing without another AI call",async()=>{
  const {ctx,dialog,field,click,input,posts} = await directPage();
  ctx.submit=()=>({ok:false,status:503,text:async()=>"本地模型不可用，请手动填写。"});
  await click("第 1 镜");
  input("修改意见","再慢一点");
  await click("AI 建议");
  assert.ok(Array.from(dialog.querySelectorAll("p")).some(p=>p.textContent?.includes("手动填写")));
  assert.equal(field("修改意见").value,"再慢一点");
  await click("手动填写");
  assert.equal(field("重拍动作（可编辑）").value,"她拿起杯子。");
  input("重拍动作（可编辑）","她慢慢拿起杯子。");
  assert.deepEqual(posts(),["/api/projects/p/director"]);
  let sent;
  ctx.submit=opts=>{sent=JSON.parse(opts.body);return ok({});};
  await click("确认重拍第 1 镜");
  assert.equal(sent.text,"她慢慢拿起杯子。");
  assert.deepEqual(posts(),["/api/projects/p/director","/api/projects/p/messages"]);
});

test("director comparison maps the same shot by relative cut time and never invents missing intervals",async()=>{
  const {run}=await reviewPage();
  run(`const primary={cuts:[{shot:1,timeline_start:0,timeline_end:4},{shot:2,timeline_start:4,timeline_end:12}]};
    const original={cuts:[{shot:1,timeline_start:0,timeline_end:2},{shot:2,timeline_start:2,timeline_end:6}]};`);
  assert.equal(run("peerTime(primary,original,4)"),2);
  assert.equal(run("peerTime(primary,original,10)"),5);
  assert.equal(run("peerTime(primary,original,12)"),null);
  assert.equal(run("peerTime(primary,{},9)"),null);
  assert.equal(run("peerTime({},original,3)"),null);
  assert.equal(run("peerTime(primary,{cuts:[{shot:2,timeline_start:7,timeline_end:7}]},5)"),null);
  const summary=run("changeSummary({...project.versions[1],change_note:'只改停顿'},project.versions)");
  assert.match(summary,/源自第 1 版.*重拍第 2 镜.*修改要求.*只改停顿/);
  assert.match(run("changeSummary({targeted_retake:true},[])"),/来源版本未知.*重拍镜号未知/);
});

test("review opens the active cut, keeps playback on refresh, releases comparisons and preserves the tooltip", async () => {
  const {ctx,run,el,requests} = await reviewPage();
  const threadPlayer=el("messages").querySelector("video");
  threadPlayer.paused=false;
  el("watch").onclick();
  const dialog = run("mediaViewer.dialog");
  assert.ok(dialog.open && threadPlayer.paused);
  const player = dialog.querySelector("video");
  assert.equal(player.src,"/b.mp4");
  player.currentTime=3;
  const repeat=button(dialog,"循环播放");
  repeat.focus();
  await repeat.onclick();
  assert.equal(ctx.document.activeElement,button(dialog,"循环播放"));
  assert.equal(player.loop,true);
  run('project.messages.push({id:11,kind:"text",role:"user",text:"测试"}); draw()');
  assert.equal(dialog.querySelector("video"),player);
  assert.equal(player.currentTime,3);
  await button(dialog,"对比 第 1 版").onclick();
  assert.ok(player.paused && !player.src && !player.poster);
  const pair = Array.from(dialog.querySelectorAll("video"));
  assert.deepEqual(pair.map(v=>[v.src,v.muted]),[["/a.mp4",true],["/b.mp4",false]]);
  const tip=el("tip");
  dialog.append(tip);
  tip.hidden=false;
  dialog.close();
  assert.ok(pair.every(v => v.paused && !v.src && !v.poster && v.loads === 1));
  assert.ok(tip.hidden && tip.parentElement === ctx.document.body);
  assert.equal(ctx.document.body.querySelector("dialog"),undefined);
  assert.equal(run("mediaViewer"),null);
  assert.ok(requests.every(([,method])=>method==="GET"));
});

test("recalled media opens the exact original, including older inactive takes and a reused reference", async () => {
  const {run,ctx} = await reviewPage();
  assert.equal(run("viewerItems(project).film.length"),2);
  assert.equal(run("viewerItems(project).reference.length"),2);
  run('openViewer("reference",10)');
  assert.equal(run('mediaViewer.dialog.querySelector("img").src'),"/ref.jpg");
  run('openViewer("film",8)');
  const dialog = run("mediaViewer.dialog");
  assert.equal(dialog.querySelector("video").src,"/a.mp4");
  const sent=[];
  ctx.submit = options => {sent.push(JSON.parse(options.body).text);return ok({id:"p"});};
  await button(dialog,"导出第 1 版").onclick();
  assert.deepEqual(sent,["导出第 1 版"]);
  assert.equal(run("mediaViewer"),null);
});

test("gallery and source shots keep distinct messages from one job, disabled and stale controls never write", async () => {
  const {el,run,requests} = await reviewPage();
  el("gallery").onclick();
  const dialog=run("mediaViewer.dialog"), img=dialog.querySelector("img");
  assert.equal(img.src,"/first.jpg");
  await button(dialog,"放大").onclick();
  assert.equal(img.style.width,"150%");
  await button(dialog,"下一项").onclick();
  assert.equal(dialog.querySelector("img").src,"/alt.jpg");
  const adopt=button(dialog,"采用首帧");
  await button(dialog,"源片 2").onclick();
  assert.equal(dialog.querySelector("video").src,"/take2.mp4");
  await adopt.onclick();
  run('project.status="rendering"; draw(); openViewer("film","a")');
  const exportButton=button(run("mediaViewer.dialog"),"导出第 1 版");
  assert.equal(exportButton.disabled,true);
  await exportButton.onclick();
  run('project.status="completed"; draw()');
  const stale=button(run("mediaViewer.dialog"),"导出第 1 版");
  assert.equal(stale.disabled,false);
  run('user="another"; updateViewer()');
  await stale.onclick();
  assert.equal(run("mediaViewer"),null);
  assert.ok(requests.every(([,method])=>method==="GET"));
});

test("gallery falls back to references and watch to source shots before crossing media types", async () => {
  const {el,run}=await reviewPage();
  run('project.messages=project.messages.filter(m=>m.kind!=="frame_candidate"); draw()');
  el("gallery").onclick();
  assert.equal(run('mediaViewer.dialog.querySelector("img").src'),"/new-ref.jpg");
  assert.equal(run('mediaViewer.dialog.querySelectorAll("video").length'),0);
  const footage=await reviewPage();
  footage.run('project.messages=project.messages.filter(m=>!["video","saved_video"].includes(m.kind)); draw()');
  footage.el("watch").onclick();
  assert.match(footage.run('mediaViewer.dialog.querySelector("video")?.src || ""'),/^\/take[12]\.mp4$/);
  footage.run("showTerms(true)");
  assert.equal(footage.run("mediaViewer"),null);
  footage.run("openViewer()");
  assert.equal(footage.run("mediaViewer"),null);
});

test("project list, export summary and progress steps use actual version, cover and saved shots", async () => {
  const {run,el}=await reviewPage();
  run('drawList([{id:"p",title:"项目",status:"completed",active_version:2,cover_url:"/b.jpg"}])');
  assert.equal(el("projects").querySelector("img").src,"/b.jpg");
  assert.match(el("projects").querySelector("small").textContent,/V2/);
  run("openExports()");
  assert.equal(el("desk-body").querySelector("img").src,"/b.jpg");
  await button(el("desk-body"),"第 1 版").onclick();
  assert.equal(el("desk-body").querySelector("img").src,"/a.jpg");
  run('drawTakes({phase:"正在拍摄第 2/3 镜",production:{total:3,completed:[1]}})');
  const steps=()=>el("takes").children[1].children.map(s=>s.dataset.state);
  assert.deepEqual(steps(),["已保存","制作中","等待中"]);
  run("drawTakes({resume:{total:3,completed:[1],next_shot:2}})");
  assert.deepEqual(steps(),["已保存","待续做","等待中"]);
  run("drawTakes({})");
  assert.equal(el("takes").hidden,true);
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
  const compare = Array.from(thread.querySelectorAll("details")).find(d => d.firstElementChild.textContent === "与重拍前对比");
  compare.open = true;
  compare.toggle();
  const pair = Array.from(compare.querySelectorAll("video"));
  assert.equal(pair.length,2);
  compare.open = false;
  compare.toggle();
  assert.ok(pair.every(v => v.paused && !v.src && v.loads === 1));
  assert.equal(compare.children.length,1);
  assert.equal(player.paused,false);
  compare.open = true;
  compare.toggle();
  const retained = Array.from(thread.querySelectorAll("video"));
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

test("storyboard uses only the adopted cut, even when the newest job and last recalled film differ", async () => {
  const {ctx,run,requests} = await page("completed");
  const shot = (job,index) => ({job,index,title:job+index, video:{url:"/"+job+index+".mp4"},
    first_frame:{url:"/"+job+index+".jpg"}, start_state:"进入",end_state:"离开"});
  const cut = (job,id) => ({id,kind:"video",payload:{job,shots:[shot(job,1),shot(job,2)],
    cuts:[{shot:2,timeline_start:1.5,timeline_end:5},{shot:1,timeline_start:0,timeline_end:1.5}]}});
  ctx.board = {...snapshot("completed"),active_version_job:"b",shots:["旧方案"],
    versions:[{job:"a",number:1},{job:"b",number:2,active:true,changed_indices:[2]},{job:"c",number:3}],
    messages:[cut("a",1),{id:2,kind:"shot_ready",payload:shot("b",2)},cut("b",3),
      {id:4,kind:"shot_ready",payload:shot("c",2)},cut("c",5),{...cut("a",6),kind:"saved_video"},
      {id:7,kind:"saved_plan",payload:{shots:["其他版本"]}}]};
  const before = JSON.stringify(ctx.board);
  const model = run("storyboardModel(board)");
  assert.equal(model.label,"第 2 版");
  assert.equal(model.shots[0].mediaId,null);
  const s = model.shots[1];
  assert.deepEqual([s.index,s.title,s.image,s.seconds,s.changed,s.mediaId,s.start,s.end],
    [2,"b2","/b2.jpg",3.5,true,2,"进入","离开"]);
  assert.equal(JSON.stringify(ctx.board),before);
  assert.notEqual(run('storyboardModel({...board,id:"q"}).key'),model.key);
  assert.notEqual(run('storyboardModel({...board,active_version_job:"a"}).key'),model.key);
  assert.equal(run('storyboardModel({...board,active_version_job:"unknown"})'),null);
  assert.ok(requests.every(([,method])=>method==="GET"));
});

test("storyboard progress binds to the running or interrupted job and ignores same-numbered shots elsewhere", async () => {
  const {ctx,run} = await page();
  ctx.board = {...snapshot(),phase:"第 2/3 镜",production:{job:"new",completed:[1],total:3},
    versions:[{active:true,job:"old",number:1}],shots:["旧镜一","旧镜二","旧镜三"],
    first_frames:[{shot:2,version:1,selected:true},{shot:3,version:1,selected:true}],
    messages:[
      {kind:"shot_ready",id:1,payload:{job:"old",index:2,first_frame:{url:"/old.jpg"}}},
      {kind:"shot_ready",id:2,payload:{job:"new",index:1,title:"抵达",video:{url:"/new.mp4"}}},
      {kind:"frame_candidate",id:3,payload:{job:"old",shot:2,version:1,image:{url:"/old.jpg"}}},
      {kind:"frame_candidate",id:4,payload:{job:"new",shot:3,version:1,image:{url:"/next.jpg"}}}]};
  const [ready,working,waiting] = run("storyboardModel(board).shots");
  assert.deepEqual([ready.mediaId,ready.status,ready.image],[2,"已保存",""]);
  assert.deepEqual([working.status,working.mediaId,working.image],["制作中",null,""]);
  assert.notEqual(working.title,"旧镜二");
  assert.deepEqual([waiting.frameId,waiting.image],[4,"/next.jpg"]);
  assert.equal(run('storyboardModel({...board,status:"failed",production:null,resume:{...board.production,next_shot:2}}).shots[1].status'),"待续做");
});

test("storyboard shows current proposal text and explicitly selected frames without guessing a length or a source", async () => {
  const {ctx,run} = await page("awaiting");
  assert.equal(run("storyboardModel(project)"),null);
  const candidate = (id,shot,version) => ({id,kind:"frame_candidate",payload:{shot,version,image:{url:"/"+id+".jpg"}}});
  ctx.board = {...snapshot("awaiting"),shots:["靠岸","回头"],versions:[{job:"a",number:1,active:true}],
    first_frames:[{shot:1,version:1,selected:true},{shot:2,version:1,selected:true}],
    messages:[candidate(1,1,1),{id:2,kind:"proposal",payload:{shots:["靠岸","回头"]}},
      candidate(3,2,1),candidate(4,2,2)]};
  const {label,shots} = run("storyboardModel(board)");
  assert.equal(label,"待确认");
  assert.equal(shots[0].image,"");
  const s = shots[1];
  assert.deepEqual([s.index,s.title,s.image,s.frameId,s.mediaId,s.seconds],[2,"回头","/3.jpg",3,null,null]);
});

async function boardPage() {
  const ui = await page("awaiting");
  const {ctx,run,el}=ui;
  ctx.current={...snapshot("awaiting"),shots:["穿过走廊","开门"],messages:[
    {kind:"proposal",id:1,payload:{shots:["穿过走廊","开门"],outline:"回家"}}
  ]};
  ctx.read=()=>ok(ctx.current);
  await run("poll(true)");
  const field = el("prompt");
  Object.assign(field,{value:"调整光线",selectionEnd:2,maxLength:8000,
    setRangeText(text,from,to){this.value=this.value.slice(0,from)+text+this.value.slice(to);}});
  assert.equal(el("switch-board").hidden,false);
  el("switch-board").onclick();
  return ui;
}

function collapsed(el) {
  assert.equal(el("info-dock").hidden,true);
  assert.equal(el("shot-info").hidden,true);
  assert.equal(el("shot-info").children.length,0);
  for(const card of el("board-track").children) {
    assert.equal(card["aria-pressed"],"false");
    assert.equal(card["aria-expanded"],"false");
  }
}

test("board selection inserts a shot at the caret and returns to the existing draft without a submit", async () => {
  const {el,ctx,requests}=await boardPage();
  const track=el("board-track");
  assert.equal(track.children.length,2);
  collapsed(el);
  assert.equal(el("board-back").disabled,true);
  el("board-next").onclick();
  collapsed(el);
  assert.equal(ctx.document.activeElement,track.children[1]);
  el("board-back").onclick();
  collapsed(el);
  assert.equal(ctx.document.activeElement,track.children[0]);
  track.onkeydown({key:"ArrowRight",preventDefault(){}});
  assert.equal(ctx.document.activeElement,track.children[1]);
  collapsed(el);
  track.children[1].onclick({detail:0});
  assert.equal(track.children[1]["aria-pressed"],"true");
  assert.equal(el("board-next").disabled,true);
  await button(el("shot-info"),"引用到对话").onclick();
  assert.equal(el("prompt").value,"调整第2镜，光线");
  assert.equal(ctx.document.activeElement,el("prompt"));
  assert.equal(el("storyboard").hidden,true);
  assert.equal(el("switch-board")["aria-pressed"],"false");
  assert.ok(requests.every(([,method])=>method==="GET"));
});

test("stale board controls cannot touch drafts after switching proposal or leaving a workspace", async () => {
  const {el,ctx,run}=await boardPage();
  el("board-track").children[0].onclick();
  const stale=button(el("shot-info"),"引用到对话");
  ctx.current={...ctx.current,shots:["换个地点"],messages:[...ctx.current.messages,
    {kind:"proposal",id:2,payload:{shots:["换个地点"],outline:"新安排"}}]};
  await run("poll(true)");
  assert.equal(el("board-track").children.length,1);
  collapsed(el);
  await stale.onclick();
  assert.equal(el("prompt").value,"调整光线");
  el("board-track").children[0].onclick();
  const late=button(el("shot-info"),"引用到对话");
  run("showTerms(true)");
  assert.equal(el("storyboard").hidden,true);
  assert.equal(el("board-track").children.length,0);
  await late.onclick();
  assert.equal(el("prompt").value,"调整光线");
  run("leaveWorkspace()");
  assert.equal(el("switch-board").hidden,true);
});

test("the board keeps its place while a new take arrives and only opens that take", async () => {
  const {el,ctx,run}=await boardPage();
  const item={id:7,kind:"shot_ready",text:"已保存",payload:{index:2,job:"job",title:"抵达",video:{url:"/2.mp4"},first_frame:{url:"/2.jpg"},reference:{url:"/r.jpg"}}};
  ctx.current={...snapshot(),production:{job:"job",total:2,completed:[]},messages:[]};
  await run("poll(true)");
  el("board-next").onclick();
  collapsed(el);
  el("board-track").children[1].onclick();
  assert.equal(button(el("shot-info"),"看源片"),undefined);
  ctx.current={...ctx.current,production:{...ctx.current.production,completed:[2]},messages:[item]};
  await run("poll(true)");
  assert.equal(el("board-position").textContent,"2 / 2");
  const player=button(el("shot-info"),"看源片");
  player.focus();
  await player.onclick();
  assert.equal(run("mediaViewer.dialog").querySelector("video").src,"/2.mp4");
  run("closeViewer()");
  assert.equal(el("storyboard").hidden,false);
  assert.equal(el("board-position").textContent,"2 / 2");
  assert.equal(ctx.document.activeElement,player);
  el("prompt").maxLength=5;
  await button(el("shot-info"),"引用到对话").onclick();
  assert.equal(el("prompt").value,"调整光线");
  assert.match(el("board-note").textContent,/长度/);
  el("switch-board").onclick();
  assert.equal(el("storyboard").hidden,true);
});

test("the retake starter is specific to the adopted rough cut and never submits or replaces a draft", async () => {
  const {ctx,el,run,requests}=await boardPage();
  const active=film("a");
  active.payload.shots=[{index:1,title:"排练",job:"a"}];
  active.payload.cuts=[{shot:1,timeline_start:0,timeline_end:4.22}];
  ctx.current={...snapshot("completed"),active_version_job:"a",
    versions:[{job:"a",number:1,active:true,mode:"rough_cut"}],messages:[active]};
  await run("poll(true)");
  el("board-track").children[0].onclick();
  const retake=button(el("shot-info"),"写重拍要求");
  await retake.onclick();
  assert.match(el("board-note").textContent,/已保留草稿/);
  assert.equal(el("prompt").value,"调整光线");
  el("prompt").value="";
  await retake.onclick();
  assert.equal(el("prompt").value,"只重拍第1镜，");
  assert.equal(el("storyboard").hidden,true);
  assert.ok(requests.every(([,method])=>method==="GET"));
  ctx.current.versions[0].mode="preview";
  el("switch-board").onclick();
  el("board-track").children[0].onclick();
  assert.equal(button(el("shot-info"),"写重拍要求"),undefined);
});

test("board opens the director at the adopted shot, preserving both chat and review scope",async()=>{
  const {run,el,requests}=await reviewPage();
  const p=run("project");
  p.versions[1].director_shots=[{index:2,token:"shot2",action:"向右看"}];
  p.versions[1].mode="rough_cut";
  const film=p.messages.find(m=>m.id===7).payload;
  film.shots=[{job:"b",index:1,title:"出门"},{job:"b",index:2,title:"看向窗外"}];
  film.cuts=[{shot:1,timeline_start:0,timeline_end:3},{shot:2,timeline_start:3,timeline_end:7}];
  run("draw()");
  el("prompt").value="未提交的构思";
  el("switch-board").onclick();
  collapsed(el);
  el("board-track").children[1].onclick();
  const edit=button(el("shot-info"),"修改此镜");
  assert.ok(edit);
  await edit.onclick();
  const dialog=run("mediaViewer.dialog");
  assert.equal(dialog.querySelector("video").src,"/b.mp4");
  assert.equal(button(dialog,"第 2 镜").getAttribute("aria-pressed"),"true");
  assert.equal(el("prompt").value,"未提交的构思");
  run("closeViewer()");
  p.versions[1].director_shots[0].token="replaced";
  await edit.onclick();
  assert.equal(run("mediaViewer"),null);
  assert.ok(requests.every(([,method])=>method==="GET"));
});

function gesture(el,target,dx,dy,end="up") {
  const plane=el("plane");
  const start={pointerId:7,isPrimary:true,button:0,target,clientX:100,clientY:100};
  const next={...start,clientX:100+dx,clientY:100+dy};
  plane.onpointerdown(start);
  plane.onpointermove(next);
  if(end)plane["onpointer"+end](next);
}

test("dragging shot 3 before 1 preserves the 2→3 cut, director version, order and chat", async()=>{
  const {run,ctx,el,requests,handlers}=await reviewPage();
  const p=run("project");
  Object.assign(p.versions[1],{mode:"rough_cut",changed_indices:[3],
    director_shots:[{index:3,token:"shot3",action:"回头"}]});
  const current=p.messages.find(m=>m.id===7).payload;
  current.shots=[1,2,3,4].map(index=>({job:"b",index,title:"镜头"+index,first_frame:{url:"/b"+index+".jpg"}}));
  current.cuts=current.shots.map(({index})=>({shot:index,timeline_start:(index-1)*4,timeline_end:index*4}));
  p.continuity={job:"b",token:"C",pairs:{}};
  const before=JSON.stringify(p);
  run("draw()");
  el("prompt").value="未发送构思";
  el("switch-board").onclick();
  const cards=el("board-track").children, links=el("shot-links").children;
  collapsed(el);
  assert.deepEqual(cards.map(c=>c.tabIndex),[-1,-1,0,-1]);
  assert.match(cards[2]["aria-label"],/本版改动/);
  const paths=links.map(edge=>edge.d);
  gesture(el,cards[2].querySelector("img"),-730,60);
  cards[2].onclick({detail:1});
  collapsed(el);
  assert.ok(parseFloat(cards[2].style.left)<parseFloat(cards[0].style.left));
  assert.deepEqual(links.map((edge,i)=>edge.d!==paths[i]),[false,true,true]);
  const calls=[];
  ctx.submit=opts=>{
    calls.push(JSON.parse(opts.body));
    return {ok:false,status:422,text:async()=>"无剪接帧"};
  };
  await el("continuity").onclick();
  assert.deepEqual(calls,[{action:"frames",job:"b",token:"C",left:2,right:3}]);
  run("dismissDesk()");
  collapsed(el);
  cards[2].onclick({detail:0});
  const detail=el("shot-info");
  assert.match(detail.querySelector("h3").textContent,/第 3 镜 · 镜头3/);
  await button(detail,"修改此镜").onclick();
  const dialog=run("mediaViewer.dialog");
  assert.equal(dialog.querySelector("video").src,"/b.mp4");
  assert.equal(button(dialog,"第 3 镜")["aria-pressed"],"true");
  handlers.keydown({key:"Escape"});
  assert.equal(detail.hidden,false);
  run("closeViewer()");
  handlers.keydown({key:"Escape"});
  assert.equal(el("storyboard").hidden,false);
  collapsed(el);
  handlers.keydown({key:"Escape"});
  assert.equal(el("storyboard").hidden,true);
  assert.equal(JSON.stringify(p),before);
  assert.equal(el("prompt").value,"未发送构思");
  assert.deepEqual(requests.filter(r=>r[1]==="POST"),[["/api/projects/p/continuity","POST"]]);
});

test("board pan, pointer zoom and cancelled drags retain the scoped layout without writing",async()=>{
  const {el,ctx,run,handlers,requests}=await boardPage();
  const card=()=>el("board-track").children[1],plane=el("plane"),scene=el("board-space");
  const initial=card().style.left;
  const transform=()=>scene.style.transform.match(/-?[0-9]+(?:\.[0-9]+)?(?=px|\)$)/g).map(Number);
  const point=()=>{const [x,y,z]=transform();return [(200-x)/z,(175-y)/z];};
  const origin=point();
  plane.wheel({clientX:216,clientY:199,deltaY:-160,preventDefault(){}});
  assert.ok(point().every((v,i)=>Math.abs(v-origin[i])<1e-6));
  for(const tool of ["zoom-in","mag","zoom-out"]) {
    el(tool).onclick();
    const start=parseFloat(card().style.left),z=transform()[2];
    gesture(el,card(),56,10);
    card().onclick({detail:1});
    collapsed(el);
    assert.ok(Math.abs((parseFloat(card().style.left)-start)*z-56)<1e-6);
  }
  const moved=card().style.left;
  gesture(el,card(),90,50,"cancel");
  assert.equal(card().style.left,moved);
  gesture(el,card(),90,30,null);
  handlers.blur();
  assert.equal(card().style.left,moved);
  gesture(el,card(),3,4);
  card().onclick({detail:1});
  const view=transform();
  gesture(el,plane,44,21);
  assert.equal(el("shot-info").hidden,false);
  const panned=transform();
  assert.deepEqual(panned,[view[0]+44,view[1]+21,view[2]]);
  gesture(el,plane,2,0);
  collapsed(el);
  assert.deepEqual(transform(),panned);
  el("switch-board").onclick();
  el("switch-board").onclick();
  collapsed(el);
  assert.deepEqual(transform(),panned);
  assert.equal(card().style.left,moved);
  const old=ctx.current;
  gesture(el,card(),140,80,null);
  ctx.current={...old,status:"failed",resume:{job:"another",total:2,completed:[],next_shot:2}};
  await run("poll(true)");
  collapsed(el);
  assert.equal(card().style.left,initial);
  ctx.current=old;
  await run("poll(true)");
  collapsed(el);
  assert.equal(card().style.left,moved);
  assert.deepEqual(transform(),panned);
  el("frame-all").onclick();
  assert.equal(card().style.left,moved);
  el("arrange").onclick();
  assert.equal(card().style.left,initial);
  card().onclick({detail:0});
  card().onclick({detail:0});
  collapsed(el);
  card().onclick({detail:0});
  el("detail-close").onclick();
  collapsed(el);
  assert.equal(ctx.document.activeElement,card());
  assert.equal(el("prompt").value,"调整光线");
  assert.ok(requests.every(([,method])=>method==="GET"));
});

test("workbench shortcuts stage verified choices without changing the draft, then apply once",async()=>{
  const {ctx,run,el,requests}=await boardPage();
  const data={token:"read",basis:["awaiting",null,1,null,null],job:null,data:{},
    prefs:{project:{},defaults:{},muted:[]},memory:{values:{},paused:false,hints:[]},
    caps:{task:"粗剪",models:[
      {task:"粗剪",id:"a",label:"已核验模型",available:true,selectable:true},
      {task:"粗剪",id:"b",label:"未安装模型",available:false,selectable:true},
      {task:"单镜预览",id:"c",label:"仅预览模型",available:true,selectable:true},
    ]}};
  const sent=[];
  ctx.submit=opts=>{
    assert.equal(opts.headers["X-VE-Profile"],"user");
    const body=JSON.parse(opts.body);
    sent.push(body);
    if(body.action==="settings"){
      data.token="applied";
      data.prefs.project=data.prefs.effective=body.payload.project;
    }
    return ok(structuredClone(data));
  };
  const root=el("desk-body");
  el("board-track").children[1].onclick({detail:0});
  await el("ve-assist").onclick();
  assert.equal(el("desk-title").textContent,"创作助手");
  assert.equal(Array.from(root.querySelectorAll("option")).find(o=>o.selected).value,"2");
  for(const label of ["节奏与批注","诊断与对比","故事状态","创作记忆","创作参数"]){
    const tab=button(root,label);
    await tab.onclick();
    assert.equal(tab["aria-pressed"],"true");
    assert.equal(el("error").hidden,true);
  }
  run("dismissDesk()");
  await el("ve-models").onclick();
  const models=Array.from(root.querySelectorAll("details")).find(group=>
    group.querySelector("summary")?.textContent==="本地模型、参考图与耗时");
  assert.equal(models.open,true);
  assert.equal(button(root,"未安装模型"),undefined);
  assert.equal(button(root,"仅预览模型"),undefined);
  button(root,"9:16").click();
  assert.equal(button(root,"应用更改").disabled,true);
  button(root,"横屏 4:3").click();
  button(root,"无声").click();
  button(root,"已核验模型").click();
  assert.deepEqual(sent,[{action:"read"},{action:"read"}]);
  const save=button(root,"应用更改");
  await Promise.all([save.click(),save.click()]);
  assert.equal(sent.length,3);
  assert.equal(sent[2].action,"settings");
  assert.equal(sent[2].token,"read");
  assert.deepEqual(sent[2].payload.project,{aspect_ratio:"横屏",sound:"无声"});
  assert.deepEqual(sent[2].payload.models,{"粗剪":"a"});
  assert.equal(el("aspect-label").textContent,"横屏 4:3");
  assert.equal(el("sound-label").textContent,"无声");
  assert.equal(el("prompt").value,"调整光线");
  assert.equal(el("board-position").textContent,"2 / 2");
  button(root,"竖屏 3:4").click();
  const late=button(root,"应用更改");
  run("showTerms(true)");
  await late.click();
  assert.equal(el("desk").open,false);
  assert.equal(sent.length,3);
  assert.ok(requests.every(([url,method])=>method==="GET"||url==="/api/projects/p/assist"));
});

test("continuity uses corrected cut records before actions and distinguishes hints from conflicts", async () => {
  const {run} = await page("completed");
  const check = (a,b) => run("continuityCheck("+JSON.stringify(a)+","+JSON.stringify(b)+")");
  const next = {start:"杯子仍在桌面"};
  const action = "女孩左手拿起红杯";
  const hint = check({title:action},next);
  assert.equal(hint.status,"review");
  assert.match(hint.notes.join(""),/左手.*桌上/);
  assert.equal(check({end:action},next).status,"conflict");
  assert.equal(check({action,end:"红杯已放回桌上"},next).status,"ok");
  assert.equal(check({action:action+"，最后放回桌上"}, next).status,"ok");
  assert.equal(check({action:action+"，没放回桌上"}, next).status,"review");
  assert.equal(check({end:"女孩在门口"},{start:"她在窗边"}).status,"conflict");
  assert.equal(check({end:"女孩坐着"},{start:"女孩站着"}).status,"conflict");
  assert.equal(check({end:"左手拿着钥匙"},{start:"右手拿着钥匙"}).status,"conflict");
  assert.equal(check({end:"她拿着黑色雨伞"},{start:"她拿着黄色雨伞"}).status,"conflict");
  assert.equal(check({end:"女孩穿红色外套"},{start:"女孩穿蓝色外套"}).status,"conflict");
});

test("continuity leaves deliberate edits, uncertain subjects and missing evidence for the creator",async()=>{
  const {run} = await page("completed");
  const state = (end,start) => run("continuityCheck("+JSON.stringify({end})+","+JSON.stringify({start})+").status");
  assert.equal(state("女孩穿红外套","她换上蓝外套"),"review");
  assert.equal(state("女孩左手拿着手机","换手后右手握着手机"),"review");
  assert.equal(state("相机在姐姐手中","相机在妹妹手中"),"review");
  assert.equal(state("两人都穿白衬衫","她穿着黑衬衫"),"review");
  assert.equal(state("她没有拿起钥匙","钥匙在桌上"),"unknown");
  assert.equal(state("女孩站在窗边","门铃响起"),"unknown");
  assert.equal(state("镜头结束","镜头开始"),"unknown");
  assert.equal(state("",""),"unknown");
});

test("continuity: preserve pair drafts, save only once and restore the review without creating jobs",async()=>{
  const {run,ctx,el,requests}=await boardPage();
  const p=run("project");
  p.shots.push("落座");
  p.messages[0].payload.shots=[...p.shots];
  p.continuity={job:null,token:"draft",pairs:{}};
  run("draw()");
  assert.equal(el("continuity").hidden,false);
  await el("continuity").onclick();
  const root=el("desk-body");
  const field=()=>root.querySelector("textarea");
  field().value="站在画面左侧";
  field().oninput();
  await button(root,"有意变化").onclick();
  await button(root,"第 2 镜到第 3 镜").onclick();
  assert.equal(field().value,"");
  await button(root,"第 1 镜到第 2 镜").onclick();
  assert.equal(field().value,"站在画面左侧");
  assert.equal(button(root,"有意变化")["aria-pressed"],"true");
  const sent=[];
  ctx.submit=opts=>{
    const body=JSON.parse(opts.body);
    sent.push(body);
    return ok({continuity:{job:null,token:"saved",pairs:{1:{end:body.end,start:"",decision:body.decision}}}});
  };
  const save=button(root,"保存本处");
  await Promise.all([save.onclick(),save.onclick()]);
  assert.deepEqual(sent,[{job:null,token:"draft",action:"save",left:1,right:2,end:"站在画面左侧",start:"",decision:"intentional"}]);
  assert.equal(save.disabled,true);
  run("dismissDesk()");
  await el("continuity").onclick();
  assert.equal(field().value,"站在画面左侧");
  field().value="改动";
  field().oninput();
  assert.equal(button(root,"有意变化")["aria-pressed"],"false");
  await button(root,"撤销更改").onclick();
  assert.equal(field().value,"站在画面左侧");
  assert.deepEqual(requests.filter(r=>r[1]==="POST"),[["/api/projects/p/continuity","POST"]]);
});

test("continuity: only show active cut, handle missing frames and discard late replies",async()=>{
  const {run,ctx,el,requests}=await reviewPage();
  const p=run("project");
  p.versions[1].director_shots=[{index:2,token:"shot2",action:"向右看"}];
  p.versions[1].mode="rough_cut";
  const film=p.messages.find(m=>m.id===7).payload;
  film.shots=[1,2,3].map(index=>({index,job:"b",title:"段落"+index}));
  film.cuts=[1,2,3].map(shot=>({shot,timeline_start:(shot-1)*3,timeline_end:shot*3}));
  p.continuity={job:"b",token:"film",pairs:{}};
  run("draw()");
  el("switch-board").onclick();
  el("board-track").children[0].onclick();
  let reply,signal;
  ctx.submit=opts=>{signal=opts.signal;return new Promise(resolve=>{reply=resolve;});};
  const first=el("continuity").onclick();
  const root=el("desk-body");
  assert.equal(Array.from(root.querySelectorAll("strong")).filter(t=>t.textContent.includes("本版改动")).length,2);
  const target={job:"b",token:"film",action:"frames",left:2,right:3};
  let sent;
  ctx.submit=opts=>{sent=JSON.parse(opts.body);return {ok:false,status:422,text:async()=>"无剪接帧"};};
  await button(root,"第 2 镜到第 3 镜").onclick();
  assert.deepEqual(sent,target);
  assert.equal(signal.aborted,true);
  const image="data:image/jpeg;base64,";
  const response=n=>ok({before:{time:n-.05,image:image+n+"a"},after:{time:n,image:image+n+"b"},
    brightness_delta:16,color_delta:3,flags:["后镜明显变亮"]});
  ctx.submit=()=>response(6);
  await button(root,"重新读取").onclick();
  reply(response(3));
  await first;
  assert.deepEqual(Array.from(root.querySelectorAll("img"),i=>i.src),[image+"6a",image+"6b"]);
  assert.ok(Array.from(root.querySelectorAll("p")).some(v=>v.textContent?.includes("后镜明显变亮")));
  await button(root,"修改此镜").onclick();
  assert.equal(el("desk").open,false);
  const dialog=run("mediaViewer.dialog");
  assert.equal(dialog.querySelector("video").src,"/b.mp4");
  assert.equal(button(dialog,"第 2 镜").getAttribute("aria-pressed"),"true");
  assert.equal(requests.filter(r=>r[1]==="POST" && r[0]!=="/api/projects/p/continuity").length,0);
});

test("cut controls follow the logical pair and never open details or submit while moving",async()=>{
  const {run,ctx,el,requests}=await reviewPage();
  const p=run("project"), opened=[];
  Object.assign(ctx,{innerWidth:1000,innerHeight:750});
  ctx.window.VECut={open:(...args)=>opened.push(["cut",...args]),close(){}};
  ctx.window.VEBranches={open:(...args)=>opened.push(["branch",...args]),close(){},refresh(){},clear(){}};
  Object.assign(p.versions[1],{mode:"rough_cut",director_shots:[{index:3,token:"T",action:"回头"}]});
  const current=p.messages.find(m=>m.id===7).payload;
  current.shots=[1,2,3].map(index=>({job:"b",index,title:"镜头"+index}));
  current.cuts=current.shots.map(({index})=>({shot:index,timeline_start:(index-1)*4,timeline_end:index*4}));
  p.continuity={job:"b",token:"C",pairs:{}};
  run("draw()");
  el("switch-board").onclick();
  const cards=el("board-track").children, pins=el("splice-pins").children;
  assert.equal(pins.length,2);
  const old=pins.map(x=>x.style.left);
  gesture(el,cards[2],86,105);
  assert.equal(pins[0].style.left,old[0]);
  assert.notEqual(pins[1].style.left,old[1]);
  pins[1].onclick();
  collapsed(el);
  const trigger=target=>target.oncontextmenu({currentTarget:target,clientX:438,clientY:388,
    preventDefault(){},stopPropagation(){}});
  pins[1].getBoundingClientRect=cards[2].getBoundingClientRect=()=>({});
  trigger(pins[1]);
  await button(ctx.document.body,"画面检查").onclick();
  trigger(cards[2]);
  await button(ctx.document.body,"影像分支").onclick();
  assert.deepEqual(opened,[["cut",2],["cut",2,"visual"],["branch","b",3]]);
  collapsed(el);
  cards[2].onclick({detail:0});
  await button(el("shot-info"),"试剪 2 → 3").onclick();
  assert.deepEqual(opened.at(-1),["cut",2]);
  el("switch-board").onclick();
  assert.equal(el("splice-pins").children.length,0);
  pins[1].onclick();
  assert.equal(opened.length,4);
  assert.ok(requests.every(([,method])=>method==="GET"));
});

test("local shot tools bind source and scope, preserve draft, and do not infer absence", async()=>{
  const {run,ctx,dialog,click,input,field,posts}=await directPage();
  const film=run("project.messages.find(m=>m.id===6).payload");
  film.receipt={id:"receipt"};
  film.shots=[{index:1,video:{url:"/take1.mp4"}}];
  film.cuts[0].source_sha256="a".repeat(64);
  const calls=[];
  ctx.submit=opts=>{
    const data=JSON.parse(opts.body);calls.push(data);
    return ok({...data,first:2,last:81,frames:80,source_frames:94,
      source_sha256:film.cuts[0].source_sha256,trims:[],slip:true,finding:"unknown"});
  };
  await click("第 1 镜");await settle();
  assert.equal(calls.length,1);assert.equal(calls[0].action,"diagnose");
  assert.equal(calls[0].job,"a");assert.equal(calls[0].shot,1);
  assert(!button(dialog,"准备修改第 1 镜"));
  assert(!button(dialog,"滑移试剪"),"an inactive version never opens another version's cut");
  input("修改意见","松手再起身。");
  await click("只重剪本镜");await click("取消重剪");
  assert.equal(field("修改意见").value,"松手再起身。");
  const picker=Array.from(dialog.querySelectorAll("select")).find(t=>t["aria-label"]==="原片动作判断");
  picker.value="缺少";picker.onchange();
  assert(!button(dialog,"只重剪本镜"));
  await click("准备修改第 1 镜");
  assert.equal(field("重拍动作（可编辑）").value,"松手再起身。");
  await click("取消");
  assert.equal(field("修改意见").value,"松手再起身。");
  assert.deepEqual(posts(),["/api/projects/p/cut-desk"]);
});

test("production strip opens one matching take, preserves focus on polling, rejects stale buttons",async()=>{
  const {ctx,run,el,requests}=await page();
  ctx.session={...snapshot(),phase:"正在拍摄第 2/3 镜",production:{job:"set-A",total:3,completed:[1]}};
  run("project=session;draw(true)");
  const steps=()=>el("takes").children[1].children;
  const original=steps()[1],before=requests.length;
  original.focus();
  run("project.production.completed=[1,2];drawTakes(project)");
  assert.equal(steps()[1],original);
  assert.equal(original.dataset.state,"已保存");
  assert.equal(ctx.document.activeElement,original);
  original.onclick();
  assert.equal(run("boardState.position"),1);
  run('hideBoard();project.production.job="set-B";drawTakes(project)');
  assert.notEqual(steps()[1],original);
  original.onclick();
  assert.equal(run("boardState"),null);
  run("project.production=null; drawTakes(project)");
  assert.equal(el("takes").hidden,true);
  original.onclick();
  assert.equal(run("boardState"),null);
  assert.equal(requests.length,before);
});

test("double-click and Shift+Enter review the bound shot without moving the canvas or submitting",async()=>{
  const {run,el,ctx,requests,timers}=await reviewPage();
  const p=run("project"),seen=[];
  ctx.window.ShotReview={refresh(){},label:job=>job==="b"?"单镜对照":"",open:(...args)=>seen.push(args)};
  p.versions[1].mode="rough_cut";
  p.messages.find(m=>m.id===7).payload.shots=[1,2,3].map(index=>({
    job:"b",index,title:"第 "+index+" 镜",first_frame:{url:"/b"+index+".jpg"}
  }));
  run("draw()");el("switch-board").onclick();
  const [first,second,third]=el("board-track").children,still=first.querySelector("img");
  Object.assign(still,{naturalWidth:1280,naturalHeight:720});
  still.onload();
  assert.equal(third.style.height,"203px");
  assert.equal(second.dataset.shot,"2");
  assert.equal(second.dataset.watch,"单镜对照");
  assert.equal(second.dataset.ready,"true");
  collapsed(el);
  gesture(el,el("plane"),30,15);
  const transform=el("board-space").style.transform,waits=timers.size;
  gesture(el,second,0,0);
  second.onclick({detail:1});
  assert.equal(el("shot-info").hidden,false);
  assert.equal(seen.length,0);
  second.onclick({detail:2});
  second.ondblclick({});
  assert.equal(seen.length,1);
  assert.equal(seen[0][0],"b");assert.equal(seen[0][1],2);assert.equal(seen[0][2],second);
  assert.equal(timers.size,waits);
  assert.equal(run("boardState.position"),1);
  assert.equal(el("board-space").style.transform,transform);
  third.onkeydown({shiftKey:true,key:"Enter",preventDefault(){}});
  assert.equal(seen.length,2);
  assert.equal(seen[1][1],3);assert.equal(seen[1][2],third);
  second.ondblclick({ctrlKey:true});
  third.ondblclick({target:{closest:()=>true}});
  assert.equal(seen.length,2);
  p.active_version_job="a";
  second.ondblclick({});
  assert.equal(seen.length,2);
  run("hideBoard()");
  second.ondblclick({});
  assert.equal(seen.length,2);
  assert.ok(requests.every(([,method])=>method==="GET"));
});

test("motion contract keeps CSS, script defaults and computed changes together",async()=>{
  const {ctx}=await page();
  const css=fs.readFileSync(path.join(__dirname,"../web/styles.css"),"utf8");
  const prop=key=>css.match(new RegExp("--ve-"+key+":\\s*([^;]+);"))?.[1];
  for(const k of ["hover","icon","pop","morph","panel","card","return","review","intro","out"]){
    assert.match(prop(k)||"",/^\d+ms$/,k);
    assert.equal(ctx.window.VEMotion.ms(k)+"ms",prop(k));
  }
  for(const k of ["ease","shift","exit"]) assert.equal(ctx.window.VEMotion.ease(k),prop(k));
  const window={getComputedStyle:()=>({getPropertyValue:key=>({"--ve-panel":" 285ms ","--ve-pop":"bad","--ve-shift":" linear "}[key]||"")})};
  vm.runInNewContext(source.slice(0,source.indexOf("const el =")), {window,document:{documentElement:{}}});
  assert.equal(window.VEMotion.ms("panel"),285);
  assert.equal(window.VEMotion.ms("pop"),180);
  assert.equal(window.VEMotion.ease("shift"),"linear");
});

test("motion contract keeps empty composer and visible shot in place on focus and selection",async()=>{
  const {el}=await boardPage();
  Object.assign(el("plane"),{clientWidth:800,clientHeight:720});
  el("info-dock").offsetHeight=115;
  el("arrange").onclick();
  const current=()=>el("board-space").style.transform;
  const before=current(),card=el("board-track").children[0];
  card.onclick();
  assert.equal(current(),before);
  el("detail-close").onclick();
  assert.equal(current(),before);
  el("info-dock").offsetHeight=220;
  card.onclick();
  assert.notEqual(current(),before,"a covered shot is still brought into view");
  const revealed=current();
  el("detail-close").onclick();
  assert.equal(current(),revealed);
  const css=fs.readFileSync(path.join(__dirname,"../web/styles.css"),"utf8");
  assert.doesNotMatch(css,/#composer\.writing #prompt\s*\{[^}]*height|#composer:focus-within\s*\{[^}]*transform:/);
});

test("motion contract uses named durations across the workbench styles",()=>{
  const root=path.join(__dirname,"../web");
  const files=fs.readdirSync(root).filter(f=>f.endsWith(".css"));
  const declarations=fs.readFileSync(path.join(root,"styles.css"),"utf8");
  for(const f of files){
    const css=fs.readFileSync(path.join(root,f),"utf8").replace(/\/\*[\s\S]*?\*\//g,"");
    for(const [rule] of css.matchAll(/\b(?:animation|transition)(?:-duration|-delay)?\s*:[^;}]+/g)){
      assert.doesNotMatch(rule,/(?:^|[,\s])[\d.]+m?s\b/,f+" "+rule);
      for(const [,key] of rule.matchAll(/var\((--ve-[a-z-]+)\)/g))
        assert.ok(declarations.includes(key+":"),f+" "+key);
    }
  }
});
