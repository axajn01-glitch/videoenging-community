// Exercise the modules actually served by the offline workbench.
const bundle = require('node:fs').readFileSync(require('node:path').join(__dirname,'../web/app.js'),'utf8');
const modulesInOrder = {
  formats: 'function veFormatGeometry(',
  params: 'function veParamCrop(',
  plan: 'function veDirectionRules(',
  revision: 'function veRevisionTools(',
  assist: 'let veInstance=null;',
  end: 'function canUseDesk() {'
};
function section(name) {
  const keys=Object.keys(modulesInOrder);
  const first=bundle.indexOf(modulesInOrder[name]);
  const limit=bundle.indexOf(modulesInOrder[keys[keys.indexOf(name)+1]]);
  if(first < 0 || limit <= first) throw Error('Missing module '+name);
  return bundle.slice(first,limit);
}

// formats
{
  const test=require("node:test");
  const assert=require("node:assert/strict");
  const vm=require("node:vm");
  const moduleText=section('formats');
  const geometry=vm.runInNewContext(moduleText+";veFormatGeometry");
  const close=(a,b)=>assert.ok(Math.abs(a-b)<1e-6,a+" ≠ "+b);
  const ratios=["自适应","1:1","9:16","16:9","3:4","4:3","3:2","2:3","4:5","5:4","21:9"];

  test("crops stay within the actual source for all ratios, edges and pan limits",()=>{
    for (const [w,h] of [[480,640],[1920,1080],[1279,719],[640,640]]) {
      for (const label of ratios) {
        for (const long of [1024,2048,4096]) {
          for (const p of [-3,.5,Infinity,2]) {
            const {crop:c,target:t}=geometry(w,h,label,long,p,p);
            const [a,b]=label==="自适应"?[w,h]:label.split(":").map(Number);
            close(c.w/c.h,a/b);
            assert.ok(c.x>=0 && c.y>=0 && c.x+c.w<=w+1e-6 && c.y+c.h<=h+1e-6);
            assert.ok(c.kept>0 && c.kept<=100);
            assert.equal(Math.max(t.width,t.height),long);
            assert.equal(t.width%2+t.height%2,0);
            if (label==="自适应") {close(c.w,w);close(c.h,h);assert.equal(c.kept,100);}
          }
        }
      }
    }
    const g=geometry(480,640,"9:16",1024);
    assert.equal(g.crop.x,60);
    assert.equal(g.crop.kept,75);
    assert.equal(g.crop.enlargement,1.6);
    assert.equal(g.target.width,576);
    assert.equal(g.target.height,1024);
    assert.equal(geometry(1920,1080,"16:9",1024).crop.enlargement,1);
  });
  test("pixel estimates need no asset; original framing and retained area do",()=>{
    for (const invalid of [0,NaN,Infinity,-1,.4,undefined]) {
      assert.equal(geometry(480,invalid,"自适应",4096),null);
      assert.equal(geometry(invalid,640,"3:4",1024).crop,null);
    }
    assert.equal(geometry(400,600,"4:0",1024),null);
    assert.equal(geometry(400,600,"4:3",8192),null);
    assert.equal(geometry(400,600,"4:3:2",1024),null);
  });

  class Element {
    constructor(tag) {
      this.tag=tag;this.children=[];this.handlers={};this.style={};this.draws=[];
      this.ctx={fillRect(){},strokeRect(){},drawImage:(img,...args)=>this.draws.push(args)};
    }
    append(...items){this.children.push(...items);}
    getContext(){return this.ctx;}
    setAttribute(k,v){this[k]=v;}
    getAttribute(k){return this[k];}
    addEventListener(k,cb){this.handlers[k]=cb;}
    fire(k,data={}){this.handlers[k](data);}
    contains(t){return this===t || this.children.some(c=>c.contains(t));}
    setPointerCapture(id){this.capture=id;}
    getBoundingClientRect(){return {width:240,height:320};}
    all(){return [this,...this.children.flatMap(c=>c.all())];}
  }

  const url="/api/projects/a-2/assets/b-67";
  function setup(image,source) {
    const images=[];
    const mount=vm.runInNewContext(moduleText+";veFormats",{
      document:{createElement:t=>{const e=new Element(t);if(t==="img") images.push(e);return e;}}
    });
    const root=new Element("div");
    mount(root,Object.freeze({image,orientation:"竖屏",source}));
    const find=tag=>root.all().find(x=>x.tag===tag), panel=find("details");
    const button=t=>root.all().find(x=>x.tag==="button"&&x.textContent===t);
    const frame=find("canvas");
    const open=()=>{panel.open=true;panel.fire("toggle");};
    const status=()=>root.all().find(x=>x.role==="status").textContent;
    return {images,panel,button,open,status,frame,find};
  }

  test("project asset is lazy, no external or unregistered images are fetched",()=>{
    for (const bad of [null,"",{}, "https://example.test/frame", "//external/f",
      "/api/projects/p/assets/a?url=outside", "file:///film", "/api/projects/p/assets/..",
      "/api/projects/p/assets/%2e%2e", "data:image/svg+xml;base64,PK"]) {
      const ui=setup(bad);
      ui.open();
      for (const r of ratios) ui.button(r).fire("click");
      assert.equal(ui.images.length,0);
      assert.equal(ui.frame.style.display,"none");
      assert.ok(ui.status().includes("参考尺寸"));
      ui.button("自适应").fire("click");
      assert.ok(ui.status().includes("需读取"));
    }
    const ui=setup(url);
    assert.equal(ui.images.length,0);
    ui.open();
    assert.equal(ui.images.length,1);
    assert.equal(ui.images[0].src,url);
    ui.images[0].fire("error");
    assert.equal(ui.frame.style.display,"none");
    ui.open();
    assert.equal(ui.images.length,1);
  });

  test("existing source is reused, pointer and keyboard pan only the preview",()=>{
    const img=Object.assign(new Element("img"),{src:url,naturalWidth:480,naturalHeight:640,complete:true});
    const {images,open,frame,button,status,find}=setup(url,img);
    open();
    assert.equal(images.length,0);
    assert.equal(button("取景框居中").disabled,true);
    button("9:16").fire("click");
    assert.equal(button("9:16")["aria-pressed"],"true");
    assert.match(status(),/保留约 360 × 640（75%）/);
    assert.match(status(),/1.60 倍/);
    const x=()=>frame.draws.at(-1)[0];
    assert.equal(x(),60);
    frame.fire("pointerdown",{pointerId:7,button:0,clientX:20,clientY:9});
    frame.fire("pointermove",{pointerId:8,clientX:64,clientY:9});
    assert.equal(x(),60);
    frame.fire("pointermove",{pointerId:7,clientX:34,clientY:9});
    close(x(),88);
    frame.fire("pointermove",{pointerId:7,clientX:550,clientY:9});
    assert.equal(x(),120);
    frame.fire("pointercancel",{pointerId:7});
    frame.fire("pointermove",{pointerId:7,clientX:0,clientY:9});
    assert.equal(x(),120);
    const key=key=>frame.fire("keydown",{key,preventDefault(){},stopPropagation(){}});
    key("ArrowLeft");
    close(x(),114);key("Home");assert.equal(x(),60);
    const select=find("select");
    select.value="4096";select.fire("change");
    assert.match(status(),/2304 × 4096/);
    button("16:9").fire("click");
    assert.equal(frame.draws.at(-1)[1],185);
    key("ArrowUp");close(frame.draws.at(-1)[1],166.5);
    button("取景框居中").fire("click");
    assert.equal(frame.draws.at(-1)[1],185);
    assert.equal(img.src,url);
  });

  test("actual parameter page keeps composition separate from changes and rejects another project",()=>{
    const params=section('params');
    class UI extends Element {
      constructor(t) {super(t);this.dataset={};}
      get childElementCount(){return this.children.length;}
      querySelectorAll(t){return this.all().filter(n=>n.tag===t);}
      replaceChildren(...items){this.children=items;}
      focus(){}
    }
    let dirty,writes=0;
    const root=new UI("div"), images=[];
    const render=vm.runInNewContext(moduleText+"\n"+params+"\n;veParams",{
      document:{createElement:t=>{const e=new UI(t);if(t==="img")images.push(e);return e;}}
    });
    const paramsCtx={
      root,project:{id:"a-2",messages:[]},prefs:{defaults:{},project:{},muted:[]},
      shot:{image:url},writable:true,valid:()=>true,paramsDirty:f=>{dirty=f;},
      applyParams:()=>{writes++;return true;}
    };
    const open=()=>{
      const panel=root.querySelectorAll("details").find(d=>d.children[0].textContent.includes("试构图"));
      assert.ok(panel);
      panel.open=true;
      panel.fire("toggle");
      const b=root.querySelectorAll("button").find(n=>n.textContent==="21:9");
      b.fire("click");
      assert.equal(dirty(),false);
      assert.equal(writes,0);
      return panel;
    };
    render(paramsCtx);
    Object.assign(images[0],{naturalWidth:800,naturalHeight:600,complete:true});
    const preview=open();
    assert.equal(images.length,1);
    assert.ok(preview.querySelectorAll("canvas")[0].draws.length>0);
    paramsCtx.project.id="other";
    render(paramsCtx);
    const next=open();
    assert.equal(images.filter(i=>i.src).length,1);
    assert.equal(next.querySelectorAll("canvas")[0].draws.length,0);
  });
}

