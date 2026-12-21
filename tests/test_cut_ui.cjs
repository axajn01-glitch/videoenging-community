"use strict";

// Exercise the actual desk callbacks. Media here is a controllable playback clock,
// not a decoder. test_cut_desk.py covers the server and rendered files.
const test = require("node:test"), assert = require("node:assert/strict"), vm = require("node:vm");
const js = require("node:fs").readFileSync(require.resolve("../web/cut-desk.js"), "utf8");

class Element {
  constructor(tag, text = "", cls = "") {
    this.tag = tag; this.tagName = tag.toUpperCase(); this.textContent = text;
    this.cls = cls; this.children = []; this.attrs = {}; this.style = {}; this.dataset = {};
    this.isConnected = true; this.classList = {toggle() {}};
    this.paused = true; this.currentTime = 0; this.duration = 10;
    this.clientWidth = this.naturalWidth = 320;
    this.clientHeight = this.naturalHeight = 160;
  }
  get lastChild() {return this.children.at(-1);}
  append(...items) {
    for (const item of items) this.children.push(typeof item === "string" ? new Element("text",item) : item);
  }
  replaceChildren(...items) {this.children = []; this.append(...items);}
  all() {return [this,...this.children.flatMap(c => c.all())];}
  contains(el) {return this.all().includes(el);}
  querySelectorAll(sel) {return this.all().filter(c=>c.tag===sel || c.cls.split(" ").includes(sel.slice(1)));}
  get(label) {
    const found = this.all().find(c=>c.attrs["aria-label"]===label ||
      (c.tag==="button" && c.lastChild?.textContent===label));
    assert.ok(found,"Missing control " + label);
    return found;
  }
  setAttribute(name,value) {this.attrs[name] = value;}
  removeAttribute(name) {delete this.attrs[name]; delete this[name];}
  click() {assert.ok(!this.disabled && !this.hidden); return this.onclick?.({detail:0});}
  input(value) {this.value = String(value); this.oninput(); this.onchange?.();}
  focus() {}
  getContext() {return {fillRect() {}};}
  getBoundingClientRect() {return {left:10,top:20,width:320,height:160};}
  setPointerCapture() {}
  pause() {this.paused = true;}
  play() {this.paused = false; return Promise.resolve();}
  load() {this.reloaded = true;}
}

function fixture() {
  const root = new Element("div"), dialog = new Element("dialog");
  const calls = [], media = [], viewers = [], errors = [], revoked = [];
  const project = {id:"p",versions:[{active:true,job:"a",number:1}],continuity:{job:"a",token:"t"}};
  const responses = {
    inspect:{minimum:-14,maximum:15,cut_frame:100,fps:20,seconds:10,
      left_in:10,left_out:70,right_in:15,right_out:75,left_url:"L",right_url:"R",
      left_flip:true,right_flip:false,film_url:"F",has_mix:false},
    beats:{duration:10,beats:[5.2],accents:[],message:"检测到拍点",peaks:[0,.6,1],suggestion:4},
    visual:{summary:"整帧",left_image:"before",right_image:"after",
      checks:[{name:"亮度",detail:"亮度差异",level:"review"}]},
    render:{job:"b",number:2,message:"候选已保存"}
  };
  const ctx = {
    window:{},AbortController,queueMicrotask,project,user:"u",switching:0,el:()=>dialog,
    document:{addEventListener() {},querySelectorAll:()=>[]},
    node(...args) {
      const el = new Element(...args);
      if (["video","audio"].includes(el.tag)) media.push(el);
      return el;
    },
    glyph:()=>new Element("svg"),
    URL:{createObjectURL:f=>"blob:"+f.name,revokeObjectURL:url=>revoked.push(url)},
    FileReader:class {readAsDataURL(file) {this.result = "data:audio/wav;base64,"+file.bytes; this.onload();}},
    ResizeObserver:class {observe() {} disconnect() {}},
    requestAnimationFrame(fn) {ctx.tick = fn; return 1;}, cancelAnimationFrame() {ctx.tick = null;},
    canUseDesk:()=>!!ctx.project, canWrite:()=>!ctx.busy,
    desk(title,panel) {
      ctx.dismissDesk();
      dialog.dataset.panel = panel;
      dialog.open = true;
      return root;
    },
    dismissDesk() {ctx.window.VECut.close(); dialog.open = false; root.replaceChildren();},
    api(path,method,data,signal) {
      calls.push({path,method,data:JSON.parse(JSON.stringify(data)),signal});
      return responses[data.action];
    },
    poll:async refresh=>{assert.equal(refresh,true); project.versions.push({job:"b",number:2,active:false});},
    openViewer:(...args)=>viewers.push(args), error:message=>errors.push(message)
  };
  vm.runInNewContext(js,ctx);
  const load = async (name="score.wav",size=320) => {
    const file = root.querySelectorAll("input").find(el=>el.type==="file");
    file.files = [{name,size,bytes:"UklGRg=="}];
    await file.onchange();
  };
  return {ctx,root,dialog,project,calls,media,viewers,errors,revoked,responses,load,
    status:()=>root.all().find(c=>c.attrs.role==="status").textContent,open:ctx.window.VECut.open};
}

