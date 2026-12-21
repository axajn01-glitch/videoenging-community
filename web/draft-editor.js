"use strict";
// The editor owns a scratch preview. Only an explicit save appends a draft revision.
(() => {
  let active;
  const element = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };
  const no = n => String(n).padStart(2,"0");
  const C = window.DraftCore;
  function open({state,request,done,valid,initial,index}) {
    active?.close();
    const dialog = element("dialog",null,"draft-editor");
    dialog.setAttribute("aria-label","分镜编辑");
    const header = element("header",null,"de-row de-head");
    const status = element("div","","de-status");
    status.setAttribute("role","status");
    const title = element("h2","分镜编辑");
    const scroller = element("div",null,"de-scroll");
    const board = element("section");
    const ask = element("div",null,"de-ask");
    const input = element("textarea");
    input.rows=2;input.maxLength=800;input.placeholder="描述修改，例如「在第 2 镜后加一镜，前两镜不变」";
    input.setAttribute("aria-label","分镜修改要求");
    const detail=element("section",null,"de-detail");
    const previewBox=element("section",null,"de-result");
    const historyBox=element("details",null,"de-history");
    const footer=element("footer",null,"de-row de-foot");
    let busy=false, selected=[], pending=null, turn=0, userPick=false, source=state, closed=false;
    const history=()=>source.history;
    const shots=()=>history().at(-1).shots;
    const alive=()=>!closed && valid();
    const warn=e=>{status.textContent=e?.message || String(e); status.classList.add("de-warn");};
    const say=text=>{status.classList.remove("de-warn");status.textContent=text;};
    const requireLive=()=>{if(!alive())throw Error("当前分镜已变化，请重新打开。");};
    function handle(f) {
      return ev=>{
        if (busy) return;
        try { requireLive();const r=f(ev); if(r?.catch)r.catch(warn); }catch(e){warn(e);}
      };
    }
    function btn(text,fn,style="") {
      const b=element("button",text,"de-btn "+style);b.type="button";b.onclick=handle(fn);return b;
    }
    function cleanup(){
      if(closed)return;
      closed=true;turn++;
      window.DraftBoard.destroy(board);dialog.remove();
      if(active?.dialog===dialog) active=null;
    }
    function close(){
      if(dialog.open)dialog.close();
      cleanup();
    }
    active={dialog,close};
    dialog.addEventListener("close",cleanup);
    const dismiss=btn("关闭",close); dismiss.onclick=close;
    const caption=element("span",state.source,"de-mute");
    header.append(title,caption,dismiss);
    function spin(on){
      busy=on;scroller.inert=on;footer.inert=on;dialog.setAttribute("aria-busy",String(on));
    }
    async function call(body) {
      requireLive();
      const tick=turn;
      const result=await request({...body,token:source.token});
      if(tick!==turn || closed)throw Error("修改对象已变化，请重试。");
      return result;
    }
    const submit=btn("理解修改",async()=>{
      const text=input.value.trim();
      if(!text) {input.focus();return;}
      spin(true);say("正在本机整理修改范围…");
      try {
        const ids=userPick?selected:[];
        const data=await call({action:"suggest",input:text,selected:ids});
        requireLive();
        if (!data.shots) {say(data.reply);return;}
        preview(data.shots,"对话修订",{input:text,orientation:data.orientation,ai:true});
      }finally{spin(false);}
    },"de-primary");
    input.onkeydown=e=>{
      if((e.ctrlKey||e.metaKey)&&e.key==="Enter"&&!e.isComposing){e.preventDefault();submit.click();}
    };
    ask.append(input,submit);
    function renderBoard(){
      window.DraftBoard.render(board,{
        key:source.key || source.token, shots:shots(),selected,
        select(ids){if(busy)return;selected=ids;userPick=true;turn++;clearPreview();drawDetail();drawHistory();renderBoard();},
        preview:handleBoard, insertAfter:pending?.insertAfter,
        canTap:()=>alive() && !busy && !pending,
        image:s=>s.origin ? source.images?.[s.origin] || "" : "",
        async continueShot(shot,branch) {
          const result=await call({action:"continue",selected:[shot.id],branch});
          requireLive();return result.choices;
        }
      });
    }
    function handleBoard(next,label){
      requireLive();preview(next,label);
    }
    function clearPreview(){
      pending=null;previewBox.replaceChildren();previewBox.hidden=true;
      footer.replaceChildren(element("span","编辑只保存文字草稿，制作需另行确认。","de-mute"));
      say("");
    }
    function preview(next,label,options={}) {
      requireLive();
      const old=shots();
      next=structuredClone(next);
      C.validate(next); C.checkLocks(old,next);
      if(JSON.stringify(next)===JSON.stringify(old)&&!options.orientation&&!options.fork)
        throw Error("内容没有变化，原稿已保留。");
      const added=next.findIndex(s=>!old.some(o=>o.id===s.id));
      pending={shots:next,label,input:options.input||"",orientation:options.orientation||"",
        fork:!!options.fork, intentional:options.intentional||[],insertAfter:next[added-1]?.id};
      const diff=C.diff(old,next);
      const list=element("div",null,"de-diff");
      const kept=[];
      for(const change of diff) {
        const {id,from,to,type,before,after}=change;
        if(type==="保留"){kept.push(no(to));continue;}
        const row=element("div",null,"de-change");
        const verb=type+(from&&to&&from!==to?" "+no(from)+" → "+no(to):" "+no(to||from));
        const tag=element("strong",verb);
        const line=element("div");
        const a=old.find(s=>s.id===id),b=next.find(s=>s.id===id);
        if(before&&before!==after)line.append(element("del",before));
        if(b){
          if(!a||before!==after) {
            const rewrite=element("textarea");rewrite.value=after;rewrite.rows=2;rewrite.maxLength=800;
            rewrite.setAttribute("aria-label","修订第 "+to+" 镜");
            rewrite.oninput=()=>{
              b.text=rewrite.value;
              if(options.impact){
                const panel=previewBox.querySelector(".de-impact");
                if(panel){
                  pending.shots=pending.shots.map(s=>s.id===b.id?b:old.find(x=>x.id===s.id));
                  pending.intentional=[];
                  panel.remove();
                  previewBox.querySelector(".de-kept").textContent="只改本镜，已清除联动。若需同步请重新预览。";
                }
              }
            };
            line.append(rewrite);
            window.Creator?.corrections(line,rewrite,()=>options.input||"",before||"",
              next.filter((_,i)=>Math.abs(i+1-to)===1).map(s=>s.text),!!a?.locks?.length,from||to);
          }else line.append(element("span",after));
          if(a?.duration!==b.duration)line.append(element("small","预演时长 "+b.duration+" 秒"));
          if(JSON.stringify(a?.locks||[])!==JSON.stringify(b.locks))
            line.append(element("small",b.locks.length?"已锁定 "+b.locks.join("、"):"已解除锁定"));
          if(b.parents?.length)line.append(element("small","由原镜结构调整而来，素材需重新核对。"));
        }
        row.append(tag,line);list.append(row);
      }
      previewBox.hidden=false;
      previewBox.replaceChildren(element("h3",label+" · "+next.length+" 镜"+(options.ai?" · AI 建议":"")));
      if(options.input)previewBox.append(element("p","原话　"+options.input,"de-mute"));
      previewBox.append(list);
      if(kept.length||options.impact)previewBox.append(element("p",kept.length?"保留 "+kept.join("、"):"","de-mute de-kept"));
      if(options.orientation)previewBox.append(element("p","本片画幅改为"+options.orientation+"，保留个人默认。"));
      if(options.impact)showImpacts(options.impact);
      if(diff.some(d=>d.from && d.from!==d.to))previewBox.append(element("p","镜序变化后原首帧保留在历史中，位置改变的镜头需重新选用首帧。","de-mute"));
      footer.replaceChildren(element("span","尚未制作","de-mute"),
        btn("取消修改",()=>{clearPreview();renderBoard();input.focus();}),
        btn("保存草稿",save,"de-primary"));
      say("请核对改动，可直接修订建议文字。"); renderBoard();
      previewBox.scrollIntoView({block:"nearest"});
    }
    function showImpacts({id,key,value}){
      const items=C.impacts(shots(),id,key,value,source.story);
      if(!items.length)return;
      const wrap=element("div",null,"de-impact");
      wrap.append(element("strong","可能影响的后续镜头"),element("p","默认只改此镜，勾选后同步明确关联的内容。","de-mute"));
      const original=pending.shots.map(s=>({...s}));
      const linked=element("div");
      const refresh=()=>{
        linked.replaceChildren();
        const diff=C.diff(shots(),pending.shots);
        for(const d of diff.filter(d=>d.id!==id&&d.type==="修改"))
          linked.append(element("p","同步 "+no(d.to)+"　"+d.before+" → "+d.after));
        const kept=diff.filter(d=>d.type==="保留").map(d=>no(d.to));
        previewBox.querySelector(".de-kept").textContent=kept.length?"保留 "+kept.join("、"):"";
      };
      for(const item of items){
        const row=element("label"), check=element("input");
        check.type="checkbox";check.disabled=!!(item.unknown||item.locked);
        check.onchange=handle(()=>{
          if(check.checked){
            try{pending.shots=C.edit(pending.shots,item.id,key,value);}
            catch(e){check.checked=false;throw e;}
          }
          else pending.shots=pending.shots.map(s=>s.id===item.id?original.find(a=>a.id===s.id):s);
          refresh();
          say(check.checked?"将同步修改第 "+item.number+" 镜的"+key+"为「"+value+"」":"已取消同步第 "+item.number+" 镜。");
        });
        row.append(check,document.createTextNode("第 "+item.number+" 镜 · "+item.reason));
        wrap.append(row);
      }
      const mark=element("label"),toggle=element("input");toggle.type="checkbox";
      toggle.onchange=()=>{pending.intentional=toggle.checked?[id]:[];};
      mark.append(toggle,document.createTextNode("标为有意变化，随本次修订记录"));wrap.append(mark,linked);
      previewBox.append(wrap);
    }
    async function save(){
      if(!pending)return;
      const {insertAfter,...data}=pending;
      C.validate(data.shots);C.checkLocks(shots(),data.shots);
      data.protected=Object.fromEntries(data.shots.filter(s=>s.locks.length).map(s=>[s.id,
        Object.fromEntries(s.locks.map(k=>[k,C.fields(s.text)[k]]))]));
      spin(true);say("正在保存草稿…");
      try{
        await call({action:"save",...data});
        close();await done();
      } finally {spin(false);}
    }
    function drawDetail(){
      detail.replaceChildren();
      const s=shots().find(x=>x.id===selected[0]);
      if(!s||selected.length!==1) {
        detail.append(element("p",selected.length?"已选 "+selected.length+" 镜，在上方输入共同修改要求。":"选择一镜即可逐项编辑。","de-mute"));return;
      }
      const n=shots().indexOf(s)+1;
      const original=element("textarea");original.value=s.text;original.rows=2;original.maxLength=800;
      original.setAttribute("aria-label","第 "+n+" 镜原文");
      const headline=element("div",null,"de-row");
      headline.append(element("h3","第 "+no(n)+" 镜 · 分镜原文"),
        btn("预览原文修改",()=>preview(C.edit(shots(),s.id,"text",original.value),"修改原文",{input:original.value})));
      detail.append(headline,original);
      const fields=C.fields(s.text), grid=element("div",null,"de-grid");
      for(const [key,value] of Object.entries(fields)){
        const locked=s.locks.includes(key);
        const row=element("div",null,"de-field");
        const edit=element("input");edit.type="text";edit.value=value;edit.placeholder="未指定";
        edit.setAttribute("aria-label",key);edit.readOnly=locked;edit.maxLength=300;
        const lock=btn(locked?"解锁":"锁定",()=>preview(C.lock(shots(),s.id,key,!locked),(locked?"解除锁定":"锁定")+key));
        lock.disabled=!locked&&!value;
        const apply=btn("预览",()=>{
          const v=edit.value.trim();
          preview(C.edit(shots(),s.id,key,v),(v?"修改":"删除")+key,{impact:{id:s.id,key,value:v},input:v?key+"改为"+v:"删除"+key});
        });
        apply.disabled=locked;
        edit.onkeydown=e=>{if(e.key==="Enter"&&!e.isComposing)apply.click();};
        row.append(element("label",key),edit,lock,apply);grid.append(row);
      }
      detail.append(grid,element("p","按原文识别，可清空后预览删除。原文中的锁定项需先单独解锁。","de-mute"));
      const performance=element("details");
      performance.append(element("summary","表演强度与节奏"));
      const controls=element("div",null,"de-row");
      const key=element("select");key.setAttribute("aria-label","调节项目");
      for(const name of ["情绪","幅度","速度","节奏","运镜"])key.append(element("option",name));
      const level=element("select");level.setAttribute("aria-label","表演强度");
      for(const name of ["轻微","中等","强烈"])level.append(element("option",name));
      const idea=element("textarea");idea.rows=2;idea.setAttribute("aria-label","调整建议");
      const change=()=>{idea.value=C.strength(key.value,level.selectedIndex+1,s.text);};
      key.onchange=level.onchange=change;change();
      controls.append(key,level,btn("预览建议",()=>{
        const name=key.value==="运镜"?"运镜":"动作";
        const v=idea.value.trim();
        if(!v)throw Error("请保留动作建议。");
        const replacement=name==="运镜"?C.edit(shots(),s.id,name,v):
          C.edit(shots(),s.id,"text",s.text+" 表演要求："+v);
        preview(replacement,"调节"+key.value,{input:level.value+" · "+v.slice(0,700)});
      }));
      performance.append(controls,idea,element("p","原动作与结尾保留。按原时长检查建议，实际效果需看片。","de-mute"));detail.append(performance);
    }
    function drawHistory(){
      historyBox.replaceChildren(element("summary","创作回溯 · "+history().length+" 份记录"));
      history().forEach((h,i)=>{
        const row=element("div",null,"de-log");
        row.append(element("strong","第 "+(i+1)+" 稿 · "+h.label),element("small",h.at||""));
        if(h.input)row.append(element("p",h.input));
        if(h.intentional?.length)row.append(element("p","已标记有意变化"));
        if(i)for(const d of C.diff(history()[i-1].shots,h.shots).filter(c=>c.type!=="保留")){
          row.append(element("p",d.type+" "+no(d.to||d.from)+"　"+(d.before||"—")+" → "+(d.after||"—"),"de-mute"));
        }
        const bar=element("div",null,"de-row");
        if(i)bar.append(btn("撤销这次修改",()=>preview(C.undo(history(),i),"撤销第 "+(i+1)+" 稿的修改")));
        if(i<history().length-1){
          bar.append(btn("从此稿另起",()=>preview(structuredClone(h.shots),"恢复第 "+(i+1)+" 稿",{fork:true})));
          const id=selected[0], target=h.shots.find(s=>s.id===id);
          if(target){
            const fields=element("select");fields.setAttribute("aria-label","要恢复的元素");
            for(const k of Object.keys(C.fields(target.text)))fields.append(element("option",k));
            bar.append(fields,btn("恢复此项",()=>preview(C.restore(history(),i,id,fields.value),"恢复"+fields.value)));
          }
        }
        row.append(bar);historyBox.prepend(row);
      });
      historyBox.prepend(historyBox.querySelector("summary"));
    }
    scroller.append(board,ask,previewBox,detail,historyBox);
    dialog.append(header,scroller,status,footer);document.body.append(dialog);
    try{
      selected=[(shots()[index-1]||shots()[0]).id];userPick=!!index;
      dialog.showModal();clearPreview();renderBoard();drawDetail();drawHistory();
      if(initial){
        if(initial.source!==source.key||JSON.stringify(initial.before)!==JSON.stringify(shots()))
          throw Error("来源分镜已变化，请重新输入修改要求。");
        input.value=initial.input;
        preview(initial.shots,initial.label,{input:initial.input,orientation:initial.orientation,ai:initial.manual!==true});
      }
    }catch(e){warn(e);}
    return dialog;
  }
  window.DraftEditor={open,close:()=>active?.close()};
})();
