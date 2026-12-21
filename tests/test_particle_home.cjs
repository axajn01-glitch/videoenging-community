"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {runInNewContext} = require("node:vm");
const script = readFileSync(join(__dirname, "../web/particle-home.js"), "utf8");

function element() {
  const events = new Map(), classes = new Set(), style = new Map();
  return {
    classList:{contains: c=>classes.has(c), add:c=>classes.add(c), remove:c=>classes.delete(c)},
    style:{setProperty:(key,val)=>style.set(key,val),removeProperty:key=>style.delete(key)},
    listeners:events, dataset:{}, children:new Set(), styleMap:style,
    addEventListener:(name,fn)=>events.set(name,fn),
    removeEventListener:name=>events.delete(name),
    emit:(name,event={})=>events.get(name)?.(event),
    append(el) {this.children.add(el);el.remove=()=>this.children.delete(el);},
  };
}

// Exercise the shipped script against a virtual frame clock. No service,
// GPU, page navigation, project data, or reading editor text.
function mount({motion=true,home=true,noContext=false,glow=false}={}) {
  const signal = element(), view = element(), doc = element(), media = element();
  const shell = element(), prompt = element(), projects = element(), sidebarItems = [];
  const wave = {...element(),parentElement:signal,clientWidth:1280,clientHeight:512,
    getBoundingClientRect(){return {left:0,top:0,width:this.clientWidth,height:this.clientHeight};}};
  Object.defineProperty(prompt, "value", {get(){throw new Error("read prompt");}});
  const composer = {...element(),getBoundingClientRect(){return {top:shell.classList.contains("is-home") ? 180 : 506};}};
  const frames = new Map(), timers = new Map(), layers = new Set();
  const pulses = [];
  let now=0, id=0, sync, resize, dots=0, paints=0, trace=0;
  const brightness = new Map();
  const ctx = {
    setTransform(){},
    createRadialGradient(){return {addColorStop(){}};},
    drawImage(){},save(){},restore(){},translate(){},scale(){},
    clearRect(){dots=trace=0;paints++;layers.clear();brightness.clear();},
    fillRect(x,y,r){
      dots++;
      layers.add(this.fillStyle);
      brightness.set(this.fillStyle,Math.max(brightness.get(this.fillStyle)||0,this.globalAlpha));
      trace += x + 2*y + r;
    }
  };
  if (home) shell.classList.add("is-home");
  media.matches=!motion;
  doc.getElementById = id=>({shell,wave,prompt,composer,projects})[id];
  if (glow) {
    doc.documentElement = {dataset:{veTheme:"glacier"}};
    signal.after = node=>{signal.next=node;};
  }
  doc.createElement = name=> {
    if (glow && name==="div") return {...element(),
      setAttribute(key,value){this[key]=value;},
      animate(steps,options){
        const pulse={target:this,steps,options,cancel(){this.cancelled=true;}};
        pulses.push(pulse);
        return pulse;
      }
    };
    assert.equal(name,"canvas");
    return {...element(),getContext:kind=>{
      assert.equal(kind,"2d");
      return noContext ? null : ctx;
    }};
  };
  Object.assign(view,{
    requestAnimationFrame(cb){frames.set(++id,cb);return id;},
    cancelAnimationFrame:key=>frames.delete(key),
    setTimeout(cb){timers.set(++id,cb);return id;},
    clearTimeout:key=>timers.delete(key),
    devicePixelRatio:2,matchMedia:()=>media
  });
  const box = {window:view,document:doc,performance:{now:()=>now},sidebarItems,
    MutationObserver:class {constructor(cb){sync=cb;} observe(){}},
    ResizeObserver:class {constructor(cb){resize=cb;} observe(){}}
  };
  runInNewContext(script,box);
  function step(count=1,interval=50) {
    for(let n=0;n<count;n++) {
      now+=interval;
      const current = [...frames.values()];
      assert.ok(current.length<=1, "multiple active clocks");
      frames.clear();
      for(const cb of current)cb(now);
    }
    return {dots,trace,layers:layers.size,paints,near:brightness.get("#d7eeff")};
  }
  return {view,doc,media,shell,prompt,composer,wave,frames,timers,sync,resize,step,sidebarItems,signal,pulses,
    mountAgain:()=>runInNewContext(script,box),
    canvas:()=>[...signal.children][0],
    get tier(){return signal.dataset.motion;},
    assertIdle(){assert.equal(frames.size,0);assert.equal(signal.children.size,0);assert.equal(this.tier,undefined);}
  };
}

