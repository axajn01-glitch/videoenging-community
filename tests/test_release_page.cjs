// Run with node tests/test_release_page.cjs. No browser, server, files written or GPU.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");
const source = fs.readFileSync(path.join(__dirname, "../web/app.js"), "utf8");

const running = {version:"A", manifest:"a".repeat(64), channel:"stable"};
const required = {version:"B", manifest:"b".repeat(64), channel:"stable"};
const state = {managed:true, current:false, running, required, workspace_id:"1".repeat(32),
  workspace_location:"d".repeat(64), code:"RELEASE_MISMATCH"};
const draft = "改第 2 镜，其他镜头沿用。";
const success = body => ({ok:true, json:async () => body});
const mismatch = data => ({ok:false, status:409, headers:{get:() => "application/json"},
  text:async () => JSON.stringify({...state,...data})});

async function page(initial=state, hash="#project") {
  const elements = new Map(), calls=[];
  function el(id) {
    if (!elements.has(id)) elements.set(id, {addEventListener(){},value:""});
    return elements.get(id);
  }
  const context = vm.createContext({
    document:{getElementById:el}, window:{addEventListener(){},confirm(){return true;}},
    location:{hash, search:"", origin:"http://127.0.0.1:8181", pathname:"/",
      assign(url){ this.target = url; }},
    File:class {}, ResizeObserver:class {observe(){}}, URL, URLSearchParams, AbortController, setTimeout, clearTimeout,
    fetch:async (url, options) => {
      calls.push({url,options});
      if (calls.length===1) return success(initial);
      return context.answer(url);
    },
  });
  const run = code => vm.runInContext(code, context);
  run(source);
  await new Promise(resolve => setImmediate(resolve));
  return {context, calls, el, run};
}

test("managed messages and reference uploads carry page identity and location", async () => {
  const {context,run,calls} = await page();
  context.answer=()=>success({});
  await run('api("projects/p/messages","POST",{text:"试用"})');
  await run('api("projects/p/reference","POST",new File())');
  for (const {options} of calls.slice(1)) {
    assert.equal(options.headers["X-Videoengine-Page"], running.manifest);
    assert.equal(options.headers["X-Videoengine-Workspace"], state.workspace_id);
    assert.equal(options.headers["X-Videoengine-Location"], state.workspace_location);
  }
});

test("version conflict retains the draft, transfers it only after a click and never resubmits", async () => {
  const {context,run,el,calls} = await page();
  el("prompt").value=draft;
  context.answer=()=>mismatch({});
  await assert.rejects(run('api("projects/p/messages","POST",{text:el("prompt").value})'),/尚未提交/);
  assert.equal(el("prompt").value,draft);
  assert.equal(el("open-release").disabled,false);
  assert.equal(context.location.target,undefined);
  context.answer=()=>success({url:"http://127.0.0.1:8199/",manifest:required.manifest,workspace_id:state.workspace_id});
  await el("open-release").onclick();
  const args=new URLSearchParams(context.location.target.hash.slice(1));
  assert.equal(args.get("draft"),draft);
  assert.equal(args.get("location"),state.workspace_location);
  assert.equal(args.get("project"),"project");
  assert.equal(args.get("ve-target"),required.manifest);
  assert.deepEqual(calls.map(x=>x.url),["/api/release","/api/projects/p/messages","/api/release/open"]);
  assert.ok(!calls[2].options.body.includes(draft));
});

test("wrong workspace or a clone with the same ID disables transfer", async () => {
  for (const data of [{workspace_id:"other"},{workspace_location:"other"}]) {
    const {context,run,el} = await page();
    el("prompt").value=draft;
    context.answer=()=>mismatch(data);
    await assert.rejects(run('api("projects","POST",{})'),/尚未提交/);
    assert.equal(el("prompt").value,draft);
    assert.equal(el("open-release").disabled,true);
    assert.equal(run("handoff"),null);
    assert.equal(context.location.target,undefined);
  }
});

test("a wrong destination retains the draft and never opens a project", async () => {
  const args = new URLSearchParams({"ve-target":running.manifest,workspace:state.workspace_id,
    location:"wrong",project:"project",draft});
  const {el,calls} = await page({...state,current:true},"#"+args);
  assert.equal(el("prompt").value,draft);
  assert.match(el("error").textContent,/交接记录不一致/);
  assert.equal(calls.length,1);
});