test("rolling preview inserts the exact source handle, preserves original sound and loops within the pair",async()=>{
  const {ctx,root,open,media,calls} = fixture();
  await open(2);
  const [film,overlay] = media;
  film.onloadedmetadata();
  assert.equal(film.src,"F");
  assert.deepEqual(calls[0].data,{job:"a",token:"t",left:2,right:3,action:"inspect"});
  assert.ok(root.get("另存候选").disabled);
  root.get("切点偏移帧数").input(4);
  assert.equal(overlay.src,"L");
  assert.equal(overlay.style.transform,"scaleX(-1)");
  assert.equal(overlay.muted,true);
  assert.equal(overlay.hidden,false);
  assert.equal(Math.floor(overlay.currentTime*20),73);
  root.get("播放").click();
  assert.ok(!film.paused && film.currentTime < 5);
  film.currentTime=5.1; ctx.tick();
  assert.equal(overlay.hidden,false);
  assert.equal(overlay.currentTime,3.6);
  film.currentTime=5.2; ctx.tick();
  assert.equal(overlay.hidden,true);
  film.currentTime=7.8; ctx.tick();
  assert.ok(!film.paused && film.currentTime<3);
  root.get("暂停").click();
  root.get("切点偏移帧数").input(-6);
  assert.equal(overlay.src,"R");
  assert.equal(overlay.style.transform,"");
  assert.equal(Math.floor(overlay.currentTime*20),9);
  root.get("对比原版").click();
  assert.ok(overlay.hidden && root.get("另存候选").disabled);
  root.get("回到调整版").click();
  assert.equal(Number(root.get("切点偏移帧数").value),-6);
  root.get("预览时间").input(97);
  assert.ok(overlay.hidden===false && film.paused);
  ctx.dismissDesk();
  assert.ok(media.every(m=>m.paused && m.reloaded && !m.src));
  assert.equal(ctx.tick,null);
});

test("music snap is opt-in, comparison is dry and only one confirmed candidate is saved",async()=>{
  const {root,open,media,calls,load,revoked,viewers,project} = fixture();
  await open(2);
  await load();
  assert.equal(calls[1].data.music,"UklGRg==");
  assert.equal(calls[1].data.action,"beats");
  assert.equal(Number(root.get("切点偏移帧数").value),0);
  root.get("配乐音量").input(49);
  root.get("对齐节拍").click();
  assert.equal(Number(root.get("切点偏移帧数").value),4);
  assert.equal(media[2].volume,.49);
  assert.equal(media[2].paused,false);
  root.get("对比原版").click();
  assert.ok(media[2].paused);
  root.get("回到调整版").click();
  root.get("另存候选").click();
  root.get("继续调整").click();
  root.get("另存候选").click();
  assert.equal(calls.length,2);
  const confirm = root.get("确认另存");
  await Promise.all([confirm.click(),confirm.click()]);
  assert.equal(calls.length,3);
  assert.ok(calls.every(c=>c.path==="projects/p/cut-desk" && c.method==="POST"));
  assert.deepEqual(calls[2].data,{job:"a",token:"t",left:2,right:3,action:"render",offset:4,
    music:"UklGRg==",gain:.49});
  assert.deepEqual(revoked,["blob:score.wav"]);
  root.get("对比新候选").click();
  assert.deepEqual(viewers,[["film","b",null,"",true]]);
  assert.deepEqual(project.versions.map(v=>v.active),[true,false]);
});

