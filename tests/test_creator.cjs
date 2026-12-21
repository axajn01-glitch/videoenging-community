"use strict";
const test=require("node:test"),assert=require("node:assert/strict");
const {checkText,correct,timing,clockRows,insert,signature,planDraft,rememberText}=require("../web/creator.js");
test("reference goes after the selection and preserves suffix, original and limits",()=>{
  const before="她轻轻放回杯子";
  assert.equal(insert(before,3,"第2镜，",20),"她轻轻第2镜，放回杯子");
  assert.throws(()=>insert(before,5,"新",7));
  assert.throws(()=>insert(before,-2,"",50));
  assert.notEqual(signature({index:2,title:before}),signature({index:1,title:before}));
});
test("hand, camera, negation and missing actions remain separate choices",()=>{
  const draft="左手轻触杯沿，然后回头，镜头缓慢拉远。";
  const rows=checkText("右手轻触杯沿，停半拍。不要回头。","镜头推进。",draft);
  assert(rows.some(r=>r.type==="违反否定"));
  assert(rows.some(r=>r.label==="停半拍"));
  assert.equal(correct(draft,rows.find(r=>r.label==="右手")),draft.replace("左手","右手"));
  assert.equal(correct(draft,rows.find(r=>r.label==="推进")),draft.replace("拉远","推进"));
  assert.throws(()=>correct("左手，左手",rows[0]));
  assert.equal(checkText("不要回头","","她不要回头。").length,0);
});
test("assistance checks action order and camera direction without silently changing the draft",()=>{
  assert(checkText("先轻触再放回","","先放回再轻触。").some(x=>x.type==="顺序"));
  assert(checkText("换成微笑","她眯眼。","她眯眼微笑。").some(x=>x.type==="多出"));
  assert(checkText("镜头拉远","镜头推进。","镜头拉远。").length===0);
  assert(checkText("继续拍","","镜头继续推进，女孩眯起眼。",["镜头推进，女孩眯眼"]).length);
});
test("performance timeline is exclusive, duration exact and cannot split across an adjacent shot",()=>{
  for(const s of [1,3,5,4.25,1.875]){
    const rows=clockRows(s,"伸手，停顿，放回。"),spans=timing(rows,s);
    assert.equal(spans[0].from,0);
    assert.equal(spans.at(-1).to,Math.round(s*1000));
    assert.equal(spans[0].to,spans[1].from);
    rows[0].ms+=1;
    assert.throws(()=>timing(rows,s));
  }
  assert.throws(()=>timing([{text:"",ms:800}],.8));
  assert.throws(()=>timing([{text:"a",ms:-1}],1));
});

test("downstream planning stops at the first independent shot and never mutates links",()=>{
  const {affected}=require("../web/creator.js");
  const links={1:{mode:"continuous"},2:{mode:"inherit"},3:{mode:"independent"},4:{mode:"inherit"}};
  const before=structuredClone(links);
  assert.deepEqual(affected(links,1).map(row=>row.shot),[2,3]);
  assert.deepEqual(affected(links,3),[]);
  assert.deepEqual(links,before);
});
test("do not apply a neighbouring shot's direction to the current shot",()=>{
  assert.deepEqual(checkText("第一镜拉远，第二镜慢一点","镜头推进。","镜头缓慢推进。",[],2),[]);
  assert(checkText("第 ２ 个镜头换成她微笑","她眯眼","她眯眼微笑。").some(r=>r.type==="多出"));
});

test("a correction never borrows a hand or a camera direction from a different shot",()=>{
  assert.deepEqual(checkText("第2镜改用左手","","右手拿杯。",[],1),[]);
  assert.deepEqual(checkText("第十一镜右手拿杯，第十二镜左手拿杯。","","左手拿杯。",[],12),[]);
  assert.deepEqual(checkText("请保留第一镜，第二镜用左手。","","右手拿杯。",[],3),[]);
});
test("a forbidden motion does not turn into a positive request",()=>{
  for(const [command,draft] of [
    ["不要拉远，改为推进","镜头拉远。"],
    ["不要用左手，换成右手。","左手轻触杯沿。"],
    ["不要回头","她先回头，然后不再回头。"]
  ]){
    const rows=checkText(command,"",draft);
    assert.ok(rows.some(r=>r.type==="违反否定"||r.type==="相反"),command);
  }
  assert.deepEqual(checkText("不要用左手，改为右手。","","她用右手。"),[]);
  assert.deepEqual(checkText("先拿起，再放回。","","她拿起杯子，再放回。"),[]);
  const change=checkText("回头","","她不回头。").find(r=>r.label==="回头");
  assert.equal(correct("她不回头。",change),"她回头。");
});
test("an ambiguous direction must not silently change an unrelated word",()=>{
  const warnings=checkText("镜头推进","","女孩拉开窗帘。");
  assert.ok(warnings.every(r=>!r.from.includes("拉开")));
  assert.ok(checkText("先放回，再拿起。","","拿起杯子，然后放回。").some(r=>r.type==="顺序"));
});
test("preview rows come from the current shot, never from the sample",()=>{
  const rows=clockRows(5,"推开窗，向远处张望，再关窗。");
  assert.deepEqual(rows.map(r=>r.text),["推开窗","向远处张望","再关窗"]);
  assert.equal(timing(rows,5).at(-1).to,5000);
  assert.deepEqual(clockRows(3,"小猫转头。"),[{text:"小猫转头",ms:3000}]);
});

test("changing a shot style preserves later handwritten lines and can be undone",()=>{
  const first="拍法建议 · 动作收小", next="拍法建议 · 快速起势";
  const line={text:"右手轻触杯沿。",history:[]};
  line.text=planDraft(line,first)+"\n\n保留手写补充，不能换杯";
  line.plan=first;
  const before=line.text;
  rememberText(line);
  line.text=planDraft(line,next);
  line.plan=next;
  assert.equal(line.text,"右手轻触杯沿。\n"+next+"\n\n保留手写补充，不能换杯");
  Object.assign(line,line.history.pop());
  assert.equal(line.text,before);
  assert.equal(line.plan,first);
  assert.equal(planDraft(line,next),before.replace(first,next));
});
test("hand-edited, ambiguous or untracked suggestions never authorize deletion",()=>{
  const plan="拍法建议 · 中景固定",next="拍法建议 · 中景拉远";
  for(const text of ["她回头。\n"+plan+"，只动眼睛",plan+"\n保留\n"+plan,"手写\n拍法建议 · 不要移动"]){
    assert.equal(planDraft({text,plan},next),text+"\n"+next);
  }
  assert.equal(planDraft({text:plan},next),plan+"\n"+next);
});