// params
{
  // No device or network required.
  const vm=require("node:vm");
  const assert=require("node:assert/strict");
  const test=require("node:test");
  const source=section('params');
  const plain=x=>JSON.parse(JSON.stringify(x));
  function setup(extra={}) {
    const calls=[],images=[],imageRefs=[],paints=[],formats=[];
    class El {
      constructor(tag) {this.tag=tag;this.children=[];this.dataset={};this.style={};this.textContent="";}
      set src(url) {images.push(url);imageRefs.push(this);}
      getContext(){return {drawImage(...args){paints.push(args.slice(1));},strokeRect(){}};}
      append(...items){this.children.push(...items);}
      get childElementCount(){return this.children.length;}
      replaceChildren(...items){this.children=items;}
      setAttribute(k,v){this[k]=v;}
      addEventListener(k,f){this[k]=f;}
      focus(){}
      contains(n){return this===n || this.children.some(c=>c.contains(n));}
      querySelectorAll(tag){return this.children.flatMap(c=>[...(c.tag===tag?[c]:[]),...c.querySelectorAll(tag)]);}
      text(){return [this.textContent,...this.children.map(c=>c.text())].join(" ");}
    }
    const box=vm.createContext({document:{createElement:t=>new El(t)},veFormats:(node,params)=>formats.push(params)});
    vm.runInContext(source,box);
    let dirty;
    const root=new El("div");
    const ctx={root,valid:()=>true,writable:true,project:{id:"p"},prefs:{defaults:{},project:{},muted:[]},
      paramsDirty:f=>{dirty=f;},applyParams:async payload=>{calls.push(plain(payload));return false;},...extra};
    box.veParams(ctx);
    function b(k) {
      const elem=root.querySelectorAll("button").find(b=>b.dataset.param===k);
      assert.ok(elem,"Missing "+k);
      return elem;
    }
    return {root,ctx,b,click:k=>b(k).click(),dirty:()=>dirty(),calls,box,images,imageRefs,paints,formats};
  }
  test("real dimensions, inherited preview and explicit per-film override match actual precedence",()=>{
    const prefs={project:{sound:"无声"},defaults:{sound:"旁白",aspect_ratio:"横屏"},muted:["sound"]};
    const {root,dirty,b,click,calls}=setup({prefs});
    assert.match(root.text(),/640 × 480/);
    assert.match(root.text(),/画幅来自个人默认，声音来自本片指定/);
    assert.equal(dirty(),false);
    assert.equal(b("apply").disabled,true);
    click("aspect_ratio-横屏"); // freeze an inherited value
    assert.equal(dirty(),true);
    click("defaults");click("aspect_ratio-竖屏");
    assert.match(root.text(),/480 × 640/);
    assert.match(root.text(),/本片将使用横屏和无声/);
    click("project");click("aspect_ratio-");
    assert.match(root.text(),/竖屏 · 3:4/);
    click("reset");
    assert.equal(dirty(),false);
    assert.equal(calls.length,0);
    assert.deepEqual(prefs.project,{sound:"无声"});
  });
  test("only changed fields sent together, forget explicitly confirmed, failed save keeps draft",async()=>{
    const {b,click,calls,dirty,root}=setup({prefs:{defaults:{sound:"无声"},project:{aspect_ratio:"横屏"},muted:[]}});
    click("aspect_ratio-");click("sound-旁白");
    click("defaults");click("mute-aspect_ratio");click("forget-sound");
    assert.equal(b("apply").disabled,true);
    click("keep");click("forget-sound");click("forget");click("forget-sound");
    assert.match(root.text(),/无声/);
    click("forget-sound");click("forget");click("aspect_ratio-横屏");
    await click("apply");
    assert.deepEqual(calls,[{project:{aspect_ratio:"",sound:"旁白"},defaults:{aspect_ratio:"横屏"},
      muted:["aspect_ratio"],forget:["sound"],models:{}}]);
    assert.equal(dirty(),true);
    assert.match(root.text(),/草稿仍保留/);
  });
  test("repeated clicks, busy project, detached buttons and stale profile cannot submit",async()=>{
    let resolve,n=0;
    const {b,click,ctx}=setup({applyParams:()=>{n++;return new Promise(r=>{resolve=r;});}});
    click("sound-旁白");
    const stale=b("apply");
    click("sound-无声");stale.click();
    assert.equal(n,0);
    const inFlight=click("apply");click("apply");
    assert.equal(n,1);
    ctx.valid=()=>false;
    resolve(false);await inFlight;
    click("apply");assert.equal(n,1);
    const busy=setup({writable:false});
    busy.click("sound-无声");busy.click("apply");
    assert.equal(busy.dirty(),false);
    assert.deepEqual(busy.calls,[]);
  });
  test("hints require explicit choices, ignore and apply independently; unsupported ratios never remap",()=>{
    const {box,click,calls,root}=setup({prompt:"请做横版短片，无声"});
    click("skip-sound");click("hint-aspect_ratio");
    assert.match(root.text(),/横屏 · 4:3 · 环境声/);
    assert.deepEqual(calls,[]);
    for (const prompt of ["请做 16:9 横屏","4K横版","不要横屏","竖屏和横屏","不要旁白","旁白或静音"])
      assert.equal(box.veParamHints(prompt).some(h=>h.value),false,prompt);
  });
  test("only locally verified routes can be selected, locked route and hidden candidates never submitted",async()=>{
    const model=(id,task="粗剪",details={})=>({task,id,label:id,available:true,selectable:true,...details});
    const {root,click,calls}=setup({caps:{models:[
      model("a","粗剪",{selected:true}),model("b"),model("missing","粗剪",{available:false}),model("unrelated","单镜预览"),
      model("unknown","粗剪",{available:undefined}),model("lock","首帧",{selected:true,selectable:false}),model("hidden","首帧")]}});
    assert.doesNotMatch(root.text(),/missing|unknown|hidden|unrelated/);
    assert.match(root.text(),/lock/);
    click("model-粗剪-b");await click("apply");
    assert.deepEqual(calls[0].models,{"粗剪":"b"});
  });
  test("estimates strictly match local device, duration, dimensions, task and model",()=>{
    const {box}=setup();
    const match={task:"粗剪",device:"test",model:"foo",width:480,height:640,seconds:20,elapsed:8,peak_mb:145};
    const caps={task:"粗剪",device:"test",seconds:20,history:[match,{...match,elapsed:9.7,peak_mb:199}]};
    for(const key of ["task","device","model","seconds","width","height"]) caps.history.push({...match,[key]:"wrong",elapsed:300,peak_mb:999});
    assert.deepEqual(plain(box.veParamEstimate(caps,"foo",480,640)),{n:2,low:8,high:10,peak:199});
    assert.equal(box.veParamEstimate(caps,"foo",640,480),null);
    assert.equal(box.veParamEstimate({...caps,device:null},"foo",480,640),null);
  });
  test("only this project's registered image path enters crop preview; no image URL in settings",()=>{
    for(const url of ["https://example.test/a.jpg","/api/projects/other/assets/x","/api/projects/p/assets/../x","data:text/html,x"])
      assert.deepEqual(setup({shot:{image:url}}).images,[]);
    const url="/api/projects/p/assets/x";
    for (const reference_id of [null,"other"])
      assert.deepEqual(setup({project:{id:"p",reference_id,messages:[{kind:"reference",payload:{url,id:"x"}}]}}).images,[]);
    const {box,images,formats,click}=setup({project:{id:"p",messages:[{kind:"reference",payload:{url}}]}});
    click("aspect_ratio-横屏");
    assert.deepEqual(images,[url]);
    assert.equal(formats.at(-1).orientation,"横屏");
    assert.equal(formats.at(-1).image,url);
    assert.deepEqual(plain(box.veParamCrop(1280,720,480,640)),{x:370,y:0,w:540,h:720,loss:58});
    assert.equal(box.veParamCrop(0,128,480,640),null);
  });
  test("a conflicting reference warns but never changes the draft before selection, late images are ignored",async()=>{
    const {imageRefs,paints,dirty,root,click,ctx,calls}=setup({shot:{image:"/api/projects/p/assets/img"}});
    const img=imageRefs[0];
    Object.assign(img,{naturalWidth:1280,naturalHeight:720});
    img.onload();
    assert.equal(dirty(),false);
    assert.match(root.text(),/损失 58%/);
    assert.deepEqual(paints[1].slice(0,4),[370,0,540,720]);
    click("hint-crop");
    assert.equal(dirty(),true);
    assert.match(root.text(),/横屏 · 4:3/);
    await click("apply");
    assert.deepEqual(calls,[{project:{aspect_ratio:"横屏"},defaults:{},muted:[],forget:[],models:{}}]);
    const n=paints.length;
    ctx.valid=()=>false;img.onload();
    assert.equal(paints.length,n);
  });
}

