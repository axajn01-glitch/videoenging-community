"use strict";

// A menu, keyboard gesture or exact natural-language command only opens a preview.
window.Handoff = (() => {
  const modes = {auto:"自动判断",continuous:"连续拍摄",inherit:"状态继承",independent:"独立拍摄"};
  let live;
  const pairError="请先选择本版按顺序相邻的两镜，原稿已保留。";
  function available(left) {
    const p = typeof project !== "undefined" && project;
    if (!p?.continuity?.token || !Number.isInteger(left) || left < 1 || !p.handoffs?.[left]) return false;
    const job = p.continuity.job;
    return job ? p.status === "completed" && p.active_version_job === job :
      p.status === "awaiting" && job === null;
  }
  function link(left) {
    return available(left) ? project.handoffs[left] : null;
  }
  function command(text) {
    const value = String(text).normalize("NFKC").replace(/\s/g,"").replace(/[。！!]$/, "");
    const pair = value.match(/^(?:请)?第?([一二三四五六七八九十两\d]+)镜(?:头)?(?:接着|接在|接续)第?([一二三四五六七八九十两\d]+)镜(?:头)?(?:后面?|之后)?(?:继续)?拍(?:摄)?$/);
    const single = value.match(/^(?:请)?从第?([一二三四五六七八九十两\d]+)镜(?:头)?的?(?:最后一帧|末帧|剪出帧)(?:接着拍|继续拍|连续拍摄|接拍)(?:摄|下一镜)?$/);
    if (!pair && !single) return false;
    const number = n => {
      if (/^\d+$/.test(n)) return Number(n);
      const index = ["","一","二","三","四","五","六","七","八","九","十","十一","十二"].indexOf(n.replace("两","二"));
      return index > 0 ? index : NaN;
    };
    const left = number(pair ? pair[2] : single[1]);
    if ((pair && left+1 !== number(pair[1])) || !available(left))
      error(pairError);
    else open(left,"continuous");
    return true;
  }
  function close() {
    if (!live) return;
    clearTimeout(live.timer);
    live.controller.abort();
    live = null;
  }
  function refresh() {
    if (live && !live.valid()) {
      close();
      if (el("desk").dataset.panel === "handoff") dismissDesk();
    }
  }
  function open(left, preferred) {
    if (!canUseDesk() || !available(left)) return;
    const right = left+1, pid = project.id, owner = user, ticket = switching;
    const {job,token} = project.continuity, choice = link(left);
    const version = project.versions?.find(v=>v.job===job);
    const root = desk("第 "+left+" 镜 → 第 "+right+" 镜 · 镜头接续","handoff");
    if (!root) return;
    if (el("error")?.textContent===pairError) error("");
    const same = () => ticket === switching && owner === user && pid === project?.id && canUseDesk();
    const session = live = {controller:new AbortController(),
      valid:()=>live===session && same() && available(left) && project.continuity.token===token &&
        el("desk").open && el("desk").dataset.panel==="handoff"};
    const active = session.valid;
    const box = cls => node("div",undefined,"hf-"+cls);
    const button = (label,fn,cls="") => {
      const b = node("button",label,"hf-button "+cls);
      b.type="button";
      b.onclick=()=>{if (active() && !writing) fn();};
      return b;
    };
    const info = text=>node("p",text,"hf-info");
    let data, frame = preferred ? null : choice.frame, selected = preferred || choice.mode;
    let writing=false, loading=false, pending=false, seq=0, advice, visible=false;
    const tabs=box("modes"), view=box("view"), controls=box("controls"), notes=box("notes"), options=box("options");
    const status=info(""), footer=box("footer"), change=box("confirm"), summary=info("");
    status.setAttribute("role","status");
    const motion=node("input"); motion.type="text";motion.maxLength=120;
    motion.setAttribute("aria-label","本镜运动提示");motion.placeholder="可选 · 补充动作方向、速度、手别或道具位置";
    motion.value=choice.hint||"";
    const accept=node("input");accept.type="checkbox";
    const replace=node("label");
    replace.append(accept,"本次明确改用衔接图，保留原已选首帧");
    const save=button("保存选择",()=>send("save"));
    const retake=button("预览重拍范围",()=>confirmScope(),"hf-primary");
    const cancel=button("取消",()=>dismissDesk());
    const modeButtons={};
    for(const [key,title] of Object.entries(modes)){
      const b=modeButtons[key]=button(title,()=>{
        if(key===selected) return;
        selected=key;
        if (key==="auto" || key==="independent") frame=data?.default;
        accept.checked=false;
        schedule();
      });
      tabs.append(b);
    }
    function markMode(){
      for(const [key,b] of Object.entries(modeButtons)) b.setAttribute("aria-pressed",String(key===selected));
    }
    function isLinked(){return selected==="continuous" || selected==="inherit";}
    function controlsReady(){
      const ready=!!data && !writing && !loading && !pending && canWrite();
      const changed=!!job && data?.frame_index!==data?.default;
      replace.hidden=!isLinked() || !data?.protected;
      motion.hidden=!isLinked();
      save.disabled=!ready || (isLinked() && data.protected && !accept.checked) || (changed && selected!=="inherit");
      retake.hidden=!job || !isLinked();
      retake.disabled=save.disabled || !!data?.unavailable;
      for(const b of Object.values(modeButtons)) b.disabled=writing;
    }
    function resetConfirmation(){
      change.replaceChildren(); change.hidden=true; footer.hidden=false;
    }
    function scope(){
      const related=[];
      for(let i=right;["continuous","inherit"].includes(link(i)?.mode);i++){
        related.push("第 "+(i+1)+" 镜"+(i===right?"直接受影响":"可能相关"));
      }
      return related;
    }
    function confirmScope(){
      if(!active() || !canWrite() || retake.disabled) return;
      const n=version?.number, extras=scope();
      const detail=info("来源第 "+n+" 版，第 "+left+" 镜源帧 "+data.frame_index+"。仅重拍第 "+right+
        " 镜，其余镜头沿用原源片和选段。重建声音，额外配乐不继承。新片另存候选，采用版不变。");
      const ok=button("确认只重拍第 "+right+" 镜",()=>send("retake"),"hf-primary");
      change.replaceChildren(detail);
      if (extras.length) change.append(info(extras.join("，")+"。保留原片，完成后可从连线逐处复查。"));
      change.append(button("返回修改",resetConfirmation),ok);
      change.hidden=false;footer.hidden=true;
      ok.focus();
    }
    function image(src,title){
      const figure=node("figure"), img=node("img");
      img.alt=title; img.src=src;
      figure.append(img,node("figcaption",title));return figure;
    }
    function showImages(){
      if(!data || data.waiting) return;
      const pos=data.frame_index, inherit=selected==="inherit" || (selected==="auto" && data.suggested==="inherit");
      const src=inherit?data.crop_image:data.left_image;
      const title=(inherit?"裁切参考":"前镜源帧")+" "+pos+" · "+(pos/data.fps).toFixed(3)+" 秒";
      const next=visible && advice?.visible_image;
      view.replaceChildren(image(src,title),image(next || data.right_image,next?"本版下镜首次可见画面":"本版下镜原首帧"));
    }
    function draw(){
      controls.replaceChildren();notes.replaceChildren();view.replaceChildren();
      if (data.waiting) {
        view.append(info("等待第 "+left+" 镜选段。此处只保存意图，确认整片制作后再按真实选段接续。"));
        notes.append(info("自动判断将在前镜完成后对照场景与机位。连续拍摄直接用剪出帧，状态继承以中心约 80% 区域裁切。独立拍摄保留本镜开场。"));
        return;
      }
      const {frame_index:pos,default:end,first,last,fps,box:crop}=data;
      const delta=data.display_offset===undefined?pos-end:data.display_offset;
      showImages();
      const bar=box("bar"), slider=node("input");
      slider.type="range";slider.min=first;slider.max=last;slider.step=1;slider.value=pos;
      slider.setAttribute("aria-label","零基源帧号");
      const cursor=node("output",String(pos));
      slider.oninput=()=>{cursor.textContent=slider.value;frame=Number(slider.value);schedule(160);};
      const step=dir=>{frame=Math.max(first,Math.min(last,(frame??pos)+dir));schedule();};
      const prev=button("前一帧",()=>step(-1)), next=button("后一帧",()=>step(1));
      prev.disabled=pos===first;next.disabled=pos===last;
      bar.append(prev,slider,cursor,next,button("恢复剪出帧",()=>{frame=end;schedule();}));
      controls.append(bar,info("取用 ["+first+", "+(end+1)+")，剪出帧 "+end+" · 可选至 "+last+" · "+fps+" 帧/秒 · 帧号从 0 起算"));
      if(advice?.visible_image) controls.append(button(visible?"查看下镜原首帧":"查看下镜首次可见画面",()=>{visible=!visible;draw();}));
      if(selected==="auto") notes.append(info("建议"+modes[data.suggested]+"。"+data.reason));
      if(selected==="continuous") notes.append(info("直接使用剪出帧，只按本片规格适配，不重绘。"));
      if(selected==="independent") notes.append(info("不从前镜取图，保留本镜原首帧和参考。"));
      if(selected==="inherit" || (selected==="auto" && data.suggested==="inherit")) notes.append(info("只作姿态参考，不改前镜。裁切区域 ("+crop.slice(0,2).join(", ")+") 至 ("+crop.slice(2).join(", ")+")，无需重绘。"));
      if(pos!==end) {
        const allowed=Number.isInteger(delta) && delta>=data.minimum && delta<=data.maximum;
        notes.append(info((pos>end?"选中未进入成片的余帧。":delta===null?"变速剪辑跳过了这帧，它未进入成片。":"选中前镜更早的画面。")+
          "只作姿态参考不改原片。"+(allowed ? "移切会让前镜"+(delta>0?"延长":"缩短")+Math.abs(delta/fps).toFixed(3)+
          " 秒，后镜相应调整，总时长、原声和已有配乐位置保持。先另存候选并手动采用，再打开接续。" : delta===null?"无法用移切恢复被跳过的画面。":"此处超出两镜可调余量，只能参考。")));
        if(selected!=="inherit")notes.append(button("只作姿态参考",()=>{selected="inherit";accept.checked=false;schedule();}));
        if(allowed && window.VECut)notes.append(button("调整剪出点并接续",()=>window.VECut.open(left,"trim",{offset:delta})));
      }
      if(advice?.sampled_source_frames?.some((n,i,arr)=>i && n-arr[i-1]>1))
        notes.append(info("按成片播放顺序核对源帧 "+advice.sampled_source_frames.join("、")+"。"));
      if(advice?.candidate_reason) notes.append(info(advice.candidate_reason));
      if(advice?.candidate!=null && advice.candidate!==end) {
        const b=button("试选推荐帧 "+advice.candidate,()=>{frame=advice.candidate;schedule();});
        notes.append(b,info("候选帧细节分值 "+advice.best_score+"，剪出帧 "+(advice.default_score??"不可比")+"。"));
      }
      notes.append(info("试选只更新预览。眼部和遮挡提示只依据局部变化，无法确认人物身份。"));
      if(advice?.motion) {
        const m=advice.motion;
        notes.append(info("剪出帧 "+end+" 前的画面纹理向"+m.direction+"，约 "+m.per_frame+" 像素/成片帧（"+m.grid.join("×")+" 采样）。主体运动和运镜需看片确认。"));
        if(isLinked())notes.append(button("填入运动提示",()=>{
          const typed=motion.value.trim(),hint=advice.hint;
          if(!typed.includes(hint)){
            const next=typed?typed+"。"+hint:hint;
            if(next.length>motion.maxLength){status.textContent="合并后超过 120 个字，已保留原提示。";return;}
            motion.value=next;resetConfirmation();
          }
          motion.focus();
        }));
      }else notes.append(info("镜尾运动依据不足，请自行判断方向和速度。"));
      if(data.unavailable)notes.append(info(data.unavailable));
      summary.textContent="第 "+version.number+" 版 · 下镜开场 "+data.next_action;
    }
    function schedule(delay=0) {
      if(!active() || writing)return;
      ++seq;pending=true;resetConfirmation();markMode();controlsReady();
      clearTimeout(session.timer);
      session.timer=setTimeout(inspect,delay);
    }
    function payload(action){
      const body={action,left,right,token,job,mode:selected};
      if(job && Number.isInteger(frame))body.frame=frame;
      if(action==="inspect")body.analyze=!advice;
      else {
        if(isLinked()) {
          body.replace=accept.checked;
          body.hint=motion.value.trim();
          if(job)body.preview_sha256=data.selected_sha256;
        }
        if(action==="retake")body.confirm=true;
      }
      return body;
    }
    async function inspect(){
      if(!active() || loading || writing || !pending)return;
      const turn=seq;
      loading=true;pending=false;controlsReady();
      status.textContent=job?"正在核对源片与选段…":"正在核对分镜…";
      try {
        const got=await api("projects/"+pid+"/handoff","POST",payload("inspect"),session.controller.signal);
        if(!active() || turn!==seq)return;
        data=got; frame=data.frame_index;
        if(!advice && job)advice=got;
        draw(); status.textContent=choice.review || "";
      } catch(e) {
        if(active() && turn===seq){data=null;view.replaceChildren();controls.replaceChildren();notes.replaceChildren();
          status.textContent=e.message || "读取失败，原片已保留。";
          notes.append(button("重新定位",()=>{frame=null;schedule();}));}
      }finally{
        loading=false;
        if(active()){controlsReady();if(pending)inspect();}
      }
    }
    async function send(action){
      if(!active() || !canWrite() || writing || loading || pending || !data || save.disabled)return;
      if(action==="retake" && (retake.disabled || change.hidden))return;
      writing=true; controlsReady();status.textContent=action==="retake"?"正在提交单镜候选…":"正在保存选择…";
      try{
        await api("projects/"+pid+"/handoff","POST",payload(action));
        if(active())dismissDesk();
        if(same())await poll(true);
      }catch(e){
        if(active()){status.textContent=e.message || "操作未完成，请核对本版状态。";resetConfirmation();}
      }finally{writing=false;if(active())controlsReady();}
    }
    accept.onchange=()=>{resetConfirmation();controlsReady();};
    motion.oninput=resetConfirmation;
    options.append(motion,replace);
    footer.append(cancel,save,retake);
    if(job && window.VECut) {
      const more=box("tools");
      more.append(button("连线试剪与音乐卡点",()=>window.VECut.open(left)),
                  button("画面检查",()=>window.VECut.open(left,"visual")));
      root.append(more);
    }
    root.append(summary,tabs,view,controls,notes,options,status,change,footer);
    schedule();
  }
  return {open,close,refresh,command,available,link};
})();