test("chat light has no clock, never reads prompt text and acknowledges successful sends only",()=>{
  const ui=mount({glow:true,home:false});
  const floor=ui.signal.next;
  assert.equal(floor.className,"ve-chat-glow");
  assert.equal(floor["aria-hidden"],"true");
  assert.equal(floor.hidden,false);
  ui.mountAgain();
  assert.equal(ui.signal.next,floor);
  ui.composer.emit("submit");
  assert.equal(ui.pulses.length,0);
  for (let i=0;i<45;i++)ui.prompt.emit("input",{isComposing:true});
  assert.equal(ui.pulses.length,1);
  assert.equal(ui.pulses[0].options.duration,360);
  ui.pulses[0].onfinish();
  ui.step(1);ui.prompt.emit("input");assert.equal(ui.pulses.length,2);
  ui.view.ParticleHome.sent();
  assert.equal(ui.pulses[1].cancelled,true);
  assert.equal(ui.pulses[2].options.duration,420);
  ui.view.emit("pagehide");
  assert.equal(ui.pulses[2].cancelled,true);
  ui.view.ParticleHome.sent();assert.equal(ui.pulses.length,3);
  ui.view.emit("pageshow");ui.view.ParticleHome.sent();assert.equal(ui.pulses.length,4);
  for(const slot of floor.children)slot.animate=()=>{throw new Error("unavailable")};
  assert.doesNotThrow(()=>ui.view.ParticleHome.sent());
  ui.assertIdle();assert.equal(ui.timers.size,0);
});

test("local rim follows the home and chat editors without enabling the chat floor on home",()=>{
  const ui=mount({glow:true,home:true}),floor=ui.signal.next;
  const rimOf=editor=>[...editor.children].find(x=>x.className==="ve-editor-rim");
  const rim=rimOf(ui.composer);
  const rail=[...ui.composer.children].find(x=>x.className==="ve-beam-rail");
  assert.equal(rim["aria-hidden"],"true");
  assert.equal(rim.hidden,false);
  assert.equal(rim.dataset.still,undefined);
  assert.ok(floor.hidden&&rail.hidden);
  ui.prompt.emit("input");assert.equal(ui.pulses.length,0);
  ui.shell.classList.remove("is-home");ui.sync();
  assert.ok(!rim.hidden&&!floor.hidden&&!rail.hidden);
  for(const blocked of ["on-board","reviewing-terms"]){
    ui.shell.classList.add(blocked);ui.sync();
    assert.ok(rim.hidden&&floor.hidden&&rail.hidden);
    ui.shell.classList.remove(blocked);ui.sync();
  }
  const host=element(),editor=element();
  ui.view.ParticleHome.preview(host,editor);
  const preview=rimOf(editor);
  ui.media.matches=true;ui.sync();
  assert.ok(!rim.hidden&&!preview.hidden);
  assert.equal(rim.dataset.still,"1");
  assert.equal(preview.dataset.still,"1");
  ui.media.matches=false;
  ui.doc.documentElement.dataset.veGlo="off";ui.doc.emit("ve-appearance-change");
  assert.ok(rim.hidden&&preview.hidden&&rail.hidden&&floor.hidden);
  ui.doc.documentElement.dataset.veGlo="on";ui.doc.emit("ve-appearance-change");
  assert.ok(!rim.hidden&&!preview.hidden);
  ui.view.ParticleHome.preview(null);ui.mountAgain();
  assert.equal([...ui.composer.children].filter(e=>e.className==="ve-editor-rim").length,1);
  ui.assertIdle();
});

