"use strict";
const test=require("node:test"),assert=require("node:assert/strict"),vm=require("node:vm");
const source=require("node:fs").readFileSync(require.resolve("../web/handoff.js"),"utf8");
const settle=()=>new Promise(done=>setTimeout(done,14));
class E {
  constructor(tag,text="",cls=""){Object.assign(this,{tag,textContent:text,cls,children:[],attrs:{},dataset:{}});}
  setAttribute(k,v){this.attrs[k]=v;}
  append(...rows){this.children.push(...rows);}
  replaceChildren(...rows){this.children=rows;}
  all(){return [this,...this.children.flatMap(v=>v instanceof E?v.all():[])];}
  focus(){this.focused=true;}
}
function fixture(waiting=false) {
  const body=new E("section"),dialog=new E("dialog"),calls=[],cuts=[],errors=[];
  const job=waiting?null:"a";
  const project={id:"p",status:waiting?"awaiting":"completed",active_version_job:job,versions:job?[{job,number:1}]:[],
    continuity:{token:"proof",job},handoffs:{1:{mode:"auto",label:"自动判断"},2:{mode:"inherit"}}};
  const ctx={window:{VECut:{open:(...args)=>cuts.push(args)}},project,el:()=>dialog,canUseDesk:()=>true,
    canWrite:()=>true,switching:0,user:"u",node:(...args)=>new E(...args),error:x=>errors.push(x),
    desk:(title,panel)=>{dialog.open=true;dialog.dataset.panel=panel;body.replaceChildren();return body;},
    dismissDesk:()=>{dialog.open=false;ctx.window.Handoff.close();},poll:async()=>{},AbortController,clearTimeout,setTimeout,
    async api(route,method,data) {
      assert.equal(route,"projects/p/handoff");assert.equal(method,"POST");calls.push(data);
      return waiting?{waiting,protected:false}:{frame_index:data.frame??83,default:83,first:4,last:93,
        protected:true,minimum:-4,maximum:8,box:[48,64,432,576],fps:16,selected_sha256:"hash",candidate:85,
        left_image:"tail",right_image:"next",visible_image:"visible",crop_image:"crop",suggested:"independent",
        hint:"向右",motion:{direction:"右",grid:[120,160],per_frame:2},next_action:"举杯"};
    }};
  vm.runInNewContext(source,ctx);
  function get(label){
    const el=body.all().find(c=>c.textContent===label || c.attrs["aria-label"]===label || c.type===label);
    assert.ok(el,label);return el;
  }
  function click(label){const b=get(label);assert.ok(!b.disabled&&!b.hidden,label);b.onclick();}
  return {ctx,ui:ctx.window.Handoff,body,dialog,calls,cuts,errors,get,click};
}
test("typed command opens exact adjacent pair and never sends",async()=>{
  const {ui,calls,errors,ctx,dialog}=fixture();
  assert.equal(ui.command("从第一镜最后一帧接着拍。"),true);
  await settle();
  assert.equal(calls.length,1);assert.equal(calls[0].action,"inspect");
  assert.equal(calls[0].mode,"continuous");
  ctx.user="new";ui.refresh();assert.equal(dialog.open,false);
  assert.equal(ui.command("第3镜接着第1镜拍"),true);assert.equal(errors.length,1);
  assert.equal(ui.command("角色说，从第一镜最后一帧接着拍"),false);
  assert.equal(ui.available(0),false);
});
test("draft intent saves without a fabricated frame or production",async()=>{
  const {ui,calls,click,body}=fixture(true);
  assert.equal(ui.command("第 2 镜接着第 1 镜拍"),true);
  await settle();assert.equal(body.all().some(x=>x.tag==="img"),false);
  click("保存选择");await settle();
  assert.deepEqual(calls.map(x=>x.action),["inspect","save"]);
  assert.equal(calls[1].frame,undefined);assert.equal(calls[1].confirm,undefined);
});
test("protect selected frame, manual stepping and rolling-cut preview",async()=>{
  const {ui,calls,click,get,cuts}=fixture();
  ui.open(1,"continuous");await settle();
  assert.ok(get("保存选择").disabled);
  click("后一帧");await settle();assert.equal(calls.at(-1).frame,84);
  click("调整剪出点并接续");
  assert.equal(cuts[0][2].offset,1);
  click("只作姿态参考");await settle();
  const box=get("checkbox");box.checked=true;box.onchange();
  click("填入运动提示");click("保存选择");await settle();
  assert.equal(calls.at(-1).mode,"inherit");assert.equal(calls.at(-1).frame,84);
  assert.equal(calls.at(-1).hint,"向右");assert.equal(calls.at(-1).preview_sha256,"hash");
  assert.equal(calls.filter(x=>x.action==="retake").length,0);
});
test("suggestions require an explicit trial and can be ignored without a save",async()=>{
  const {ui,calls,ctx,body,click}=fixture();
  const api=ctx.api;
  ctx.api=async(...args)=>({...await api(...args),candidate:81,candidate_reason:"已找到可比邻帧",best_score:24,default_score:11});
  ui.open(1,"continuous");await settle();
  assert.ok(body.all().some(x=>x.textContent==="已找到可比邻帧"));
  assert.deepEqual(calls.map(v=>v.action),["inspect"]);
  assert.equal(calls[0].frame,undefined);
  click("试选推荐帧 81");await settle();assert.equal(calls.at(-1).frame,81);
  click("恢复剪出帧");await settle();assert.equal(calls.at(-1).frame,83);
  click("取消");await settle();assert.deepEqual(calls.map(v=>v.action),["inspect","inspect","inspect"]);
});
test("no trial button when the default is preferred or evidence is unavailable",async()=>{
  for(const candidate of [83,null]){
    const {ui,ctx,body,calls}=fixture();
    const api=ctx.api;
    ctx.api=async(...args)=>({...await api(...args),candidate,candidate_reason:"请手动核对",motion:null});
    ui.open(1,"continuous");await settle();
    assert.ok(!body.all().some(x=>/^试选推荐帧|填入运动提示/.test(x.textContent)));
    assert.ok(body.all().some(x=>x.textContent==="请手动核对"));
    assert.deepEqual(calls.map(v=>v.action),["inspect"]);
  }
});
test("confirmation sends one retake only after explicit replacement",async()=>{
  const {ui,calls,click,get}=fixture();
  ui.open(1,"continuous");await settle();
  const box=get("checkbox");box.checked=true;box.onchange();
  click("预览重拍范围");click("返回修改");assert.equal(calls.length,1);
  click("预览重拍范围");
  const confirm=get("确认只重拍第 2 镜");confirm.onclick();confirm.onclick();await settle();
  assert.equal(calls.length,2);assert.equal(calls[1].confirm,true);assert.equal(calls[1].replace,true);
  assert.equal(calls[1].frame,83);assert.equal(calls[1].job,"a");
});
test("late decoder cannot fill another project's panel",async()=>{
  const {ctx,ui,body}=fixture();
  let done;
  ctx.api=()=>new Promise(resolve=>done=resolve);
  ui.open(1);await settle();
  ctx.project.id="new";ui.refresh();
  done({waiting:false,left_image:"private",right_image:"private"});await settle();
  assert.equal(body.all().some(x=>x.tag==="img"),false);
});