// plan
{
  const test = require('node:test');
  const assert = require('node:assert/strict');
  const vm = require('node:vm');
  const path = require('node:path');
  const file=section('plan');

  class Element {
    constructor(tagName) { this.tagName=tagName;this.children=[];this.handlers={};this.value="";this.textContent=""; }
    addEventListener(e,f){this.handlers[e]=f;}
    setAttribute(k,v){this[k]=v;}
    append(...items){this.children.push(...items);}
    replaceChildren(...items){this.children=items;}
    flatten(){return [this,...this.children.flatMap(c=>c.flatten())];}
    contains(child){return this.flatten().includes(child);}
    named(t,n=0){
      const item=this.flatten().filter(c=>c.textContent===t)[n];
      assert.ok(item,"missing "+t);return item;
    }
    click(t,n){return this.named(t,n).handlers.click();}
    enter(t,v,event='input'){
      const field=this.named(t).children[0];
      field.value=String(v);field.handlers[event]();return field;
    }
    focus(){}
  }
  const api=vm.runInNewContext(file+';({vePlan,veBeats,veDirectionRules})',{
    document:{createElement:t=>new Element(t)},window:{confirm:()=>true}
  });
  const inspect=o=>JSON.parse(JSON.stringify(o));
  function scenario() {
    const records=[],drafts=[],views=[],warnings=[],jumps=[];
    const shot={index:3,title:'红杯',action:'左手伸手，拿起红杯，再放回桌上',end:'放回桌上'};
    const cut={shot:3,timeline_start:10,timeline_end:15};
    const ctx={
      project:{id:'fixture',active_version_job:'v2',status:'completed',messages:[{role:'user',text:'竖屏拍摄。保留红杯。'}]},
      film:{job:'v2',cuts:[cut]},shot,cut,time:12.875,prompt:'',model:{shots:[shot]},
      data:{},root:new Element('main'),prefs:{defaults:{aspect_ratio:'横屏'}},
      writable:true,valid:()=>true,
      save:async()=>{records.push(inspect(ctx.data));return true;},
      draft:v=>drafts.push(v),view:(...a)=>views.push(a),notify:v=>warnings.push(v),jump:(...a)=>jumps.push(a)
    };
    return {ctx,r:ctx.root,records,drafts,views,warnings,jumps};
  }

  test('director uses observed action and explicit memory without overriding fixed framing',()=>{
    const {ctx}=scenario();
    ctx.memory={values:{景别:'特写',运镜:'跟拍'}};
    ctx.data.intent="不要运镜\n必须左手拿红杯";
    const {ideas,check,withIntent}=api.veDirectionRules(ctx);
    const list=ideas(ctx.shot.action);
    assert.equal(list.length,4);
    assert.ok(list.every(item=>item.move==="固定机位"&&item.text.includes("红杯")));
    assert.ok(list.some(item=>item.size==="手部特写"));
    assert.match(withIntent('停顿'),/左手拿红杯/);
    assert.ok(check('右手拿红杯','跟拍').length>=2);
    assert.equal(check('不要右手拿红杯').length,0);
  });
  test('preflight distinguishes advisories, unbound imagery and model availability',()=>{
    const {ctx}=scenario();
    ctx.caps={models:[{label:"A",selected:true,available:false,reason:"缺少依赖"},{label:"B",selected:false,available:false}]};
    const issues=api.veDirectionRules(ctx).check("用首帧和参考图，竖屏，拿起红杯，停顿，放回，转身，离开，4K");
    const list=issues.map(x=>x.msg).join(" ");
    for(const s of ["首帧","参考图","横屏","缺少依赖","动作","显存"]) assert.match(list,new RegExp(s));
    assert.doesNotMatch(list,/B 当前不可用/);
    ctx.shot.image="/local";
    ctx.film.reference={url:"/local"};
    assert.equal(api.veDirectionRules(ctx).check('用首帧和参考图').length,1);
  });
  test('explicitly adopting and saving a plan leaves original messages and camera settings intact',async()=>{
    const {ctx,r,drafts,records}=scenario();
    const before=inspect(ctx.project);
    api.vePlan(ctx);
    assert.deepEqual(ctx.data,{});
    await r.click("＋ 保留红杯");
    await r.click("采用此方案",1);
    await r.click("保存意图与方案");
    assert.equal(records.length,1);
    assert.equal(drafts.length,0);
    assert.match(records[0].plan[3].text,/手部特写/);
    await r.click("放入对话草稿");
    assert.match(drafts[0],/第3镜.*手部特写.*\n必须保留：保留红杯/);
    assert.deepEqual(ctx.project,before);
    ctx.valid=()=>false;
    await r.click("放入对话草稿");
    assert.equal(drafts.length,1);
  });
  test('split and reorder a pause without crossing boundaries or touching footage',async()=>{
    const {ctx,r,records,drafts,warnings}=scenario();
    const original=inspect(ctx.cut);
    api.veBeats(ctx);
    assert.deepEqual(ctx.data,{});
    await r.click("之前加停顿",1);
    const {rows}=ctx.data.beats[3];
    assert.equal(rows[1].text,"停顿");
    await r.click("前移");
    assert.equal(ctx.data.beats[3].rows[0].text,"停顿");
    r.enter("结束秒数",1.25,"change");
    assert.equal(ctx.data.beats[3].rows[0].end,1.25);
    r.enter("结束秒数",9,"change");
    assert.equal(warnings.length,1);
    assert.equal(ctx.data.beats[3].rows[0].end,1.25);
    await r.click("保存节奏");
    assert.equal(records[0].beats[3].rows.at(-1).end,5);
    await r.click("放入对话草稿");
    assert.match(drafts[0],/0–1.25 秒 停顿/);
    assert.deepEqual(ctx.cut,original);
  });
  test('absolute annotations stay in the active cut and round-trip a precise seek',async()=>{
    const {ctx,r,views,warnings,records}=scenario();
    api.veBeats(ctx);
    r.enter("看片意见","碰到杯柄前停一下");
    await r.click("添加批注");
    assert.deepEqual(records[0].notes,[{job:"v2",shot:3,time:12.875,offset:2.875,text:'碰到杯柄前停一下'}]);
    await r.click('回看');
    assert.deepEqual(views,[["v2",3,12.875]]);
    await r.click('编辑');
    r.enter('成片秒数',15);
    await r.click("保存修改");
    assert.equal(warnings.length,1);
    assert.equal(ctx.data.notes[0].time,12.875);
    r.enter('成片秒数',10);
    await r.click("保存修改");
    assert.equal(ctx.data.notes[0].time,10);
    assert.equal(ctx.data.notes.length,1);
    await r.click("删除");
    assert.equal(ctx.data.notes.length,0);
  });
  test('refused saves and stale controls cannot add a phantom note',async()=>{
    const {ctx,r,views}=scenario();
    ctx.save=async()=>false;
    api.veBeats(ctx);
    r.enter("看片意见","再慢些");
    await r.click("添加批注");
    assert.equal(ctx.data.notes?.length||0,0);
    ctx.valid=()=>false;
    await r.click("添加批注");
    assert.equal(ctx.data.notes?.length||0,0);
    assert.equal(views.length,0);
  });
  test('hand-entered durations do not create film annotations',async()=>{
    const {ctx,r}=scenario();
    ctx.film={job:"v1"};
    api.veBeats(ctx);
    r.enter("预计秒数",5);
    await r.click("按预计时长安排");
    assert.equal(ctx.data.beats[3].duration,5);
    assert.equal(r.flatten().some(c=>c.textContent==="添加批注"),false);
  });

  test('only explicit adoption stores choices, rewriting clears all recommendation metadata',async()=>{
    const {ctx,r}=scenario();
    const values={景别:'远景',运镜:'摇摄',风格:'绘画',节奏:'舒缓'};
    ctx.memory={values};
    api.vePlan(ctx);
    assert.ok(!ctx.data.plan);
    await r.click("采用此方案",3);
    assert.deepEqual(inspect(ctx.data.plan[3].choices),values);
    r.enter("采用的拍法 · 可修改","改用特写");
    assert.ok(!ctx.data.plan[3].choices);
    assert.equal(ctx.memory.values.景别,"远景");
  });
  test('preflight inspects other shots, never setting state on an idle visit',()=>{
    const {ctx}=scenario();
    ctx.model.shots.push({index:4,title:"按选中的首帧继续拍"});
    const evidence=api.veDirectionRules(ctx).check('红杯放回桌上');
    assert.match(evidence[0].msg,/第 4 镜提到首帧/);
    assert.deepEqual(ctx.data,{});
  });
  test('ambiguous cuts and stale notes do not leak to the selected frame',()=>{
    const {ctx,r}=scenario();
    ctx.data.notes=[{job:'v1',shot:3,time:10.2,text:'旧版文字'},{job:'v2',shot:2,time:10.2,text:'邻镜文字'}];
    api.veBeats(ctx);
    assert.ok(!r.flatten().some(n=>n.textContent.includes("文字")));
    ctx.film.cuts.push({...ctx.cut});
    assert.equal(api.veDirectionRules(ctx).knownCut,false);
  });
}