test("independent rising waves overlap, recycle and stop with the beam",()=>{
  const ui=mount({glow:true,home:false}),floor=ui.signal.next;
  const rail=[...ui.composer.children].find(x=>x.className==="ve-beam-rail");
  assert.equal([...rail.children][0].className,"ve-beam");
  assert.deepEqual([...floor.children].slice(0,2).map(x=>x.className),["ve-pool-back","ve-pool-front"]);
  for(let i=0;i<7;i++){ui.prompt.emit("input",{isComposing:true});ui.step();}
  assert.equal(ui.pulses.length,7);
  assert.equal(new Set(ui.pulses.map(a=>a.target)).size,6);
  assert.equal(ui.pulses[0].cancelled,true);
  ui.pulses[0].oncancel();
  for(const p of ui.pulses.slice(1)){
    assert.equal(p.target.className,"ve-flare");
    assert.match(p.steps.at(-1).transform,/-32%/);
    assert.equal(p.steps.at(-1).opacity,0);
    assert.ok(!p.cancelled);
  }
  ui.doc.hidden=true;ui.doc.emit("visibilitychange");
  assert.ok(ui.pulses.every(a=>a.cancelled));
  assert.equal(rail.dataset.still,"1");
  ui.doc.hidden=false;ui.doc.emit("visibilitychange");
  assert.equal(rail.dataset.still,undefined);
  ui.shell.classList.add("on-board");ui.sync();assert.equal(rail.hidden,true);
  ui.assertIdle();
});

test("appearance trial is separate, respects reduced motion and cleans up",()=>{
  const ui=mount({glow:true,home:true}),host=element(),editor=element();
  ui.doc.querySelector=()=>({open:true});
  const demo=ui.view.ParticleHome.preview(host,editor);
  demo.bloom();assert.equal(ui.pulses.length,1);
  assert.ok([...host.children][0].children.has(ui.pulses[0].target));
  assert.equal(ui.signal.next.hidden,true);
  ui.doc.documentElement.dataset.veMotion="reduced";
  ui.sync();demo.bloom();assert.equal(ui.pulses.length,1);
  assert.ok(ui.pulses[0].cancelled);
  ui.doc.documentElement.dataset.veMotion="full";ui.sync();demo.bloom(true);
  ui.view.ParticleHome.preview(null);
  assert.ok(ui.pulses[1].cancelled);
});

test("chat light follows preferences, pauses for production, and leaves the board and preview alone",()=>{
  const ui=mount({glow:true,home:false}),floor=ui.signal.next,root=ui.doc.documentElement.dataset;
  const blocked=()=>{ui.sync();ui.view.ParticleHome.sent();assert.equal(ui.pulses.length,0);};
  for(const c of ["on-board","reviewing-terms","is-home"]) {
    ui.shell.classList.add(c);blocked();assert.equal(floor.hidden,true);ui.shell.classList.remove(c);
  }
  root.veGlo="off";blocked();assert.equal(floor.hidden,true);
  root.veGlo="on";root.veMotion="reduced";blocked();assert.equal(floor.hidden,false);
  root.veMotion="full";ui.media.matches=true;blocked();ui.media.matches=false;
  ui.doc.hidden=true;blocked();ui.doc.hidden=false;
  ui.sidebarItems.push({status:"rendering"});blocked();ui.sidebarItems.pop();
  ui.doc.querySelector=()=>({open:true});blocked();ui.doc.querySelector=()=>null;
  ui.sync();ui.prompt.emit("input");assert.equal(ui.pulses.length,1);
  root.veGlo="off";ui.doc.emit("ve-appearance-change");
  assert.equal(ui.pulses[0].cancelled,true);assert.equal(floor.hidden,true);
  ui.shell.classList.add("is-home");ui.sync();assert.equal(ui.frames.size,1);
  root.veMotion="reduced";ui.doc.emit("ve-appearance-change");ui.assertIdle();
  root.veMotion="full";ui.doc.emit("ve-appearance-change");assert.equal(ui.frames.size,1);
});

test("home adds three depth planes in order; resize and repeated renders keep a single clock",()=>{
  const ui = mount();
  assert.equal(ui.tier,"full");
  assert.equal(ui.step().layers,1);
  assert.equal(ui.step(2).layers,2);
  const opening=ui.step(3);
  assert.equal(opening.layers,3);
  assert.ok(opening.near>0 && opening.near<ui.step(4).near*.8,"the front plane fades in");
  assert.ok(ui.canvas().width<=1728 && ui.canvas().height<=968);
  ui.mountAgain();
  for(let i=0;i<10;i++){ui.resize();ui.sync();}
  assert.equal(ui.frames.size,1);
  assert.equal(ui.signal.children.size,1);
  ui.wave.clientWidth=320;
  ui.resize();
  assert.ok(ui.step().dots>0);
  assert.equal(ui.canvas().width,480);
  ui.wave.clientHeight=0;ui.resize();ui.assertIdle();
});

