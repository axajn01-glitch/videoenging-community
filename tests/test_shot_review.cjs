// Offline receipt, version, frame and protected-note tests. The browser and
// real decoder are verified independently against both original film files.
"use strict";
const test=require("node:test");
const assert=require("node:assert/strict");
const {receipt,pair,code,mapped,mappedTime,followRate,frameAt,rate,point,geometry,splitBox,clauses,assessment}=require("../web/shot-review.js");
const {ledger,capture}=require("../web/film-review.js");

function film(job="v3",frames=[80,80,80,80],fps=16) {
  let cursor=0;
  return {job,video:{id:job,url:"/api/projects/movie/assets/"+job,sha256:job},
    shots:frames.map((_,i)=>({index:i+1,job})),
    cuts:frames.map((n,i)=>({shot:i+1,in_frame:4,out_frame_exclusive:n+4,fps:String(fps),
      timeline_start:cursor/fps,timeline_end:(cursor+=n)/fps}))};
}
function project(){
  const jobs=["original","other","v3"];
  return {id:"movie",messages:jobs.map(j=>({kind:"video",payload:film(j)})),
    versions:jobs.map((job,i)=>({job,mode:"rough_cut",video_sha256:job,source_job:i?"original":null,number:i+1,active:i===1}))};
}
test("the source job of V3 is V1 regardless of V2 and adoption",()=>{
  const p=project(),before=structuredClone(p);
  assert.deepEqual(pair(p,"v3").map(s=>s.job),["original","v3"]);
  assert.equal(pair(p,"original")[0],null);assert.deepEqual(p,before);
});

