"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {runInNewContext} = require("node:vm");
const D = require("../web/draft-core.js");

const scene = "女孩穿白裙在傍晚的海边慢慢走，镜头缓慢推进";
const story = (...states) => states.map((shots,i) => ({
  shots, label:"修订 " + i, input:"测试 " + i, at:i,
}));
function freeze(shots) {
  for (const s of shots) {
    Object.freeze(s.locks);
    if (s.parents) Object.freeze(s.parents);
    Object.freeze(s);
  }
  return Object.freeze(shots);
}

test("browser API is isolated and supports the same actions as the test module", () => {
  const box = {window:{}};
  runInNewContext(readFileSync(join(__dirname,"../web/draft-core.js"),"utf8"),box);
  const api = box.window.DraftCore;
  assert.deepEqual(Object.keys(api),Object.keys(D));
  const rows = api.seed(["第一镜","第二镜"]);
  assert.equal(rows.length,2);
  assert.notEqual(rows[0].id,rows[1].id);
});

test("AI-13 extracts six literal fields and changes only the specified time", () => {
  assert.deepEqual(D.fields(scene),{
    人物:"女孩",服装:"白裙",时间:"傍晚",场景:"海边",动作:"慢慢走",运镜:"镜头缓慢推进",
  });
  const rows = freeze(D.seed([scene,"她在海边看向远方"]));
  const after = D.edit(rows,rows[0].id,"时间","清晨");
  assert.deepEqual(after[0],{...rows[0],text:scene.replace("傍晚","清晨")});
  assert.deepEqual(after[1],rows[1]);
  const details = D.diff(rows,after);
  assert.deepEqual(details.map(x => [x.type,x.from,x.to]),[["修改",1,1],["保留",2,2]]);
  assert.equal(details[0].before,scene);
  assert.equal(details[0].after,after[0].text);
  assert.equal(rows[0].text,scene);
});

test("AI-13 explicit values, punctuation and unknowns are never invented", () => {
  assert.deepEqual(Object.values(D.fields("石头。")),["","","","","",""]);
  const rows=D.seed(["女孩穿着白色裙子，在傍晚的海边慢慢走，镜头缓慢推进。"]);
  assert.equal(D.fields(rows[0].text).服装,"白色裙子");
  assert.equal(D.fields("不要穿白裙，穿红裙。").服装,"红裙");
  assert.equal(D.fields("慢一点，轻一点，别动镜头。").时间,"");
  const x=D.seed(["动作：拿起纸条；运镜：侧向移动。"]);
  const withName=D.edit(x,x[0].id,"人物","小栀");
  assert.equal(D.fields(withName[0].text).人物,"小栀");
  const phrase = "伸手，又收回，再拿起";
  const withAction=D.edit(withName,x[0].id,"动作",phrase);
  assert.equal(D.fields(withAction[0].text).动作,phrase);
  assert.equal(D.fields(withAction[0].text).运镜,"侧向移动");
  assert(!D.edit(withAction,x[0].id,"动作","")[0].text.includes("又收回"));
});

test("AI-13 deletes only the selected phrase and its grammatical connector", () => {
  const rows=freeze(D.seed([scene]));
  const drop = key => D.edit(rows,rows[0].id,key,"")[0].text;
  assert.equal(drop("时间"),"女孩穿白裙在海边慢慢走，镜头缓慢推进");
  assert.equal(drop("场景"),"女孩穿白裙在傍晚慢慢走，镜头缓慢推进");
  assert.equal(drop("服装"),"女孩在傍晚的海边慢慢走，镜头缓慢推进");
  assert.equal(drop("运镜"),"女孩穿白裙在傍晚的海边慢慢走");
  assert.equal(drop("动作"),"女孩穿白裙在傍晚的海边，镜头缓慢推进");
  const repeated=D.seed(["她在傍晚走进海边，回忆起傍晚。"]);
  assert.equal(D.edit(repeated,repeated[0].id,"时间","清晨")[0].text,"她在清晨走进海边，回忆起傍晚。");
});

