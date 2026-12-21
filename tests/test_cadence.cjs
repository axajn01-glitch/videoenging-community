"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {recorder, retime, report, scopeOf, attach, resources} = require("../web/cadence.js");
const D = require("../web/draft-core.js");
const {timeline} = require("../web/draft-board.js");
const source = fs.readFileSync(path.join(__dirname,"../web/app.js"), "utf8");
const estimate = vm.runInNewContext(source.slice(source.indexOf("function veParamEstimate("),
  source.indexOf("function veParamHints(")) + "\nveParamEstimate;");
const shots = () => D.seed(["走出巷口","推门","落座","抬手","喝茶"]);
const stamps = [0,3000,5000,6000,7000,11000];
const durations = [3000,2000,1000,1000,4000];

test("Six taps map to five draft durations on the existing preview clock", () => {
  const draft = shots(), original = structuredClone(draft), r = recorder(5);
  stamps.forEach(t => r.tap(t));
  assert.deepEqual(r.parts,durations);
  const next = retime(draft,r.parts);
  assert.deepEqual(next.map(s=>s.duration),[3,2,1,1,4]);
  assert.deepEqual(next.map(s=>s.id),draft.map(s=>s.id));
  assert.equal(timeline(next).total,11000);
  assert.equal(timeline(next).index(7000),4);
  assert.doesNotThrow(()=>D.checkLocks(draft,next));
  assert.deepEqual(draft,original);
  assert.throws(()=>r.tap(12000));
  assert.equal(r.recording,false);
});

test("Edit, undo, restart, partial timing and nested metadata do not leak", () => {
  const r = recorder(5);
  stamps.slice(0,4).forEach(t=>r.tap(t));
  r.edit(1,4550);
  assert.equal(r.recording,false);
  r.tap(15000);r.tap(17123);
  assert.deepEqual(r.parts,[3000,4550,1000,2123]);
  r.undo();r.undo();
  assert.deepEqual(r.parts,durations.slice(0,3));
  r.reset();assert.deepEqual(r.parts,[]);
  r.undo();assert.deepEqual(r.parts,durations.slice(0,3));
  const draft=shots(), next=retime(draft,r.parts);
  assert.equal(next[4].duration,draft[4].duration);
  next[1].locks.push("人物");
  assert.deepEqual(draft[1].locks,[]);
  assert.deepEqual(D.diff(draft,retime(draft,r.parts)).filter(t=>t.type!=="保留").map(t=>t.to),[1,2,3]);
});

test("Control key auto-repeat, invalid intervals and hidden time cannot add bad durations", () => {
  const take = recorder(2);
  assert.throws(()=>take.tap(NaN));
  take.tap(.49);assert.throws(()=>take.tap(99));
  take.tap(100.4);
  take.pause();
  take.tap(930000);take.tap(1530000);
  assert.deepEqual(take.parts,[100,600000]);
  assert.throws(()=>take.edit(0,600001));
  assert.throws(()=>take.edit(1,100.1));
  assert.throws(()=>take.edit(2,3000));
  assert.throws(()=>retime(shots(),[]));
  assert.throws(()=>retime(shots(),[0]));
  assert.throws(()=>retime(shots(),[...durations,123]));
  take.undo();take.tap(3000000);
  assert.throws(()=>take.tap(3600001));
  assert.equal(take.recording,false);
});

function fixture() {
  const p={id:"A",status:"awaiting",reference_id:"r",messages:[{kind:"reference",
    payload:{id:"r",url:"/api/projects/A/assets/r"}}],
    first_frames:[{selected:true,shot:2,version:1}],preferences:{effective:{aspect_ratio:"横屏"}}};
  const sample={device:"标准配置",task:"粗剪",model:"h3",width:640,height:480,seconds:11,
    elapsed:104.1,peak_mb:5289,rise_mb:955};
  const caps={task:"粗剪",device:"标准配置",available_mb:900,total_mb:8112,seconds:11,
    models:[{task:"粗剪",id:"h3",selected:true,available:true,label:"MiniMax H3"}],
    history:[sample,{...sample,elapsed:87.7}]};
  const ctx={project:p,shots:shots()};
  return {p,caps,sample,ctx};
}
const field=(rows,key)=>rows.find(r=>r.key===key)?.value;

test("Estimate only matches comparable device, task, model, size and duration",()=>{
  const {ctx,caps,sample}=fixture();
  const mismatched=[{device:"6 GB"},{task:"预览"},{model:"wan"},{width:480,height:640},
    {seconds:12},{elapsed:-1}].map(delta=>({...sample,elapsed:6000,...delta}));
  caps.history.push(...mismatched);
  const rows=report(ctx,caps,estimate);
  assert.match(scopeOf(ctx),/新拍 01、02、03、04、05/);
  assert.match(field(rows,"模型"),/MiniMax H3/);
  assert.match(field(rows,"显存"),/900 \/ 8112/);
  assert.match(field(rows,"耗时"),/预计 87–105 秒 · 本机同规格 2 次/);
  assert.match(field(rows,"素材"),/有本片参考图 · 第 02 镜已选首帧/);
  assert.match(field(rows,"留意"),/超过当前余量/);
  caps.history=[sample];
  assert.match(field(report(ctx,caps,estimate),"耗时"),/上次/);
  caps.history=mismatched;
  assert.match(field(report(ctx,caps,estimate),"耗时"),/暂时无法估算/);
});