// Exercise the actual modal handlers with stubbed media clocks. No decoder,
// filesystem writes, API calls or claims about compositor output here.
function modal(p=project(),comparison=true,motion=null){
  const noop=()=>{},nodes=[],timers=new Map(),animations=[];
  let nextFrame;
  class Element {
    constructor(tag,textContent,className){
      Object.assign(this,{tag,textContent,className,dataset:{},children:[],listeners:{},isConnected:true,
        style:{setProperty:(key,value)=>{this.style[key]=value}},classList:Object.assign(new Set(),{remove(key){this.delete(key)},toggle:noop})});
      nodes.push(this);
    }
    append(...children){this.children.push(...children)}
    replaceChildren(...children){this.children=children}
    add(option){this.append(option)}
    get lastChild(){return this.children.at(-1)}
    setAttribute(name,value){this[name]=String(value)}
    addEventListener(name,callback,options){
      this.listeners[name]=callback;
      if(tagged.has(this))options?.signal?.addEventListener("abort",()=>{
        if(this.listeners[name]===callback)delete this.listeners[name];
      },{once:true});
    }
    animate(frames,options){
      let finish;
      const finished=new Promise(resolve=>{finish=resolve});
      const item={target:this,frames,options,finished,finish,cancel(){this.cancelled=true;finish()}};
      animations.push(item);
      return item;
    }
    showModal(){this.focus()}
    focus(){document.activeElement=this}
    setPointerCapture(id){this.captured=id}
    closest(){return null}
    querySelector(tag){return this.children.find(el=>el.tag===tag)}
    getBoundingClientRect(){return {left:100,bottom:50,width:800}}
    click(){if(!this.disabled)this.onclick({target:this})}
    requestVideoFrameCallback(fn){this.present=fn;return 1}
    play(){this.paused=false;return Promise.resolve()}
    pause(){this.paused=true}
    remove(){this.isConnected=false}
    close(){document.activeElement=document.body}
  }
  const node=(...args)=>new Element(...args),origin=node("button");
  const document=Object.assign(node("document"),{body:node("body"),activeElement:origin,querySelectorAll:()=>[]});
  const window=Object.assign(node("window"),{FilmReview:require("../web/film-review.js")});
  const reduced=Object.assign(node("media-query"),{matches:!!motion?.reduced});
  const tagged=new Set([window,reduced]);
  const card=motion?node("button"):null;
  if(card){
    const thumb=node(".shot-thumb");
    thumb.getBoundingClientRect=()=>({left:200,top:150,right:400,bottom:270,width:200,height:120});
    card.append(thumb);
    window.VEMotion={ms:key=>({review:420,return:360,morph:220})[key],ease:key=>"token-"+key};
  }
  const env={window,document,node,project:p,canUseDesk:()=>true,canWrite:()=>false,user:"a",switching:1,
    termsVersion:1,veBasis:()=>"basis",AbortController,glyph:()=>node("svg"),matchMedia:()=>reduced,
    boardState:{model:{key:"movie/film/v3"}},
    Option:Element,ResizeObserver:class {observe(){} disconnect(){}},innerWidth:1024,innerHeight:768,
    setTimeout:(fn,ms)=>{timers.set(fn,ms);return fn},clearTimeout:fn=>timers.delete(fn),
    requestAnimationFrame:fn=>{nextFrame=fn;return 1},cancelAnimationFrame:()=>{nextFrame=null},releaseMedia:noop};
  require("node:vm").runInNewContext(require("node:fs").readFileSync(require.resolve("../web/shot-review.js"),"utf8"),env);
  const review=window.ShotReview;
  assert.equal(review.label("original"),"单镜审阅");
  assert.equal(review.label("missing"),"");
  assert.equal(review.label("v3"),comparison?"单镜对照":"单镜审阅");
  assert.equal(review.open("v3",3,card),true);
  const cls=name=>nodes.find(n=>n.className===name);
  const players=nodes.filter(n=>n.tag==="video"&&!n.className);
  for(const v of players){
    Object.assign(v,{readyState:3,videoWidth:480,videoHeight:640,duration:20});
    v.listeners.loadedmetadata();
  }
  const track=cls("sr-scrub"),scope=cls("sr-legend").children[0],note=cls("sr-actions").children[0];
  const seek=n=>{track.value=n;track.oninput()};
  return {document,origin,cls,review,players,track,scope,note,seek,timers,tick:()=>nextFrame(5000),
    window,reduced,card,animations};
}
test("card review shares motion timing and cancels the previous direction before reopening",async()=>{
  const {animations,review,card,origin,document,window}=modal(project(),true,{});
  assert.deepEqual(animations.map(a=>[a.target.className,a.options.duration]),[["sr-dialog",420],["sr-screen",420]]);
  assert.ok(animations.every(a=>a.options.easing==="token-ease"));
  assert.ok(review.close());
  assert.ok(animations[0].cancelled&&animations[1].cancelled);
  assert.equal(document.activeElement,origin);
  assert.equal(animations[2].target,card.children[0]);
  assert.equal(card.children[0].dataset.returning,"1");
  assert.equal(animations[2].options.duration,360);
  assert.equal(animations[2].options.easing,"token-shift");
  assert.ok(review.open("v3",3,card));
  assert.ok(animations[2].cancelled);
  assert.equal(card.children[0].dataset.returning,undefined);
  await new Promise(setImmediate);
  window.listeners.pointerdown();
  assert.ok(animations[3].cancelled&&animations[4].cancelled);
  assert.ok(review.close(true));
  assert.equal(animations.length,5);
});
test("keyboard interruption leaves A/B switching and scrubbing immediate",()=>{
  const {animations,review,window,cls,track,seek}=modal(project(),true,{});
  seek(205);
  const event={key:"a",target:track,preventDefault(){},stopPropagation(){}};
  window.listeners.keydown(event);
  cls("sr-dialog").listeners.keydown(event);
  assert.equal(cls("sr-stage").dataset.show,"A");
  assert.equal(track.value,205);
  assert.equal(animations.length,2);
  assert.ok(animations.every(a=>a.cancelled));
  seek(209);assert.equal(track.value,209);
  assert.ok(review.close());
  window.listeners.wheel();
  assert.ok(animations[2].cancelled);
});
test("review stops for reduced motion and releases input listeners when the return finishes",async()=>{
  const {animations,review,reduced,window,card}=modal(project(),true,{reduced:true});
  assert.ok(review.close());
  assert.equal(animations.length,0);
  reduced.matches=false;
  assert.ok(review.open("v3",3,card));
  reduced.matches=true;reduced.listeners.change();
  assert.equal(animations.length,2);
  assert.ok(animations.every(a=>a.cancelled));
  reduced.matches=false;
  assert.ok(review.close());
  assert.equal(card.children[0].dataset.returning,"1");
  animations.at(-1).finish();
  await new Promise(setImmediate);
  assert.equal(card.children[0].dataset.returning,undefined);
  assert.equal(window.listeners.pointerdown,undefined);
  assert.equal(window.listeners.keydown,undefined);
  assert.equal(reduced.listeners.change,undefined);
});
test("switching comparison modes or limiting the full film to its current shot retains the frame",()=>{
  const {cls,track,scope,note,seek,document,review,origin}=modal();
  const modes=cls("sr-modes");
  seek(200);
  for(const b of modes.children){
    b.click();
    assert.equal(modes.dataset.mode,b.dataset.mode);
    assert.equal(cls("sr-stage").dataset.view,b.dataset.mode);
    assert.equal(track.value,200);
  }
  const divider=cls("sr-divider");
  divider.value=73;divider.oninput();
  assert.equal(cls("sr-stage").style["--cut"],"73%");
  scope.click();
  assert.equal(track.value,200);
  seek(239);
  assert.equal(scope.title,"只看第 3 镜");
  seek(240);
  assert.equal(scope.title,"只看第 4 镜");
  seek(272);
  assert.equal(note.title,"批注到 B · 第 4 镜");
  scope.click();
  assert.deepEqual([track.min,track.value,track.max],[240,272,319]);
  assert.equal(cls("sr-name").lastChild.value,"4");
  assert.equal(review.close(),true);
  assert.equal(document.activeElement,origin);
});
test("A, wipe, B and side-by-side preserve frame, independent audio owner and note binding",()=>{
  const {cls,seek,track,note,review,players}=modal();
  const dock=cls("sr-dock"),stage=cls("sr-stage"),sash=cls("sr-sash"),dialog=cls("sr-dialog");
  const [a,wipe,b]=dock.children;
  const key=key=>dialog.listeners.keydown({key,target:track,preventDefault(){},stopPropagation(){}});
  const verify=(mode,side)=>{
    assert.equal(stage.dataset.view,mode);
    assert.equal(stage.dataset.show,side);
    assert.equal(note.title,"批注到 "+side+" · 第 3 镜");
    assert.equal(track.value,200);
    assert.equal(sash.hidden,mode!=="wipe");
    assert.equal(dock.dataset.selected,mode==="solo"?side:mode);
    assert.ok(players.every(v=>v.muted));
  };
  seek(200);verify("wipe","B");
  a.click();verify("solo","A");
  wipe.click();verify("wipe","A");
  b.click();verify("solo","B");
  key("p");verify("pair","B");
  key("a");verify("solo","A");
  key("w");verify("wipe","A");
  key("b");verify("solo","B");
  assert.ok(review.close());
});
test("dragging the comparison line moves only the mask and handles capture loss",()=>{
  const {cls,seek,track,players,document}=modal();
  const sash=cls("sr-sash"),divider=cls("sr-divider"),stage=cls("sr-stage");
  seek(200);
  const times=players.map(v=>v.currentTime);
  const move=(x,id=5)=>sash.onpointermove({pointerId:id,clientX:x});
  sash.onpointerdown({pointerId:5,isPrimary:true,button:0,clientX:500});
  assert.equal(sash.captured,5);assert.equal(document.activeElement,divider);
  move(700,7);assert.equal(stage.style["--cut"],"50%");
  move(700);assert.equal(stage.style["--cut"],"75%");
  move(-50);assert.equal(stage.style["--cut"],"0%");
  move(1050);assert.equal(stage.style["--cut"],"100%");
  sash.onlostpointercapture();move(300);assert.equal(stage.style["--cut"],"100%");
  assert.deepEqual(players.map(v=>v.currentTime),times);
  assert.equal(track.value,200);
});
test("vertical, letterboxed and zoomed films use the visible media bounds for the wipe",()=>{
  const view={x:.5,y:.5,zoom:1};
  const tall=geometry(1280,512,480,640,view),wide=geometry(1280,512,1920,640,view);
  const zoom=geometry(1280,512,480,640,{...view,zoom:4});
  assert.deepEqual(splitBox(1280,512,[tall,tall]),{left:448,top:0,width:384,height:512});
  assert.deepEqual(splitBox(1280,512,[zoom,zoom]),{left:0,top:0,width:1280,height:512});
  const letterbox=splitBox(1280,512,[wide,wide]);
  assert.ok(Math.abs(letterbox.top-128/3)<1e-6);assert.equal(letterbox.width,1280);
  assert.deepEqual(splitBox(1280,512,[tall,wide]),{left:0,top:0,width:1280,height:512});
  const {cls}=modal(),stage=cls("sr-stage"),sash=cls("sr-sash"),line=cls("sr-divider");
  for(const panel of [stage,...cls("sr-screen").children])Object.assign(panel,{clientWidth:1280,clientHeight:512});
  cls("sr-dock").children[1].click();
  assert.equal(stage.style["--cut"],"640px");
  sash.onpointerdown({pointerId:5,isPrimary:true,button:0,clientX:640});
  sash.onpointermove({pointerId:5,clientX:525});
  assert.equal(line.value,20);assert.equal(stage.style["--cut"],"524.8px");
  sash.onpointermove({pointerId:5,clientX:30});assert.equal(stage.style["--cut"],"448px");
  sash.onpointermove({pointerId:5,clientX:1200});assert.equal(stage.style["--cut"],"832px");
  line.value=75;line.oninput();assert.equal(stage.style["--cut"],"736px");
});
test("unverified predecessor, failed media and decode drift never enable a false wipe",()=>{
  const p=project();p.versions[2].source_job="missing";
  const single=modal(p,false);
  assert.equal(single.cls("sr-dock").hidden,true);
  assert.equal(single.cls("sr-modes").hidden,true);
  assert.equal(single.cls("sr-sash").hidden,true);
  assert.equal(single.cls("sr-stage").dataset.view,"solo");
  single.review.close();
  for(const failure of ["decode","timeout"]){
    const {cls,players,timers,review}=modal();
    if(failure==="decode")players[0].listeners.error();
    else [...timers].find(([,ms])=>ms===2200)[0]();
    assert.equal(cls("sr-dock").children[1].disabled,true);
    assert.equal(cls("sr-sash").hidden,true);
    assert.equal(cls("sr-modes").children[0].disabled,true);
    assert.equal(cls("sr-stage").dataset.view,"solo");
    assert.equal(cls("sr-alert").hidden,false);
    review.close();assert.equal(timers.size,0);
  }
});
test("a partially decoded strip cannot present an earlier tile under a later shot",()=>{
  const {cls,track,scope}=modal();
  scope.click();
  cls("sr-thumbs").append({dataset:{frame:"10"}});
  cls("sr-peek").hidden=false;
  track.onpointermove({clientX:865});
  assert.equal(cls("sr-peek").hidden,true);
});
test("rolling edits use the selected version's shot and keyboard context menu",()=>{
  const p=project();
  p.versions[2].rolling_cut={kind:"roll"};
  p.messages[0].payload=film("original",[80,80,88,72]);
  const {cls,track,scope,note,seek}=modal(p);
  scope.click();seek(244);
  const [a,b]=cls("sr-badges").children;
  a.click();
  assert.equal(note.title,"批注到 A · 第 3 镜");
  cls("sr-dialog").listeners.keydown({key:"F10",shiftKey:true,target:b,preventDefault(){},stopPropagation(){}});
  assert.equal(cls("sr-menu")["aria-label"],"B · 第 3 版");
  assert.equal(note.title,"批注到 B · 第 4 镜");
  assert.equal(track.value,244);
});
test("idle playback wakes without changing audio, and selecting a shot during playback wins over pause",()=>{
  const {cls,track,scope,document,players,timers,review}=modal();
  scope.click();
  const root=cls("sr-review"),play=cls("sr-play"),pick=cls("sr-name").lastChild;
  play.click();
  const idle=[...timers].find(([,ms])=>ms===2000);
  idle[0]();
  assert.equal(root.classList.has("sr-idle"),true);
  root.listeners.pointermove();
  assert.equal(root.classList.has("sr-idle"),false);
  assert.deepEqual(players.map(v=>v.muted),[true,false]);
  players[1].currentTime=12.5;
  pick.value="2";pick.onchange();
  assert.deepEqual([track.min,track.value,track.max],[80,80,159]);
  assert.equal(document.activeElement,track);
  assert.ok(players.every(v=>v.muted&&v.paused));
  review.close();
  assert.equal(timers.size,0);
});
test("no implicit predecessor, duplicate owner, foreign asset, cycle or altered digest",()=>{
  for(const change of [p=>p.versions[2].source_job="deleted",p=>p.versions[2].source_job="v3",
    p=>p.messages.push(p.messages[0]),p=>p.versions.push(p.versions[0]),
    p=>p.messages[0].payload.video.sha256="changed",p=>p.messages[0].payload.video.url="/api/projects/b/assets/original"]){
    const p=project();change(p);assert.equal(pair(p,"v3")[0],null);
  }
  const p=project();p.messages[2].payload.video.url="https://example.invalid/clip";
  assert.deepEqual(pair(p,"v3"),[]);
});
test("zero-based display time and exclusive end",()=>{
  const v=film(),clock=receipt(v);
  assert.deepEqual(clock.ranges[2],{shot:3,start:160,stop:240});
  assert.equal(code(200,16),"00:12:08");assert.equal(code(239,16),"00:14:15");
  assert.equal(frameAt(12.5,16),200);
  for(const n of [160,199,200,201,239])assert.equal(capture(v,n/16,"R").shot,3);
  assert.equal(capture(v,240/16,"C").shot,4);
  assert.equal(capture(v,20,"M"),null);
});
test("different rates, offsets, missing range, no borrowing from next shot",()=>{
  const a=receipt(film()),b=receipt(film("v1",[120,96,72,120],24));
  assert.equal(mapped(a,b,160,false),216);
  assert.equal(mapped(a,b,200,false),276);
  assert.equal(mapped(a,b,207,false),286);
  assert.equal(mapped(a,b,208,false),null);
  assert.equal(mapped(a,b,239,false),null);
  assert.equal(mapped(a,b,240,false),288);
  assert.equal(mapped(a,b,320,false),null);
  assert.equal(mapped(a,receipt(film("v1",[80,80])),200,false),null);
});
test("running comparisons use elapsed sub-frame time without borrowing the next shot",()=>{
  const src=receipt(film()),dst=receipt(film("v1",[120,96,72,120],24));
  assert.equal(mappedTime(src,src,12.536,false),12.536);
  assert.equal(mappedTime(src,dst,12.536,false),11.536);
  assert.equal(mappedTime(src,dst,12.536,true),12.536);
  assert.equal(mappedTime(src,dst,13,false),null);
  assert.equal(mappedTime(src,dst,15.012,false),12.012);
  for(const t of [NaN,-.5,20,Infinity])assert.equal(mappedTime(src,dst,t,true),null);
  for(let n=0;n<src.end;n++){
    const offset=mappedTime(src,dst,n/src.fps,false);
    assert.equal(mapped(src,dst,n,false),offset===null?null:frameAt(offset,dst.fps));
  }
});
test("muted follower corrects clock drift smoothly around the selected playback rate",()=>{
  for(const speed of [.25,.5,1,1.5,2]){
    assert.equal(followRate(speed,.003),speed);
    assert.equal(followRate(speed,-.003),speed);
    assert.ok(followRate(speed,.008)>speed);
    assert.ok(followRate(speed,-.008)<speed);
    assert.equal(followRate(speed,.12),speed*1.2);
    assert.equal(followRate(speed,-.12),speed*.8);
    let offset=.081;
    for(let i=0;i<20;i++)offset-=(followRate(speed,offset)-speed)*.1;
    assert.ok(Math.abs(offset)<.004);
  }
});
test("rolling, slip and assembly comparisons share the absolute film timeline",()=>{
  const result=receipt(film("v3",[84,76,80,80])),source=receipt(film("v1"));
  for(const n of [79,80,81,82,83,84,200])assert.equal(mapped(result,source,n,true),n);
  assert.equal(mapped(result,source,83,false),null);
  assert.equal(mapped(result,source,84,false),80);
  assert.equal(mapped(result,receipt(film("v1",[120,120,120,120],24)),200,true),300);
});
test("reject ambiguous, mismatched and nonintegral receipts",()=>{
  for(const change of [v=>v.cuts.splice(1,1),v=>v.cuts[0].fps=0,v=>v.cuts[0].timeline_end=5.01,
    v=>v.cuts[1].timeline_start=4.5,v=>v.cuts[1].shot=1,v=>v.cuts[1].fps=24,v=>v.cuts[2].out_frame_exclusive=85,
    v=>v.shots[2].job="unknown",v=>v.shots.push(v.shots[3]),v=>v.cuts[3]=null]){
    const v=film();change(v);assert.equal(receipt(v),null);
  }
  assert.equal(rate("24000/1001"),24000/1001);assert.equal(rate("12/0"),0);
});
test("preserve native aspect, reject margins and keep position under a zoom",()=>{
  const r=geometry(1000,800,480,640,{x:.5,y:.5,zoom:1});
  assert.deepEqual(r,{width:600,height:800,left:200,top:0});
  assert.equal(point(100,120,r),null);assert.deepEqual(point(500,400,r),[.5,.5]);
  const z=geometry(1000,800,480,640,{x:.33,y:.45,zoom:4});
  assert.deepEqual(point(500,400,z),[.33,.45]);
  const landscape=geometry(320,600,640,480,{x:.5,y:.5,zoom:1});
  assert.deepEqual(landscape,{width:320,height:240,left:0,top:180});
  assert.equal(point(10,110,landscape),null);
});
test("intent review is explicit, per shot and editable without replacing the original",()=>{
  const text="右手轻触杯沿，停半拍、缓慢放回。";
  const terms=clauses(text);assert.deepEqual(terms,["右手轻触杯沿","停半拍","缓慢放回"]);
  const notes=[{shot:3,text:"【原意·看到了】右手轻触杯沿"},{shot:3,text:"【原意·没看到】停半拍"},
    {shot:3,text:"【原意·不确定】缓慢放回"},{shot:4,text:"【原意·看到了】停半拍"},{shot:3,text:"停半拍"}];
  assert.deepEqual([...assessment(notes,3,terms).values()],["看到了","没看到","不确定"]);
  notes.push({shot:3,text:"【原意·看到了】停半拍"});
  assert.equal(assessment(notes,3,terms).get("停半拍"),"看到了");
});
function store(initial,reply=n=>n){
  const sent=[],basis=["completed","stamp",9,"v1",null],job="v3";
  let valid=true;
  const db=ledger({basis:JSON.stringify(basis),job,live:()=>valid,request:async body=>{
    sent.push(body);return {job,basis,token:"token"+sent.length,
      data:body.payload?reply(body.payload):{intent:"现有手写内容",notes:initial}};
  }});
  return {sent,db,expire:()=>{valid=false}};
}
const saved={...capture(film(),12.5,"R"),id:"a".repeat(32)},another={...saved,id:"b".repeat(32)};
test("delete only one exact ID after reload, retain same-time duplicate, other data and token",async()=>{
  const {db,sent}=store([saved,another]);await db.load();
  assert.equal(await db.save(null),false);assert.equal(await db.save(null,"missing"),false);
  assert.equal(await db.save(null,saved.id),true);
  assert.deepEqual(db.notes(),[another]);assert.equal(sent.at(-1).token,"token1");
  assert.equal(sent.at(-1).payload.intent,"现有手写内容");
});
test("legacy, duplicate ID, revoked and conflict results are never guessed or retried",async()=>{
  for(const initial of [[capture(film(),12.5,"R")],[saved,saved],[{...saved,job:"v1"}]]){
    const {db,sent}=store(initial);await db.load();assert.equal(await db.save(null,saved.id),false);
    assert.equal(sent.length,1);
  }
  const {db,sent,expire}=store([saved],data=>({...data,notes:[saved]}));await db.load();
  await assert.rejects(db.save(null,saved.id));assert.equal(await db.save(null,saved.id),false);
  await db.load();expire();assert.equal(await db.save(null,saved.id),false);assert.equal(sent.length,3);
});