test("mixed versions, oversize audio, absent beats and removing a track do not fabricate a new cut",async()=>{
  const {open,root,calls,load,status,responses,revoked} = fixture();
  responses.inspect.has_mix = true;
  await open(2);
  assert.ok(root.get("导入音乐").hidden);
  await load();
  assert.equal(calls.length,1);
  responses.inspect.has_mix = false;
  responses.beats.suggestion = null;
  await open(2);
  await load("big.wav",14*1024**2+1);
  assert.match(status(),/14 MiB/);
  assert.equal(calls.length,2);
  await load();
  assert.ok(root.get("对齐节拍").disabled && !root.get("另存候选").disabled);
  root.get("对比原版").click();
  root.get("移除").click();
  assert.deepEqual(revoked,["blob:score.wav"]);
  assert.ok(root.get("对比原版").disabled && root.get("另存候选").disabled);
});

test("visual review compares two normalized selections and clears stale comparison when either moves",async()=>{
  const {open,root,calls,responses} = fixture();
  responses.visual.metrics = {local_change:{x:.96,y:.04}};
  await open(1,"visual");
  assert.deepEqual(calls[0].data,{job:"a",token:"t",left:1,right:2,action:"visual",left_roi:null,right_roi:null});
  root.get("定位色差").click();
  for (const frame of root.querySelectorAll(".rc-region")) {
    assert.equal(frame.style.left,"76%");
    assert.equal(frame.style.top,"0%");
  }
  assert.equal(calls.length,1);
  root.get("清除选区").click();
  const [a,b] = root.querySelectorAll(".rc-select");
  a.onpointerdown({button:0,pointerId:1,clientX:90,clientY:60});
  a.onpointerup({pointerId:1,clientX:250,clientY:140});
  assert.ok(root.get("比较选区").disabled);
  b.click();
  responses.visual = {...responses.visual,summary:"局部"};
  await root.get("比较选区").click();
  assert.deepEqual(calls[1].data.left_roi,[.25,.25,.5,.5]);
  assert.deepEqual(calls[1].data.right_roi,[.32,.32,.36,.36]);
  assert.equal(root.querySelectorAll(".rc-summary")[0].textContent,"局部");
  b.onkeydown({key:"ArrowUp",preventDefault() {}});
  assert.equal(root.querySelectorAll(".rc-summary")[0].textContent,"整帧");
  root.get("清除选区").click();
  assert.ok(root.get("比较选区").disabled && root.querySelectorAll(".rc-region").every(el=>el.hidden));
  await root.get("连线试剪").click();
  root.get("切点偏移帧数").input(3);
  await root.get("画面检查").click();
  await root.get("连线试剪").click();
  assert.equal(Number(root.get("切点偏移帧数").value),3);
  assert.equal(calls.length,3);
});

test("closing aborts reads, switching ignores late responses, and a changed adopted job blocks saving",async()=>{
  const {ctx,open,root,calls,project,responses,media,status} = fixture();
  let complete;
  const original=responses.inspect;
  responses.inspect = new Promise(done=>{complete=done;});
  const wait=open(2);
  ctx.dismissDesk();
  assert.ok(calls[0].signal.aborted);
  complete(original);
  await wait;
  assert.equal(media.length,0);
  responses.inspect = new Promise(done=>{complete=done;});
  const late=open(2);
  ctx.switching++;
  complete(original);
  await late;
  assert.equal(media.length,0);
  responses.inspect=original;
  await open(2);
  root.get("切点偏移帧数").input(3);
  root.get("另存候选").click();
  project.continuity.job="new";
  await root.get("确认另存").click();
  assert.equal(calls.length,3);
  assert.match(status(),/来源版本已变化/);
});

test("renderer errors leave the draft intact and a media error disables saving",async()=>{
  const {open,root,responses,media,status} = fixture();
  await open(2);
  root.get("切点偏移帧数").input(8);
  root.get("另存候选").click();
  responses.render = Promise.reject(Error("余帧不足"));
  await root.get("确认另存").click();
  assert.match(status(),/余帧不足/);
  root.get("继续调整").click();
  assert.equal(Number(root.get("切点偏移帧数").value),8);
  media[0].onerror();
  assert.ok(root.get("播放").disabled && root.get("另存候选").disabled);
});

