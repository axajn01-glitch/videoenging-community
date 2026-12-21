"use strict";
const test = require("node:test"), assert = require("node:assert/strict");
const core = global.DraftCore = require("../web/draft-core.js");
const board = require("../web/draft-board.js");

// Small DOM stand-in for deterministic keyboard, request and playback tests.
class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.events = {}; this.attrs = {};
    this.style = {}; this.dataset = {}; this.isConnected = true;
    this.offsetLeft = 0; this.clientWidth = 420; this.offsetWidth = 160;
  }
  setAttribute(k,v) { this.attrs[k] = v; }
  removeAttribute(k) { if (k === "data-branch") delete this.dataset.branch; delete this.attrs[k]; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  remove() { this.isConnected = false; }
  contains(e) { return this === e || this.children.some(c => c.contains(e)); }
  addEventListener(kind,fn) { this.events[kind] = fn; }
  fire(kind, data={}) { assert.ok(!this.disabled); return this.events[kind](data); }
  focus() { document.activeElement = this; }
  getClientRects() { return [1]; }
  all() { return [this,...this.children.flatMap(n => n.all())]; }
  querySelector(query) {
    return this.all().find(n => query === "[data-branch]" ? n.dataset.branch : query.split(",").includes(n.tag));
  }
  find(label) {
    const found = this.all().find(n => n.attrs["aria-label"] === label || n.textContent === label);
    assert.ok(found, "Missing " + label);
    return found;
  }
  items(name) { return this.all().filter(n => n.className === "db-" + name); }
  click(label) { return this.find(label).fire("click"); }
}
global.document = {createElement: tag => new Node(tag)};
let frame;
global.requestAnimationFrame = callback => { frame = callback; return 1; };
global.cancelAnimationFrame = () => { frame = undefined; };
const tick = () => new Promise(r => setImmediate(r));
function fixture(overrides) {
  const host = new Node("div"), proposed = [], picked = [];
  const shots = core.seed(["女孩看海，闭上眼睛。","镜头缓慢推进。"]);
  const ctx = {
    key: "user/project/v1", shots, selected:[shots[0].id],
    select(ids) { ctx.selected = ids; picked.push(ids); },
    preview(next, label) { proposed.push({next, label}); },
    image: s => s.origin === 1 ? "/api/projects/sample/assets/frame" : "",
    continueShot: async (_, path) => path.length ? ["慢慢坐下。"] : ["站起来。","看向远方。"],
    ...overrides
  };
  board.render(host, ctx);
  return {host, ctx, shots:ctx.shots, proposed, picked};
}
test.afterEach(() => board.destroy());

test("cut boundaries, decimal lengths, reordering and grapheme-safe splits", () => {
  const t = board.timeline([{duration:.1},{duration:.2},{duration:5}]);
  assert.deepEqual(t.cuts,[{start:0,end:100},{start:100,end:300},{start:300,end:5300}]);
  assert.deepEqual([0,99,100,299,300,t.total].map(t.index),[0,0,1,1,2,2]);
  assert.equal(board.timeline([{duration:5},{duration:2}]).index(4999),0);
  assert.deepEqual(board.splitPoints("她👩‍🎨看海"),[1,6,7]);
  assert.deepEqual(board.splitPoints(" 她 "),[]);
  assert.deepEqual(board.splitPoints("站。"),[]);
});

test("selection, keyboard and insertion marker never submit changes", () => {
  const {host,ctx,shots,picked,proposed} = fixture();
  const cards = host.items("card");
  cards[0].fire("keydown", {key:"ArrowRight",preventDefault() {}});
  assert.equal(document.activeElement,cards[1]);
  assert.deepEqual(picked,[]);
  cards[1].fire("click",{ctrlKey:true});
  assert.deepEqual(picked.at(-1),shots.map(s=>s.id));
  host.click("清空选择");
  assert.deepEqual(picked.at(-1),[]);
  board.render(host,{...ctx,insertAfter:shots[1].id});
  assert.equal(host.items("card")[1].dataset.insert,"true");
  assert.deepEqual(proposed,[]);
});

test("explicit operations only emit preview snapshots and preserve lock checks", () => {
  const {host,shots,proposed} = fixture();
  const original = JSON.stringify(shots);
  host.click("复制");
  assert.equal(proposed.at(-1).next[1].origin,null);
  host.click("与下镜合并");
  assert.equal(proposed.at(-1).next.length,1);
  host.click("拆分"); host.click("预览拆分");
  assert.equal(proposed.at(-1).next.length,3);
  host.click("删除"); assert.deepEqual(proposed.at(-1).next,[shots[1]]);
  host.click("改序"); host.find("调整后的镜号").value="2"; host.click("预览改序");
  assert.deepEqual(proposed.at(-1).next,[shots[1],shots[0]]);
  host.click("插入");
  host.find("插入位置").value="-1";
  host.find("新分镜内容").value="黎明。";
  host.click("预览插入");
  assert.equal(proposed.at(-1).next[0].text,"黎明。");
  assert.equal(JSON.stringify(shots),original);
  const guarded = fixture({shots:core.lock(shots,shots[0].id,"人物",true),selected:[shots[0].id]});
  guarded.host.click("删除");
  assert.match(guarded.host.items("note")[0].textContent,/锁定/);
  assert.deepEqual(guarded.proposed,[]);
});

