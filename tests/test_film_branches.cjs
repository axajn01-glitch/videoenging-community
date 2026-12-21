"use strict";
const test = require("node:test"), assert = require("node:assert/strict"), vm = require("node:vm");
const source = require("node:fs").readFileSync(require.resolve("../web/film-branches.js"),"utf8");

// Exercise the actual dialog callbacks against the workbench's existing contracts.
class Element {
  constructor(tag,text,cls) {
    this.tag=tag; this.textContent=text; this.className=cls;
    this.children=[]; this.attrs={}; this.style={}; this.dataset={};
  }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children=items; }
  setAttribute(name,value) { this.attrs[name]=value; }
  all() { return [this,...this.children.flatMap(c=>c.all())]; }
  querySelector(tag) { return this.all().find(c=>c.tag===tag); }
  items(cls) { return this.all().filter(c=>c.className==="fb-"+cls); }
  get(label) {
    const el=this.all().find(c=>c.attrs["aria-label"]===label) || this.all().find(c=>c.textContent===label);
    assert.ok(el,"Missing "+label);
    return el;
  }
  input(text) { this.value=text; this.oninput(); }
  click() { assert.ok(!this.disabled && !this.hidden); return this.onclick(); }
  focus() {}
}

function fixture() {
  const root=new Element("div"), dialog=new Element("dialog"), calls=[], viewers=[], errors=[];
  const versions=[null,"A","A","B","missing"].map((source_job,i)=>{
    const job="ABCDE"[i];
    return {
      job,source_job,mode:"rough_cut",number:i+1,active:job==="B",music_mix:job==="D",
      changed_indices:i?[2]:[],video_sha256:"v-"+job,
      director_shots:[1,2].map(index=>({index,action:"动作 "+job+index,token:job+index}))
    };
  });
  const messages=versions.map(v=>({
    kind:"video",payload:{job:v.job,candidate:!!v.source_job,video:{
      id:v.job,url:"/api/projects/p/assets/"+v.job,sha256:v.video_sha256
    },cuts:[{shot:1,timeline_start:0,timeline_end:1.2},{shot:2,timeline_start:1.2,timeline_end:5}]}
  }));
  const project={id:"p",active_version_job:"B",messages,versions,status:"completed"};
  const ctx={
    window:{},document:{querySelectorAll:()=>[]},crypto:require("node:crypto"),AbortController,setTimeout,clearTimeout,
    user:"u",switching:0,sending:false,project,el:()=>dialog,
    node:(...args)=>new Element(...args),
    action:(text,onclick,cls)=>Object.assign(new Element("button",text,cls),{onclick}),
    canWrite:()=>!ctx.sending && ctx.project.status!=="rendering",canUseDesk:()=>!!ctx.project,
    filmCut:(film,index)=>film.cuts.find(c=>c.shot===index),
    veBasis:p=>JSON.stringify([p.status,p.messages.length,p.active_version_job]),
    desk(title,panel) {
      ctx.window.VEBranches.close();
      root.replaceChildren();
      dialog.dataset.panel=panel;
      dialog.open=true;
      return root;
    },
    dismissDesk() {
      ctx.window.VEBranches.close();
      root.replaceChildren();
      dialog.open=false;
    },
    releaseMedia(el) { for (const c of el.all()) if (c.tag==="video") c.released=true; },
    openViewer:(...args)=>viewers.push(args),error:msg=>errors.push(msg),
    api:(path,method,data,signal)=>{
      calls.push({path,method,data:JSON.parse(JSON.stringify(data)),signal});
      return ctx.result();
    },
    result:()=>({suggestion:"建议 "+calls.length}),poll:async()=>{},draw() {}
  };
  vm.runInNewContext(source,ctx);
  const api=ctx.window.VEBranches;
  return {root,dialog,ctx,api,project,calls,viewers,errors};
}

test("tree follows the actual source jobs, seeks the chosen shot and opens the existing viewer",()=>{
  const {api,root,viewers,calls,dialog,project}=fixture();
  Object.assign(project.versions[3],{targeted_retake:true,change_note:"她停下脚步。"});
  project.versions.reverse();
  api.open("A",2);
  const nav=root.items("version");
  assert.deepEqual(nav.map(b=>b.children[0].children[0].textContent),
    ["第 1 版","第 2 版","第 4 版","第 3 版","第 5 版"]);
  assert.equal(nav[2].items("take")[0].textContent,"她停下脚步。");
  assert.match(nav[4].children[1].textContent,/来源不可用/);
  assert.equal(nav[2].style.marginInlineStart,"26px");
  const clip=root.querySelector("video");
  assert.equal(clip.src,"/api/projects/p/assets/A");
  clip.duration=5; clip.onloadedmetadata();
  assert.equal(clip.currentTime,1.2);
  nav[2].click();
  assert.ok(clip.released);
  assert.equal(root.querySelector("video").src,"/api/projects/p/assets/D");
  assert.match(root.items("warning")[0].textContent,/配乐不会继承/);
  root.get("对比来源版").click();
  assert.equal(dialog.open,false);
  assert.deepEqual(viewers,[["film","D",null,"",true,2]]);
  api.open("C",1);
  root.get("看片与采用").click();
  assert.deepEqual(viewers[1],["film","C",null,"",false,1]);
  assert.equal(project.active_version_job,"B");
  assert.equal(calls.length,0);
});

