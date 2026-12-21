// Per-view controls. Native selection, shot order and adopted versions are never layout state.
"use strict";
(() => {
  const clamp = (v, low, high) => Math.max(low, Math.min(v,high));
  function place(x,y,width,height,vw,vh) {
    return [clamp(x,8,vw-width-8),clamp(y,8,vh-height-8)];
  }
  const blank = () => ({selection:[],groups:[],locked:[],names:{},dots:true});
  const sorted = ids => [...new Set(ids)].sort((a,b)=>a-b);
  function scope(state,position) {
    let ids = state.selection.includes(position) ? state.selection.slice() : [position];
    for (const group of state.groups)
      if(group.some(i=>ids.includes(i))) ids.push(...group);
    return sorted(ids).filter(i=>!state.locked.includes(i));
  }
  function regroup(groups,indices,join) {
    const rest=groups.map(group=>group.filter(i=>!indices.includes(i))).filter(group=>group.length>1);
    if(join && indices.length>1) rest.push(sorted(indices));
    return rest;
  }
  function shift(points,before,ids,offsetX,offsetY) {
    for(const i of ids) {
      points[i].x=before[i].x+offsetX;
      points[i].y=before[i].y+offsetY;
    }
  }
  function toggleSelection(ids,i,range) {
    if(range && ids.length) {
      const start=ids.at(-1), dir=i>start?1:-1, next=new Set(ids);
      for(let n=start;n!==i;n+=dir) next.add(n);
      next.add(i);return [...next];
    }
    return ids.includes(i)?ids.filter(n=>n!==i):[...ids,i];
  }
  function snapshot(state,pose) {
    return structuredClone({state,points:pose.points});
  }
  function restore(target,pose,old) {
    Object.assign(target,old.state);
    pose.points=old.points;
    pose.auto=false;
  }
  // Priority is deliberately independent of the selected detail or arrow-key cursor.
  function targetKind({image, video, pin, card, selected, plane, message}) {
    if(image) return "image";
    if(video) return "video";
    if(pin) return "link";
    if(card) return selected ? "multi" : "card";
    if(plane) return "plane";
    if(message) return "message";
    return "";
  }
  function identity(owner,ticket,p) {
    return JSON.stringify([owner,ticket,p.id,p.status,p.active_version_job,
      p.versions?.find(v=>v.active)?.job,p.draft_token,p.continuity?.token]);
  }
  // Only expose facts present in the selected version. In particular, generation
  // defaults may have changed since the take was saved.
  function shotParams(shot,version) {
    const lines=["第 "+shot.index+" 镜 · "+shot.title];
    if(Number.isInteger(version?.number))lines.push("来源版本  "+version.number);
    if(Number.isFinite(shot.seconds))lines.push("剪辑时长  "+Number(shot.seconds.toFixed(3))+" 秒");
    if(shot.action && shot.action!==shot.title)lines.push("动作  "+shot.action);
    if(shot.start)lines.push("开场  "+shot.start);
    if(shot.end)lines.push("收尾  "+shot.end);
    return lines.join("\n");
  }
  function changedDraft(core,source,mode,indices,value,expected) {
    const before=source.history.at(-1).shots;
    if(expected && (before.length!==expected.length ||
      before.some((s,i)=>s.text!==expected[i])))
      throw Error("分镜草稿有更新，请从「编辑草稿」核对当前镜序。");
    let shots=before;
    if(mode==="复制分镜") shots=core.structure(before,"copy",before[indices[0]].id);
    else if(mode==="插入分镜") shots=core.structure(before,"insert",before.at(-1).id,value);
    else for(const i of indices)
      shots=core.edit(shots,before[i].id,"text",before[i].text+" "+value);
    core.validate(shots);
    core.checkLocks(before,shots);
    return {source:source.key,before,shots,manual:true,label:mode,input:""};
  }
  if(typeof module!=="undefined" && module.exports) {
    module.exports={place,blank,scope,regroup,shift,toggleSelection,snapshot,restore,targetKind,identity,changedDraft,shotParams};
    return;
  }

  const cache=new Map();
  let here=null,menu=null,popup=null,hold=null,drag=null,suppress=null;
  const editable="textarea,input,select,[contenteditable]:not([contenteditable=false]),[role=textbox]";
  function bind() {
    const key=identity(user,switching,project), board=boardState, context=here;
    return ()=>canUseDesk() && board===boardState && context===here &&
      key===identity(user,switching,project) &&
      (!board || board.model.key===storyboardModel(project)?.key);
  }
  const live=()=>here && here.board===boardState && canUseDesk() && here.owner===user && here.pid===project.id;
  function button(label,fn,style="") {
    const b=node("button",label,style);b.type="button";
    b.onclick=e=>{e.stopPropagation();try{const p=fn(e);p?.catch?.(report);}catch(err){report(err)}};
    return b;
  }
  function report(err) {
    if(!canUseDesk())return;
    const note=popup?.querySelector(".sm-note");
    if(note) note.textContent=err.message;
    else error(err.message);
  }
  function close(focus=false) {
    if(!menu)return;
    const {target,root}=menu;
    menu=null;root.remove();
    if(target.getAttribute?.("aria-haspopup")==="menu")target.setAttribute("aria-expanded","false");
    if(focus && target.isConnected)target.focus({preventScroll:true});
  }
  function dismiss() {
    if(!popup)return;
    const old=popup;popup=null;
    old.querySelectorAll("video").forEach(v=>{v.pause();v.removeAttribute("src");v.load();});
    old.close();old.remove();
  }
  function dialog(label,detail="") {
    dismiss();
    const modal=popup=node("dialog",undefined,"sm-sheet");
    modal.setAttribute("aria-label",label);
    modal.append(node("h2",label));
    if(detail) modal.append(node("p",detail));
    const body=node("section"), note=node("p",undefined,"sm-note"), footer=node("footer");
    note.setAttribute("role","status");
    footer.append(button("关闭",dismiss));
    modal.append(body,note,footer);
    modal.addEventListener("cancel",e=>{e.preventDefault();dismiss();});
    document.body.append(modal);modal.showModal();
    const check=bind();
    return {body,footer,note,valid:()=>popup===modal&&check()};
  }
  function ask(title,detail,initial,apply,ok,limit=800) {
    const view=dialog(title,detail), field=node("textarea");
    field.rows=3;field.maxLength=limit;field.value=initial;field.setAttribute("aria-label",title);
    view.body.append(field);field.focus();field.select();
    view.footer.firstChild.textContent="取消";
    view.footer.append(button(ok,()=>{
      if(!view.valid())return dismiss();
      const text=field.value.trim();
      if(!text || text.length>limit)throw Error("请输入 1 至 "+limit+" 字。");
      dismiss();
      return apply(text);
    },"sm-yes"));
  }
  function quote(text) {
    const input=el("prompt");
    const addition=(input.value.trim()?"\n":"")+text;
    if(input.maxLength>0 && input.value.length+addition.length>input.maxLength)
      throw Error("已保留输入框中的草稿，请先缩短内容。");
    if(boardState)hideBoard();
    input.setRangeText(addition,input.value.length,input.value.length,"end");
    input.dispatchEvent(new Event("input",{bubbles:true}));
    input.focus();
  }
  async function copy(text) {
    const valid=bind();
    try {await navigator.clipboard.writeText(text);}
    catch {
      if(!valid())return;
      const view=dialog("手动复制","选中下方文字后按 Ctrl + C。"),field=node("textarea");
      field.readOnly=true;field.value=text;view.body.append(field);field.focus();field.select();
    }
  }
  function canDraft() {
    return canWrite() && !!project.draft_token && project.status==="awaiting" &&
      !!window.DraftCore && !!window.DraftEditor;
  }
  function draft(mode,ids,value) {
    if(!canDraft())return;
    const check=bind();
    const expected=here?.board.model.shots.map(s=>s.title);
    return editStoryboard(source=>{
      if(!check())throw Error("分镜已变化，请重新打开。");
      return changedDraft(window.DraftCore,source,mode,ids,value,expected);
    });
  }
  function insert(text) {
    const preview=canDraft();
    ask("新建分镜",preview?"追加到当前分镜末尾，预览后再决定是否保存。":"填入对话草稿，保留当前作品，不自动发送。",text,
      value=>preview?draft("插入分镜",[],value):quote("追加一镜，"+value),preview?"预览分镜":"填入草稿");
  }
  function local(url) {
    const path=new URL(url,location.href);
    if(!url || path.origin!==location.origin || !/^https?:$/.test(path.protocol))
      throw Error("仅支持当前本机项目中的素材。");
    return path.href;
  }
  function download(url,filename) {
    const a=node("a");a.download=filename;a.href=local(url);a.click();
  }
  function saveCanvas(canvas,valid) {
    canvas.toBlob(blob=>{
      if(!valid())return;
      if(!blob)return report(Error("无法读取此帧。"));
      const a=node("a");a.download="videoenging-frame.png";a.href=URL.createObjectURL(blob);
      a.click();setTimeout(()=>URL.revokeObjectURL(a.href),10000);
    },"image/png");
  }
  async function reference(makeFile) {
    const view=dialog("用作本片参考图","另存到当前项目的参考图记录，不覆盖原图，不启动制作。");
    view.footer.firstChild.textContent="取消";
    view.footer.append(button("确认使用",async e=>{
      if(!view.valid()||!canWrite())return dismiss();
      const btn=e.currentTarget;btn.disabled=true;
      try {
        const file=await makeFile();
        if(!view.valid()||!canWrite())return;
        const list=new DataTransfer();
        list.items.add(file);el("file").files=list.files;
        dismiss();
        return el("file").onchange();
      } finally {btn.disabled=false;}
    },"sm-yes"));
  }
  function inspectImage(url,edit=false) {
    const view=dialog(edit?"编辑图片副本":"放大查看","原图保持不变。");
    const img=node("img");img.alt="本机项目图片";
    img.onerror=()=>{if(view.valid())view.note.textContent="图片无法读取，请检查素材。";};
    img.src=local(url);view.body.append(img);
    if(!edit)return;
    const canvas=node("canvas");canvas.hidden=true;view.body.append(canvas);
    let turns=0,mirror=false;
    function draw() {
      if(!view.valid()||!img.naturalWidth || img.naturalWidth*img.naturalHeight>24000000)
        throw Error("暂时无法编辑此尺寸的图片。");
      const w=img.naturalWidth,h=img.naturalHeight;
      canvas.width=turns%2?h:w;canvas.height=turns%2?w:h;
      const ctx=canvas.getContext("2d");
      ctx.translate(canvas.width/2,canvas.height/2);ctx.rotate(turns*Math.PI/2);
      if(mirror)ctx.scale(-1,1);
      ctx.drawImage(img,-w/2,-h/2);img.hidden=true;canvas.hidden=false;
    }
    view.footer.append(button("旋转 90°",()=>{turns=(turns+1)%4;draw();}),
      button("镜像",()=>{mirror=!mirror;draw();}),
      button("保存副本",()=>{draw();saveCanvas(canvas,view.valid);},"sm-yes"));
  }
  function play(url,loop,edge) {
    const view=dialog(edge?"提取"+edge:"片段预览",edge?"按播放器可解码的首尾画面保存 PNG。":"仅播放此片段。");
    const v=node("video");v.controls=!edge;v.loop=loop;v.playsInline=true;
    v.onerror=()=>{if(view.valid())view.note.textContent="片段无法播放，请检查源片。";};
    if(edge) {
      const save=button("保存"+edge,()=>{
        if(!view.valid()||!v.videoWidth||v.seeking)return;
        const canvas=node("canvas");canvas.width=v.videoWidth;canvas.height=v.videoHeight;
        canvas.getContext("2d").drawImage(v,0,0);saveCanvas(canvas,view.valid);
      },"sm-yes");
      view.footer.append(save);save.disabled=true;
      v.onloadeddata=()=>{
        if(!view.valid())return;
        if(edge==="首帧") save.disabled=false;
        else if(Number.isFinite(v.duration)&&v.duration>0) {
          v.onseeked=()=>{if(view.valid())save.disabled=false;};
          v.currentTime=Math.max(0,v.duration-.001);
        }
      };
    }
    view.body.append(v);v.src=local(url);
    if(!edge)return v.play();
  }

  function decorate() {
    if(!here)return;
    const {cards,state,more,board}=here;
    el("plane").classList.toggle("sm-no-grid",!state.dots);
    cards.forEach((card,i)=>{
      const marked=state.selection.includes(i), lock=state.locked.includes(i);
      const group=state.groups.findIndex(g=>g.includes(i));
      const badge=card.querySelector(".sm-badge");
      badge.textContent=[marked?"✓":"",group<0?"":"组 "+(group+1),lock?"已锁定":""].filter(Boolean).join("  ");
      card.classList.toggle("sm-marked",marked);
      card.classList.toggle("sm-locked",lock);
      const name=state.names[i] || board.model.shots[i].title;
      card.querySelector("strong").textContent=name;
      card.title=name+(card.dataset.watch?" · 双击"+card.dataset.watch:"")+" · Ctrl 多选，Shift 连选";
      card.setAttribute("aria-label",[card.dataset.originalLabel,state.names[i],badge.textContent].filter(Boolean).join("，"));
    });
    more.textContent=state.selection.length?"已选 "+state.selection.length+"  ···":"更多";
    more.title=state.selection.length?"已选镜头操作":"画布操作";
    more.setAttribute("aria-label",more.title);
  }
  function saveUndo(previous) {
    here.undo.push(previous);
    if(here.undo.length>30)here.undo.shift();
  }
  function change(apply) {
    const prev=snapshot(here.state,spatial.sceneLayout());
    apply(here.state);
    saveUndo(prev);
    decorate();spatial.scenePaint();
  }
  function undo() {
    if(!live() || !here.undo.length)return;
    restore(here.state,spatial.sceneLayout(),here.undo.pop());
    decorate();spatial.scenePaint();
  }
  function select(ids) {
    here.state.selection=ids;
    if(ids.length)spatial.close();
    decorate();
  }
  function numbers(ids) {
    return ids.map(i=>here.board.model.shots[i].index).join("、");
  }
  function compare(ids) {
    const view=dialog("并排对比","仅查看画布中的镜头，不替换版本。");
    view.body.className="sm-compare";
    ids.forEach(i=>{
      const shot=here.board.model.shots[i];
      const card=node("section");
      card.append(node("h3","第 "+shot.index+" 镜"));
      if(shot.image) {
        const img=node("img");img.alt="第 "+shot.index+" 镜首帧";img.src=local(shot.image);
        card.append(img);
      }
      card.append(node("p",shot.title));
      if(shot.action && shot.action!==shot.title)card.append(node("p",shot.action));
      view.body.append(card);
    });
  }
  function batch(ids) {
    const editableIds=ids.filter(i=>!here.state.locked.includes(i));
    const locked=ids.filter(i=>here.state.locked.includes(i));
    const summary="仅改第 "+numbers(editableIds)+" 镜。"+(locked.length?"保留已锁定的第 "+numbers(locked)+" 镜。":"");
    const manual=canDraft();
    ask("统一修改",summary+(manual?"向所选分镜追加同一段文字，下一步逐镜预览。":"仅填入草稿。发送与制作仍需另行确认。"),"",
      value=>manual?draft("统一修改",editableIds,value):quote(summary+value),manual?"预览逐镜改动":"填入草稿");
  }
  function groupMove(ids) {
    const moving=sorted(ids.flatMap(i=>scope(here.state,i)));
    const view=dialog("移动选中卡片","移动第 "+numbers(moving)+" 镜，已锁定的卡片保持原位。镜序不变。");
    const x=node("input"),y=node("input");
    for(const [input,text] of [[x,"横向偏移"],[y,"纵向偏移"]]) {
      const label=node("label",text+"（像素）");
      input.type="number";input.value="0";input.step=1;input.min=-4096;input.max=4096;input.required=true;
      label.append(input);view.body.append(label);
    }
    view.footer.firstChild.textContent="取消";
    view.footer.append(button("移动",()=>{
      if(!view.valid())return dismiss();
      if(!x.checkValidity()||!y.checkValidity())throw Error("请输入 −4096 至 4096 之间的整数。");
      const dx=x.valueAsNumber,dy=y.valueAsNumber;
      dismiss();
      if(!dx&&!dy)return;
      change(()=>{
        const pose=spatial.sceneLayout();
        shift(pose.points,pose.points,moving,dx,dy);pose.auto=false;
      });
    },"sm-yes"));
    x.focus();x.select();
  }
  function videoActions(items,url,version,shotNumber) {
    if(!url)return;
    items.push(["播放",()=>play(url,false)],["循环预览",()=>play(url,true)],
      ["提取首帧",()=>play(url,false,"首帧")],["提取尾帧",()=>play(url,false,"尾帧")]);
    const films=viewerItems(project).film;
    const bound=version?.job && films.some(m=>m.version?.job===version.job);
    if(bound && version.source_job && films.some(m=>m.version?.job===version.source_job))
      items.push(["对照来源版",()=>window.ShotReview?.open(version.job,shotNumber||version.changed_indices?.[0]||1)
        || openViewer("film",version.job,null,"",true)]);
    if(bound && version.director_shots?.length && canWrite())
      items.push(["分镜修改",()=>openViewer("film",version.job,shotNumber || 0)]);
    items.push(["下载原文件",()=>download(url,"videoenging.mp4")]);
  }
  function imageActions(items,img,locked) {
    const url=img.currentSrc||img.src;
    if(!url)return;
    items.push(["放大查看",()=>inspectImage(url)],["编辑副本",()=>inspectImage(url,true)]);
    if(canWrite()&&!locked) {
      items.push(["用作参考图",()=>reference(async()=>{
        const res=await fetch(local(url),{redirect:"error",mode:"same-origin"});
        if(!res.ok)throw Error("参考图读取失败。");
        const blob=await res.blob();
        const ext={"image/jpeg":"jpg","image/png":"png","image/webp":"webp"}[blob.type];
        if(!ext)throw Error("请选择 JPEG、PNG 或 WebP 图片。");
        return new File([blob],"reference."+ext,{type:blob.type});
      })],
      ["替换本片参考图…",()=>el("file").click()]);
    }
    items.push(["保存图片",()=>download(url,new URL(url,location.href).pathname.split("/").at(-1)||"photo")]);
  }
  function shotCommands(items,i) {
    const {board,state}=here, shot=board.model.shots[i];
    if(shot.mediaId!=null)items.push(["看源片",()=>openViewer("shot",shot.mediaId)]);
    else if(shot.frameId!=null)items.push(["看首帧",()=>openViewer("frame",shot.frameId)]);
    const v=project.versions?.find(v=>board.model.key===project.id+"/film/"+v.job);
    const label=v && window.ShotReview?.label?.(v.job);
    if(label)items.push([label,()=>window.ShotReview.open(v.job,shot.index,here.cards[i])]);
    else if(v&&viewerItems(project).film.some(item=>item.version?.job===v.job))
      items.push(["查看成片",()=>openViewer("film",v.job,null,"",false,shot.index)]);
    items.push(["复制镜头参数",()=>copy(shotParams(shot,v))]);
    if(state.locked.includes(i)||!canWrite())return;
    if(canDraft())items.push(["修改分镜",()=>{selectShot(i);return editStoryboard();}]);
    if(board.model.canRetake) {
      if(shot.directorJob&&shot.directorToken)
        items.push(["修改此镜",()=>openViewer("film",shot.directorJob,shot.index)]);
      else items.push(["写重拍要求",()=>quote("只重拍第"+shot.index+"镜，")]);
    }
  }
  function cardCommands(items,i) {
    const {board,state}=here, shot=board.model.shots[i],locked=state.locked.includes(i);
    const selected=state.selection.includes(i);
    const text=shot.action || shot.title;
    shotCommands(items,i);
    items.push(["查看详情",()=>selectShot(i,true)],
      [selected?"移出多选":"加入多选",()=>select(toggleSelection(state.selection,i,false))],
      [locked?"解锁卡片":"锁定卡片",()=>change(s=>{s.locked=toggleSelection(s.locked,i,false);})]);
    if(!locked) items.push(["重命名卡片",()=>ask("重命名卡片","只改本次画布的显示名称，不改分镜内容。",
      state.names[i]||shot.title.slice(0,64),v=>change(s=>{s.names[i]=v;}),"保存名称",64)]);
    if(shot.image)items.push(["查看图片",()=>inspectImage(shot.image)]);
    if (window.ShotReview && board.model.key.startsWith(project.id+"/film/")) {
      const v=project.versions.find(v=>board.model.key===project.id+"/film/"+v.job);
      if(v?.mode==="rough_cut") {
        for(const next of project.versions.filter(other=>other.source_job===v.job && other.changed_indices?.includes(shot.index)))
          if(window.ShotReview.label?.(next.job)==="单镜对照")
            items.push(["对照第 "+next.number+" 版",()=>window.ShotReview.open(next.job,shot.index,here.cards[i])]);
      }
    }
    items.push(["复制镜头文字",()=>copy(text)],["引用到对话",()=>window.Creator?window.Creator.quote(shot):quote("第 "+shot.index+" 镜，")]);
    if(window.Creator) items.push(["引用并附动作",()=>window.Creator.quote(shot,true)],
      ["校对与预演",()=>window.Creator.open(shot.index)]);
    if(window.Handoff?.available(shot.index)) items.push(["接下一镜",()=>window.Handoff.open(shot.index)]);
    if(!locked&&canWrite()) {
      if(canDraft()&&board.model.shots.length<12)items.push(["复制成新镜",()=>draft("复制分镜",[i],"")]);
      if(board.model.canRetake)items.push(...shotTools(board,i));
    }
    if(here.undo.length)items.push(["撤销画布操作",undo]);
  }
  function multiCommands(items) {
    const {state}=here, ids=sorted(state.selection);
    const unlocked=ids.filter(i=>!state.locked.includes(i));
    const locked=ids.filter(i=>state.locked.includes(i));
    items.push(["并排对比",()=>compare(ids)]);
    if(unlocked.length) {
      items.push(["批量移动…",()=>groupMove(ids)]);
      if(unlocked.length>1)items.push(["归为一组",()=>change(s=>{
        s.groups=regroup(s.groups,unlocked,true);
      })]);
      if(state.groups.some(g=>g.some(i=>unlocked.includes(i))))
        items.push(["移出分组",()=>change(s=>{s.groups=regroup(s.groups,unlocked,false);})]);
      if(canWrite())items.push(["统一修改…",()=>batch(ids)]);
      items.push(["锁定所选卡片",()=>change(s=>{s.locked=sorted([...s.locked,...ids]);})]);
    }
    if(locked.length)items.push(["解锁所选卡片",()=>change(s=>{s.locked=s.locked.filter(i=>!ids.includes(i));})]);
    items.push(["取消多选",()=>select([])]);
    if(here.undo.length)items.push(["撤销画布操作",undo]);
  }
  function planeCommands(items) {
    if(canWrite())items.push(["新建分镜…",()=>insert("")]);
    if(canWrite()&&navigator.clipboard?.readText)items.push(["粘贴分镜…",async()=>{
      const valid=bind();let text="";
      try {text=await navigator.clipboard.readText();}catch { /* Manual paste remains available. */ }
      if(valid()&&canWrite()) insert(text);
    }]);
    items.push(["全选镜头",()=>select(here.cards.map((_,i)=>i))]);
    if(here.state.selection.length)items.push(["取消多选",()=>select([])]);
    if(!here.state.locked.length)items.push(["整理画布",()=>el("arrange").click()]);
    items.push(["适应全局",()=>el("frame-all").click()],["恢复 100%",()=>el("mag").click()],
      [here.state.dots?"隐藏点阵":"显示点阵",()=>change(s=>{s.dots=!s.dots;})]);
    if(here.undo.length)items.push(["撤销画布操作",undo]);
  }
  async function linkFocus(index,beat) {
    const valid=bind();
    await window.VECut.open(index);
    if(!valid() || el("desk").dataset.panel!=="rolling")return;
    const pane=el("desk-body");
    const control=beat?[...pane.querySelectorAll("button")].find(b=>b.textContent==="导入音乐")
      :pane.querySelector('input[aria-label="切点偏移帧数"]');
    control?.scrollIntoView({block:"nearest"});control?.focus();
  }
  function commands(target,override="") {
    const items=[];
    const msg=target.closest("#messages .msg");
    const m=msg && project.messages.find(row=>String(row.id)===msg.dataset.message);
    const card=target.closest("#board-track .shot-card"),i=card&&here?here.cards.indexOf(card):-1;
    const pin=target.closest(".splice-pin,#shot-links path");
    const image=target.closest("img") || target.closest(".picture-button")?.querySelector("img");
    const video=target.closest("video,[data-asset-kind=shot],[data-asset-kind=film]");
    const plane=target.closest("#plane");
    if((card||plane||pin||override)&&!live())return null;
    if((card&&i<0) || (msg&&!m))return null;
    const selected=card&&here.state.selection.length>1&&here.state.selection.includes(i);
    const kind=override||targetKind({image:!!image&&(card||msg),video:video&&msg,pin,card,selected,plane,message:msg});
    let name="";
    if(kind==="plane") {
      name="分镜画布";planeCommands(items);
    } else if(kind==="multi") {
      name="已选第 "+numbers(sorted(here.state.selection))+" 镜";multiCommands(items);
    } else if(kind==="card") {
      name="第 "+here.board.model.shots[i].index+" 镜";cardCommands(items,i);
    } else if(kind==="link") {
      const at=pin.matches("path")?[...el("shot-links").children].indexOf(pin):here.pins.indexOf(pin);
      if(at<0||!shotTools(here.board,at,true).length)return null;
      const index=at+1;
      name="第 "+index+" 镜 → 第 "+(index+1)+" 镜";
      if(window.Handoff?.available(index))items.push(["镜头接续",()=>window.Handoff.open(index)]);
      if(shotTools(here.board,at,true).some(([name])=>name.startsWith("试剪 ")))
        items.push(["连线试剪",()=>window.VECut.open(index)],["调整切点",()=>linkFocus(index,false)],
        ["对齐节拍…",()=>linkFocus(index,true)],["画面检查",()=>window.VECut.open(index,"visual")]);
    } else if(kind==="image") {
      name=i<0?"镜头图片":"第 "+here.board.model.shots[i].index+" 镜 · 图片";
      imageActions(items,image,i>=0&&here.state.locked.includes(i));
      if(i>=0){
        shotCommands(items,i);
        items.push(["全部镜头操作",()=>openMenu(card,null,"card")]);
      }
      if(m?.kind==="frame_candidate" && viewerItems(project).frame.some(v=>v.id!==m.id&&v.data.shot===m.payload.shot))
        items.push(["对比首帧",()=>openViewer("frame",m.id,null,"",true)]);
    } else if(kind==="video") {
      name="视频片段";
      const version=project.versions?.find(v=>v.job===m.payload?.job);
      videoActions(items,m.payload?.video?.url,version,m.kind==="shot_ready"?m.payload?.index:null);
    } else if(kind==="message") {
      name="对话消息";
      const text=m.text||m.payload?.outline;
      if(text) {
        items.push(["复制文字",()=>copy(text)],["引用到对话",()=>quote("「"+text+"」")]);
        if(canWrite())items.push(["重新编辑…",()=>ask("重新编辑","仅填入输入框，原消息与原草稿保留。",text,quote,"填入草稿")],
          ["转为分镜草稿…",()=>insert(text)]);
      }
    }
    return items.length?{items,kind,name}:null;
  }

  function overflow(shot,extras) {
    const trigger=button("···",()=>{
      if(menu?.target===trigger)return close(true);
      if(!live()||here.board.model.shots[here.board.position]!==shot)return;
      openMenu(trigger,null,"",{kind:"detail",name:"第 "+shot.index+" 镜 · 更多操作",
        items:extras.map(b=>[b.textContent,()=>b.click()])});
    },"reply-option extra-trigger");
    trigger.title="更多镜头操作";
    trigger.setAttribute("aria-label",trigger.title);
    trigger.setAttribute("aria-haspopup","menu");
    trigger.setAttribute("aria-expanded","false");
    return trigger;
  }
  function openMenu(target,point,override="",custom=null) {
    if(!canUseDesk()||document.querySelector("dialog[open]")||target.closest(editable))return false;
    const result=custom||commands(target,override);
    if(!result)return false;
    clearHold();close();
    const origin=target.closest("button,.splice-pin,.msg")||target;
    const valid=bind(), {items,kind,name}=result;
    const root=node("div",undefined,"sm-menu");
    root.setAttribute("role","menu");root.setAttribute("aria-label",name);
    root.dataset.kind=kind;
    root.append(node("div",name,"sm-heading"));
    const session=menu={target:origin,root,valid};
    const buttons=items.map(([label,run])=>{
      const b=button(label,()=>{
        if(menu!==session)return;
        close(true);
        if(!origin.isConnected||!valid()||document.querySelector("dialog[open]"))return;
        return run();
      });
      b.setAttribute("role","menuitem");b.tabIndex=-1;root.append(b);return b;
    });
    document.body.append(root);
    if(origin.getAttribute?.("aria-haspopup")==="menu")origin.setAttribute("aria-expanded","true");
    const rect=origin.getBoundingClientRect();
    const left=kind==="detail"?rect.right-root.offsetWidth:point?.clientX??rect.left;
    const top=kind==="detail"?rect.top-root.offsetHeight-6:point?.clientY??rect.bottom;
    const [x,y]=place(left,top,root.offsetWidth,root.offsetHeight,innerWidth,innerHeight);
    root.style.left=x+"px";root.style.top=y+"px";
    root.style.transformOrigin=(Math.max(0,(point?.clientX??rect.left)-x))+"px "+Math.max(0,(point?.clientY??rect.bottom)-y)+"px";
    session.buttons=buttons;
    buttons[0].focus({preventScroll:true});
    return true;
  }
  const stop=e=>{e.preventDefault();e.stopImmediatePropagation();};
  function mount(board,pins) {
    unmount();
    const ids=board.model.shots.map(s=>s.index);
    const key=JSON.stringify([user,project.id,board.model.key,ids]);
    if(!cache.has(key)) {
      cache.set(key,{state:blank(),undo:[]});
      if(cache.size>20)cache.delete(cache.keys().next().value);
    }
    const cards=Array.from(el("board-track").children);
    const more=button("更多",e=>{
      if(live())openMenu(e.currentTarget,null,here.state.selection.length?"multi":"plane");
    },"sm-tools");
    more.setAttribute("aria-haspopup","menu");
    el("board-tools").append(more);
    here={...cache.get(key),board,pins,cards,more,owner:user,pid:project.id};
    for (const card of cards) {
      card.dataset.originalLabel=card.getAttribute("aria-label");
      const trigger=node("span","···","sm-card-more");
      trigger.setAttribute("aria-hidden","true");
      trigger.title="更多操作 · Shift + F10";
      const badge=node("span",undefined,"sm-badge");
      const thumb=card.querySelector(".shot-thumb");
      thumb.append(badge);
      card.querySelector(".shot-meta").append(trigger);
      window.Creator?.dragHandle(card,board.model.shots[cards.indexOf(card)]);
      card.setAttribute("aria-keyshortcuts",card.dataset.watch?"Shift+F10 Shift+Enter":"Shift+F10");
    }
    decorate();
  }
  function message(box,m) {
    if(!m.text&&!m.payload?.outline)return;
    const more=button("···",()=>openMenu(box),"sm-message-more");
    more.title="更多操作";more.setAttribute("aria-label","更多消息操作");
    more.setAttribute("aria-haspopup","menu");
    box.prepend(more);box.tabIndex=-1;
  }
  function clearHold() {
    if(hold)clearTimeout(hold.timer);
    hold=null;
  }
  function endDrag(cancel) {
    const d=drag;drag=null;
    if(!d||!live()||d.owner!==here)return;
    const pose=spatial.sceneLayout(), before=d.old.points;
    if(cancel) {
      pose.points=before;spatial.scenePaint();return;
    }
    const dx=pose.points[d.i].x-before[d.i].x,dy=pose.points[d.i].y-before[d.i].y;
    if(!dx&&!dy)return;
    shift(pose.points,before,d.indices,dx,dy);
    spatial.scenePaint();saveUndo(d.old);
    suppress={until:performance.now()+320,at:here.cards[d.i]};
  }
  function unmount() {
    clearHold();close();dismiss();drag=null;suppress=null;
    if(here) {
      here.more.remove();here=null;
      el("plane").classList.remove("sm-no-grid");
    }
  }
  function reset() {
    unmount();cache.clear();
  }
  function key(e) {
    if(e.isComposing || e.keyCode===229)return;
    if(menu) {
      if(!menu.valid()){close();return;}
      const {buttons}=menu, index=buttons.indexOf(document.activeElement);
      if(e.key==="Escape"||e.key==="Tab"){stop(e);close(true);return;}
      if(e.key==="Enter"||e.key===" "){stop(e);if(!e.repeat)buttons[index]?.click();return;}
      const n=buttons.length;
      const next={ArrowUp:(n+index-1)%n,ArrowDown:(index+1)%n,Home:0,End:n-1}[e.key];
      if(Number.isInteger(next)){stop(e);buttons[next].focus();}
      return;
    }
    if(e.target.closest?.(editable)||document.querySelector("dialog[open]"))return;
    if(e.key==="ContextMenu"||(e.shiftKey&&e.key==="F10")) {
      if(e.target.closest && openMenu(e.target))stop(e);
      return;
    }
    if(!live())return;
    if(e.key==="Escape"&&drag) {
      stop(e);spatial.sceneCancel();endDrag(true);return;
    }
    if(e.key==="Escape"&&here.state.selection.length) {
      stop(e);select([]);return;
    }
    if(!e.target.closest?.("#storyboard")||e.target.closest("video,audio")||e.altKey||e.shiftKey||drag)return;
    if(e.ctrlKey||e.metaKey) {
      if(e.key.toLowerCase()==="a") {stop(e);select(here.cards.map((_,i)=>i));}
      if(e.key.toLowerCase()==="z"&&here.undo.length) {stop(e);undo();}
    }
  }
  function down(e) {
    clearHold();suppress=null;
    const t=e.target;
    if(menu?.root.contains(t)||(menu && menu.target===t.closest?.(".extra-trigger")))return;
    close();
    if(e.button!==0 || e.isPrimary===false || !canUseDesk() || !t.closest ||
      t.closest(editable+",dialog,.sm-tools,.sm-message-more")||drag)return;
    if(t.closest(".sm-card-more,.creator-handle")){e.stopPropagation();return;}
    if(e.pointerType==="touch"||e.pointerType==="pen") {
      const h=hold={id:e.pointerId,x:e.clientX,y:e.clientY};
      h.timer=setTimeout(()=>{
        if(h!==hold||!t.isConnected)return;
        clearHold();
        if(!openMenu(t,e))return;
        if(here)spatial.sceneCancel();endDrag(true);
        suppress={until:performance.now()+1100,at:t.closest("button,.msg")||t};
      },500);
    }
    if(!live())return;
    const i=here.cards.indexOf(t.closest(".shot-card"));
    if(i<0)return;
    if(here.state.locked.includes(i)||e.ctrlKey||e.metaKey||e.shiftKey) {
      e.stopPropagation();return;
    }
    drag={id:e.pointerId,owner:here,i,old:snapshot(here.state,spatial.sceneLayout()),indices:scope(here.state,i)};
  }
  function move(e) {
    if(hold&&hold.id===e.pointerId&&Math.hypot(e.clientX-hold.x,e.clientY-hold.y)>5)clearHold();
    if(!drag || drag.id!==e.pointerId || drag.owner!==here || drag.indices.length<2)return;
    const points=spatial.sceneLayout().points,before=drag.old.points,i=drag.i;
    shift(points,before,drag.indices,points[i].x-before[i].x,points[i].y-before[i].y);
    spatial.scenePaint();
  }
  function click(e) {
    const t=e.target;
    if(suppress&&performance.now()<suppress.until&&e.detail!==0&&suppress.at.contains(t)){
      suppress=null;stop(e);return;
    }
    if(!live()||!t.closest||t.closest("dialog"))return;
    if(t.closest("#arrange")) {
      if(here.state.locked.length) {
        stop(e);return error("请先解锁卡片再整理整个画布。");
      }
      saveUndo(snapshot(here.state,spatial.sceneLayout()));return;
    }
    const card=t.closest(".shot-card"),i=here.cards.indexOf(card);
    if(i<0) {
      if(t.closest("#plane")&&!t.closest(".splice-pin,#shot-links path"))select([]);
      return;
    }
    if(t.closest(".creator-handle")){stop(e);window.Creator?.quote(here.board.model.shots[i]);return;}
    if(t.closest(".sm-card-more")) {stop(e);openMenu(t);return;}
    if(e.ctrlKey||e.metaKey||e.shiftKey) {
      stop(e);select(toggleSelection(here.state.selection,i,e.shiftKey));
    } else if(here.state.selection.length) select([]);
  }

  window.addEventListener("contextmenu",e=>{
    if(!e.target.closest||e.target.closest(editable)||menu?.root.contains(e.target))return;
    if(openMenu(e.target,e.clientX||e.clientY?e:null))stop(e);
  },true);
  window.addEventListener("click",click,true);
  window.addEventListener("keydown",key,true);
  window.addEventListener("pointerdown",down,true);
  window.addEventListener("pointermove",move);
  window.addEventListener("pointerup",e=>{
    clearHold();if(drag?.id===e.pointerId)endDrag(false);
  });
  window.addEventListener("pointercancel",e=>{
    clearHold();if(drag?.id===e.pointerId)endDrag(true);
  },true);
  window.addEventListener("blur",()=>{clearHold();close();endDrag(true);});
  window.addEventListener("resize",()=>close());
  window.addEventListener("wheel",e=>{if(menu&&!menu.root.contains(e.target))close();},{capture:true,passive:true});
  window.SceneMenu={mount,unmount,message,reset,overflow,locked:i=>!!(live()&&here.state.locked.includes(i))};
  for(const box of document.querySelectorAll("#messages .msg")) {
    const m=project?.messages.find(m=>String(m.id)===box.dataset.message);
    if(m)message(box,m);
  }
  if(boardState?.model)mount(boardState,[...el("splice-pins").children]);
})();