async function exportPage() {
  const {context,run,calls} = await page({...state, current:true});
  const writes = [];
  context.navigator = {clipboard:{writeText:async text => writes.push(text)}};
  context.document.createElement = tag => ({
    tag, children:[], dataset:{},
    append(...items) { this.children.push(...items); },
    setAttribute(key,value) { this[key] = value; },
    removeAttribute(key) { delete this[key]; },
    hasAttribute(key) { return key in this; },
    querySelectorAll(type) {
      return this.children.flatMap(c => [...(c.tag===type ? [c] : []), ...c.querySelectorAll(type)]);
    },
    select() { this.selected = true; },
  });
  run('termsAccepted=true; project = {id:"p1",active_version_job:"other"}');
  const original = calls.length;
  const render = () => run(`renderMsg({role:"assistant",kind:"export",id:7,text:"导出完成",payload:{
    export_receipt:{film_version:2},
    job:"j1", video:{name:"movie.mp4",url:"/movie"},cover:{name:"cover.jpg",url:"/cover"},
    title_file:{name:"title.txt",url:"/title"}}})`);
  const card = render();
  const panel = card.querySelectorAll("details")[0];
  const button = label => card.querySelectorAll("button").find(b => b.textContent===label);
  const expand = () => { panel.open = true; return panel.ontoggle(); };
  const status = panel.querySelectorAll("p").find(p => p.role==="status");
  return {context,run,calls,original,card,panel,button,expand,status,writes,render};
}

test("an export allows a single, explicit browser request and retains all local downloads on failure", async () => {
  const {context,run,calls,original,card,button:find} = await exportPage();
  const [, , links, center] = card.children;
  const button = find("打开抖音创作者中心"), status = center.children.at(-1);
  assert.deepEqual(links.children.map(a => a.download), ["movie.mp4", "cover.jpg", "title.txt"]);
  assert.equal(button.textContent, "打开抖音创作者中心");
  assert.equal(status.role, "status");
  assert.equal(calls.length, original);
  context.answer = () => success({dispatched:true});
  await Promise.all([button.onclick(), button.onclick()]);
  assert.equal(calls.length, original + 1);
  const {url,options} = calls.at(-1);
  assert.equal(url, "/api/projects/p1/exports/7/open-douyin");
  assert.equal(options.method, "POST");
  assert.equal(options.body, undefined);
  assert.equal(options.headers["X-Videoengine-Page"], running.manifest);
  assert.equal(options.headers["X-Videoengine-Workspace"], state.workspace_id);
  assert.match(status.textContent, /已请求默认浏览器/);
  context.answer = () => ({ok:false, status:503, text:async () => "无法启动默认浏览器。"});
  await button.onclick();
  assert.match(status.textContent, /无法启动默认浏览器/);
  assert.ok(status.textContent.includes("https://creator.douyin.com/"));
  assert.equal(button.disabled, false);
  assert.deepEqual(links.children.map(a => a.href), ["/movie", "/cover", "/title"]);
  const errorCard = run('renderMsg({role:"assistant",kind:"error",text:"无法导出",payload:{}})');
  assert.equal(errorCard.children.length, 2);
});

