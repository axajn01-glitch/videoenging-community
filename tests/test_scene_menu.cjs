"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const file = require.resolve("../web/scene-menu.js");
const code = fs.readFileSync(file,"utf8");
const S = require(file), C = require("../web/draft-core.js");
test("copy shot parameters keeps only known shot facts and the matching version",()=>{
  const shot={index:2,title:"到站",action:"抬头",seconds:3.75,start:"静止",end:"站起",directorToken:"private"};
  assert.equal(S.shotParams(shot,{number:5,job:"never copy"}),"第 2 镜 · 到站\n来源版本  5\n剪辑时长  3.75 秒\n动作  抬头\n开场  静止\n收尾  站起");
  assert.equal(S.shotParams({index:1,title:"开场",seconds:null}),"第 1 镜 · 开场");
});
test("nested and hovered targets take priority over a previously selected card",()=>{
  assert.equal(S.targetKind({card:true,image:true,selected:true,plane:true}),"image");
  assert.equal(S.targetKind({pin:true,plane:true}),"link");
  assert.equal(S.targetKind({video:true,message:true}),"video");
  assert.equal(S.targetKind({message:true}),"message");
  assert.equal(S.targetKind({card:true,plane:true}),"card");
  assert.equal(S.targetKind({selected:true,card:true,plane:true}),"multi");
  assert.equal(S.targetKind({plane:true}),"plane");
  assert.equal(S.targetKind({}),"");
});
test("menus stay within viewport at each corner",()=>{
  for(const [w,h] of [[320,240],[1680,1024]])for(const left of [0,w])for(const top of [0,h]){
    const [x,y]=S.place(left,top,206,210,w,h);
    assert.ok(x>=8&&x+206<=w-8&&y>=8&&y+210<=h-8);
  }
});
test("selection and reverse ranges respect explicit order",()=>{
  const a=S.toggleSelection([],3,false);
  assert.deepEqual(S.toggleSelection(a,1,true),[3,2,1]);
  assert.deepEqual(S.toggleSelection(a,3,false),[]);
  assert.deepEqual(S.toggleSelection(a,3,true),[3]);
});
test("drag follows selection and temporary groups while skipping locked cards",()=>{
  const s=S.blank();
  s.selection=[0,1];s.groups=[[1,2],[3,4]];s.locked=[2,4];
  assert.deepEqual(S.scope(s,0),[0,1]);
  assert.deepEqual(S.scope(s,3),[3]);
  s.locked=[];
  assert.deepEqual(S.scope(s,0),[0,1,2]);
  assert.deepEqual(S.regroup(s.groups,[2,4],true),[[2,4]]);
  assert.deepEqual(S.regroup(s.groups,[2],false),[[3,4]]);
});
test("live movement does not accumulate offsets and undo restores names, locks and layout",()=>{
  const s=S.blank(),p={points:[{x:0,y:1},{x:2,y:3},{x:4,y:5}],auto:true};
  const saved=S.snapshot(s,p);
  s.locked=[1];s.names[0]="别名";
  S.shift(p.points,saved.points,[0,2],3,4);
  S.shift(p.points,saved.points,[0,2],-10,15);
  assert.deepEqual(p.points,[{x:-10,y:16},{x:2,y:3},{x:-6,y:20}]);
  S.restore(s,p,saved);
  assert.deepEqual(s,S.blank());
  assert.deepEqual(p.points,[{x:0,y:1},{x:2,y:3},{x:4,y:5}]);
});
test("previewing batch changes, inserts and copies keeps the saved draft immutable",()=>{
  const rows=["甲","乙","丙"],source={key:"first",history:[{shots:C.seed(rows)}]};
  const saved=JSON.stringify(source);
  const apply=(mode,ids,text)=>S.changedDraft(C,source,mode,ids,text,rows);
  const result=apply("统一修改",[0,2],"推进");
  assert.equal(result.manual,true);
  assert.deepEqual(result.shots.map(x=>x.text),["甲 推进","乙","丙 推进"]);
  assert.deepEqual(apply("复制分镜",[1],"").shots.map(x=>x.text),["甲","乙","乙","丙"]);
  assert.deepEqual(apply("插入分镜",[],"丁").shots.map(x=>x.text),["甲","乙","丙","丁"]);
  assert.equal(JSON.stringify(source),saved);
  assert.throws(()=>S.changedDraft(C,source,"复制分镜",[0],"",["过期"]),/分镜草稿有更新/);
});
test("project, profile, version, token and switch changes invalidate a bound action",()=>{
  const base={id:"p",status:"awaiting",draft_token:"d",continuity:{token:"x"},versions:[{active:true,job:"v1"}]};
  const id=S.identity("a",1,base);
  for(const patch of [{id:"b"},{status:"completed"},{active_version_job:"b"},{continuity:{}},{draft_token:"2"},{versions:[]}])
    assert.notEqual(S.identity("a",1,{...base,...patch}),id);
  assert.notEqual(S.identity("a",2,base),id);
  assert.notEqual(S.identity("b",1,base),id);
});