test("Never extrapolate explicit estimates from unknown models or memory",()=>{
  const {ctx,caps,p}=fixture();
  caps.models[0].id="auto";caps.available_mb=null;
  p.messages=[];
  let rows=report(ctx,caps,estimate);
  assert.match(field(rows,"模型"),/自动选型/);
  assert.match(field(rows,"显存"),/暂无/);
  assert.match(field(rows,"耗时"),/暂时无法估算/);
  assert.match(field(rows,"素材"),/不完整/);
  caps.models[0].available=false;
  rows=report(ctx,caps,estimate);
  assert.match(field(rows,"模型"),/未核实/);
});

test("Pickups use source version, not selected new-film model or whole-film samples",()=>{
  const {ctx,caps,p}=fixture();
  p.versions=[{job:"old",video_model:"wan",music_mix:true},{job:"new",video_model:"h3"}];
  caps.models.push({id:"wan",available:true,label:"Wan 2.2",task:"粗剪",selected:false});
  Object.assign(ctx,{job:"old",retake:3,shots:[1,2,3,4].map(index=>({index})),
    film:{job:"old",cuts:[1,2,3,4].map(shot=>({shot}))}});
  const rows=report(ctx,caps,estimate);
  assert.match(scopeOf(ctx),/重拍 03 · 复用 01、02、04/);
  assert.match(field(rows,"模型"),/Wan 2\.2/);
  assert.match(field(rows,"声音"),/不会继承/);
  assert.match(field(rows,"耗时"),/暂时无法估算/);
  ctx.shots[2].frame_version=9;
  assert.match(field(report(ctx,caps,estimate),"素材"),/找不到/);
  ctx.film.cuts=[];
  assert.match(field(report(ctx,caps,estimate),"素材"),/不完整/);
});

class Element {
  constructor(tag) {this.tag=tag;this.children=[];this.isConnected=true;}
  setAttribute(name,value){this[name]=value;}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;}
  remove(){this.isConnected=false;}
  focus(){document.activeElement=this;}
}
global.document={createElement:name=>new Element(name)};

test("Keyboard scoped to the tap pad, stale draft cannot preview, exit discards",()=>{
  const host=new Element("header");
  let preview=null, live=true;
  attach(host,{shots:shots(),live:()=>live,stop(){},preview:s=>{preview=s;}});
  const [launch]=host.children;
  assert.equal(host.onkeydown,undefined);
  launch.onclick();
  const sheet=host.children[1];
  const [,pad,rows,,controls]=sheet.children;
  let prevented=0;
  const key=(timeStamp,extras={})=>pad.onkeydown({timeStamp,key:" ",preventDefault(){prevented++;},...extras});
  assert.equal(document.activeElement,pad);
  key(0);key(400,{repeat:true});key(600,{isComposing:true});
  key(1000,{key:"a"});key(1200,{ctrlKey:true});
  key(3000);
  assert.equal(prevented,3);assert.equal(rows.children.length,1);
  const input=rows.children[0].children[1];
  assert.equal(input.onkeydown,undefined);
  input.value="2.375";input.validity={valid:true};
  input.onchange();
  live=false;controls.children[3].onclick();
  assert.equal(preview,null);
  live=true;controls.children[3].onclick();
  assert.equal(preview[0].duration,2.375);
  assert.equal(preview[1].duration,5);
  assert.equal(document.activeElement,launch);
  preview=null;
  launch.onclick();host.children[2].children[4].children[2].onclick();
  assert.equal(preview,null);
});

test("Resource disclosure reads only on request, rejects late replies from other sessions",async()=>{
  const {ctx,caps,p}=fixture(), host=new Element("article");
  let finish;
  const calls=[];
  Object.assign(global,{switching:1,user:"a",project:p,canUseDesk:()=>true,
    veBasis:()=>"[1]",veParamEstimate:estimate,
    api:(path,method,body)=>new Promise(resolve=>{calls.push([path,method,body]);finish=resolve;})});
  resources(host,ctx);
  const [details]=host.children;
  assert.equal(calls.length,0);
  details.open=true;
  const pending=details.ontoggle();
  assert.deepEqual(calls,[["projects/A/assist","POST",{action:"read"}]]);
  global.user="b";
  finish({basis:[1],caps,token:"t"});await pending;
  assert.equal(details.children[1].children.some(el=>el.textContent?.includes("H3")),false);
  global.user="a";
  const changed=details.ontoggle();
  finish({basis:[2],caps,token:"t"});await changed;
  assert.equal(details.children[1].children[0].textContent,"未核实");
  const good=details.ontoggle();
  finish({basis:[1],caps,token:"t"});await good;
  assert.equal(details.children[1].children.some(el=>el.textContent?.includes("H3")),true);
});