const publication = {
  version:2, job:"j1", title:"影片标题", description:"海边小憩", topics:"#海边", folder:"Z:/p1",
  paths:{video:"Z:/p1/a.mp4",cover:"Z:/p1/b.jpg",title_file:"Z:/p1/c.txt"},copied:false,
  media:{format:"MP4",width:480,height:640,duration:10,audio_tracks:1,video_codec:"h264",
    audio_codec:"aac",bytes:1048576,warnings:[]},
};
test("panel reads the explicitly exported cut, edits locally and only saves on request", async () => {
  const {context,button,calls,original,expand,writes,panel,render,run} = await exportPage();
  context.answer=()=>success(publication);
  await expand();
  assert.deepEqual(calls.slice(original).map(c=>c.url),["/api/projects/p1/exports/7/assist"]);
  assert.ok(panel.querySelectorAll("p").some(p=>/MP4.*H264.*480 × 640.*10 秒.*AAC.*1 条音轨/.test(p.textContent)));
  assert.equal(panel.querySelectorAll("div").find(d=>d.className==="publication-paths").textContent,
    Object.values(publication.paths).join("\n"));
  const [desc,tags]=panel.querySelectorAll("textarea");
  assert.equal(desc.value,"【AI 生成】"+publication.description);
  assert.equal(tags.value,publication.topics);
  desc.value="我的简介"; desc.oninput();
  tags.value="#新话题"; tags.oninput();
  for (const name of ["复制简介","复制话题","复制视频路径","复制封面路径","复制标题"]) await button(name).onclick();
  assert.deepEqual(writes,["【AI 生成】我的简介","#新话题",publication.paths.video,publication.paths.cover,publication.title]);
  assert.deepEqual(calls.slice(original+1).map(c=>c.url.split("/").pop()),Array(5).fill("paths"));
  context.answer=()=>success({...publication, copied:true, folder:"Z:/copy"});
  await button("另存发布素材").onclick();
  assert.match(calls.at(-1).url,/\/save-copy$/);
  assert.equal(button("另存发布素材").hidden,true);
  assert.equal(desc.value,"我的简介");
  for (const [profile,expected] of [["", "#新话题"],["other",publication.topics]]) {
    run("user="+JSON.stringify(profile));
    const reopened=render().querySelectorAll("details")[0];
    reopened.open=true;
    await reopened.ontoggle();
    assert.equal(reopened.querySelectorAll("textarea")[1].value,expected);
  }
  assert.ok(calls.slice(original).every(c=>!c.options.body && c.options.method==="POST"));
});

test("folder and submission actions send only the local export ID, no paths or drafts", async () => {
  const {context,calls,button,card,original,expand}=await exportPage();
  context.answer=()=>success(publication);
  await expand();
  context.answer=()=>success({dispatched:true,target:"upload"});
  await button("打开导出文件夹").onclick();
  await button("打开抖音投稿页").onclick();
  const status=card.children.at(-1).children.at(-1);
  assert.match(status.textContent,/请求默认浏览器打开抖音视频投稿页/);
  context.answer=()=>success({dispatched:true,target:"creator"});
  await button("打开抖音投稿页").onclick();
  assert.match(status.textContent,/请求默认浏览器打开抖音创作者中心/);
  assert.ok(card.querySelectorAll("p").some(p=>p.textContent.includes("声明 AI")));
  assert.deepEqual(calls.slice(original).map(c=>c.url),["assist","open-folder","open-upload","open-upload"]
    .map(route=>"/api/projects/p1/exports/7/"+route));
  assert.ok(calls.slice(original).every(c=>c.options.body===undefined && c.options.headers["X-Videoengine-Page"]===running.manifest));
});

test("missing files, stale versions and unavailable clipboard never copy an unchecked path",async()=>{
  const {context,button,expand,status,writes,panel}=await exportPage();
  context.answer=()=>success({...publication,media:null,media_error:"缺少探测工具"});
  await expand();
  assert.ok(panel.querySelectorAll("p").some(p=>p.textContent==="缺少探测工具"));
  const body=panel.children[1];
  const draft=panel.querySelectorAll("textarea")[0];
  draft.value="保留本地修改"; draft.oninput();
  context.answer=()=>({ok:false,status:404,text:async()=>"文件缺失"});
  await button("复制视频路径").onclick();
  assert.match(status.textContent,/文件缺失/);
  assert.equal(body.hidden,true);
  context.answer=()=>success({...publication,version:1});
  await button("重新检查").onclick();
  assert.match(status.textContent,/版本不符/);
  assert.equal(body.hidden,true);
  context.answer=()=>success(publication);
  await button("重新检查").onclick();
  assert.equal(body.hidden,false);
  assert.equal(draft.value,"保留本地修改");
  context.navigator.clipboard=undefined;
  await button("复制视频路径").onclick();
  const manual=status.children[0];
  assert.equal(manual.value,publication.paths.video);
  assert.equal(manual.selected,true);
  assert.deepEqual(writes,[]);
});