// revision
{
  const test = require("node:test");
  const assert = require("node:assert/strict");
  const fs = require("node:fs");
  const path = require("node:path");
  const vm = require("node:vm");

  class Element {
    constructor(tag) { this.tag=tag;this.children=[];this.handlers={}; }
    append(...kids) { this.children.push(...kids); }
    replaceChildren(...kids) { this.children=kids; }
    addEventListener(event,fn) { this.handlers[event]=fn; }
    setAttribute(k,v) { this[k]=v; }
    all() { return [this,...this.children.flatMap(e=>e.all())]; }
    content(){return this.all().map(e=>e.textContent||"").join(" ");}
    match(label) {
      const node=this.all().find(el=>el.textContent===label||el["aria-label"]===label);
      assert.ok(node,"Missing "+label);return node;
    }
    enter(label,value,event="input"){
      let field=this.match(label);
      if(field.tag==="label")field=field.children[0];
      if (field.type==="checkbox") field.checked=value;
      else field.value=value;
      field.handlers[event]();
    }
    click(label){return this.match(label).handlers.click();}
  }
  const code=section('revision');
  const api=vm.runInNewContext(code+";({veRevision,veStory,t:veRevisionTools()})",{document:{createElement:t=>new Element(t)}});
  const clean=x=>JSON.parse(JSON.stringify(x));
  function fixture(){
    const messages=[],versions=[];
    for (const job of ["a","b","z"]) {
      const number=versions.length+1;
      const shots=[1,2,3].map(index=>({index,job,title:"测试"+index,
        reference:{sha256:"1".repeat(64)},first_frame:{sha256:"2".repeat(64)},
        video:{url:"/v.mp4",sha256:(job==="b"&&index===2?"d":"a").repeat(64)}}));
      const cuts=shots.map(({index:i,video})=>({shot:i,timeline_start:i*5-5,timeline_end:i*5,
        source_sha256:video.sha256,source_frames:111,fps:"16/1",in_frame:8,out_frame_exclusive:88,sound:{mode:"环境声"}}));
      const director_shots=shots.map(({index})=>({index,token:"opaque",action:job==="b"&&index===2?"抬手":"低头"}));
      messages.push({kind:"video",payload:{job,shots,cuts,video:{url:"/"+job+".mp4"}}});
      versions.push({job,number,mode:"rough_cut",source_job:job==="b"?"a":null,changed_indices:job==="b"?[2]:[],active:job==="b",director_shots});
    }
    const film=messages[1].payload;
    const project={id:"p",status:"completed",versions,messages,active_version_job:"b",
      continuity:{job:"b",pairs:{1:{start:"她穿着蓝外套，右手拿着杯子",end:"杯子在桌上",decision:"intentional"}}}};
    const shots=film.shots.map(({index,title})=>({index,title,action:"拿起红杯",start:"低头",end:"放回桌上",
      directorJob:"b",directorToken:"opaque",changed:index===2}));
    const root=new Element("main"),views=[],saves=[],notices=[],jumps=[];
    const ctx={root,project,film,cut:film.cuts[1],model:{shots,label:"第 2 版",canRetake:true},shot:shots[1],
      valid:()=>true,writable:true,data:{intent:"必须左手拿杯"},view:(...args)=>views.push(args),jump:(...a)=>jumps.push(a),
      save:async()=>{saves.push(clean(ctx.data));return true;},notify:t=>notices.push(t)};
    return {ctx,root,views,saves,notices,jumps};
  }
  test("diagnosis keeps requests separate from evidence for source trim and one-shot retakes",()=>{
    const {ctx}=fixture(),t=api.t;
    const d=(note,source,c=ctx.cut)=>t.diagnose(2,c,{kind:"按描述分析",source,note},ctx.data.intent);
    assert.equal(d("动作太急","未看").route,"review");
    assert.equal(d("动作太急","已有").route,"trim");
    assert.deepEqual(clean(d("动作太急","已有").h),[.5,23/16]);
    assert.equal(d("动作太急","已有",{...ctx.cut,in_frame:0,out_frame_exclusive:111}).route,"review");
    assert.equal(d("人物首帧换人","缺少").route,"review");
    assert.equal(d("跨镜换手","缺少").route,"story");
    assert.equal(d("旁白太急","缺少").area,"声音");
    assert.equal(d("第3镜也要放慢动作","缺少").route,"review");
    assert.equal(d("全片动作太快","缺少").route,"review");
    assert.equal(d("动作太急","缺少").route,"retake");
    assert.equal(d("动作太急，不要重拍","缺少").route,"review");
    ctx.data.intent="只能剪辑";
    assert.equal(d("动作太急","缺少").seed,"");
    for(const x of [{fps:"0/0"},{fps:""},{fps:"12/1/2"},{in_frame:-1},{timeline_end:null},{out_frame_exclusive:112}])
      assert.equal(t.handles({...ctx.cut,...x}),null);
  });
  test("reuse only matching annotations, guard stale controls, pass seed to the exact shot without submitting",async()=>{
    const {ctx,root,views,saves}=fixture();
    const original=clean(ctx.project);
    ctx.data.notes=[{shot:2,time:5,text:"拿杯前停一下"},{shot:3,time:7,text:"错误镜号"},
      {shot:2,time:8,job:"a",text:"不同版本"},{shot:2,time:10,text:"越界"}];
    api.veRevision(ctx);
    assert.doesNotMatch(root.content(),/错误镜号|不同版本|越界/);
    await root.click("加入意见");
    root.enter("源片有目标动作吗","缺少");
    assert.match(root.content(),/只重拍第 2 镜/);
    await root.click("保存本镜意见");
    assert.deepEqual(saves[0].problem[2],{note:"拿杯前停一下",kind:"按描述分析",at:5,source:"缺少"});
    assert.equal(views.length,0);
    await root.click("带入单镜修改");
    assert.deepEqual(views,[["b",2,5,false,"拿杯前停一下\n保留要求：必须左手拿杯"]]);
    ctx.valid=()=>false;
    await root.click("带入单镜修改");
    assert.equal(views.length,1);
    assert.deepEqual(ctx.project,original);
  });
  test("version evidence follows source job even with a newer candidate, unknown fields stay unknown",async()=>{
    const {ctx,root,views}=fixture();
    const first=ctx.project.messages[0].payload;
    ctx.film.cuts[0].sound.mode="无声";
    ctx.film.cuts[0].timeline_end=4.5;
    ctx.film.cuts[0].out_frame_exclusive=80;
    delete ctx.film.shots[0].reference;
    ctx.film.shots[2].job="wrong";
    const rows=api.t.compare(first,ctx.film,...ctx.project.versions);
    assert.deepEqual(clean(rows[0].changed),["取用范围","时长","声音模式"]);
    assert.deepEqual(clean(rows[0].unknown),["参考图"]);
    assert.deepEqual(clean(rows[1].changed),["源片","动作记录"]);
    assert.deepEqual(clean(rows[2].same),[]);
    api.veRevision(ctx);
    assert.match(root.content(),/第 1 版 → 第 2 版/);
    await root.click("并排看片");
    assert.deepEqual(views,[["b",2,null,true]]);
    root.enter("与第 2 版对照","第 3 版","change");
    assert.match(root.content(),/手动对照/);
    assert.doesNotMatch(root.content(),/并排看片|重拍记录/);
    await root.click("只看第 3 版");
    assert.deepEqual(views.at(-1),["z",2]);
    assert.equal(ctx.project.active_version_job,"b");
  });
  test("missing source is never inferred from the most recent completed version",()=>{
    const {ctx,root}=fixture();
    ctx.project.versions[1].source_job="deleted";
    api.veRevision(ctx);
    assert.match(root.content(),/缺少指定来源版/);
    assert.doesNotMatch(root.content(),/并排看片|只看第 3 版|第 3 版 →/);
  });
  test("story state respects the active review, user corrections and original project data",async()=>{
    const {ctx,root,saves,jumps}=fixture();
    const before=clean(ctx.project);
    api.veStory(ctx);
    assert.match(root.content(),/跨镜记录 · 她穿着蓝外套|文字推测/);
    assert.match(root.content(),/第 1 镜收尾 → 第 2 镜开场 · 有改动/);
    assert.match(root.content(),/第 2 镜收尾 → 第 3 镜开场 · 有改动/);
    assert.match(root.content(),/有意变化/);
    root.enter("开场 · 服装","灰色外套");
    root.enter("收尾 · 道具与归属","红杯放回桌上");
    root.enter("本人已核对所填内容 ",true,"change");
    assert.match(root.content(),/本人确认/);
    await root.click("保存本镜记录");
    assert.deepEqual(saves[0].story,{2:{start:{outfit:"灰色外套"},end:{prop:"红杯放回桌上"},confirmed:true}});
    await root.click("查看第 3 镜");
    assert.deepEqual(jumps,[["story",3]]);
    const originalStory=clean(ctx.data);
    const other={...ctx,root:new Element("main"),data:{},project:{...ctx.project,continuity:{job:"z",pairs:ctx.project.continuity.pairs}}};
    api.veStory(other);
    assert.doesNotMatch(other.root.content(),/灰色外套|她穿着蓝外套|有意变化/);
    root.enter("收尾 · 人物与位置","窗边");
    assert.equal(ctx.data.story[2].confirmed,false);
    await root.click("恢复分镜原记录");
    assert.equal(ctx.data.story,undefined);
    ctx.data=originalStory;
    root.replaceChildren();api.veStory(ctx);
    assert.equal(root.match("开场 · 服装").value,"灰色外套");
    ctx.valid=()=>false;
    root.enter("开场 · 服装","白色外套");
    assert.equal(ctx.data.story[2].start.outfit,"灰色外套");
    assert.deepEqual(ctx.project,before);
  });
  test("proposal corrections only flag adjacent edges, never join gaps or infer unseen story state",()=>{
    const {ctx}=fixture();
    const shots=ctx.model.shots.map(s=>({...s,changed:false}));
    const story={2:{end:{prop:"放回桌上"}}};
    assert.deepEqual(clean(api.t.edges(shots,2,story,{}).map(e=>e.affected)),[false,true]);
    assert.equal(api.t.edges(shots.filter(s=>s.index!==2),3,story,{}).length,0);
    assert.equal(api.t.snapshot(shots[0],"start",{},{}).values.prop.source,"未记录");
  });
  test("source review and trim limits use only the current take; a new director token invalidates handoff",async()=>{
    const {ctx,root,views,notices}=fixture();
    const sources=[];
    ctx.source=i=>sources.push(i);
    ctx.shot.mediaId=5;
    api.veRevision(ctx);
    await root.click("查看本镜源片");
    assert.deepEqual(sources,[2]);
    root.enter("想改哪里","动作太快，触碰前停一下");
    root.enter("源片有目标动作吗","已有");
    assert.match(root.content(),/保持 80 帧不变，入点可在源片第 0–31 帧/);
    assert.doesNotMatch(root.content(),/带入单镜修改/);
    root.enter("源片有目标动作吗","缺少");
    ctx.project.versions[1].director_shots[1].token="replaced";
    await root.click("带入单镜修改");
    assert.equal(views.length,0);
    assert.match(notices[0],/变化/);
  });
}