// Exercise the real event handlers. A missing global here catches accidental service or send calls.
function fixture() {
  const events={},timers=[],calls=[];
  const dom={querySelector:()=>null,querySelectorAll:()=>[]};
  const win={addEventListener(name,fn){events[name]=fn;}};
  function node(tag,textContent,cls) {
    return {tag,textContent,cls,style:{},attrs:{},dataset:{},children:[],isConnected:true,
      setAttribute(k,v){this.attrs[k]=v;},append(...args){this.children.push(...args);},
      prepend(...args){this.children.unshift(...args);},focus(){dom.activeElement=this;},
      getBoundingClientRect:()=>({left:10,bottom:110}),offsetWidth:180,offsetHeight:120,
      contains(t){return t===this||this.children.includes(t);},remove(){this.isConnected=false;},
      closest(s){return s.includes(".msg")&&this.cls==="msg"?this:null;},click(){this.onclick({stopPropagation(){}});}};
  }
  dom.body=node("body");const msg=node("article","","msg");msg.dataset.message="1";
  const context={window:win,document:dom,boardState:null,project:{id:1,messages:[{id:1,text:"镜头文字"}]},
    switching:0,user:"a",node,terms:true,innerWidth:320,innerHeight:240,
    canUseDesk:()=>context.terms,canWrite:()=>true,error:e=>{throw Error(e);},
    navigator:{clipboard:{writeText(t){calls.push(t);}}},performance:{now:()=>10},
    setTimeout(f){timers.push(f);return timers.length;},clearTimeout(n){timers[n-1]=null;}};
  vm.runInNewContext(code,context);
  function event(type,opts={}) {
    const e={button:0,isPrimary:true,pointerId:1,clientX:300,clientY:200,
      target:msg,preventDefault(){this.prevented=true;},stopImmediatePropagation(){this.stopped=true;},...opts};
    events[type](e);return e;
  }
  return {context,event,calls,dom,msg,timers};
}
test("Shift F10, arrow keys, Escape return focus without invoking an action",()=>{
  const {event,calls,dom,msg}=fixture();
  assert.ok(event("keydown",{key:"F10",shiftKey:true}).prevented);
  assert.equal(dom.activeElement.textContent,"复制文字");
  event("keydown",{key:"ArrowDown"});
  assert.equal(dom.activeElement.textContent,"引用到对话");
  assert.ok(event("keydown",{key:"Escape"}).stopped);
  assert.equal(dom.activeElement,msg);
  assert.deepEqual(calls,[]);
});
test("Enter acts on the message, long-press opens a menu, a moving touch cancels",()=>{
  const {event,calls,timers,dom}=fixture();
  event("pointerdown",{pointerType:"touch"});
  event("pointermove",{clientX:99,clientY:99});
  assert.equal(timers[0],null);
  event("pointerdown",{pointerType:"touch"});timers[1]();
  assert.equal(dom.activeElement.textContent,"复制文字");
  event("keydown",{key:"Enter"});
  assert.deepEqual(calls,["镜头文字"]);
});
test("expired actions cannot use the clipboard and typed text keeps its native menu",()=>{
  for(const mutate of [c=>c.user="b",c=>c.terms=false,c=>c.project.id++,c=>c.project.active_version_job="v2"]) {
    const {context,event,calls,dom}=fixture();
    assert.ok(event("contextmenu").prevented);
    mutate(context);dom.activeElement.click();
    assert.deepEqual(calls,[]);
    assert.equal(event("contextmenu",{target:{closest:()=>true}}).prevented,undefined);
  }
});