test("offline browser failure keeps the local draft, title can be selected manually when clipboard access is denied",async()=>{
  const {context,button,expand,card,panel,status,run}=await exportPage();
  context.answer=()=>success(publication);
  await expand();
  context.answer=()=>{ throw new TypeError("Failed to fetch"); };
  await button("打开抖音投稿页").onclick();
  assert.match(card.children.at(-1).children.at(-1).textContent,/creator\.douyin\.com/);
  assert.equal(panel.querySelectorAll("textarea")[0].value,"【AI 生成】"+publication.description);
  context.answer=()=>success(publication);
  context.navigator.clipboard.writeText=async()=>{ throw Error("NotAllowedError"); };
  await button("复制标题").onclick();
  assert.equal(status.children[0].value,publication.title);
  assert.ok(status.children[0].selected && status.children[0].readOnly);
  const preview=run('publicationTools("p1",8,{job:"j2",video:{}})');
  assert.deepEqual(preview.querySelectorAll("button").map(b=>b.textContent),["打开抖音创作者中心"]);
});

test("publication drafts stay local and cannot be copied after the source changes",async()=>{
  for(const name of ["复制简介","复制话题"]){
    const {context,button,expand,panel,writes,calls}=await exportPage();
    context.answer=()=>success({...publication,media:{...publication.media,ai_disclosure:true}});
    await expand();
    assert(panel.querySelectorAll("p").some(n=>/已写入 AI 声明/.test(n.textContent)));
    for (const field of panel.querySelectorAll("textarea")){field.value="仅在本机";field.oninput()}
    context.answer=()=>({ok:false,status:409,text:async()=>"原件已改变"});
    await button(name).onclick();
    assert.equal(calls.at(-1).options.body,undefined);
    assert.match(calls.at(-1).url,/\/paths$/);
    assert.deepEqual(writes,[]);
    assert.equal(panel.children[1].hidden,true);
    context.answer=()=>success({...publication,media:{...publication.media,ai_disclosure:false}});
    await button("重新检查").onclick();
    assert(panel.querySelectorAll("p").some(n=>/未检出 AI 声明/.test(n.textContent)));
    assert.equal(panel.querySelectorAll("textarea")[0].value,"仅在本机");
    context.answer=()=>success({...publication,job:"different"});
    await button(name).onclick();
    assert.deepEqual(writes,[]);
  }
});

for (const name of ["复制封面路径","复制简介","复制话题"]) test("late export checks cannot overwrite the clipboard after a project change: "+name,async()=>{
  const {context,button,expand,run,writes,calls}=await exportPage();
  context.answer=()=>success(publication);
  await expand();
  let finish;
  context.answer=()=>new Promise(resolve=>{ finish=resolve; });
  const pending=button(name).onclick();
  await new Promise(resolve=>setImmediate(resolve));
  const signal=calls.at(-1).options.signal;
  run("nav=()=>{}; stopPolling=()=>{}; projectRead=async()=>{}; openProject('p2')");
  assert.equal(signal.aborted,true);
  finish(success(publication));
  await pending;
  assert.deepEqual(writes,[]);
  assert.equal(run("publicationRequest"),null);
});

test("film buttons request the displayed version even when another version is active", async () => {
  const {context,run} = await page();
  context.document.createElement = tag => ({
    tag, children:[], dataset:{}, addEventListener(){}, setAttribute(){},
    append(...items) { this.children.push(...items); },
  });
  run('project = {id:"p1", status:"completed", versions:[{job:"old",number:1,active:false},{job:"current",number:2,active:true}]}');
  const submissions = [];
  context.submit = command => submissions.push(command);
  run("send = submit");
  const card = run(`renderMsg({role:"assistant",kind:"video",id:5,text:"旧版",payload:{
    job:"old", title:"旧版",video:{url:"/first"},cover:{url:"/poster"},shots:[]}})`);
  const buttons = card.children.filter(item => item.tag === "button");
  assert.deepEqual(buttons.map(b => b.textContent), ["采用第 1 版", "导出第 1 版"]);
  for (const b of buttons) await b.onclick();
  assert.deepEqual(submissions, ["采用第1版成片", "导出第 1 版"]);
});