test("no background work in existing projects, terms, board, hidden pages or during production",()=>{
  const ui=mount({home:false});
  ui.assertIdle();
  ui.shell.classList.add("is-home");ui.sync();ui.step();
  const old=ui.canvas();
  ui.doc.hidden=true;ui.doc.emit("visibilitychange");ui.assertIdle();
  assert.equal(old.width,0);
  assert.equal(old.height,0);
  assert.equal(old.listeners.size,0);
  ui.doc.hidden=false;ui.doc.emit("visibilitychange");
  for(const status of ["planning","discussing","queued","rendering"]) {
    ui.sidebarItems.push({status});ui.sync();ui.assertIdle();
    ui.sidebarItems.pop();ui.sync();assert.equal(ui.frames.size,1);
  }
  for(const name of ["reviewing-terms","on-board"]) {
    ui.shell.classList.add(name);ui.sync();ui.assertIdle();
    ui.shell.classList.remove(name);ui.sync();
  }
  ui.view.emit("pagehide");ui.assertIdle();
  ui.view.emit("pageshow");ui.sync();assert.equal(ui.frames.size,1);
  ui.shell.classList.remove("is-home");ui.sync();ui.assertIdle();
});

test("simulated stalls independently lower particle count and frame budget, then stop",()=>{
  const ui=mount();
  const full=ui.step(10).dots;
  ui.step(6,95);
  assert.equal(ui.tier,"light");
  const slim=ui.step(1,100);
  assert.ok(slim.dots<full*.55 && slim.dots>0);
  assert.ok(ui.canvas().width<=1024);
  assert.equal(ui.step().paints,slim.paints);
  ui.step(7,200);ui.assertIdle();
  ui.resize();ui.sync();ui.assertIdle();
});

test("a slow side panel wakes a local crest on movement without restarting the idle clock",()=>{
  const ui=mount();
  ui.wave.clientWidth=814;ui.wave.clientHeight=614;ui.resize();
  ui.step(10);ui.step(6,95);ui.step(7,200);ui.assertIdle();
  const point=(x,type="mouse")=>ui.shell.emit("pointermove",{clientX:x,clientY:368,pointerType:type});
  point(130,"touch");ui.assertIdle();
  point(130);
  assert.equal(ui.tier,"pointer");
  assert.equal(ui.frames.size,1);
  const left=ui.step(1,200);
  assert.ok(left.dots>50 && left.dots<2600);
  assert.ok(ui.canvas().width<=400 && ui.canvas().height<=512);
  const first=ui.canvas().style.left;
  for(let i=0;i<80;i++)point(650+i);
  assert.equal(ui.frames.size,1);
  assert.notEqual(ui.step(1,200).trace,left.trace);
  assert.notEqual(ui.canvas().style.left,first);
  ui.step(15,200);
  assert.equal(ui.frames.size,0);
  point(400);ui.step(1,200);
  ui.shell.emit("pointerleave");ui.step(12,200);ui.assertIdle();
  point(400);ui.step(1,200);
  ui.view.emit("blur");ui.step(12,200);ui.assertIdle();
  for(const busy of ["planning","discussing","rendering","queued"]){
    ui.sidebarItems.push({status:busy});point(170);ui.assertIdle();
    ui.sidebarItems.pop();
  }
  point(240);ui.step();
  ui.doc.hidden=true;ui.doc.emit("visibilitychange");point(170);ui.assertIdle();
  ui.doc.hidden=false;ui.doc.emit("visibilitychange");ui.assertIdle();
  ui.shell.classList.add("on-board");point(140);ui.assertIdle();ui.shell.classList.remove("on-board");
  ui.shell.classList.remove("is-home");point(550);ui.assertIdle();ui.shell.classList.add("is-home");
  ui.media.matches=true;ui.media.emit("change");point(280);ui.assertIdle();
  ui.media.matches=false;ui.media.emit("change");
  point(580);ui.step();ui.canvas().emit("contextlost");point(470);ui.assertIdle();
});

test("the pointer-only overlay keeps the base terrain at its original brightness",()=>{
  const css=readFileSync(join(__dirname,"../web/particle-home.css"),"utf8");
  for(const rule of css.split("}").filter(r=>r.includes("#wave")&&r.includes("opacity:"))){
    assert.match(rule,/:not\(\[data-motion="pointer"\]\)/);
  }
  assert.match(css,/\[data-motion="pointer"\] \.tidal-field.*83%,transparent/);
});

