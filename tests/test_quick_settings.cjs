"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const settings = require("../web/quick-settings.js");
const source = fs.readFileSync(path.join(__dirname,"../web/quick-settings.js"),"utf8");
const workbench = fs.readFileSync(path.join(__dirname,"../web/app.js"),"utf8");
const snapshot = () => ({
  prefs:{project:{},defaults:{sound:"环境声"},muted:["sound"],effective:{sound:"环境声"}},
  token:"t1",basis:["idle",1],job:null,
  caps:{task:"粗剪",seconds:20,models:[
    {id:"auto",label:"自动选型",selectable:true,available:true,task:"粗剪",selected:true},
    {id:"h3",label:"MiniMax H3",selectable:true,available:true,task:"粗剪"},
    {id:"wan",label:"Wan",selectable:true,available:false,task:"粗剪"},
    {id:"qwen",label:"Qwen3-4B",selectable:false,available:true,task:"编剧",selected:true},
    {id:"other",label:"其他",selectable:true,available:true,task:"单镜预览"}
  ]}
});
test("production dimensions are fixed and preview-only ratios never serialize", () => {
  assert.equal(settings.ratios.length,10);
  assert.deepEqual(settings.ratios.slice(0,5),["1:1","9:16","16:9","3:4","4:3"]);
  assert.deepEqual(settings.sizes[settings.direction("横屏")],[640,480]);
  assert.deepEqual(settings.sizes[settings.direction("竖屏")],[480,640]);
  for (const value of ["自适应",...settings.ratios,"4K","4 张"]) {
    const draft = {token:"t1",scope:"project",value};
    assert.equal(settings.delta(snapshot(),"aspect_ratio",draft),null);
    assert.equal(settings.delta(snapshot(),"aspect_ratio",{...draft,value:"竖屏",preview:value}),null);
  }
});
test("reference padding uses oriented dimensions, preserving both borders", () => {
  assert.deepEqual(settings.padding(832,1104,576,1024),{left:0,right:0,top:130,bottom:130,w:576,h:764});
  assert.deepEqual(settings.padding(480,640,640,480),{left:140,right:140,top:0,bottom:0,w:360,h:480});
  assert.deepEqual(settings.padding(640,480,480,640),{left:0,right:0,top:140,bottom:140,w:480,h:360});
  assert.equal(settings.padding(0,0,480,640),null);
});
test("reject stale, off-project, saved or network references", () => {
  const payload = {url:"/api/projects/p/assets/r",id:"r"};
  const p = {id:"p",reference_id:"r",messages:[{kind:"reference",payload}]};
  assert.equal(settings.reference(p),payload.url);
  assert.equal(settings.reference({...p,reference_id:null}),null);
  assert.equal(settings.reference({...p,id:"another"}),null);
  for (const url of ["https://example.invalid/x","/api/projects/p/assets/../x","/api/projects/p/assets/r?x"]) {
    payload.url = url;
    assert.equal(settings.reference(p),null);
  }
});
test("canonical task, enabled unique routes and tokens are required", () => {
  const s = snapshot();
  assert.deepEqual(settings.routes(s.caps).video.map(m => m.id),["auto","h3"]);
  assert.deepEqual(settings.routes(s.caps).fixed.map(m => m.id),["qwen"]);
  const draft = {scope:"project",value:"h3",token:"t1"};
  assert.deepEqual(settings.delta(s,"models",draft).models,{"粗剪":"h3"});
  for (const value of ["other","wan","qwen","auto","missing"]) {
    assert.equal(settings.delta(s,"models",{...draft,value}),null);
  }
  assert.equal(settings.delta(s,"models",{...draft,token:"old"}),null);
  s.caps.models.push({...s.caps.models[1]});
  assert.equal(settings.delta(s,"models",draft),null);
});
test("placement fits the visual viewport at top, bottom, low height and magnification", () => {
  for (const viewport of [{width:1140,height:790},{width:320,height:228,offsetTop:26,offsetLeft:12}]) {
    const {width:vw,height:vh,offsetLeft:x=0,offsetTop:y=0} = viewport;
    const width = Math.min(374,vw-16);
    for (const left of [x,x+vw-64]) for (const top of [y+10,y+vh/2,y+vh-35]) {
      const place = settings.placement({top,bottom:top+30,width:64,left},width,450,viewport);
      assert.ok(place.x>=x+8 && place.x+width<=x+vw-8);
      assert.ok(place.y>=y+8 && place.y+Math.min(450,place.maxHeight)<=y+vh-8);
    }
  }
});
test("only one scope is written, reminder and other preference are retained", () => {
  const s = snapshot(), prefs = s.prefs;
  assert.equal(settings.source(prefs,"aspect_ratio"),"系统预设");
  assert.equal(settings.source(prefs,"sound"),"个人默认");
  prefs.project.sound = "无声";
  assert.equal(settings.source(prefs,"sound"),"本片指定");
  assert.equal(settings.effective(prefs,"sound"),"无声");
  const d = {scope:"defaults",value:"旁白",token:s.token};
  assert.deepEqual(settings.delta(s,"sound",d),{project:{},defaults:{sound:"旁白"},muted:["sound"],forget:[],models:{}});
  assert.equal(settings.delta(s,"sound",{...d,scope:"unknown"}),null);
  assert.equal(settings.delta(s,"sound",{...d,value:"环境声"}),null);
});

