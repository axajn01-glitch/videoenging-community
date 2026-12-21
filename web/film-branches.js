/* Film versions are the only source of the tree. Writing an idea never queues a take. */
"use strict";
window.VEBranches = (() => {
  const ideas = [
    ["动作", "改变中间动作，加入一次短暂停顿，再继续原动作。"],
    ["景别", "主体逐渐靠近镜头，从原来的构图过渡到近景。"],
    ["运镜", "动作保持自然，镜头跟随主体缓慢向前移动。"],
    ["剧情", "为本镜设计不同的动作选择，用具体反应表现转折。"],
  ];
  const drafts = new Map();
  let current = null;

  // A version can only descend from a preceding completed film. Never attach an
  // orphan to the active version, even when the two have identical media hashes.
  function forest(items) {
    const roots = [], byJob = new Map();
    for (const film of items.slice().sort((x,y) => x.number-y.number)) {
      const parent = byJob.get(film.source_job);
      const entry = {film, parent, children:[]};
      (parent ? parent.children : roots).push(entry);
      byJob.set(film.job,entry);
    }
    const order = [], stack = roots.slice().reverse().map(entry=>({entry, depth:0}));
    while (stack.length) {
      const {entry, depth} = stack.pop();
      order.push({...entry,depth});
      for (let i=entry.children.length-1;i>=0;i--) stack.push({entry:entry.children[i],depth:depth+1});
    }
    return {byJob, order};
  }

  function close() {
    const session = current;
    current = null;
    session?.pending?.abort();
    if (session) releaseMedia(session.panel);
  }
  function clear() { close(); drafts.clear(); }
  function refresh() {
    if (!current) return;
    if (!current.live()) {
      close();
      if (el("desk").dataset.panel === "film-branches") dismissDesk();
    } else current.sync();
  }

  function open(job, index) {
    if (!canUseDesk()) return;
    const pid = project.id, owner = user, ticket = switching, basis = veBasis(project);
    const versionKey = () => JSON.stringify(project.versions?.map(v=>
      [v.job,v.number,v.video_sha256,v.source_job,v.active,v.director_shots?.map(s=>s.token)]));
    const versionBasis = versionKey();
    const local = asset => asset && typeof asset.id === "string" && /^[\w-]+$/.test(asset.id)
      && asset.url === "/api/projects/"+pid+"/assets/"+asset.id;
    const films = new Map();
    for (const {kind,payload} of project.messages) {
      if (kind === "video" && payload?.job && local(payload.video)) films.set(payload.job,payload);
    }
    const valid = (project.versions || []).filter(v=>v.mode==="rough_cut" && films.has(v.job) &&
      (!v.video_sha256 || films.get(v.job).video.sha256===v.video_sha256));
    const tree = forest(valid);
    let selected = tree.byJob.get(job);
    if (!selected || !Number.isInteger(index) ||
        !selected.film.director_shots?.some(s=>s.index===index && s.token)) {
      error("无法核对这版的分镜和原片，请重新选择已完成的镜头。");
      return;
    }
    const host = desk("影像分支","film-branches");
    if (!host) return;
    for (const player of document.querySelectorAll("video")) player.pause();
    const panel = node("div",undefined,"fb-layout");
    const session = current = {panel,live,sync:()=>{},pending:null,posting:false};
    function sameProject() {
      return switching===ticket && user===owner && canUseDesk() && project.id===pid;
    }
    function live() {
      if (session!==current || !sameProject() || !el("desk").open ||
          el("desk").dataset.panel!=="film-branches" || veBasis(project)!==basis) return false;
      return versionKey()===versionBasis;
    }
    const aside=node("div",undefined,"fb-tree"), details=node("section",undefined,"fb-details");
    const nav=node("div",undefined,"fb-versions");
    aside.append(node("h3","影片版本 · "+valid.length),nav);
    panel.append(aside,details);
    host.append(panel);
    const busy=()=>!!session.pending || session.posting;
    const blocked=()=>!live() || busy() || !canWrite();
    const buttons=new Map();
    const button=(text,fn,cls="fb-action")=>action(text,fn,cls);
    for (const {film:v,depth,parent} of tree.order) {
      const info=parent ? "从第 "+parent.film.number+" 版" : v.source_job ? "来源不可用" : "原始影片";
      const b=button("",()=>{
        if (!live() || busy() || selected.film.job===v.job) return;
        selected=tree.byJob.get(v.job);
        const shots=v.director_shots||[];
        index=(shots.find(s=>s.index===index)||shots.find(s=>v.changed_indices?.includes(s.index))||shots[0])?.index;
        render();
      },"fb-version");
      b.style.marginInlineStart=Math.min(depth,4)*13+"px";
      if (depth) b.dataset.branch="true";
      const title=node("span",undefined,"fb-version-head");
      title.append(node("strong","第 "+v.number+" 版"));
      if (v.active) title.append(node("span","已采用","fb-adopted"));
      else if (films.get(v.job).candidate) title.append(node("span","候选"));
      const change=v.changed_indices?.length ? " · 第 "+v.changed_indices.join("、")+" 镜" : "";
      b.append(title,node("small",info+change));
      // Keep sibling takes distinguishable when they changed exactly the same shot.
      if (v.change_note && (v.targeted_retake || v.rolling_cut)) {
        const summary=node("span",v.change_note,"fb-take");
        summary.title=v.change_note;
        b.append(summary);
      }
      buttons.set(v.job,b);
      nav.append(b);
    }

    let epoch=0;
    function render() {
      releaseMedia(details);
      details.replaceChildren();
      const stamp=++epoch, v=selected.film, film=films.get(v.job), shots=v.director_shots||[];
      const shot=shots.find(s=>s.index===index && s.token);
      const token=shot?.token;
      const alive=()=>epoch===stamp && live();
      for (const [key,b] of buttons) b.setAttribute("aria-pressed",String(key===v.job));
      const top=node("div",undefined,"fb-row");
      top.append(node("h3","第 "+v.number+" 版"+(v.active?" · 当前采用":"")));
      const select=node("select");
      select.setAttribute("aria-label","分支镜头");
      for (const s of shots) {
        const option=node("option","第 "+s.index+" 镜");
        option.value=String(s.index);
        select.append(option);
      }
      select.value=String(index);
      select.onchange=()=>{
        if (!alive() || busy()) return;
        const target=shots.find(s=>s.index===Number(select.value));
        if (!target) return;
        index=target.index;
        render();
        details.querySelector("select")?.focus();
      };
      if (shots.length) top.append(select);
      const viewer=compare=>{
        if (!alive() || busy()) return;
        dismissDesk();
        openViewer("film",v.job,null,"",compare,shot ? index : null);
      };
      const watch=button("看片与采用",()=>viewer(false));
      const compare=button("对比来源版",()=>viewer(true));
      top.append(watch);
      if (selected.parent) top.append(compare);
      const stage=node("div",undefined,"fb-source");
      const clip=node("video");
      clip.controls=true;
      clip.playsInline=true;
      clip.preload="metadata";
      clip.setAttribute("aria-label","第 "+v.number+" 版影片");
      const cut=shot && filmCut(film,index);
      if (cut) clip.onloadedmetadata=()=>{
        if (alive() && cut.timeline_start<clip.duration) clip.currentTime=cut.timeline_start;
      };
      const original=node("div",undefined,"fb-original");
      const label=shot ? "原动作"+(shot.frame_version?" · 首帧 V"+shot.frame_version:"") : "只能看片";
      original.append(node("small",label),node("p",shot?.action||"这版缺少完整分镜，无法继续重拍。"));
      if (shot && !cut) original.append(node("small","缺少时间区间，请手动定位。"));
      clip.onerror=()=>{
        if (alive()) original.append(node("small","无法播放，请先核对项目文件。","fb-warning"));
      };
      clip.src=film.video.url;
      stage.append(clip,original);
      details.append(top,stage);
      if (!shot) { session.sync=()=>{}; return; }

      // Separate each in-page sketch by author, film and shot. No automatic
      // transfer to a new token: recheck the complete instruction before use.
      const key=JSON.stringify([owner,pid,v.job,v.video_sha256,index]);
      if (!drafts.has(key)) {
        if (drafts.size>=80) drafts.delete(drafts.keys().next().value);
        drafts.set(key,{choice:0,list:ideas.map(([,note])=>({note,text:"",token}))});
      }
      const saved=drafts.get(key);
      const tabs=node("div",undefined,"fb-tabs");
      tabs.setAttribute("role","group");
      tabs.setAttribute("aria-label","本镜的候选方向");
      const picks=ideas.map(([name],i)=>{
        const pick=button("",()=>{
          if (!alive() || busy() || inReview || saved.choice===i) return;
          saved.choice=i;
          showIdea();
        },"fb-option");
        pick.append(node("strong",name),node("span"));
        tabs.append(pick);
        return pick;
      });
      const group=node("div",undefined,"fb-work");
      const field=(title,rows)=>{
        const label=node("label",title), input=node("textarea");
        input.rows=rows; input.maxLength=800; input.setAttribute("aria-label",title);
        label.append(input);
        return {label,input};
      };
      const note=field("探索方向",2), take=field("候选动作",3);
      take.input.placeholder="让 AI 根据意见写一版，或直接填写完整动作。";
      const notice=node("p","","fb-notice");
      notice.setAttribute("role","status");
      const row=node("div",undefined,"fb-row");
      const ai=button("AI 写建议",suggest);
      const cancel=button("停止等待",()=>{
        if (!alive() || !session.pending) return;
        session.pending.abort();
        session.pending=null;
        notice.textContent="已停止等待，未提交重拍。";
        sync();
      });
      row.append(note.label,ai,cancel);
      const scope=node("p","","fb-scope");
      const footer=node("div",undefined,"fb-row");
      const prepare=button("核对重拍范围",()=>{
        if (!alive() || blocked() || inReview || prepare.disabled) return;
        inReview=true;
        const text=take.input.value.trim();
        proposal={text,shot:index,choice:saved.choice};
        notice.textContent="只重拍第 "+index+" 镜"+(shots.length>1?"，其他镜头沿用第 "+v.number+" 版":"")+
          "。完成后另存为候选，当前采用版不变。";
        sync();
        back.focus();
      },"fb-primary");
      const back=button("返回修改",()=>{
        if (!alive() || busy()) return;
        inReview=false;
        proposal=null;
        notice.textContent="";
        sync();
        take.input.focus();
      });
      const submit=button("确认重拍第 "+index+" 镜",confirmTake,"fb-primary");
      footer.append(back,prepare,submit);
      group.append(row,take.label);
      details.append(tabs,group,notice,scope);
      if (v.music_mix) details.append(node("small","重拍会重建声音，额外配乐不会继承。","fb-warning"));
      details.append(footer);
      let draft,inReview=false,proposal=null;
      function sync() {
        const locked=blocked(), freeze=busy()||inReview;
        select.disabled=freeze;
        for (const b of buttons.values()) b.disabled=freeze;
        for (const b of [watch,compare]) b.disabled=freeze;
        picks.forEach((b,i)=>{
          b.disabled=freeze;
          b.setAttribute("aria-pressed",String(saved.choice===i));
          b.children[1].textContent=saved.list[i].text.trim()||"待拟定";
        });
        note.input.readOnly=take.input.readOnly=freeze;
        ai.disabled=locked||!draft.note.trim();
        ai.hidden=!!session.pending;
        ai.textContent=draft.text.trim()?"重写此建议":"AI 写建议";
        cancel.hidden=!session.pending;
        row.hidden=inReview;
        prepare.hidden=inReview;
        prepare.disabled=locked||!draft.text.trim()||draft.text.trim()===shot.action.trim();
        submit.hidden=back.hidden=!inReview;
        back.disabled=busy();
        submit.disabled=!inReview||locked;
        scope.textContent=!canWrite() && !session.posting ? "请等当前任务结束后再拟定或提交动作。" : inReview ? "来源 · 第 "+v.number+" 版　/　第 "+index+" 镜　/　"+ideas[saved.choice][0] :
          "每个方向各存一份页内草稿。只改本镜动作，景别、运镜和剧情变化以成片为准。";
      }
      function showIdea() {
        draft=saved.list[saved.choice];
        note.input.value=draft.note;
        take.input.value=draft.text;
        notice.textContent=draft.token!==token && draft.text.trim()?"项目已更新，使用前请重新核对原动作和候选。":"";
        sync();
      }
      note.input.oninput=()=>{
        if (!alive()||busy()||inReview) return;
        draft.note=note.input.value;
        notice.textContent=draft.text.trim()?"方向已变，候选动作留待你改写。":"";
        sync();
      };
      take.input.oninput=()=>{
        if (!alive()||busy()||inReview) return;
        draft.text=take.input.value;
        draft.token=token;
        notice.textContent=draft.text.trim()===shot.action.trim()?"候选与原动作相同，请先修改。":"";
        sync();
      };
      const target={job:v.job,shot:index,token};
      async function suggest() {
        if (!alive() || blocked() || inReview || ai.disabled) return;
        const req=session.pending=new AbortController();
        const limit=setTimeout(()=>req.abort(),38000);
        notice.textContent="正在本机拟定动作…";
        sync();
        try {
          const r=await api("projects/"+pid+"/director","POST",{...target,text:draft.note.trim()},req.signal);
          if (!alive() || session.pending!==req || req.signal.aborted || !canWrite()) return;
          const value=typeof r?.suggestion==="string" ? r.suggestion.trim() : "";
          if (!value || value.length>take.input.maxLength) throw Error("未获得完整建议，可手动填写。");
          draft.text=take.input.value=value;
          draft.token=token;
          notice.textContent=value===shot.action.trim()?"建议与原动作相同，请手动调整。":"仅生成了文字，可编辑或切换其他方向。";
        } catch (e) {
          if (!alive() || session.pending!==req) return;
          notice.textContent=req.signal.aborted?"建议超时，请稍后再试。":
            e.name==="TypeError"?"本地服务连接中断，已保留草稿。":e.message;
          if (e.status===409) await poll(true);
        } finally {
          clearTimeout(limit);
          if (session.pending===req) {
            session.pending=null;
            if (alive()) sync();
          }
        }
      }
      async function confirmTake() {
        if (!alive() || blocked() || !inReview || submit.disabled || !proposal ||
            proposal.shot!==index || proposal.choice!==saved.choice ||
            proposal.text!==draft.text.trim() || proposal.text!==take.input.value.trim()) return;
        // Reuse the id even after a lost acknowledgement or a dialog reopen.
        const text=proposal.text;
        if (draft.sent!==text || draft.sentToken!==token) {
          draft.sent=text;
          draft.sentToken=token;
          draft.requestId=crypto.randomUUID();
        }
        session.posting=sending=true;
        notice.textContent="正在提交单镜重拍…";
        sync();
        try {
          await api("projects/"+pid+"/messages","POST",{text,director:target,request_id:draft.requestId});
          if (draft.text.trim()===text && draft.sentToken===token) draft.text="";
          if (alive()) dismissDesk();
        } catch (e) {
          if (alive()) notice.textContent=e.name==="TypeError"?"未收到回执，请先查看制作进度。":e.message;
        } finally {
          session.posting=sending=false;
          if (sameProject()) await poll(true);
          if (alive()) sync();
          if (canUseDesk()) draw();
        }
      }
      session.sync=sync;
      showIdea();
    }
    render();
    buttons.get(job)?.scrollIntoView?.({block:"nearest",inline:"nearest"});
  }
  return Object.freeze({open,close,clear,refresh});
})();