test("a long pointer sweep survives both slow tiers and cleans up on resize",()=>{
  const ui=mount();ui.step(10);
  for(let i=0;i<20;i++){
    ui.shell.emit("pointermove",{clientX:60+42*i,clientY:248,pointerType:"mouse"});
    ui.step(1,210);
  }
  assert.equal(ui.tier,"pointer");
  assert.equal(ui.signal.children.size,1);
  ui.wave.clientWidth=0;ui.resize();ui.assertIdle();
  ui.wave.clientWidth=800;ui.resize();ui.assertIdle();
});

test("lost or unavailable context and reduced motion keep static fallback available",()=>{
  mount({noContext:true}).assertIdle();
  const ui=mount({motion:false});
  ui.assertIdle();
  ui.media.matches=false;ui.media.emit("change");
  ui.step();
  ui.media.matches=true;ui.media.emit("change");ui.assertIdle();
  ui.media.matches=false;ui.media.emit("change");ui.step();
  ui.canvas().emit("contextlost");ui.assertIdle();
  ui.doc.emit("visibilitychange");ui.assertIdle();
  assert.equal(ui.wave.parentElement,ui.signal);
});

test("pointer decays and input is a short pulse independent of text, clipboard and composition",()=>{
  const control=mount(), ui=mount();
  assert.equal(ui.step(10).trace,control.step(10).trace);
  ui.shell.emit("pointermove",{clientX:140,clientY:184,pointerType:"mouse"});
  assert.notEqual(ui.step().trace,control.step().trace);
  ui.shell.emit("pointerleave");
  assert.ok(Math.abs(ui.step(45).trace-control.step(45).trace)<1);
  ui.prompt.emit("input",{isComposing:true});
  assert.ok(Math.abs(ui.step(6).trace-control.step(6).trace)>1);
  assert.ok(Math.abs(ui.step(14).trace-control.step(14).trace)<1);
  assert.deepEqual([...ui.prompt.listeners.keys()],["input"]);
});

test("only a success hook animates delivery; navigation and stale responses do not",()=>{
  const ui=mount();
  ui.step();
  ui.shell.classList.remove("is-home");ui.sync();ui.assertIdle();
  assert.equal(ui.timers.size,0);
  ui.shell.classList.add("is-home");ui.sync();
  ui.view.ParticleHome.sent();ui.step(34);
  ui.shell.classList.remove("is-home");ui.sync();
  assert.equal(ui.timers.size,0);
  ui.shell.classList.add("is-home");ui.sync();
  ui.view.ParticleHome.sent();
  ui.shell.classList.remove("is-home");ui.sync();ui.assertIdle();
  assert.equal(ui.shell.styleMap.get("--editor-rise"),"-326px");
  assert.equal(ui.timers.size,1);
  for(const cb of ui.timers.values())cb();
  assert.equal(ui.timers.size,0);
  assert.equal(ui.shell.classList.contains("particle-delivered"),false);
});

// Keep the real drawing and event loop. Only substitute canvas and the local desk.
function entrance({width=320,height=225,autoplay=true}={}) {
  const view=element(),doc=element(),media=element(),parts={},frames=new Map(),stored=new Map();
  let now=0,id=0,trace=0;
  const local=new Map(),circles=[],windows=[];
  if(!autoplay)local.set('videoenging:skip-first-frame:qa','1');
  view.localStorage={getItem:key=>local.get(key),setItem:(key,v)=>local.set(key,v),removeItem:key=>local.delete(key)};
  const node=name=>parts[name]??=Object.assign(element(),{
    hidden:true,clientWidth:width,clientHeight:height,open:false,value:"",
    after(sibling){this.next=sibling},showModal(){this.open=true},close(){this.open=false},focus(){doc.activeElement=this},
    querySelectorAll:()=>[],getBoundingClientRect:()=>({left:40,top:50,width:240,height:95}),
    getContext(){
      const gradient=()=>({addColorStop(){}});
      return new Proxy({canvas:this,createLinearGradient:gradient,createRadialGradient:gradient,
        clearRect(){trace=0;circles.length=windows.length=0},
        roundRect(x,y,w,h){windows.push({x,y,w,h})},
        arc(x,y,r){if(this.canvas===parts['ve-vista'])circles.push({x,y,r})},
        drawImage(_,x,y){trace+=x+y}},{
        get:(obj,k)=>obj[k]??(()=>{})
      });
    }
  });
  node("shell").classList.add("is-home");
  const box=node("ve-entrance"),project={id:2,status:"draft",messages:[]},sidebarItems=[];
  doc.getElementById=name=>name==="wave"?null:node(name);
  doc.createElement=tag=>node(tag==='input'?'ve-auto-intro':++id);
  doc.createTextNode=t=>({textContent:t});
  doc.querySelector=()=>box.open?box:null;
  view.matchMedia=()=>media;
  runInNewContext(script,{window:view,document:doc,user:"qa",project,sidebarItems,
    uploads:new Set(),busyStates:new Set(["rendering"]),sending:false,canUseDesk:()=>true,
    sessionStorage:{getItem:k=>stored.get(k),setItem:(k,v)=>stored.set(k,v)},
    requestAnimationFrame:fn=>{frames.set(++id,fn);return id},cancelAnimationFrame:i=>frames.delete(i)});
  function frame() {
    assert.equal(frames.size,1);
    const [fn]=frames.values();frames.clear();fn(now+=50);
    return trace;
  }
  return {node,view,box,media,frame,frames,doc,project,sidebarItems,circles,windows,local,launch:view.FirstFrame.launch};
}