// Exercise the actual delegated controls in an isolated DOM without a serving process.
function fixture(windowOptions={}) {
  const calls = [], ids = {}, data = snapshot();
  let document;
  class Widget {
    constructor(tag,text,cls) {
      this.tag = tag; this.label = text || ""; this.className = cls;
      this.children=[];this.attrs={};this.dataset={};this.style={};this.events={};
      this.classList={add(){}};
      this.scrollTop=0;this.offsetWidth=374;this.offsetHeight=40;this.scrollHeight=410;
    }
    get textContent(){return this.label+this.children.map(c=>c.textContent).join("");}
    set textContent(v){this.label=v;this.children=[];}
    get all(){return this.children.flatMap(c=>[c,...c.all]);}
    querySelectorAll(){return this.all.filter(c=>c.tag==="button");}
    setAttribute(k,v){this.attrs[k]=v;}
    getAttribute(k){return this.attrs[k]??null;}
    removeAttribute(k){delete this.attrs[k];}
    addEventListener(k,fn){this.events[k]=fn;}
    append(...children){this.children.push(...children);}
    prepend(...children){this.children.unshift(...children);}
    before(child){ids[child.id]=child;}
    replaceChildren(...children){this.label="";this.children=children;}
    remove(){const body=document.body;body.children=body.children.filter(c=>c!==this);}
    focus(){document.activeElement=this;}
    contains(child){return this===child||this.all.includes(child);}
    click(){if (!this.disabled) (this.events.click||this.onclick)?.({preventDefault(){},stopImmediatePropagation(){}});}
    scrollIntoView(){}
    getBoundingClientRect(){return {left:500,top:630,bottom:660,width:60};}
  }
  const node=(...args)=>new Widget(...args);
  const el=id=>ids[id]??=(new Widget("button"));
  document=Object.assign(node("document"),{body:node("body"),querySelector(){return null;}});
  const window=Object.assign(node("window"),{confirm:()=>true,visualViewport:{width:1280,height:800,addEventListener(){}}},windowOptions);
  const project={id:"p",messages:[],preferences:data.prefs};
  const context=vm.createContext({
    window,document,project,node,el,user:"u",switching:1,termsVersion:"v1",AbortController,
    canUseDesk:()=>true,canWrite:()=>true,veBasis:()=>JSON.stringify(data.basis),
    ResizeObserver:class {observe(){}disconnect(){}},
    updateWorkbench(){},
    async api(url,method,body){
      calls.push(JSON.parse(JSON.stringify({url,method,body})));
      if (body.action==="settings") {
        Object.assign(data.prefs.project,body.payload.project);
        data.prefs.effective={...data.prefs.defaults,...data.prefs.project};
        data.token="t2";
      }
      return structuredClone(data);
    }
  });
  vm.runInContext(workbench.slice(workbench.indexOf("function veFormatGeometry("),workbench.indexOf("function veFormats(")),context);
  vm.runInContext(workbench.slice(workbench.indexOf("function veParamCrop("),workbench.indexOf("function veParamHints(")),context);
  vm.runInContext(source,context);
  const find=k=>document.body.all.find(c=>c.dataset.quick===k);
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  const open=async id=>{el(id).click();await tick();};
  function escape() {
    document.events.keydown({key:"Escape",preventDefault(){},stopImmediatePropagation(){}});
  }
  return {window,document,context,project,calls,data,el,find,open,escape,tick};
}
test("preview has no write path, Escape restores focus, reopening restores the draft and cancel clears it",async()=>{
  const {document,calls,el,find,open,escape} = fixture();
  await open("aspect");
  assert.equal(find("trial").attrs["aria-expanded"],"false");
  assert.equal(find("ratio-自适应").hidden,true);
  find("trial").click();
  assert.equal(find("ratio-自适应").hidden,false);
  find("ratio-9:16").click();
  assert.equal(find("apply").disabled,true);
  assert.equal(el("aspect-label").textContent,"3:4");
  assert.equal(el("aspect").dataset.quickDraft,"9:16 仅预览");
  assert.match(el("aspect").attrs["aria-label"],/当前 3:4 480×640.*9:16 仅预览/);
  escape();
  assert.equal(document.activeElement,el("aspect"));
  await open("aspect");
  assert.equal(find("trial").attrs["aria-expanded"],"true");
  assert.equal(find("ratio-9:16").attrs["aria-pressed"],"true");
  find("cancel").click();
  assert.equal(el("aspect-label").textContent,"3:4");
  assert.equal(el("aspect").dataset.quickDraft,undefined);
  assert.match(el("aspect").title,/3:4 480×640/);
  assert.deepEqual(calls.map(c=>c.body.action),["read","read"]);
});
test("double-apply only writes the exact current aspect choice, not sound defaults or video options",async()=>{
  const {calls,el,find,open,tick} = fixture();
  await open("aspect");
  find("ratio-4:3").click();
  assert.equal(el("aspect-label").textContent,"3:4");
  assert.equal(el("aspect").dataset.quickDraft,"4:3 待应用");
  const apply = find("apply");
  apply.click();apply.click();await tick();
  assert.deepEqual(calls.map(c=>c.body.action),["read","settings"]);
  assert.deepEqual(calls[1].body.payload,{project:{aspect_ratio:"横屏"},defaults:{},muted:["sound"],forget:[],models:{}});
  assert.equal(el("aspect-label").textContent,"4:3");
  assert.equal(el("aspect").dataset.quickDraft,undefined);
  assert.match(el("aspect").title,/4:3 640×480/);
});
test("model and sound drafts are distinct from applied choices, including a personal default",async()=>{
  const {open,el,find,escape,calls}=fixture();
  await open("ve-models");
  find("model-h3").click();
  escape();
  assert.equal(el("ve-models").textContent,"自动选型");
  assert.equal(el("ve-models").dataset.quickDraft,"MiniMax H3 待应用");
  await open("sound");
  find("defaults").click();
  find("sound-无声").click();
  escape();
  assert.equal(el("sound-label").textContent,"环境声");
  assert.equal(el("sound").dataset.quickDraft,"无声 待设为默认");
  assert.match(el("sound").attrs["aria-label"],/当前 环境声.*无声 待设为默认/);
  await open("sound");
  find("cancel").click();
  assert.equal(el("sound").dataset.quickDraft,undefined);
  assert.equal(el("ve-models").dataset.quickDraft,"MiniMax H3 待应用");
  assert.deepEqual(calls.map(c=>c.body.action),["read","read","read"]);
});
test("project, user, terms, storyboard version and obsolete controls cannot reuse an action",async()=>{
  for (const change of [ctx=>ctx.user="other",ctx=>ctx.project.id="p2",ctx=>ctx.termsVersion="new",
                        ctx=>ctx.canUseDesk=()=>false,ctx=>ctx.switching++,ctx=>ctx.veBasis=()=>"new"]) {
    const {context,find,calls,open} = fixture();
    await open("sound");find("sound-旁白").click();
    const apply=find("apply");
    change(context);
    apply.click();
    assert.deepEqual(calls.map(c=>c.body.action),["read"]);
  }
});
test("only one panel, stale close is inert and no unrelated commands are sent",async()=>{
  const {document,calls,open,find} = fixture();
  await open("ve-models");
  assert.ok(find("model-h3"));
  assert.equal(find("model-wan"),undefined);
  find("model-h3").click();
  const apply=find("apply");
  await open("attach");
  apply.click();
  assert.equal(document.body.children.length,1);
  assert.ok(find("upload"));
  assert.deepEqual(calls.map(c=>c.body.action),["read"]);
});
test("loaded frames retain oriented pixels for production and preview automatic framing on demand",async()=>{
  const {document,context,open,project,find,calls} = fixture();
  const create=context.node;
  let img;
  context.node=(...args)=>{
    const item=create(...args);
    if(args[0]==="img") img=item;
    return item;
  };
  project.reference_id="r";
  project.messages=[{kind:"reference",payload:{url:"/api/projects/p/assets/r",id:"r"}}];
  await open("aspect");
  img.naturalWidth=640;img.naturalHeight=480;img.onload();
  assert.match(document.body.textContent,/上下留边 140 \/ 140 px/);
  assert.equal(img.style.objectFit,"contain");
  assert.equal(find("compare-fit"),undefined);
  find("ratio-4:3").click();
  assert.match(document.body.textContent,/无留边/);
  find("trial").click();
  find("ratio-9:16").click();
  assert.equal(img.style.objectFit,"contain");
  assert.match(document.body.textContent,/上下留边 296 \/ 296 px/);
  find("compare-fit").click();
  assert.equal(img.style.objectFit,"cover");
  assert.match(document.body.textContent,/居中裁切约 58%/);
  find("ratio-自适应").click();
  assert.match(document.body.textContent,/1024×768/);
  assert.equal(img.style.objectFit,"contain");
  assert.equal(find("compare-fit"),undefined);
  assert.equal(find("apply").disabled,true);
  assert.deepEqual(calls.map(c=>c.body.action),["read"]);
});
test("quick preview of the three isolated sample bounds starts with the complete oriented image",async()=>{
  const {document,context,open,project,find,calls,el} = fixture();
  const create=context.node;
  let img;
  context.node=(...args)=>{
    const item=create(...args);
    if(args[0]==="img")img=item;
    return item;
  };
  project.reference_id="r";
  project.messages=[{kind:"reference",payload:{url:"/api/projects/p/assets/r",id:"r"}}];
  await open("aspect");
  find("trial").click();
  find("ratio-1:1").click();
  img.naturalWidth=832;img.naturalHeight=1104;img.onload();
  for(const [ratio,pixels,matte] of [
    ["1:1","480×480","左右留边 59 / 59 px"],
    ["9:16","576×1024","上下留边 130 / 130 px"],
    ["16:9","1024×576","左右留边 295 / 295 px"]
  ]){
    find("ratio-"+ratio).click();
    assert.ok(document.body.textContent.includes(pixels+" · 仅预览"));
    assert.ok(document.body.textContent.includes(matte));
    assert.equal(img.style.objectFit,"contain");
    assert.ok(document.body.textContent.includes("制作仍按 480×640"));
    assert.equal(find("apply").disabled,true);
    const toggle=find("compare-fit");
    toggle.click();
    assert.equal(img.style.objectFit,"cover");
    assert.equal(find("apply").disabled,true);
    toggle.click();
    assert.equal(img.style.objectFit,"contain");
    toggle.click();
    find("ratio-自适应").click();
    assert.equal(img.style.objectFit,"contain");
    assert.equal(find("compare-fit"),undefined);
    toggle.click();
    assert.equal(img.style.objectFit,"contain");
    assert.ok(document.body.textContent.includes("772×1024 · 仅预览"));
    assert.ok(document.body.textContent.includes("依据原图比例"));
    assert.equal(find("apply").disabled,true);
  }
  // Browser-reported natural dimensions already account for 90 degree EXIF orientation.
  img.naturalWidth=1104;img.naturalHeight=832;img.onload();
  assert.ok(document.body.textContent.includes("1024×772 · 仅预览"));
  find("ratio-16:9").click();
  assert.ok(document.body.textContent.includes("左右留边 130 / 130 px"));
  find("cancel").click();
  assert.equal(el("aspect-label").textContent,"3:4");
  assert.match(el("aspect").title,/3:4 480×640/);
  assert.deepEqual(calls.map(c=>c.body.action),["read"]);
});
test("auto with missing or unreadable reference does not claim pixels or allow a save",async()=>{
  for(const unreadable of [false,true]){
    const {document,context,open,project,find,calls} = fixture();
    const create=context.node;
    let img;
    context.node=(...args)=>{
      const item=create(...args);
      if(args[0]==="img")img=item;
      return item;
    };
    if(unreadable){
      project.reference_id="r";
      project.messages=[{kind:"reference",payload:{url:"/api/projects/p/assets/r",id:"r"}}];
    }
    await open("aspect");
    find("trial").click();
    find("ratio-自适应").click();
    if(unreadable)img.onerror();
    assert.match(document.body.textContent,unreadable?/无法读取参考图/:/暂无参考图/);
    assert.ok(document.body.textContent.includes("制作仍按 480×640"));
    assert.equal(find("apply").disabled,true);
    assert.equal(find("compare-fit"),undefined);
    assert.deepEqual(calls.map(c=>c.body.action),["read"]);
  }
});
test("dismiss while a setting is saving cannot abort the accepted update",async()=>{
  const {context,open,find,escape,tick,el}=fixture();
  await open("sound");
  find("sound-无声").click();
  const api=context.api;
  let resume;
  context.api=async(...args)=>{
    await new Promise(resolve=>{resume=resolve;});
    assert.equal(args[3].aborted,false);
    return api(...args);
  };
  find("apply").click();
  escape();
  resume();
  await tick();
  assert.equal(el("sound-label").textContent,"无声");
});
test("cancelled read cannot replace the next panel and a user reset discards staged labels",async()=>{
  const {context,window,document,open,find,el,escape,tick}=fixture();
  await open("aspect");
  find("ratio-4:3").click();
  escape();
  const api=context.api;
  let resume;
  context.api=async(...args)=>{
    await new Promise(resolve=>{resume=resolve;});
    return api(...args);
  };
  await open("sound");
  await open("attach");
  resume();
  await tick();
  assert.ok(find("upload"));
  assert.equal(find("sound-旁白"),undefined);
  window.QuickSettings.reset();
  assert.equal(el("aspect-label").textContent,"画幅");
  assert.equal(el("aspect").dataset.quickDraft,undefined);
  assert.equal(document.body.children.length,0);
});
test("switching from sound to aspect under the pointer reuses one shell and restores the current anchor", async()=>{
  const {document,open,find,el,escape,calls}=fixture();
  await open("sound");
  const root=document.body.children[0];
  assert.equal(root.dataset.control,"sound");
  assert.equal(root.style.width,"334px");
  find("sound-无声").click();
  const apply=find("apply");
  document.events.pointerdown({target:el("aspect")});
  document.events.focusin({target:el("aspect")});
  await open("aspect");
  assert.equal(document.body.children.length,1);
  assert.equal(root,document.body.children[0]);
  assert.equal(root.dataset.control,"aspect_ratio");
  assert.equal(root.style.width,"370px");
  assert.equal(el("sound").attrs["aria-expanded"],"false");
  assert.equal(el("sound").attrs["aria-controls"],undefined);
  assert.equal(el("aspect").attrs["aria-expanded"],"true");
  assert.equal(el("aspect").attrs["aria-controls"],root.id);
  assert.equal(el("sound").dataset.quickDraft,"无声 待应用");
  apply.click();
  assert.deepEqual(calls.map(c=>c.body.action),["read","read"]);
  escape();
  assert.equal(document.activeElement,el("aspect"));
  assert.equal(document.body.children.length,0);
  assert.equal(el("aspect").attrs["aria-controls"],undefined);
});
function motionFixture(reduced=false) {
  const media={matches:reduced,addEventListener(type,fn){if(type==="change") this.changed=fn;}};
  const motions=[];
  const f=fixture({
    matchMedia:()=>media,
    VEMotion:{
      ms:key=>({pop:180,morph:220,out:120})[key],
      ease:key=>({ease:"ease-out",shift:"ease-in-out",exit:"ease-in"})[key]
    }
  });
  const create=f.context.node;
  f.context.node=(...args)=>{
    const item=create(...args);
    if (args[0]==="section") {
      item.offsetWidth=334;
      item.offsetHeight=240;
      item.animate=(frames,options)=>{
        const motion={frames,options,cancel(){this.cancelled=true;}};
        motions.push(motion);
        return motion;
      };
    }
    return item;
  };
  f.el("sound").getBoundingClientRect=()=>({left:16,top:630,bottom:660,width:60});
  return {...f,motions,media};
}
test("a clamped panel animates at the trigger and reduced motion skips all geometry animations", async()=>{
  for (const reduced of [true,false]) {
    const {document,open,escape,motions}=motionFixture(reduced);
    await open("sound");
    const root=document.body.children[0];
    assert.equal(root.style.transformOrigin,"38px 240px");
    assert.equal(root.dataset.dock,"above");
    assert.equal(motions.length,reduced?0:1);
    escape();
    if (reduced) {
      assert.equal(motions.length,0);
      assert.equal(document.body.children.length,0);
    } else {
      assert.equal(motions[0].cancelled,true);
      assert.match(motions[1].frames.at(-1).transform,/,6px\)/);
    }
  }
});
test("a shared quick panel uses the motion scale and no longer accepts input during its anchored exit",async()=>{
  const {document,open,find,el,escape,calls,motions}=motionFixture();
  await open("sound");
  await open("aspect");
  const root=document.body.children[0];
  find("ratio-4:3").click();
  const cancel=find("cancel"), apply=find("apply");
  escape();
  assert.deepEqual(motions.map(m=>[m.options.duration,m.options.easing]),
    [[180,"ease-out"],[220,"ease-in-out"],[120,"ease-in"]]);
  assert.equal(document.activeElement,el("aspect"));
  assert.equal(el("aspect").attrs["aria-expanded"],"false");
  assert.equal(root.inert,true);
  cancel.click();
  apply.click();
  assert.equal(el("aspect").dataset.quickDraft,"4:3 待应用");
  assert.deepEqual(calls.map(c=>c.body.action),["read","read"]);
  motions.at(-1).onfinish();
  assert.equal(document.body.children.length,0);
});
test("a fast settings response does not restart an opening animation at the same destination",async()=>{
  const {document,window,open,escape,motions}=motionFixture();
  const loading=open("sound");
  const root=document.body.children[0];
  root.getBoundingClientRect=()=>({left:10,top:150,width:325,height:226});
  window.getComputedStyle=()=>({opacity:"0.3",transform:"matrix(.97, 0, 0, .94, 0, 4)"});
  motions[0].playState="running";
  await loading;
  assert.equal(motions.length,1);
  assert.ok(!motions[0].cancelled);
  escape();
  assert.equal(motions[1].frames[0].opacity,"0.3");
});
test("an interrupted move and closing animation continue from the displayed pose",async()=>{
  const {document,window,open,escape,motions}=motionFixture();
  await open("sound");
  const root=document.body.children[0];
  root.getBoundingClientRect=()=>({left:17,top:136,width:334,height:240});
  window.getComputedStyle=()=>({opacity:"0.63",transform:"matrix(1, 0, 0, 1, 0, 6)"});
  motions[0].playState="running";
  await open("aspect");
  assert.equal(motions[0].cancelled,true);
  const move=motions.at(-1);
  assert.equal(move.frames[0].opacity,"0.63");
  assert.match(move.frames[0].transform,/translate\(-346px,6px\)/);
  move.playState="running";
  escape();
  assert.equal(move.cancelled,true);
  const exit=motions.at(-1);
  assert.equal(exit.frames[0].opacity,"0.63");
  assert.equal(exit.frames[0].transform,"matrix(1, 0, 0, 1, 0, 6)");
  exit.oncancel();
  assert.equal(document.body.children.length,0);
});
test("reopening interrupts exit, ignores stale completion and reduced motion settles a live panel",async()=>{
  const {document,window,open,el,escape,motions,media}=motionFixture();
  el("sound").getBoundingClientRect=()=>({left:200,top:20,bottom:54,width:60});
  await open("sound");
  escape();
  const exit=motions.at(-1);
  assert.match(exit.frames.at(-1).transform,/,-6px\)/);
  await open("aspect");
  assert.equal(exit.cancelled,true);
  exit.onfinish();
  assert.equal(document.body.children.length,1);
  assert.equal(document.body.children[0].dataset.control,"aspect_ratio");
  assert.ok(!document.body.children[0].inert);
  media.matches=true;
  media.changed(media);
  assert.equal(motions.at(-1).cancelled,true);
  const count=motions.length;
  escape();
  assert.equal(motions.length,count);
  assert.equal(document.body.children.length,0);
  media.matches=false;
  await open("sound");
  escape();
  window.QuickSettings.reset();
  assert.equal(document.body.children.length,0);
});
test("model picker shows measured GPU headroom and only compares matching whole-card samples",async()=>{
  const {document,data,find,open,calls}=fixture();
  Object.assign(data.caps,{device:"本机",available_mb:3200,total_mb:6144,history:[
    {task:"粗剪",model:"h3",device:"本机",seconds:20,width:480,height:640,elapsed:80,peak_mb:5040,rise_mb:3600},
    {task:"粗剪",model:"h3",device:"本机",seconds:20,width:640,height:480,elapsed:90,peak_mb:6050,rise_mb:5400}
  ]});
  await open("ve-models");
  assert.match(document.body.textContent,/3200 \/ 6144 MiB/);
  assert.doesNotMatch(document.body.textContent,/5040|6050/);
  find("model-h3").click();
  assert.match(document.body.textContent,/整卡显存峰值 5040 MiB/);
  assert.match(document.body.textContent,/超过当前余量/);
  assert.doesNotMatch(document.body.textContent,/6050/);
  assert.deepEqual(calls.map(c=>c.body.action),["read"]);
});
test("only active references get one toolbar thumbnail per URL and stale image loads cannot leak",()=>{
  const {project,el,context,window}=fixture();
  const create=context.node, images=[];
  context.node=(...args)=>{
    const item=create(...args);
    if(args[0]==="img") {
      images.push(item);
      item.remove=()=>{el("attach").children=el("attach").children.filter(c=>c!==item);};
    }
    return item;
  };
  function apply(id){
    project.reference_id=id;
    project.messages=[{kind:"reference",payload:{id,url:"/api/projects/p/assets/"+id}}];
    window.QuickSettings.refresh(project);
  }
  apply("first");apply("first");apply("second");
  assert.equal(images.length,2);
  images[0].onload();
  assert.equal(el("attach").children.length,0);
  images[1].onload();
  assert.equal(el("attach").children[0],images[1]);
  window.QuickSettings.reset();
  assert.equal(el("attach").children.length,0);
});