test("candidates can be rewritten, branched, combined and discarded without changing sources",async () => {
  const {host,ctx,shots,proposed} = fixture();
  host.click("续写"); await tick();
  const first = host.find("改写候选 A");
  first.value="她起身。"; first.fire("input");
  host.click("从候选 A 接着写"); await tick();
  const alt = new Node("main"); board.render(alt,ctx);
  assert.equal(alt.find("改写候选 A").value,"她起身。");
  const pick = alt.find("选用候选 A.1");
  pick.checked = true; pick.fire("change");
  assert.ok(alt.find("选用候选 A").checked);
  alt.click("预览组合");
  assert.deepEqual(proposed[0].next.map(s=>s.text),[shots[0].text,"她起身。","慢慢坐下。",shots[1].text]);
  assert.equal(shots.length,2);
  alt.click("全部放弃");
  assert.equal(alt.items("option").length,0);
  assert.equal(proposed.length,1);
});

test("stale source cannot adopt a branch and a late response does not reach another version",async () => {
  const {host,ctx,shots} = fixture();
  host.click("续写"); await tick();
  board.render(host,{...ctx,shots:core.edit(shots,shots[0].id,"text","新的动作")});
  assert.ok(host.find("预览组合").disabled);
  host.click("全部放弃");
  let resolve;
  board.render(host,{...ctx,continueShot:()=>new Promise(fn=>resolve=fn)});
  host.click("续写");
  board.render(host,{...ctx,key:"user/project/v2"});
  resolve(["旧版内容"]); await tick();
  assert.equal(host.items("option").length,0);
});

test("animatic holds real frame IDs only, seeks and replays locally with no automatic writes",() => {
  const {host,shots,ctx,proposed} = fixture();
  host.click("分镜预演");
  assert.equal(host.items("still")[0].querySelector("img").src,"/api/projects/sample/assets/frame");
  host.click("下一镜");
  assert.equal(host.items("still")[0].querySelector("img"),undefined);
  assert.match(host.items("camera")[0].textContent,/推进/);
  host.click("上一镜");
  host.click("播放分镜预演"); frame(performance.now()+11000);
  assert.equal(frame,undefined);
  assert.equal(host.find("预演播放位置").value,"10000");
  host.click("播放分镜预演"); host.click("暂停分镜预演");
  assert.equal(host.find("预演播放位置").value,"0");
  const slider = host.find("预演播放位置");
  slider.value="5000"; slider.fire("input");
  assert.equal(host.items("segment")[1].attrs["aria-current"],"true");
  assert.deepEqual(proposed,[]);
  host.find("本镜预演时长（秒）").value="1.25";
  host.click("预览调时");
  assert.deepEqual(proposed[0].next.map(s=>s.duration),[5,1.25]);
  assert.equal(shots[1].duration,5);
  board.render(host,{...ctx,shots:proposed[0].next});
  assert.equal(host.find("预演播放位置").value,"5000");
  assert.equal(host.find("预演播放位置").max,"6250");
  assert.equal(host.items("segment")[1].attrs["aria-current"],"true");
  const reordered = core.structure(proposed[0].next,"move",shots[1].id,1);
  board.render(host,{...ctx,shots:reordered});
  assert.equal(host.find("预演播放位置").value,"0");
  assert.equal(host.items("segment")[0].attrs["aria-current"],"true");
  host.click("播放分镜预演");
  board.destroy(host); assert.equal(frame,undefined);
});

test("reject non-project image addresses and never reuse images for newly copied shots",() => {
  const {host,shots,ctx} = fixture({image:()=>"https://example.invalid/never-load.jpg"});
  host.click("分镜预演");
  assert.equal(host.querySelector("img"),undefined);
  const copied = core.structure(shots,"copy",shots[0].id);
  board.render(host,{...ctx,shots:copied,image:()=>"/api/projects/sample/assets/frame"});
  host.click("下一镜");
  assert.equal(host.items("still")[0].querySelector("img"),undefined);
});

test("adopting a branch only clears candidates when that proposal became the current draft",async () => {
  const {host,ctx,proposed,shots} = fixture({continueShot:async()=>({choices:["看海。","看海。",""]})});
  host.click("续写"); await tick();
  assert.equal(host.items("option").length,1);
  const pick=host.find("选用候选 A");
  pick.checked = true; pick.fire("change"); host.click("预览组合");
  board.render(host,{...ctx,selected:[shots[1].id]});
  assert.equal(host.items("option").length,1);
  board.render(host,{...ctx,shots:proposed[0].next});
  assert.equal(host.items("option").length,0);
  assert.equal(host.items("card").length,3);
});

test("failed continuation and cancelled in-flight request preserve the draft",async () => {
  const {host,ctx,proposed} = fixture({continueShot:async()=>{throw Error("离线模型不可用");}});
  host.click("续写"); await tick();
  assert.equal(host.items("note")[0].textContent,"离线模型不可用");
  let resolve;
  board.render(host,{...ctx,continueShot:()=>new Promise(fn=>resolve=fn)});
  host.click("续写");
  host.click("全部放弃");
  resolve(["不会写入"]); await tick();
  assert.equal(host.items("option").length,0);
  assert.equal(host.items("card").length,2);
  assert.deepEqual(proposed,[]);
});