test("opening public pages needs explicit disclosure each time and never transfers the text", async () => {
  const {context,calls,button,expand,original,writes,panel}=await exportPage();
  let questions=[];
  context.window.confirm=prompt=>{questions.push(prompt);return false;};
  for(const label of ["打开抖音创作者中心","打开抖音投稿页"]) await button(label).onclick();
  assert.equal(questions.length,2);
  assert.ok(questions.every(q=>/授权.*欧盟.*AI 生成/.test(q)));
  assert.equal(calls.length,original);
  context.answer=()=>success(publication);
  await expand();
  assert.equal(calls.at(-1).options.headers["X-Videoengine-Disclosure"],undefined);
  await button("复制简介").onclick();
  assert.equal(writes[0],"【AI 生成】海边小憩");
  const desc=panel.querySelectorAll("textarea")[0];
  desc.value="重写的说明";
  await button("复制简介").onclick();
  assert.equal(writes[1],"【AI 生成】重写的说明");
  assert.equal(desc.value,"重写的说明");
  context.answer=()=>success({dispatched:true});
  context.window.confirm=()=>true;
  for(const label of ["打开抖音创作者中心","打开抖音投稿页"]) {
    await button(label).onclick();
    const {options}=calls.at(-1);
    assert.equal(options.headers["X-Videoengine-Disclosure"],"ai-rights-territory-confirmed");
    assert.equal(options.body,undefined);
  }
});

// Use the same event handlers as the workbench, without opening the real OS file picker or a browser.
async function workbench() {
  const {context,run,el,calls} = await page();
  const created = tag => ({
    tag,children:[],dataset:{},style:{},hidden:false,classList:{toggle(){}},
    contains(node){return this===node||this.children.some(c=>c.contains(node));},
    querySelectorAll(tag){return this.children.flatMap(c=>[...(c.tag===tag?[c]:[]),...c.querySelectorAll(tag)]);},
    querySelector(tag){return this.querySelectorAll(tag)[0]||null;},
    append(...items){this.children.push(...items);},
    replaceChildren(...items){this.children=items;},
    setAttribute(k,v){this[k]=v;},addEventListener(k,f){this["on"+k]=f;},
    showModal(){this.open=true;},close(){this.open=false;},focus(){this.focused=true;},
    click(){return this.onclick();},
  });
  context.document.createElement=created;
  for (const name of ["desk","desk-body","desk-title","projects","search","shell","terms-panel",
    "menu-button","scrim","prompt","attach","starters","software","preferences-open","wave"]) {
    Object.assign(el(name),created("div"));
  }
  el("search").value="";
  el("terms-panel").hidden=true;
  const commands=[];
  context.submit=text=>commands.push(text);
  run(`send=submit; termsAccepted=true; user="u1"; project={id:"p",title:"作品",status:"completed",
    preferences:{project:{},defaults:{sound:"无声"},effective:{sound:"无声"},muted:["aspect_ratio"]},
    messages:[1,2].map(n=>({kind:"video",id:n,payload:{job:"j"+n,title:"片"+n,video:{url:"/"+n}}})),
    versions:[{number:1,job:"j1",active:true},{number:2,job:"j2"}]}`);
  const children=n=>[n,...n.children.flatMap(children)];
  const buttons=()=>children(el("desk-body")).filter(n=>n.tag==="button");
  const click=t=>buttons().find(b=>b.textContent===t).onclick();
  return {context,run,el,calls,commands,buttons,click};
}

test("preferences distinguish project and personal scope, confirm erasure, and block while busy", async () => {
  const {context,run,commands,buttons,click}=await workbench();
  const requests=[];
  context.creativeApi=async(path,method,body)=>{
    assert.equal(path,"projects/p/assist");
    assert.equal(method,"POST");
    requests.push(structuredClone(body));
    return {token:"t",basis:[run("project.status"),null,2,null,null],job:null,data:{},
      prefs:run("project.preferences"),caps:{models:[]},memory:{values:{},hints:[]}};
  };
  await run("api=creativeApi;updateWorkbench=()=>{};openPreferences('sound')");
  await click("环境声");
  await click("个人默认");
  await click("环境声");
  await click("恢复画幅提醒");
  await click("忘掉画幅偏好");
  assert.ok(buttons().find(b=>b.textContent==="应用更改").disabled);
  await click("保留");
  await click("忘掉画幅偏好");
  await click("确认忘掉");
  assert.equal(requests.length,1);
  await click("应用更改");
  assert.deepEqual(requests[1],{action:"settings",token:"t",payload:{
    project:{sound:"环境声"},defaults:{sound:"环境声"},muted:[],forget:["aspect_ratio"],models:{}}});
  await run("project.status='rendering';openPreferences()");
  assert.ok(buttons().find(b=>b.textContent==="竖屏 3:4").disabled);
  await click("竖屏 3:4");
  await click("应用更改");
  assert.deepEqual(requests.map(r=>r.action),["read","settings","read"]);
  assert.deepEqual(commands,[]);
});