// desk
{
  // Component integration: no browser, no external service, no model.
  const test=require('node:test'), assert=require('node:assert/strict'), vm=require('node:vm');
  const js=section;
  class E {
    constructor(tag,text='',cls=''){Object.assign(this,{tag,textContent:text,className:cls,style:{},children:[],dataset:{},value:'',handlers:{}})}
    append(...nodes){this.children.push(...nodes)}
    replaceChildren(...nodes){this.children=nodes}
    addEventListener(k,fn){this.handlers[k]=fn}
    setAttribute(k,v){this[k]=v}
    getAttribute(k){return this[k]??null}
    focus(){}
    get childElementCount(){return this.children.length}
    contains(v){return this.all().includes(v)}
    all(){return [this,...this.children.flatMap(e=>e.all())]}
    querySelectorAll(tag){return this.all().slice(1).filter(e=>e.tag===tag)}
    click(){return (this.onclick||this.handlers.click)()}
    getContext(){return {drawImage(){},strokeRect(){}}}
    match(text,tag){const f=this.all().find(e=>e.textContent===text&&(!tag||e.tag===tag)); assert.ok(f,'Missing '+text);return f}
    showModal(){this.open=true}
    close(){this.open=false}
  }
  function setup(){
    const controls={}, el=k=>controls[k]??=new E(k),node=(...a)=>new E(...a);
    const calls=[],apiState={token:"1",job:"B",basis:["completed",1,2,"B","cut"],data:{},
      prefs:{project:{},defaults:{},muted:[]},caps:{models:[]},memory:{values:{},paused:false,hints:[]}};
    const film={job:"B",video:{url:'/b.mp4'},cuts:[1,2].map(shot=>({shot,timeline_start:5*(shot-1),timeline_end:5*shot})),
      shots:[1,2].map(index=>({job:"B",index,title:"海边",action:"女孩沿海边走向灯塔",seconds:5}))};
    const project={id:'p',status:'completed',updated:1,active_version_job:'B',messages:[{kind:'video',payload:film,id:2}],
      versions:[{job:"B",number:2,mode:"rough_cut",active:true}],continuity:{job:"B",token:"cut",pairs:{}}};
    const c=vm.createContext({document:{createElement:node},window:{confirm:()=>true},el,node,project,
      user:"a",switching:1,boardState:null,AbortController,queueMicrotask,setTimeout,URL,console,
      action:(t,f,cls)=>Object.assign(node("button",t,cls),{onclick:f}),canUseDesk:()=>true,canWrite:()=>true,
      storyboardModel:()=>({label:"第 2 版",shots:film.shots,canRetake:true}),
      updateWorkbench(){},desk(t,type){el("desk").dataset.panel=type;el("desk").open=true;return el("desk-body")},
      dismissDesk(){c.veDestroy();el("desk").close()},
      api:async(path,method,body)=>{
        assert.equal(path,'projects/p/assist');assert.equal(method,'POST');calls.push(structuredClone(body));
        if(body.action!=="read"){
          assert.equal(body.token,apiState.token);
          apiState.token=String(+apiState.token+1);
          if(body.action==="save")apiState.data=structuredClone(body.payload);
          if(body.action==="settings")Object.assign(apiState.prefs.project,body.payload.project);
          if(body.action==="preset")apiState.preset=structuredClone(body.payload);
          if(body.action==="memory")apiState.memory.values[body.payload.key]=body.payload.value;
        }
        return structuredClone(apiState);
      }});
    vm.runInContext(["formats","params","plan","revision","assist"].map(js).join('\n'),c);
    const root=el("desk-body");
    return {c,el,calls,apiState,root,click:text=>root.match(text,"button").click()};
  }
  test("all six panels mount, notes persist across tabs, memory stays optional and settings are applied once",async()=>{
    const {c,root,click,calls,apiState}=setup();
    await c.veOpen("plan",2);
    await click("采用此方案");
    await click("保存意图与方案");
    assert.ok(apiState.data.plan['2'].text);
    await click("节奏与批注");
    const input=root.querySelectorAll('textarea').find(e=>e.placeholder?.includes("碰到杯柄"));
    input.value="停顿稍长";
    await click("添加批注");
    assert.equal(apiState.data.notes[0].time,5);
    await click("诊断与对比");
    await click("故事状态");
    await click("创作记忆");
    const memory=root.querySelectorAll('input')[0];memory.value="中景";memory.oninput();
    await click("记住");assert.equal(apiState.memory.values["景别"],"中景");
    await click("创作参数");
    await click("横屏 4:3");await click("应用更改");
    assert.equal(apiState.prefs.project.aspect_ratio,"横屏");
    assert.deepEqual(calls.map(b=>b.action),["read","save","save","memory","settings"]);
  });
  test("late read and old controls stay inert after a user or film switch",async()=>{
    const {c,root,click,calls}=setup();
    const pending=c.veOpen();c.switching++;await pending;
    assert.equal(root.querySelectorAll('button').length,0);
    await c.veOpen();c.project.active_version_job="C";
    await click("保存意图与方案");
    assert.deepEqual(calls.map(b=>b.action),["read","read"]);
  });
  test("the exact boundary belongs to the next shot, wrong versions cannot annotate",async()=>{
    const {c,root,calls}=setup();
    const video={currentTime:5,pause(){this.paused=true;}};
    const stage={querySelectorAll:()=>[video]},notice={};
    await c.veMarkMoment("A",stage,notice);assert.equal(calls.length,0);
    await c.veMarkMoment("B",stage,notice);
    assert.equal(video.paused,true);
    assert.equal(root.querySelectorAll("option").find(e=>e.selected).value,"2");
    assert.ok(root.querySelectorAll("input").some(e=>e.value===5));
  });

  test("annotate the older cut at its own timestamp and preserve the adopted film",async()=>{
    const {c,root,apiState,click,calls}=setup();
    const a=structuredClone(c.project.messages[0].payload);
    a.job="A"; a.shots.forEach(s=>s.job="A");
    a.cuts[0].timeline_end=a.cuts[1].timeline_start=3;
    c.project.messages.unshift({kind:"video",payload:a,id:1});
    c.project.versions.unshift({job:"A",number:1,mode:"rough_cut",active:false});
    c.storyboardModel=p=>({label:"第 1 版",shots:p.messages.find(m=>m.payload.job===p.active_version_job).payload.shots});
    const video={currentTime:4.5,pause(){}};
    const stage={querySelectorAll:()=>[video]};
    apiState.job="A";
    await c.veMarkMoment("A",stage,{});
    assert.equal(root.querySelectorAll("option").find(e=>e.selected).value,"2");
    assert.ok(!root.all().some(e=>["跨镜核对","创作参数","放入对话草稿"].includes(e.textContent)));
    const input=root.querySelectorAll("textarea").find(e=>e.placeholder?.includes("碰到杯柄"));
    input.value="停顿";
    await click("添加批注");
    assert.deepEqual(calls.map(b=>[b.action,b.job]),[["read","A"],["save","A"]]);
    assert.deepEqual(apiState.data.notes,[{job:"A",shot:2,time:4.5,offset:1.5,text:"停顿"}]);
    assert.equal(c.project.active_version_job,"B");
    assert.ok(!root.all().some(e=>e.textContent==="打开本镜诊断"));
    apiState.job="B";
    await c.veMarkMoment("A",stage,{});
    assert.ok(root.all().some(e=>e.textContent.includes("已停止批注")));
  });
  test("saving a personal preset is separate from applying it and cannot substitute a missing model",async()=>{
    const {c,root,apiState,click,calls}=setup();
    apiState.caps.models=[{id:"wan",task:"粗剪",label:"Wan",available:true,selectable:true,selected:true}];
    await c.veOpen("params");
    await click("横屏 4:3");
    await click("无声");
    await click("保存为个人预设");
    assert.deepEqual(apiState.preset,{aspect_ratio:"横屏",sound:"无声",model:"wan"});
    assert.deepEqual(apiState.prefs.project,{});
    await c.veOpen("params");
    await click("填入本片");
    assert.deepEqual(apiState.prefs.project,{});
    await click("应用更改");
    assert.equal(apiState.prefs.project.aspect_ratio,"横屏");
    apiState.caps.models=[];
    await c.veOpen("params");
    assert.equal(root.match("填入本片","button").disabled,true);
    await click("删除预设");
    assert.equal(apiState.preset,null);
    assert.equal(apiState.prefs.project.sound,"无声");
    assert.deepEqual(calls.map(b=>b.action),["read","preset","read","settings","read","preset"]);
  });
  function adviceDesk() {
    const f=setup();
    f.el("prompt").value="山谷的全景，无声";
    f.apiState.caps={task:"粗剪",available_mb:2500,total_mb:8188,
      narration:{message:"中文语音可用，当前无台词。"},
      models:[{id:"qwen",label:"Qwen",task:"编剧",available:true,selectable:false},
        {id:"auto",label:"自动",task:"粗剪",selected:true,selectable:true,available:true},
        {id:"wan",label:"Wan",task:"粗剪",selected:false,selectable:true,available:true}]};
    const api=f.c.api;
    f.c.api=(path,method,body)=>{
      if(body.action!=="advise")return api(path,method,body);
      f.calls.push(structuredClone(body));
      return f.response(body);
    };
    f.response=()=>({token:"1",job:"B",basis:f.apiState.basis,
      advice:[{key:"aspect_ratio",value:"横屏",reason:"拍摄山谷全景"},{key:"sound",value:"无声",reason:"草稿指定"},
        {key:"model",value:"missing",reason:"无可用模型"}],notice:"请核对"});
    return f;
  }
  test("Qwen needs a click, does not apply anything, and one proposal can be adopted independently",async()=>{
    const {c,root,el,click,calls}=adviceDesk();
    await c.veOpen("params");
    assert.deepEqual(calls.map(x=>x.action),["read"]);
    await click("本地 AI 参数建议");
    assert.deepEqual(calls.map(x=>x.action),["read","advise"]);
    assert.equal(calls[1].payload.text,el("prompt").value);
    assert.ok(!root.all().some(e=>e.textContent==="采用未指定"));
    assert.ok(root.all().some(e=>String(e.textContent).includes("2500 / 8188 MiB")));
    await click("采用横屏");
    await click("忽略此项");
    assert.equal(calls.length,2);
    await click("应用更改");
    assert.deepEqual(calls[2].payload.project,{aspect_ratio:"横屏"});
    assert.deepEqual(calls[2].payload.models,{});
    assert.equal(el("prompt").value,"山谷的全景，无声");
  });
  test("late advice never overrides newer edits, user switch or expired token",async()=>{
    for(const stale of ["manual","user","token","prompt"]){
      const f=adviceDesk();
      const {c,el,root,click,calls}=f;
      await c.veOpen("params");
      let finish;
      const response=f.response();
      f.response=()=>new Promise(resolve=>{finish=resolve});
      const wait=click("本地 AI 参数建议");
      await Promise.resolve();
      if(stale==="manual")await click("无声");
      if(stale==="user")c.switching++;
      if(stale==="token")response.token="expired";
      if(stale==="prompt")el("prompt").value="不同的故事";
      finish(response);
      await wait;
      assert.equal(calls.length,2);
      assert.ok(!root.all().some(e=>e.textContent==="采用横屏"));
    }
  });
  test("narration and resource checks are informative even when advice cannot run",async()=>{
    const f=adviceDesk();
    f.apiState.caps.models=f.apiState.caps.models.filter(x=>x.id!=="qwen");
    await f.c.veOpen("params");
    assert.ok(f.root.match("本地 AI 参数建议","button").disabled);
    await f.click("旁白");
    assert.ok(f.root.all().some(e=>String(e.textContent).includes("中文语音可用")));
    assert.equal(f.calls.length,1);
  });
  test("a timeout leaves manual choices editable, no job or message submitted",async()=>{
    const f=adviceDesk();
    f.response=()=>{throw Error("超时，请手动选择。")};
    await f.c.veOpen("params");
    await f.click("横屏 4:3");
    await f.click("本地 AI 参数建议");
    assert.ok(f.root.all().some(e=>String(e.textContent).includes("超时")));
    assert.equal(f.calls.length,2);
    await f.click("应用更改");
    assert.deepEqual(f.calls[2].payload.project,{aspect_ratio:"横屏"});
  });
}