test("four directions keep separate drafts and only the reviewed one submits to its exact candidate",async()=>{
  const {api,root,calls,project,dialog}=fixture();
  api.open("D",2);
  for (const [i,pick] of root.items("option").entries()) {
    pick.click();
    await root.get("AI 写建议").click();
    assert.equal(root.get("候选动作").value,"建议 "+(i+1));
  }
  assert.equal(new Set(calls.map(c=>c.data.text)).size,4);
  assert.ok(calls.every(c=>c.path==="projects/p/director" && c.method==="POST" &&
    c.data.shot===2 && c.data.token==="D2" && c.data.job==="D"));
  root.items("option")[2].click();
  root.get("核对重拍范围").click();
  assert.ok(root.items("version").every(b=>b.disabled));
  root.get("返回修改").click();
  root.get("候选动作").input("相机缓慢跟随，女孩转身。");
  root.get("核对重拍范围").click();
  assert.equal(calls.length,4);
  const submit=root.get("确认重拍第 2 镜");
  const first=submit.click();
  await submit.onclick();
  await first;
  assert.equal(calls.length,5);
  assert.equal(calls[4].path,"projects/p/messages");
  assert.match(calls[4].data.request_id,/^[\w-]+$/);
  assert.deepEqual(calls[4].data.director,{job:"D",shot:2,token:"D2"});
  assert.equal(calls[4].data.text,"相机缓慢跟随，女孩转身。");
  assert.equal(project.active_version_job,"B");
  assert.equal(dialog.open,false);
});

test("lost acknowledgement reuses the submission id after reopen",async()=>{
  const {api,ctx,calls,root}=fixture();
  api.open("A",1);
  root.get("候选动作").input("看向远方。");
  root.get("核对重拍范围").click();
  ctx.result=()=>{throw new TypeError("offline");};
  await root.get("确认重拍第 1 镜").click();
  assert.match(root.items("notice")[0].textContent,/回执/);
  api.open("A",1);
  root.get("核对重拍范围").click();
  ctx.result=()=>({id:"p"});
  await root.get("确认重拍第 1 镜").click();
  assert.equal(calls.length,2);
  assert.deepEqual(calls[0].data,calls[1].data);
});

test("cancelling, leaving and changing projects discard late suggestions",async()=>{
  for (const action of ["cancel","leave","switch"]) {
    const {api,ctx,root,calls}=fixture();
    let resolve;
    ctx.result=()=>new Promise(r=>{resolve=r;});
    api.open("A",1);
    const wait=root.get("AI 写建议").click();
    if (action==="cancel") root.get("停止等待").click();
    if (action==="leave") ctx.dismissDesk();
    if (action==="switch") { ctx.switching++; api.refresh(); }
    assert.equal(calls[0].signal.aborted,true);
    resolve({suggestion:"旧建议"});
    await wait;
    api.open("A",1);
    assert.equal(root.get("候选动作").value,"");
    assert.equal(calls.length,1);
  }
});

test("drafts are scoped to version and shot, cleared on sign out and cannot submit stale tokens",async()=>{
  const {api,ctx,root,calls,project,dialog}=fixture();
  api.open("A",2);
  root.get("候选动作").input("动作 A2");
  assert.ok(root.get("核对重拍范围").disabled);
  root.get("候选动作").input("新想法");
  const select=root.get("分支镜头");
  select.value="1"; select.onchange();
  assert.equal(root.get("候选动作").value,"");
  root.items("version")[1].click();
  assert.equal(root.get("候选动作").value,"");
  api.open("A",2);
  assert.equal(root.get("候选动作").value,"新想法");
  root.get("核对重拍范围").click();
  const stale=root.get("确认重拍第 2 镜");
  project.versions[0].director_shots[1].token="other";
  await stale.onclick();
  api.refresh();
  assert.equal(dialog.open,false);
  assert.equal(calls.length,0);
  api.open("A",2);
  assert.match(root.items("notice")[0].textContent,/重新核对/);
  api.clear(); ctx.user="new"; api.open("A",2);
  assert.equal(root.get("候选动作").value,"");
});

test("unverified media is omitted, legacy films are playable and a busy project cannot submit",()=>{
  const {api,root,project,errors,calls}=fixture();
  project.messages[0].payload.video.url="/api/projects/other/assets/A";
  project.messages[1].payload.video.sha256="changed";
  project.versions[2].director_shots=[];
  for (const job of ["A","B","C"]) api.open(job,1);
  assert.equal(errors.length,3);
  project.status="rendering";
  api.open("D",1);
  assert.ok(root.get("AI 写建议").disabled);
  root.get("候选动作").input("看看远方。");
  assert.ok(root.get("核对重拍范围").disabled);
  assert.equal(root.items("version").length,3);
  root.items("version")[0].click();
  assert.ok(root.get("只能看片"));
  assert.equal(root.querySelector("textarea"),undefined);
  assert.equal(calls.length,0);
});