test("opening export does not submit, and selection stays bound to the specified film",async()=>{
  const {run,calls,commands,click,buttons}=await workbench();
  const before=calls.length;
  run("openExports()");
  assert.ok(buttons().some(b=>b.textContent==="导出第 1 版"));
  await click("第 2 版");
  assert.equal(calls.length,before);
  assert.deepEqual(commands,[]);
  await click("导出第 2 版");
  assert.deepEqual(commands,["导出第 2 版"]);
  assert.equal(run("project.versions[0].active"),true);
});

test("shortcuts and local search respect composition, modal, and agreement state",async()=>{
  const {context,run,commands,el}=await workbench();
  let modal=false;
  const handlers={};
  Object.assign(context.document,{querySelectorAll:()=>[],querySelector:()=>modal,
    addEventListener(name,fn){handlers[name]=fn;}});
  run("wireWorkbench();drawList([{id:'p',title:'海边'},{id:'q',title:'车站',active_version:3}])");
  el("search").value="车";
  el("search").oninput();
  assert.equal(el("projects").children.length,1);
  assert.equal(el("projects").children[0].title,"车站");
  const event={code:"KeyK",key:"k",ctrlKey:true,preventDefault(){}};
  handlers.keydown({...event,isComposing:true});
  assert.ok(!el("desk").open);
  modal=true;
  handlers.keydown(event);
  assert.ok(!el("desk").open);
  modal=false;
  handlers.keydown(event);
  assert.ok(el("desk").open);
  run("dismissDesk();termsAccepted=false");
  handlers.keydown(event);
  assert.ok(!el("desk").open);
  assert.deepEqual(commands,[]);
});

test("a late conflict cannot move the previous user's command into another project", async () => {
  const {context,run,el} = await page();
  let reply;
  context.answer = () => new Promise(resolve => { reply = resolve; });
  const pending = run('api("projects/p/messages","POST",{text:"旧草稿"})');
  run('++switching; user="new"; project={id:"next"}; handoff=null');
  el("release-handoff").hidden = true;
  reply(mismatch({}));
  await assert.rejects(pending, /尚未提交/);
  assert.equal(run("handoff"),null);
  assert.equal(el("release-handoff").hidden,true);
});

test("pending release launch ignores navigation and replacement of the original handoff", async () => {
  for (const change of ['++switching; project={id:"next"}; handoff=null', 'showHandoff(pageRelease,"新指令")']) {
    const {context,run,el} = await page();
    let reply;
    context.answer = () => new Promise(resolve => { reply = resolve; });
    const pending = el("open-release").onclick();
    run(change);
    el("prompt").value = "新的输入";
    reply(success({url:"http://127.0.0.1:8199/",manifest:required.manifest,workspace_id:state.workspace_id}));
    await pending;
    assert.equal(context.location.target,undefined);
    assert.equal(el("prompt").value,"新的输入");
  }
});

test("a delayed release selection cannot reopen a handoff after leaving the project", async () => {
  const {context,run,el} = await page();
  context.history = {replaceState(){}};
  context.location.href = "http://127.0.0.1:8181/#project";
  let reply;
  context.answer = () => new Promise(resolve => { reply = resolve; });
  const pending = el("release-choice").onchange({target:{value:required.manifest}});
  run('++switching; project={id:"next"}; handoff=null');
  el("release-handoff").hidden = true;
  reply(success(state));
  await pending;
  assert.equal(run("handoff"),null);
  assert.equal(el("release-handoff").hidden,true);
});