test("lock protects fields from direct, whole text, structural and history changes", () => {
  const rows=freeze(D.seed([scene,"下一镜"])), id=rows[0].id;
  const lock=freeze(D.lock(rows,id,"服装",true));
  assert.throws(()=>D.lock(rows,rows[1].id,"服装",true),/填写/);
  for (const value of ["红裙",""]) assert.throws(()=>D.edit(lock,id,"服装",value),/锁定/);
  assert.throws(()=>D.edit(lock,id,"text",scene.replace("白裙","红裙")),/锁定/);
  assert.throws(()=>D.structure(lock,"merge",id),/锁定/);
  assert.throws(()=>D.structure(lock,"split",id,3),/锁定/);
  assert.throws(()=>D.structure(lock,"delete",id),/锁定/);
  assert.throws(()=>D.restore(story(rows,lock),0,id,"服装"),/锁定/);
  const copy=D.structure(lock,"copy",id);
  assert.deepEqual(copy[1].locks,["服装"]);
  const modified=D.edit(lock,id,"时间","清晨");
  assert.deepEqual(D.fields(modified[0].text).服装,"白裙");
  const released=D.lock(modified,id,"服装",false);
  assert.equal(D.fields(D.edit(released,id,"服装","红裙")[0].text).服装,"红裙");
});

test("AI-15 and AI-16 batch insertion, order and source association", () => {
  const a=freeze(D.seed(["起身","走动"]));
  const b=D.structure(a,"insert",a[0].id,["抬头","闭眼"]);
  assert.deepEqual(b.map(s=>s.text),["起身","抬头","闭眼","走动"]);
  assert.deepEqual(b.map(s=>s.origin),[1,null,null,2]);
  assert.deepEqual(D.diff(a,b).map(x=>x.type),["保留","新增","新增","移动"]);
  const c=D.structure(b,"move",a[1].id,1);
  assert.deepEqual(c.map(x=>x.text),["走动","起身","抬头","闭眼"]);
  assert.deepEqual(c[0],a[1]);
  const first=D.structure(c,"insert",null,"从门口出发");
  assert.equal(first[0].text,"从门口出发");
  const del=D.structure(first,"delete",first[0].id);
  assert.deepEqual(del,c);
  assert.equal(D.diff(first,del).find(x=>x.type==="删除").from,1);
});

test("whole proposal validation prevents a second conflicting outfit and silent unlocking", () => {
  const base=D.seed([scene,"沙滩"]);
  const a=freeze(D.lock(base,base[0].id,"服装",true));
  const bad = patch => [{...a[0],...patch},a[1]];
  assert.throws(()=>D.checkLocks(a,[a[1]]),/锁定/);
  assert.throws(()=>D.checkLocks(a,bad({text:scene+"，再换上红裙"})),/锁定/);
  assert.throws(()=>D.checkLocks(a,bad({text:scene.replace("白裙","红裙"),locks:[]})),/锁定/);
  const b=D.edit(a,a[0].id,"时间","清晨");
  assert.equal(D.checkLocks(a,b),b);
});

test("copy, split and merge mark new shots for source review and preserve duration", () => {
  const a=freeze(D.seed(["先拿起杯子 再放回桌上","起身"])),id=a[0].id;
  const copy=D.structure(a,"copy",id)[1];
  assert.deepEqual(copy.parents,[id]);
  assert.equal(copy.origin,null);
  assert.notEqual(copy.id,id);
  const split=freeze(D.structure(a,"split",id,5));
  assert.equal(split[0].duration+split[1].duration,5);
  assert.deepEqual(split.map(x=>x.text),["先拿起杯子","再放回桌上","起身"]);
  for (const s of split.slice(0,2)) {
    assert.equal(s.origin,null);
    assert.deepEqual(s.parents,[id]);
    assert.notEqual(s.id,id);
  }
  const combined=D.structure(split,"merge",split[0].id);
  assert.equal(combined[0].text,"先拿起杯子，再放回桌上");
  assert.deepEqual(combined[0].parents,[split[0].id,split[1].id]);
  assert.equal(combined[0].origin,null);
  assert.equal(combined[0].duration,5);
  assert.deepEqual(a[1],combined[1]);
  assert.deepEqual(D.undo(story(a,split),1),a);
  assert.deepEqual(D.undo(story(a,split,combined),2),split);
});