test("reopening the correct pair clears only the related stale warning",async()=>{
  const {ui,dialog,ctx,calls}=fixture();
  const notice=new E("div");
  ctx.el=id=>id==="error"?notice:dialog;
  ctx.error=msg=>{notice.textContent=msg};
  ui.command("第 3 镜接着第 1 镜拍");
  assert.match(notice.textContent,/相邻/);
  ui.command("从第二镜最后一帧继续拍");
  await settle();
  assert.equal(notice.textContent,"");
  assert.deepEqual(calls.map(a=>a.action),["inspect"]);
  notice.textContent="其他未解决的错误";
  ui.open(1);
  await settle();
  assert.equal(notice.textContent,"其他未解决的错误");
});

test("mapped source skips cannot become cuts, motion advice keeps written instructions",async()=>{
  const {ctx,ui,body,calls,cuts,get,click}=fixture(),api=ctx.api;
  ctx.api=async(...args)=>{
    const result=await api(...args);
    return {...result,display_offset:result.frame_index===82?null:result.frame_index===81?-1:0,
      sampled_source_frames:[79,81,83]};
  };
  ui.open(1,"continuous");await settle();
  const field=get("本镜运动提示");
  field.value="保留手写内容";click("填入运动提示");click("填入运动提示");
  assert.equal(field.value,"保留手写内容。向右");
  field.value="静".repeat(120);click("填入运动提示");assert.equal(field.value.length,120);
  click("前一帧");await settle();
  assert.ok(body.all().some(x=>/变速剪辑跳过/.test(x.textContent)));
  assert.ok(!body.all().some(x=>x.textContent==="调整剪出点并接续"));
  click("前一帧");await settle();
  click("调整剪出点并接续");assert.equal(cuts[0][2].offset,-1);
  assert(calls.every(c=>c.action==="inspect"));
});