test("first frame moves while idle, merges into composer once and can be replayed or skipped",()=>{
  const a=entrance();
  a.launch();
  assert.ok(a.box.open);
  const first=a.frame(),clock=a.node("ve-clock").textContent;
  assert.notEqual(first,a.frame());
  assert.notEqual(a.node("ve-clock").textContent,clock);
  a.node("ve-go").onclick();a.node("ve-go").onclick();
  for(let i=0;i<9;i++)a.frame();
  assert.equal(a.box.dataset.joining,"1");
  for(let i=0;i<9;i++)a.frame();
  assert.ok(a.box.open,"must still be joining at 850ms");
  assert.equal(parseFloat(a.node("ve-corners").style.left),34);
  assert.equal(parseFloat(a.node("ve-corners").style.height),107);
  a.frame();
  assert.equal(a.frames.size,0);
  assert.equal(a.doc.activeElement,a.node("prompt"));
  assert.equal(a.node("ve-vista").width,1);
  a.launch();assert.equal(a.box.open,false);
  a.node("ve-replay").onclick();assert.ok(a.box.open);
  a.box.emit("keydown",{key:"Escape",preventDefault(){},stopPropagation(){}});
  assert.equal(a.frames.size,0);assert.equal(a.box.open,false);
});

test("skip automatic entrance for drafts, previous work, handoff, reduced motion and active jobs",()=>{
  const a=entrance();
  for(const [node,key,value] of [[a.node("prompt"),"value","草稿"],[a.project,"messages",[1]],
      [a.project,"versions",[1]],[a.project,"resume",true],[a.doc,"hidden",true],[a.media,"matches",true],
      [a.node("release-handoff"),"hidden",false],[a.project,"status","rendering"]]){
    const before=node[key];node[key]=value;a.launch();assert.equal(a.box.open,false,key);node[key]=before;
  }
  a.launch();assert.ok(a.box.open);
  a.doc.hidden=true;a.doc.emit("visibilitychange");assert.equal(a.frames.size,0);
  a.doc.hidden=false;a.doc.emit("visibilitychange");a.frame();
  a.sidebarItems.push({status:"rendering"});a.view.FirstFrame.sync();
  assert.equal(a.box.open,false);assert.equal(a.frames.size,0);
  a.node("ve-replay").onclick();assert.equal(a.box.open,false);
});

test("five windows show an unclipped moon in the second right panel and react to a pointer",()=>{
  for (const [width,height] of [[1920,880],[814,989],[390,755]]) {
    const a=entrance({width,height}),b=entrance({width,height});
    a.launch();b.launch();
    for(let i=0;i<25;i++){a.frame();b.frame()}
    a.node("ve-opening").emit("pointermove",{clientX:width*.85,clientY:height*.57,
      pointerType:"mouse",target:{closest:()=>null}});
    assert.notEqual(a.frame(),b.frame());
    const tiles=[...new Map(a.windows.map(w=>[w.x,w])).values()];
    assert.equal(tiles.length,5);
    assert.equal(a.circles.length,1);
    const moon=a.circles[0],pane=tiles[3];
    assert.ok(moon.x-moon.r>=pane.x&&moon.x+moon.r<=pane.x+pane.w);
    assert.ok(moon.y-moon.r>=pane.y&&moon.y+moon.r<=pane.y+pane.h);
    a.node("ve-vista").emit("contextlost");
    assert.equal(a.box.open,false);assert.equal(a.frames.size,0);
  }
});