test("structural errors and limits leave the original untouched", () => {
  const a=freeze(D.seed(["起身🌊海边"])), id=a[0].id;
  assert.throws(()=>D.structure(a,"delete",id));
  assert.throws(()=>D.structure(a,"copy","stale"));
  assert.throws(()=>D.structure(a,"merge",id));
  assert.throws(()=>D.structure(a,"move",id,3));
  assert.throws(()=>D.structure(a,"move",id,1.5));
  assert.throws(()=>D.structure(a,"split",id,3));
  assert.throws(()=>D.structure(a,"split",id,0));
  assert.throws(()=>D.structure(a,"insert",id,["ok","  "]));
  assert.throws(()=>D.edit(a,id,"text","含有\0空字符"));
  assert.throws(()=>D.structure(a,"insert",id,Array(12).fill("片段")));
  assert.throws(()=>D.validate([a[0],a[0]]));
  assert.throws(()=>D.edit(a,id,"__proto__",""));
  assert.throws(()=>D.edit(a,id,"text"," "));
  assert.throws(()=>D.edit(a,id,"text","走".repeat(801)));
  assert.equal(D.edit(a,id,"text","🌊".repeat(800))[0].text.length,1600);
  for (const t of [0,0.09,NaN,-1,Infinity,601])
    assert.throws(()=>D.edit(a,id,"duration",t));
  const b=D.edit(a,id,"duration",0.1);
  assert.throws(()=>D.structure(b,"split",id,2));
  assert.equal(a[0].duration,5);
});

test("AI-17 three strengths keep the specified hand, cup, and ending", () => {
  const phrase="她用右手拿起红杯，最后把红杯放回桌上。";
  const all=[1,2,3].map(n=>D.strength("情绪",n,phrase));
  assert.match(all[0],/略停/);
  assert.match(all[1],/中途停/);
  assert.match(all[2],/又收回/);
  for (const advice of all) {
    assert.match(advice,/右手.*红杯/);
    assert.match(advice,/最后把红杯放回桌上。$/);
  }
  for (const key of ["幅度","情绪","速度","节奏","运镜"]) {
    assert.equal(new Set([1,2,3].map(level=>D.strength(key,level,phrase))).size,3);
  }
  assert.throws(()=>D.strength("运镜",4,phrase));
  assert.doesNotMatch(D.strength("情绪",3,"不要拿杯子"),/拿起/);
});

test("AI-19 presents actual records, locks and uncertainties without writing them", () => {
  const a=D.seed(["开场","转场","女孩穿白裙","女孩穿白裙","女孩穿红裙","她站起","女孩穿红裙"]);
  const locked=freeze(D.lock(a,a[3].id,"服装",true));
  const saved={7:{start:{person:"女孩",outfit:"白裙"}}};
  const impacted=D.impacts(locked,a[2].id,"服装","红裙",saved);
  assert.deepEqual(impacted.map(x=>x.number),[4,6,7]);
  assert.equal(impacted[0].locked,true);
  assert.equal(impacted[0].unknown,false);
  assert.match(impacted[0].reason,/女孩.*白裙/);
  assert.equal(impacted[1].unknown,true);
  assert.match(impacted[2].reason,/故事记录.*白裙/);
  assert.equal(impacted[2].unknown,true);
  assert.deepEqual(D.impacts(locked,a[2].id,"服装","白裙"),[]);
  assert.equal(locked[3].text,"女孩穿白裙");
  assert.equal(saved[7].start.outfit,"白裙");
});