// Preferences never require a project write. Verify both schemes and the
// caller's storage when loopback restarts on a different port.
const looks = settings.appearance;
test("rock gray and ice blue are the default, with six named night and day palettes",()=>{
  const p=looks.sanitize();
  assert.equal(p.theme,"glacier");assert.equal(p.mode,"dark");
  assert.equal(p.strength,72);assert.equal(p.glow,true);assert.equal(p.auto,null);
  assert.equal(looks.palettes.length,6);
  const {colors}=looks.resolve(p,true);
  assert.deepEqual([colors.bg,colors["panel-bg"],colors.fg,colors.accent,colors.glow,colors.muted,colors.soft,colors.line],
    ["#0E1218","#1A212B","#EFF3F8","#AEC8E4","#A1BEBF","#A8B5C3","#242E3A","#323F4E"]);
  for(const preset of looks.palettes)for(const light of [false,true]) {
    const a=looks.resolve({...p,mode:"system",theme:preset.id},light);
    assert.equal(a.mode,light?"light":"dark");assert.equal(a.safe,true);
    for(const text of ["fg","muted","accent","ready","pending","error"])for(const base of ["bg","panel-bg","soft"])
      assert.ok(looks.contrast(a.colors[text],a.colors[base])>=4.5,[preset.id,a.mode,text,base].join(" "));
    assert.ok(looks.contrast(a.colors.accent,a.colors["on-accent"])>=4.5);
  }
});
test("appearance rejects malformed values, unreadable text and invisible accents",()=>{
  const p=looks.sanitize({theme:"toString",font:"__proto__",strength:328,mode:"auto",glow:"off",
    dark:{bg:"#AABBCC;url(x)",fg:"#0e1218",accent:"#0E1218"},raw:"user message",auto:false});
  assert.equal(p.strength,100);assert.equal(p.theme,"glacier");assert.equal(p.font,"system");
  assert.equal(p.auto,false);assert.equal(p.glow,true);assert.ok(!("raw" in p)&&!("bg" in p.dark));
  const {colors,safe}=looks.resolve(p,false);
  assert.equal(safe,false);assert.equal(colors.fg,"#EFF3F8");
  assert.ok(looks.contrast(colors.accent,colors.bg)>=4.5);
  assert.equal(looks.sanitize({strength:0}).strength,0);
  assert.equal(looks.sanitize({strength:NaN}).strength,72);
});
test("per-mode edits stay readable and never leak into the other scheme",()=>{
  const p=looks.sanitize({mode:"system",dark:{bg:"#142537",fg:"#e6e7e8",accent:"#8eced3"},light:{accent:"#872020"}});
  assert.equal(looks.resolve(p,false).colors.accent,"#8ECED3");
  assert.equal(looks.resolve(p,true).colors.accent,"#872020");
  assert.equal(looks.resolve(p,false).colors.fg,"#E6E7E8");
  assert.notEqual(looks.resolve(p,true).colors.bg,"#142537");
  assert.equal(looks.resolve({...p,dark:{bg:"#FFFFFF",fg:"#050505"}},false).safe,false);
});
test("changing loopback port restores only this workspace and profile's appearance",()=>{
  const key=looks.scope("one","alice");
  const doc={cookie:"ve_profile=private"}, store=looks.storage(doc,()=>null);
  const value=looks.sanitize({theme:"iris",mode:"light",auto:false,reduce:true,glow:false,light:{fg:"#171717"}});
  assert.equal(store.save(key,{...value,raw:"not a preference"}),"");
  assert.match(doc.cookie,/SameSite=Strict/);assert.doesNotMatch(doc.cookie,/alice|not.a.preference/);
  const next=looks.storage(doc,()=>null);
  assert.deepEqual(next.load(key),value);
  assert.deepEqual(next.load(looks.scope("two","alice")),looks.sanitize());
  assert.deepEqual(next.load(looks.scope("one","bob")),looks.sanitize());
});
test("private mode keeps a usable session when cookies or storage are blocked",()=>{
  const key=looks.scope("one","viewer"), broken={get cookie(){return key+"=%xx";},set cookie(v){throw new Error("denied");}};
  const data=new Map(), local=()=>({setItem:(k,v)=>data.set(k,v),getItem:k=>data.get(k)});
  const value=looks.sanitize({theme:"terra",strength:12});
  const first=looks.storage(broken,local);
  assert.match(first.save(key,value),/当前浏览器地址/);
  assert.deepEqual(looks.storage(broken,local).load(key),value);
  const session=looks.storage(broken,()=>{throw Error("blocked");});
  assert.deepEqual(session.load(key),looks.sanitize());
  assert.match(session.save(key,value),/当前页面/);assert.deepEqual(session.load(key),value);
});