test("a fitted take uses the display duration and refuses forged source maps",()=>{
  const clip=film();
  const shot=clip.cuts[2];
  Object.assign(shot,{in_frame:0,out_frame_exclusive:94,source_frames:94,
    frame_map:Array.from({length:80},(_,i)=>Math.round(i*93/79)),speed:94/80});
  assert.deepEqual(receipt(clip).ranges[2],{shot:3,start:160,stop:240});
  for(const change of [s=>s.speed=1,s=>s.frame_map.pop(),s=>s.frame_map[8]=s.frame_map[7],
    s=>s.frame_map[0]=-1,s=>s.frame_map[10]=10.5,s=>s.frame_map=null]){
    const bad=structuredClone(clip);
    change(bad.cuts[2]);assert.equal(receipt(bad),null);
  }
});

test("a source-only recut is not described as new footage",()=>{
  const app=require("node:fs").readFileSync(require.resolve("../web/app.js"),"utf8");
  const summary=require("node:vm").runInNewContext("("+app.slice(app.indexOf("function changeSummary("),app.indexOf("function directorEntry("))+")");
  const input={source_job:"original",changed_indices:[3]}, versions=[{job:"original",number:4}];
  assert.equal(summary({...input,auto_edit:true},versions),"源自第 4 版 · 用原素材自动重剪第 3 镜");
  assert.equal(summary({...input,targeted_retake:true},versions),"源自第 4 版 · 重拍第 3 镜");
  assert.match(summary({...input,rolling_cut:{kind:"slip"},change_note:"滑移"},versions),/试剪/);
});

test("stopping at a cut lands inside the final frame even with the next compositor frame queued",()=>{
  const {cls,players,track,tick,review}=modal();
  cls("sr-play").click();
  for(const v of players) {
    v.currentTime=14.986;
    v.present(0,{mediaTime:239/16});
  }
  tick();
  assert.equal(track.value,239);
  assert.ok(players.every(v=>v.paused && Math.abs(v.currentTime-(239+.15)/16)<1e-6));
  review.close();
});