function fixedFixture(kind, shot=2) {
  const f = fixture();
  f.project.messages = [{kind:"video", payload:{job:"a", shots:[{index:1},{index:2}]}}];
  f.project.versions.push({active:false,job:"z",mode:"rough_cut",number:2,video_sha256:"c".repeat(64)});
  f.responses.inspect = {
    kind, shot, count:2, source_version:kind==="assembly" ? 2 : 1, proof:"b".repeat(64), sound:"环境声",
    source_frames:96, take_in:4, take_out:84, start_frame:shot===1 ? 0 : 80, end_frame:shot===1 ? 80 : 160,
    minimum:-4, maximum:12, seconds:10, fps:16, size:[480,640], flip:true, film_url:"F", source_url:"S"
  };
  return f;
}

test("slip on the final shot previews source frame 87 and leaves the cut and dry soundtrack fixed",async()=>{
  const {open,root,media,calls,ctx} = fixedFixture("slip");
  await open(2,"slip");
  assert.deepEqual(calls[0].data,{job:"a",token:"t",left:1,right:2,action:"inspect",kind:"slip",shot:2});
  const [film,overlay] = media;
  film.onloadedmetadata();
  assert.equal(root.get("另存候选").disabled,true);
  root.get("选段偏移帧数").input(4);
  assert.ok(overlay.muted && !overlay.hidden);
  assert.equal(overlay.style.transform,"scaleX(-1)");
  assert.equal(Math.floor(overlay.currentTime*16),8);
  root.get("看末帧").click();
  assert.equal(Math.floor(film.currentTime*16),159);
  assert.equal(Math.floor(overlay.currentTime*16),87);
  root.get("前移一帧").click();
  assert.equal(Math.floor(overlay.currentTime*16),86);
  root.get("后移一帧").click();
  root.get("预览时间").input(79);
  assert.ok(overlay.hidden);
  root.get("对比原版").click();
  assert.ok(overlay.hidden && root.get("另存候选").disabled);
  root.get("回到调整版").click();
  root.get("另存候选").click();
  root.get("继续调整").click();
  assert.equal(calls.length,1);
  root.get("另存候选").click();
  await root.get("确认另存").click();
  assert.deepEqual(calls[1].data,{job:"a",token:"t",left:1,right:2,action:"render",kind:"slip",shot:2,
    proof:"b".repeat(64),offset:4});
  ctx.dismissDesk();
  assert.ok(media.every(v=>v.paused && !v.src));
});

test("assembly previews only the selected version slot and returns to the previous shot on cancellation",async()=>{
  const {open,root,calls,media,ctx} = fixedFixture("assembly",1);
  await open(1,"assembly");
  assert.equal(calls.length,0);
  const source = root.get("来源版本");
  source.value="z";
  await source.onchange();
  const expected = {job:"a",token:"t",left:1,right:2,kind:"assembly",shot:1,source:"z",source_sha256:"c".repeat(64)};
  assert.deepEqual(calls[0].data,{...expected,action:"inspect"});
  assert.equal(media[1].src,"S");
  root.get("看末帧").click();
  assert.equal(Math.floor(media[1].currentTime*16),83);
  root.get("预览时间").input(80);
  assert.ok(media[1].hidden);
  root.get("另存候选").click();
  root.get("继续调整").click();
  assert.equal(calls.length,1);
  root.get("另存候选").click();
  await root.get("确认另存").click();
  assert.deepEqual(calls[1].data,{...expected,action:"render",offset:0,proof:"b".repeat(64)});
  ctx.dismissDesk();
});

test("handoff offset is only a proposal; an unavailable frame never moves the cut",async()=>{
  const {open,root,status,calls} = fixture();
  await open(2,"trim",{offset:5});
  assert.equal(Number(root.get("切点偏移帧数").value),5);
  await open(2,"trim",{offset:-15});
  assert.equal(Number(root.get("切点偏移帧数").value),0);
  assert.match(status(),/超出可调范围/);
  assert.ok(calls.every(c=>c.data.action==="inspect"));
});