test("appearance and software controls share the intro preference, including storage failures",()=>{
  const a=entrance(),api=a.view.FirstFrame;
  assert.equal(api.autoEnabled(),true);
  assert.equal(api.setAuto(false),true);
  assert.equal(a.node("ve-auto-intro").checked,false);
  a.launch();assert.equal(a.box.open,false);
  a.view.localStorage.removeItem=()=>{throw new Error("blocked")};
  assert.equal(api.setAuto(true),false);assert.equal(api.autoEnabled(),true);
  a.doc.documentElement={dataset:{veMotion:"reduced"}};
  a.launch();assert.equal(a.box.open,false);
  a.doc.documentElement.dataset.veMotion="full";
  a.launch();a.frame();assert.equal(a.box.open,true);
  a.doc.documentElement.dataset.veMotion="reduced";
  a.doc.emit("ve-appearance-change");assert.equal(a.box.open,false);assert.equal(a.frames.size,0);
  a.node("ve-replay").onclick();assert.equal(a.box.open,true);assert.equal(a.frames.size,0);
  a.node("ve-go").onclick();assert.equal(a.box.open,false);
});

test("local intro preference skips empty launches without suppressing replay",()=>{
  const a=entrance({autoplay:false});
  a.launch();assert.equal(a.box.open,false);
  a.node("software-dialog").emit("toggle",{newState:"open"});
  const option=a.node("ve-auto-intro");
  assert.equal(option.checked,false);
  a.node("ve-replay").onclick();assert.equal(a.box.open,true);
  a.node("ve-skip").onclick();
  option.checked=true;option.onchange();assert.equal(a.local.size,0);
  option.checked=false;option.onchange();
  assert.deepEqual([...a.local],[["videoenging:skip-first-frame:qa","1"]]);
});

test("an actively edited prompt throttles idle painting and pointer movement wakes it",()=>{
  const a=mount();
  const n=a.step(10,35).paints;
  a.composer.classList.add("writing");
  assert.equal(a.step(10,35).paints-n,5);
  a.shell.emit("pointermove",{clientX:235,clientY:295,pointerType:"mouse"});
  assert.equal(a.step(10,35).paints-n,15);
  const idle=a.step(10,35).paints;
  assert.equal(a.step(10,35).paints-idle,5,"parked pointer must allow writing throttle");
});

test("the panorama, lettering and moon resize continuously around 650px",()=>{
  const a=entrance({width:649,height:830});
  a.launch();
  for(let i=0;i<23;i++)a.frame();
  const before=a.windows[4],moon=a.circles[0].x,size=parseFloat(a.box.styleMap.get("--ve-word-size"));
  a.box.clientWidth=650;
  a.view.emit("resize");a.frame();
  assert.ok(Math.abs(a.windows[4].w-before.w)<2,"the centre panel must not jump");
  assert.ok(Math.abs(a.circles[0].x-moon)<2);
  assert.ok(Math.abs(parseFloat(a.box.styleMap.get("--ve-word-size"))-size)<.5);
  assert.equal(a.frames.size,1);
  const css=readFileSync(join(__dirname,"../web/particle-home.css"),"utf8");
  assert.match(css,/#ve-entrance h1[^}]*var\(--ve-word-size/);
});

test("merge follows the shared duration and remains immediately interruptible",()=>{
  const a=entrance();
  a.view.VEMotion={ms:key=>key==="intro"?1100:0};
  a.launch();a.node("ve-go").onclick();
  for(let i=0;i<21;i++)a.frame();
  assert.ok(a.box.open);assert.equal(a.box.dataset.joining,"1");
  a.box.emit("keydown",{key:"Escape",preventDefault(){},stopPropagation(){}});
  assert.equal(a.frames.size,0);assert.equal(a.box.open,false);
  assert.equal(a.box.dataset.joining,undefined);
  a.node("ve-replay").onclick();a.node("ve-go").onclick();a.frame();
  a.media.matches=true;a.media.emit("change");
  assert.equal(a.frames.size,0);assert.equal(a.box.open,false);
  a.node("ve-replay").onclick();
  assert.ok(a.box.open);assert.equal(a.frames.size,0);
  a.node("ve-go").onclick();
  assert.equal(a.box.open,false);assert.equal(a.frames.size,0);
});
