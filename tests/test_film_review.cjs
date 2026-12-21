"use strict";
// Run with node --test tests/test_film_review.cjs. No browser, model or server.
const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const review = require("../web/film-review.js");
const {capture,shortcut,listed,ledger,impactRows} = review;
const job = "job/first";
const film = {job,shots:[1,2,3,4].map(index=>({index,job})),
  cuts:[1,2,3,4].map(shot=>({shot,timeline_start:5*(shot-1),timeline_end:5*shot}))};
const basis = JSON.stringify(["completed",17,3,"other",null]);
const version = {job,number:1,mode:"rough_cut"};
const original = {job,shot:3,time:12.478689,offset:2.478689,text:"碰到杯沿前慢一点"};
const base = {notes:[original],story:{1:{end:{prop:"水杯"}}},intent:"保留光线"};
const receipt = (data, token="first") => ({data,job,token,basis:JSON.parse(basis)});
const valid = () => true;
const settle = () => new Promise(resolve=>setImmediate(resolve));
const row = (key,time) => capture(film,time,key);

test("M G R T C are plain assistant notes on the exact selected cut",()=>{
  for (const [key,label] of Object.entries({M:"修改",G:"保留",R:"重拍",T:"节奏",C:"连续性"})) {
    assert.equal(shortcut({key:key.toLowerCase()}),key);
    assert.deepEqual(row(key,12.25),{job,shot:3,time:12.25,offset:2.25,text:"【看片标记】"+label});
  }
  assert.equal(row("X",5),null);
  assert.equal(row("M",4.999999).shot,1);
  assert.equal(row("M",5).shot,2);
  assert.equal(row("M",0).shot,1);
  assert.equal(row("M",19.999).shot,4);
  for (const t of [20,-1,NaN,Infinity,"2"]) assert.equal(row("G",t),null);
});
test("unbound, overlapping, missing or ambiguous intervals cannot create a note",()=>{
  for (const bad of [
    {job:""},{cuts:[]},{shots:[]},{shots:[{index:1,job:"wrong"}]},
    {cuts:[...film.cuts,{shot:1,timeline_start:23,timeline_end:24}]},
    {shots:[...film.shots,{index:1}]},
    {cuts:[...film.cuts,{shot:2,timeline_start:1,timeline_end:3}]}
  ]) assert.equal(capture({...film,...bad},2,"R"),null);
});
test("letters in edit fields and IME composition are left untouched",()=>{
  for(const e of [
    {ctrlKey:true},{metaKey:true},{altKey:true},{keyCode:229},{repeat:true},
    {isComposing:true},{defaultPrevented:true},{target:{isContentEditable:true}},
    {target:{closest:q=>q.includes("textarea")}}
  ]) assert.equal(shortcut({key:"r",...e}),"");
  assert.equal(shortcut({key:"R",target:{tagName:"VIDEO"}}),"R");
});
test("version list keeps imported comments in chronological order and does not mutate the source",()=>{
  const a = row("T",2), b = row("M",18);
  const notes = [b,{...a,job:"different"},{...b,shot:2},original,a];
  assert.deepEqual(listed(film,notes),[a,original,b]);
  assert.equal(notes[0],b);
});
test("record, then undo one duplicate mark, keeps unrelated review data and job token",async()=>{
  const calls = [];
  const store = ledger({job,basis,live:valid,request:async body=>{
    calls.push(body);
    return receipt(body.payload||base,"t"+calls.length);
  }});
  await store.load();
  assert.deepEqual(calls,[{action:"read",job}]);
  assert.equal(await store.save(null),false);
  assert.equal(await store.save({...original,job:"wrong"}),false);
  await store.save(row("R",5));
  await store.save(row("R",5));
  assert.equal(store.canUndo(),true);
  await store.save(null);
  assert.deepEqual(store.notes(),[original,row("R",5)]);
  await store.save(null);
  assert.equal(store.canUndo(),false);
  assert.deepEqual(calls.at(-1).payload,base);
  assert.deepEqual(calls.slice(1).map(c=>c.token),["t1","t2","t3","t4"]);
  assert.ok(calls.slice(1).every(c=>c.action==="save"&&c.job===job));
  assert.equal(base.notes.length,1);
});
test("write conflicts never retry or remove another client's note",async()=>{
  for (const conflict of [{job:"other"},{token:""},{basis:["other"]},{data:base}]) {
    let sent=0;
    const store=ledger({job,basis,live:valid,request:async body=>{
      sent++;
      return body.action==="read"?receipt(base):{...receipt(body.payload),...conflict};
    }});
    await store.load();
    await assert.rejects(store.save(row("M",5)));
    assert.equal(await store.save(null),false);
    assert.equal(await store.save(row("C",2)),false);
    assert.equal(sent,2);
  }
});
test("stale account or revoked terms and storage limit stop writes",async()=>{
  let live=true,sent=0;
  const store=ledger({job,basis,live:()=>live,request:async()=>{
    sent++;
    return receipt({...base,notes:Array(256).fill(original)});
  }});
  await store.load();
  await assert.rejects(store.save(row("R",5)),/256/);
  live=false;
  assert.equal(await store.save(row("G",2)),false);
  assert.equal(sent,1);
});
const appSource=fs.readFileSync(path.join(__dirname,"../web/app.js"),"utf8");
const start=appSource.indexOf("function veRevisionTools()");
const end=appSource.indexOf("function veRevisionUI(",start);
assert.ok(start>0&&end>start);
const tools=vm.runInNewContext(appSource.slice(start,end)+"\nveRevisionTools()");
const shots=[{index:1,action:"女孩坐下",end:"她举起水杯。"},
  {index:2,action:"看向窗外。"}, {index:3,action:"她放回水杯。"},
  {index:4,action:"她拿起钥匙。"}, {index:5,action:"树影摇晃。"}];