test("AI-20 restore or undo action while keeping later camera, duration and unrelated shot", () => {
  const a=freeze(D.seed([scene,"浪花"])), id=a[0].id;
  const b=D.edit(a,id,"动作","转身");
  const c=D.edit(b,id,"运镜","镜头缓慢拉远");
  const d=D.edit(c,id,"duration",3.5);
  const e=D.edit(d,a[1].id,"text","海浪冲上沙滩");
  const log=JSON.parse(JSON.stringify(story(a,b,c,d,e)));
  const reverted=D.undo(log,1);
  assert.deepEqual(reverted,D.restore(log,0,id,"动作"));
  assert.equal(reverted[0].text,scene.replace("推进","拉远"));
  assert.equal(reverted[0].duration,3.5);
  assert.equal(reverted[1].text,"海浪冲上沙滩");
  assert.deepEqual(log.at(-1).shots,e);
  assert.deepEqual(D.undo(log,4),d);
  assert.equal(D.undo(log,3)[0].duration,5);
});

test("AI-20 prevent partial rollback when newer edits depend on the choice", () => {
  const a=freeze(D.seed([scene,"海浪"])),id=a[0].id;
  const b=D.structure(a,"insert",id,"再起身");
  const c=D.structure(b,"copy",b[1].id);
  assert.throws(()=>D.undo(story(a,b,c),1),/引用/);
  assert.throws(()=>D.undo(story(a,b,D.structure(b,"move",b[1].id,1)),1),/重排/);
  assert.throws(()=>D.undo(story(a,b,D.edit(b,b[1].id,"duration",2)),1),/修改/);
  const dress=D.edit(a,id,"服装","红裙");
  const blue=D.edit(dress,id,"服装","蓝裙");
  assert.throws(()=>D.undo(story(a,dress,blue),1),/相同/);
  assert.throws(()=>D.undo(story(a,dress,D.lock(dress,id,"服装",true)),1),/锁定/);
  assert.throws(()=>D.restore(story(a,D.structure(a,"delete",id)),0,id,"动作"),/找不到/);
  assert.throws(()=>D.undo(story(a),0));
});

test("AI-20 undo structural change without losing independent text edits", () => {
  const a=D.seed(["开始","中间","结尾"]);
  for (const [op,arg] of [["move",3],["delete"],["copy"],["insert","额外"]]) {
    const b=D.structure(a,op,a[1].id,arg);
    const c=D.edit(b,a[0].id,"text","清晨");
    assert.deepEqual(D.undo(story(a,b,c),1),D.edit(a,a[0].id,"text","清晨"));
  }
});

test("editing a restored shot in the preview does not mutate its saved historical version", () => {
  const a=freeze(D.seed(["起身","离开"]));
  const b=D.structure(a,"delete",a[0].id);
  const preview=D.undo(story(a,b),1);
  preview[0].text="坐下";
  preview[0].locks.push("动作");
  assert.equal(a[0].text,"起身");
  assert.deepEqual(a[0].locks,[]);
});

test("AI-20 immediate undo restores every valid structural position from 1 to 12 shots", () => {
  let cases=0;
  for (let size=1;size<=12;size++) {
    const rows=freeze(D.seed(Array.from({length:size},(_,i)=>"起身 走动 "+i)));
    rows.forEach((shot,i)=>{
      const ops=rows.map((_,to)=>["move",to+1]);
      if (size<12) ops.push(["copy"],["split",2],["insert","抬头"]);
      if (i+1<size) ops.push(["merge"]);
      if (size>1) ops.push(["delete"]);
      for (const [op,arg] of ops) {
        const next=D.structure(rows,op,shot.id,arg);
        assert.deepEqual(D.undo(story(rows,next),1),rows);
        cases++;
      }
    });
  }
  assert.equal(cases,991);
});