test("affected downstream shots use actual story records and preserve the previous prop",()=>{
  const story={1:{end:{prop:"钥匙",action:"拿起钥匙。"},confirmed:true}};
  const rows=impactRows(shots,1,story,{},tools);
  assert.deepEqual(rows.map(r=>r.index),[2,3,4]);
  assert.deepEqual(rows[0].evidence,[]);
  assert.equal(rows[1].priorOnly,true);
  assert.equal(rows[2].priorOnly,false);
  assert.equal(rows[2].from.from,"本人确认");
  assert.ok(rows[2].evidence.includes("钥匙"));
  assert.ok(rows[2].evidence.includes("拿起"));
  assert.equal(story[1].end.prop,"钥匙");
  assert.deepEqual(impactRows(shots,5,story,{},tools),[]);
});
test("decisions must be reviewed after the evidence changes",()=>{
  const first=impactRows(shots,1,{}, {},tools);
  const second=impactRows(shots,1,{3:{start:{prop:"杯子已经放好"}}},{},tools);
  assert.notEqual(first[1].stamp,second[1].stamp);
});

class Element {
  constructor(tag) {
    this.tagName=tag.toUpperCase();this.handlers={};this.children=[];
    this.classList={add(){},remove(){}};
  }
  append(...nodes){this.children.push(...nodes);}
  replaceChildren(...nodes){this.children=nodes;}
  addEventListener(type,fn,opts){(this.handlers[type]??=[]).push({fn,opts});}
  dispatch(type,data={}){for(const {fn,opts} of this.handlers[type]||[]) if(!opts?.signal?.aborted) fn(data);}
  click(){if(!this.disabled) this.dispatch("click");}
  setAttribute(k,v){this[k]=v;}
  querySelector(){return null;}
  insertBefore(x){this.children.unshift(x);}
  remove(){this.removed=true;}
  focus(){}
}
function fixture() {
  const dialog=new Element("dialog"),shell=new Element("section"),buttons=new Element("div");
  const document=Object.assign(new Element("document"),{createElement:t=>new Element(t),fullscreenEnabled:true});
  shell.requestFullscreen=async()=>{document.fullscreenElement=shell;document.dispatch("fullscreenchange");};
  document.exitFullscreen=async()=>{document.fullscreenElement=null;document.dispatch("fullscreenchange");};
  const player={readyState:1,currentTime:3,pause(){this.paused=true;}};
  const stage={querySelectorAll:()=>[player]};
  const calls=[];
  const p={id:"peach",versions:[version],status:"completed"};
  const env={window:{},document,project:p,AbortController,veBasis:()=>basis,
    canUseDesk:valid,canWrite:valid,
    api:async (path,method,body)=>{
      calls.push({path,method,body});
      return receipt(body.payload||base,"token-"+calls.length);
    }};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../web/film-review.js"),"utf8"),env);
  const mod=env.window.FilmReview;
  const opts={dialog,shell,stage,buttons,current:{data:film,version},kind:"film",valid,locked:()=>false};
  mod.mount(opts);
  return {mod,opts,player,calls,document,dialog,shell,launch:buttons.children[0]};
}
test("version badge tracks the marked player and omits unknown or ambiguous shots",async()=>{
  const {mod,player,calls,dialog,shell,launch}=fixture();
  launch.click();
  await settle();
  const badge=shell.children[0].children[0].children[0];
  assert.equal(badge.textContent,"V1 · 第 1 镜");
  player.currentTime=15;
  shell.dispatch("timeupdate",{target:{}});
  assert.equal(badge.textContent,"V1 · 第 1 镜");
  shell.dispatch("seeking",{target:player});
  assert.equal(badge.textContent,"V1 · 第 4 镜");
  player.currentTime=20;
  shell.dispatch("timeupdate",{target:player});
  assert.equal(badge.textContent,"V1");
  mod.dispose(dialog);
  player.currentTime=3;
  shell.dispatch("timeupdate",{target:player});
  assert.equal(badge.textContent,"V1");
  assert.equal(calls.length,1);
});
test("fullscreen session uses capture time, serializes saves, locates and undoes after exit",async()=>{
  const {mod,player,calls,document,dialog,shell,launch}=fixture();
  assert.equal(calls.length,0);
  launch.click();
  await settle();
  assert.equal(document.fullscreenElement,shell);
  let intercepted=0;
  const keydown=(key,extra={})=>dialog.dispatch("keydown",{key,target:player,
    preventDefault(){intercepted++;},stopPropagation(){},...extra});
  keydown("c",{isComposing:true});
  for (const [i,key] of [..."MGRTC"].entries()){
    player.currentTime=3+i;
    keydown(key);
  }
  await settle();
  assert.equal(intercepted,5);
  assert.equal(calls.length,6);
  assert.ok(calls.every(e=>e.path==="projects/peach/assist"&&e.method==="POST"&&e.body.job===job));
  assert.deepEqual(Array.from(calls.at(-1).body.payload.notes,n=>n.time),[12.478689,3,4,5,6,7]);
  assert.equal(calls.at(-1).body.payload.notes[3].shot,2);
  await document.exitFullscreen();
  const [strip,,list]=shell.children[0].children;
  assert.equal(list.hidden,false);
  assert.equal(list.children.length,6);
  list.children[2].click();
  assert.equal(player.currentTime,5);
  assert.equal(player.paused,true);
  strip.children.find(b=>b.textContent==="撤销标记").click();
  await settle();
  assert.equal(calls.at(-1).body.payload.notes.length,5);
  mod.dispose(dialog);
  keydown("R");
  await settle();
  assert.equal(calls.length,7);
});
test("switching the viewer from a film to a still cancels all shortcuts",async()=>{
  const {mod,opts,calls,dialog,launch}=fixture();
  launch.click();
  await settle();
  mod.mount({...opts,kind:"frame"});
  dialog.dispatch("keydown",{key:"R"});
  await settle();
  assert.equal(calls.length,1);
  assert.equal(launch.removed,true);
});
test("the visible fullscreen exit reveals the version's notes without saving",async()=>{
  const {calls,document,shell,launch}=fixture();
  launch.click();
  await settle();
  const [strip,,list]=shell.children[0].children;
  strip.children.find(b=>b.textContent==="退出看标记").click();
  await settle();
  assert.equal(document.fullscreenElement,null);
  assert.equal(list.hidden,false);
  assert.equal(list.children.length,1);
  assert.deepEqual(calls.map(c=>c.body.action),["read"]);
});
