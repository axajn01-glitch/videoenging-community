// One viewer session, two immutable film jobs. Timeline values are zero-based
// presentation frames, never generated frame numbers or thumbnail positions.
"use strict";
(() => {
  const clamp=(v,a,b)=>Math.max(a,Math.min(v,b));
  const frameAt=(t,fps)=>Math.floor(t*fps+1e-6);
  function rate(raw) {
    if (!/^\d+(?:[./]\d+)?$/.test(String(raw))) return 0;
    const [n,d=1]=String(raw).split("/").map(Number);
    return n/d>0 && n/d<=240 ? n/d : 0;
  }
  function code(n,fps) {
    const seconds=Math.floor(n/fps+1e-8);
    return [Math.floor(seconds/60),seconds%60,n-Math.ceil(seconds*fps-1e-8)]
      .map(v=>String(v).padStart(2,"0")).join(":");
  }
  function validRange(c,count){
    const span=c.out_frame_exclusive-c.in_frame;
    if(c.frame_map===undefined)return span===count&&(c.speed==null||c.speed===1);
    const f=c.frame_map;
    return Array.isArray(f)&&count>1&&f.length===count&&f[0]===c.in_frame&&
      f.at(-1)===c.out_frame_exclusive-1&&Number.isFinite(c.speed)&&Math.abs(c.speed-span/count)<1e-6&&
      f.every((n,i)=>Number.isInteger(n)&&n>=0&&n<c.source_frames&&(!i||[1,2].includes(n-f[i-1])));
  }
  function receipt(film) {
    if (!film?.cuts?.length || !Array.isArray(film.cuts) || !Array.isArray(film.shots)) return null;
    const fps=rate(film.cuts[0]?.fps);
    if(!fps) return null;
    const ranges=[];
    let end=0;
    for (const c of film.cuts) {
      if (!c || rate(c.fps)!==fps || !Number.isInteger(c.shot) || c.shot<1 ||
          !Number.isFinite(c.timeline_start) || !Number.isFinite(c.timeline_end) ||
          ranges.some(r=>r.shot===c.shot) ||
          film.shots.filter(s=>s?.index===c.shot && (!s.job || s.job===film.job)).length!==1) return null;
      const start=Math.round(c.timeline_start*fps), stop=Math.round(c.timeline_end*fps);
      if (start!==end || stop<=start || Math.abs(start-c.timeline_start*fps)>1e-5 ||
          Math.abs(stop-c.timeline_end*fps)>1e-5 ||
          (c.in_frame!=null && !validRange(c,stop-start))) return null;
      ranges.push({start,stop,shot:c.shot});
      end=stop;
    }
    return {fps,ranges,end};
  }
  function rangeAt(clock,frame) {
    return clock?.ranges.find(r=>r.start<=frame&&frame<r.stop);
  }
  function menuSide(side,active) {
    return side==="A"?0:side==="B"?1:active;
  }
  function pair(p,job) {
    if(!Array.isArray(p?.messages)||!Array.isArray(p?.versions))return [];
    function find(id) {
      if (!id || p.versions?.filter(v=>v.job===id).length!==1) return null;
      const version=p.versions.find(v=>v.job===id);
      const hits=p.messages.filter(m=>m.kind==="video" && m.payload?.job===id);
      const film=hits[0]?.payload, asset=film?.video;
      if (version.mode!=="rough_cut" || hits.length!==1 || !asset ||
          (version.video_sha256 && version.video_sha256!==asset.sha256) ||
          !/^[\w-]+$/.test(asset.id||"") || asset.url!=="/api/projects/"+p.id+"/assets/"+asset.id) return null;
      return {film,version,job:id,asset,clock:receipt(film)};
    }
    const b=find(job), a=find(b?.version.source_job);
    if(!b) return [];
    return [a&&a.version.number<b.version.number?a:null,b];
  }
  // Seek in whole display frames, but compare running clocks without rounding
  // the lead video back to the start of its current frame.
  function mappedTime(from,to,time,rolling) {
    if(!from||!to||!Number.isFinite(time)||time<0)return null;
    const n=frameAt(time,from.fps);
    if(n>=from.end)return null;
    if(rolling)return frameAt(time,to.fps)<to.end?time:null;
    const src=rangeAt(from,n);
    const dst=to.ranges.find(r=>r.shot===src?.shot);
    if(!dst)return null;
    const pos=dst.start/to.fps+Math.max(0,time-src.start/from.fps);
    return frameAt(pos,to.fps)<dst.stop?pos:null;
  }
  function mapped(from,to,n,rolling) {
    if(!from||!Number.isInteger(n))return null;
    const time=mappedTime(from,to,n/from.fps,rolling);
    return time===null?null:frameAt(time,to.fps);
  }
  // Only the muted side follows. Ignore sub-4 ms noise and spread small
  // corrections over roughly 200 ms, with a 20% limit either way.
  function followRate(speed,delta){
    if(Math.abs(delta)<.004)return speed;
    return clamp(speed+Math.round(500*delta)/100,speed*.8,speed*1.2);
  }
  function point(x,y,rect) {
    const u=(x-rect.left)/rect.width,v=(y-rect.top)/rect.height;
    return u>=0&&u<=1&&v>=0&&v<=1 ? [u,v] : null;
  }
  function geometry(w,h,width,height,view) {
    const scale=Math.min(w/width,h/height)*view.zoom, W=width*scale,H=height*scale;
    const offset=(size,len,at)=>len<size?(size-len)/2:clamp(size/2-at*len,size-len,0);
    return {width:W,height:H,left:offset(w,W,view.x),top:offset(h,H,view.y)};
  }
  // The wipe travels over displayed pixels, not the letterbox margins.
  // Include both images if their aspect ratios differ. Clip zoomed views to
  // the visible viewport so both ends of the rail can always be reached.
  function splitBox(w,h,rects){
    if(!w||!h||!rects.length||rects.some(r=>!r))return null;
    const left=Math.max(0,Math.min(...rects.map(r=>r.left)));
    const top=Math.max(0,Math.min(...rects.map(r=>r.top)));
    const right=Math.min(w,Math.max(...rects.map(r=>r.left+r.width)));
    const bottom=Math.min(h,Math.max(...rects.map(r=>r.top+r.height)));
    return right>left&&bottom>top?{left,top,width:right-left,height:bottom-top}:null;
  }
  function clauses(text) {
    return Array.from(new Set(String(text||"").split(/[、，。；,;\n]+/).map(t=>t.trim()).filter(Boolean)));
  }
  function assessment(notes,shot,items) {
    const status=new Map();
    for(const n of notes) {
      const match=/^【原意·(看到了|没看到|不确定)】(.+)$/u.exec(n.text);
      if(n.shot===shot&&match&&items.includes(match[2]))status.set(match[2],match[1]);
    }
    return status;
  }
  if(typeof module==="object"&&module.exports){
    module.exports={rate,frameAt,code,receipt,pair,mapped,mappedTime,followRate,point,geometry,splitBox,clauses,assessment};return;
  }

  // A returning thumbnail outlives its dialog. Only one direction may animate.
  let current=null,interrupt=null;
  function close(force=false) {
    if(force)interrupt?.();
    return !current || current.close(force);
  }
  function refresh() {
    if(current&&(!current.live()||!current.sameVersion()))close(true);
  }
  const blank=()=>({zoom:1,x:.5,y:.5});
  function open(job,index,card=null) {
    if(!canUseDesk()||!Number.isInteger(index)||index<1||!window.FilmReview||!close())return false;
    const sides=pair(project,job);
    if(!sides.length){error("无法核实这版原片，请从原看片器核对素材。");return false}
    const review=window.FilmReview;
    const owner=user,ticket=switching,pid=project.id,terms=termsVersion,basis=veBasis(project);
    const identity=()=>JSON.stringify([project.versions?.map(v=>[v.job,v.source_job,v.active,v.video_sha256]),
      project.messages.filter(m=>m.kind==="video").map(m=>[m.payload?.job,m.payload?.video?.url,m.payload?.video?.sha256,m.payload?.cuts?.map(c=>[c?.shot,c?.timeline_start,c?.timeline_end,c?.fps])])]);
    const initial=identity(),focus=document.activeElement,abort=new AbortController(),{signal}=abort;
    const on=(target,name,fn,options={})=>target.addEventListener(name,fn,{...options,signal});
    const live=()=>!signal.aborted && canUseDesk() && owner===user && ticket===switching && termsVersion===terms &&
      pid===project.id && veBasis(project)===basis && identity()===initial;
    const active=()=>sides[which], other=()=>sides[1-which];
    const rolling=!!sides[1].version.rolling_cut;
    const dialog=node("dialog",undefined,"sr-dialog"),root=node("section",undefined,"sr-review");
    dialog.setAttribute("aria-label","镜头对照");
    dialog.append(root);
    const group=(cls,...children)=>{const n=node("div",undefined,cls);n.append(...children);return n};
    function button(label,click,icon,hide=false) {
      const b=node("button");b.type="button";b.title=label;b.setAttribute("aria-label",label);
      if(icon)b.append(glyph(icon));
      if(!hide)b.append(node("span",label));
      b.onclick=e=>{if(live())click(e)};
      return b;
    }
    const pressed=(b,v)=>b.setAttribute("aria-pressed",String(!!v));
    const range=(s,n)=>rangeAt(s?.clock,n);
    const cut=s=>s?.clock?.ranges.find(r=>r.shot===index);
    const usable=s=>s?.ready&&s.clock&&!s.failed;
    const linked=()=>sides.every(usable)&&!unstable;
    const mp=(s,n)=>s===active()?n:linked()?mapped(active().clock,s.clock,n,rolling):null;
    const sourceName=s=>s.letter+" · 第 "+s.version.number+" 版";
    const area=s=>whole||!cut(s)?{start:0,stop:s.clock?.end||1}:cut(s);
    const each=fn=>sides.forEach((s,i)=>{if(s)fn(s,i)});
    let which=1,mode=sides[0]?"wipe":"solo",whole=false;
    let frame=0,playing=false,sequence=false,loop=false,muted=false,holding=false,independent=false;
    let speed=1,unstable=false,serial=0,tick=0,timeout=0,loadTimer=0,noticeTimer=0,stripEpoch=0;
    let tool="",drag=null,menu=null,longPress=0,suppress=0,busy=false,panelOrigin=null;
    const drafts=new Map(),selected=new Set();
    const head=group("sr-head"),stage=group("sr-stage"),foot=group("sr-foot"),tools=group("sr-tools");
    const panel=node("aside",undefined,"sr-notes"),toast=node("p","","sr-toast");
    panel.hidden=toast.hidden=true;toast.setAttribute("role","status");
    root.append(head,stage,foot,panel,toast);
    const reduced=matchMedia("(prefers-reduced-motion: reduce)");
    let idleTimer=0,zoomTimer=0;
    function stopZoom(){
      if(!zoomTimer)return;
      clearTimeout(zoomTimer);zoomTimer=0;stage.classList.remove("sr-zooming");
    }
    function wake(){
      clearTimeout(idleTimer);
      root.classList.remove("sr-idle");
      if(playing)idleTimer=setTimeout(()=>{
        if(playing&&!signal.aborted&&panel.hidden&&!menu&&!tool&&!drag&&!holding&&!sliding)root.classList.add("sr-idle");
      },2000);
    }
    on(root,"pointermove",wake,{passive:true});
    on(root,"pointerdown",()=>{stopZoom();wake()},{capture:true});
    on(root,"focusin",wake);
    on(root,"keydown",()=>{stopZoom();wake()},{capture:true});
    on(reduced,"change",stopZoom);
    const say=text=>{toast.textContent=text;toast.hidden=!text;clearTimeout(noticeTimer);noticeTimer=setTimeout(()=>toast.hidden=true,3600)};
    const shotSelect=node("select");shotSelect.setAttribute("aria-label","查看镜头");
    const filters=group("sr-modes"),dock=group("sr-dock");
    const pairButton=button("并排",()=>setMode(mode==="pair"?"wipe":"pair"),"compare");
    pairButton.dataset.mode="pair";pairButton.title="并排对照  P";
    filters.append(pairButton);
    dock.setAttribute("role","group");dock.setAttribute("aria-label","选择查看方式");
    for(const [key,label] of [["A","版本 A"],["wipe","滑动对照"],["B","版本 B"]]){
      const b=button(label,()=>showTake(key));b.dataset.view=key;
      b.title=key==="wipe"?"滑动对照  W":key+" · 第 "+(sides[key==="A"?0:1]?.version.number??"—")+" 版";
      dock.append(b);
    }
    const noteButton=button("此刻批注",()=>annotate(),"plus");
    const exit=button("退出对照",()=>close(),"close",true);
    const title=node("strong",sides[1].film.title||project.title);
    head.append(group("sr-name",title,shotSelect),filters,group("sr-actions",noteButton,exit));
    const backdrop=group("sr-screen"),badges=group("sr-badges");
    const divider=node("input",undefined,"sr-divider");divider.type="range";divider.min=0;divider.max=100;
    divider.value=50;divider.setAttribute("aria-label","分隔线");
    const hold=button("按住暂看",()=>{});hold.className="sr-hold";
    const alert=node("p","","sr-alert");
    const sash=group("sr-sash",node("span","‹ ›"));sash.setAttribute("aria-hidden","true");
    stage.append(backdrop,divider,sash,badges,hold,dock,alert);
    const time=node("output","","sr-time");
    const playButton=button("播放",toggle,"play",true);playButton.className="sr-play";
    const seq=button("依次看",sequential),repeat=button("循环",()=>{loop=!loop;pressed(repeat,loop)},"repeat",true);
    const volume=button("静音",()=>{muted=!muted;sound();update()},"sound",true);
    const rateSelect=node("select");rateSelect.setAttribute("aria-label","播放速度");
    for(const n of [.25,.5,1,1.5,2])rateSelect.add(new Option(n+"×",n,n===1,n===1));
    rateSelect.onchange=()=>{speed=+rateSelect.value;sequence=false;each(s=>s.video.playbackRate=speed);update()};
    const zoom=button("联动特写",()=>chooseTool("zoom"),"zoomIn"),fit=button("恢复完整画幅",reset,"focus",true);
    const full=button("全屏",fullscreen,"expand",true),more=button("更多",e=>context(e,which),"sliders",true);
    tools.append(group("sr-stamp",time,zoom),group("sr-transport",seq,button("上一帧",()=>step(-1),"chevronLeft",true),
      playButton,button("下一帧",()=>step(1),"chevronRight",true),repeat),group("sr-right",rateSelect,volume,fit,full,more));
    const strip=group("sr-strip"),track=node("input",undefined,"sr-scrub"),thumbs=group("sr-thumbs");
    const pins=group("sr-pins"),peek=group("sr-peek");peek.hidden=true;
    track.type="range";track.setAttribute("aria-label","时间轴");track.step="1";
    strip.append(thumbs,track,pins,peek);
    const scope=button("全片",toggleScope,"film"),original=button("原片",watchOriginal);
    const detail=node("div","","sr-detail"),status=node("small","","sr-status");
    foot.append(tools,strip,group("sr-legend",scope,original,detail,status));
    const decoder=node("video",undefined,"sr-decoder");decoder.muted=true;decoder.playsInline=true;root.append(decoder);
    let lastStrip="",tileCount=0;
    each((s,i)=>{
      s.letter="AB"[i];s.video=node("video");s.video.muted=true;s.video.playsInline=true;s.video.preload="metadata";
      s.view=blank();s.drawings=[];s.shown=null;s.target=null;s.ready=false;s.failure="";s.epoch=0;
      s.badge=button(sourceName(s),()=>activate(i));s.badge.dataset.side=s.letter;
      s.badge.oncontextmenu=e=>{e.preventDefault();context(e,i)};
      s.position=node("small");s.badge.append(s.position);badges.append(s.badge);
      s.caption=node("p", "正在打开原片…","sr-missing");
      s.overlay=node("canvas");s.pane=group("sr-pane",s.video,s.overlay,s.caption);s.pane.dataset.side=s.letter;backdrop.append(s.pane);
      s.store=review.ledger({job:s.job,basis,live:()=>live()&&canWrite()&&!s.failed,
        request:body=>api("projects/"+encodeURIComponent(pid)+"/assist","POST",body,signal)});
    });
    // Apply pane geometry after ResizeObserver has delivered the full batch.
    // In particular the dock can change height as decoder metadata arrives.
    let layoutFrame=0;
    const resize=new ResizeObserver(()=>{
      if(!layoutFrame&&live())layoutFrame=requestAnimationFrame(()=>{layoutFrame=0;layout()});
    });
    resize.observe(stage);
    for(const v of document.querySelectorAll("video"))v.pause();
    const entry=index;
    // Keep the board's transform and its focus untouched. Only the presentation
    // layer animates, never the video timeline or a painted copy of user media.
    function boardCard(){
      if(!card||typeof boardState==="undefined"||boardState?.model?.key!==pid+"/film/"+job)return null;
      return card.isConnected?card:document.querySelector('#board-track .shot-card[data-shot="'+entry+'"]');
    }
    function transition(back){
      // Release any previous transform before measuring the board-space bounds.
      interrupt?.();
      if(!card||window.VEAppearance?.reduced()||reduced.matches||document.fullscreenElement)return;
      const thumb=boardCard()?.querySelector(".shot-thumb");
      if(!thumb?.animate)return;
      const r=thumb.getBoundingClientRect(),w=innerWidth,h=innerHeight;
      if(!r.width||!r.height||r.right<=0||r.bottom<=0||r.left>=w||r.top>=h)return;
      const motion=window.VEMotion;
      const options={duration:motion.ms(back?"return":"review"),easing:motion.ease(back?"shift":"ease")};
      if(!options.duration)return;
      const animations=[];
      if(back){
        const scale=Math.min(w/r.width,h/r.height);
        const z=r.width/(thumb.offsetWidth||r.width);
        const t="translate("+((w/2-r.left-r.width/2)/z)+"px,"+((h/2-r.top-r.height/2)/z)+"px) scale("+scale+")";
        animations.push(thumb.animate([{transform:t,opacity:.45},{transform:"none",opacity:1}],options));
        // The return preview can overlap neighbouring shots. Hit-test the board below.
        thumb.dataset.returning="1";
      }else{
        const clip="inset("+[r.top,w-r.right,h-r.bottom,r.left].map(n=>Math.max(0,n)+"px").join(" ")+" round 12px)";
        animations.push(dialog.animate([{clipPath:clip},{clipPath:"inset(0 round 0px)"}],options),
          backdrop.animate([{transform:"scale(.91)"},{transform:"none"}],options));
      }
      // No input is queued or consumed, even on a first-frame seek or A/B switch.
      const controller=new AbortController(),listen={capture:true,passive:true,signal:controller.signal};
      function release(){
        controller.abort();
        if(interrupt===stop){
          interrupt=null;
          if(back)delete thumb.dataset.returning;
        }
      }
      function stop(){
        release();
        for(const animation of animations)animation.cancel();
      }
      interrupt=stop;
      for(const type of ["pointerdown","keydown","wheel","resize","pagehide"])window.addEventListener(type,stop,listen);
      reduced.addEventListener("change",stop,listen);
      Promise.allSettled(animations.map(a=>a.finished)).then(release);
    }
    document.body.append(dialog);dialog.showModal();transition(false);
    current={live,sameVersion:()=>identity()===initial,close(force){
      if(!force && (busy||Array.from(drafts.values()).some(t=>t.trim())) &&
          !confirm(busy?"正在保存批注。退出后请重新核对回执，仍退出吗？":"放弃本次尚未保存的批注草稿并退出？"))return false;
      const restore=!force&&live();interrupt?.();stopZoom();abort.abort();current=null;
      clearTimeout(timeout);clearTimeout(loadTimer);clearTimeout(noticeTimer);clearTimeout(longPress);clearTimeout(idleTimer);
      cancelAnimationFrame(tick);cancelAnimationFrame(layoutFrame);resize.disconnect();stripEpoch++;serial++;
      each(s=>{s.video.pause();s.video.muted=true;if(s.frameId!=null)s.video.cancelVideoFrameCallback?.(s.frameId)});
      decoder.onloadedmetadata=decoder.onseeked=null;
      releaseMedia(dialog);dialog.close();dialog.remove();
      if(restore){
        transition(true);
        if(focus?.isConnected)focus.focus({preventScroll:true});
        if(document.activeElement===document.body)
          (document.querySelector('#board-track .shot-card[aria-pressed="true"]')||
            document.querySelector('#board-track .shot-card[tabindex="0"]'))?.focus({preventScroll:true});
      }
      return true;
    }};

    function fullscreen(){
      if(document.fullscreenElement)document.exitFullscreen().catch(()=>{});
      else root.requestFullscreen?.().catch(()=>say("当前窗口不支持全屏。"));
    }
    let split=null;
    const boundary=width=>(split?.left||0)+(split?.width||width)*Number(divider.value)/100;
    function showSplit(){
      const value=divider.value+"%";
      stage.style.setProperty("--cut",split?boundary(0)+"px":value);
      stage.style.setProperty("--cut-top",split?split.top+"px":"0px");
      stage.style.setProperty("--cut-height",split?split.height+"px":"100%");
      divider.setAttribute("aria-valuetext","左侧 A "+value);
    }
    divider.oninput=()=>{stopZoom();showSplit()};showSplit();
    // The native range owns the keyboard. The entire separator works as a
    // pointer handle without intercepting zoom gestures on the two videos.
    let sliding=null;
    sash.onpointerdown=e=>{
      if(!live()||e.button!==0||!e.isPrimary||tool||sash.hidden)return;
      const box=stage.getBoundingClientRect();
      if(!box.width)return;
      sliding={id:e.pointerId,x:e.clientX,value:+divider.value,width:split?.width||box.width};
      sash.setPointerCapture(e.pointerId);
      divider.focus({preventScroll:true});
      sash.dataset.drag="true";
    };
    sash.onpointermove=e=>{
      if(!live()||sliding?.id!==e.pointerId||sash.hidden)return;
      divider.value=clamp(Math.round(sliding.value+100*(e.clientX-sliding.x)/sliding.width),0,100);
      showSplit();
    };
    sash.onlostpointercapture=sash.onpointerup=sash.onpointercancel=()=>{
      if(sliding){sliding=null;delete sash.dataset.drag;if(live())wake()}
    };
    function layout(){
      if(!live())return;
      const view=holding?"solo":mode;
      const showing=holding?1-which:which;
      stage.dataset.view=view;
      stage.dataset.show="AB"[showing];
      stage.dataset.tool=tool;
      divider.hidden=sash.hidden=view!=="wipe"||!linked();
      hold.hidden=!linked()||mode!=="solo";
      hold.textContent="按住看 "+(other()?.letter||"");
      each((s,i)=>{
        const {clientWidth:w,clientHeight:h}=s.pane;
        if(!s.video.videoWidth||!w||!h)return;
        const rect=geometry(w,h,s.video.videoWidth,s.video.videoHeight,s.view);
        s.rect=rect;
        for(const part of [s.video,s.overlay])Object.assign(part.style,{
          width:rect.width+"px",height:rect.height+"px",left:rect.left+"px",top:rect.top+"px"});
        draw(s);
      });
      if(view==="wipe"){
        split=splitBox(stage.clientWidth,stage.clientHeight,sides.map(s=>s?.rect));
        showSplit();
      }
    }
    function setMode(key){
      if(!linked()&&key!=="solo")return;
      if(sequence&&key!=="solo"){pause();sequence=false;seek(frame)}
      mode=key;holding=false;layout();update();
    }
    function showTake(key){
      if(key==="wipe"){setMode("wipe");return}
      const i=key==="A"?0:1;
      if(!usable(sides[i]))return;
      if(sequence){pause();sequence=false}
      activate(i);
      if(which===i)setMode("solo");
    }
    function temporary(on){
      if(on&&(!linked()||other().target===null||!panel.hidden||menu))return;
      if(holding!==on){holding=on;layout();if(!on)wake()}
    }
    function trim(){
      pause();const s=active();
      if(!s.exact){say("请在画面停稳后重试。");return}
      // Conservative preview: infer only symmetrical dark borders on this
      // frame. No inferred region is exported or passed to production.
      const canvas=node("canvas");canvas.width=canvas.height=96;
      const ctx=canvas.getContext("2d");ctx.drawImage(s.video,0,0,96,96);
      const rgba=ctx.getImageData(0,0,96,96).data;
      function dark(row,column){
        const i=(row*96+column)*4;
        return Math.max(rgba[i],rgba[i+1],rgba[i+2])<20;
      }
      const margin=vertical=>{
        for(let i=0;i<27;i++){
          let lit=0;
          for(let j=0;j<96;j++){
            const black=vertical?dark(j,i)&&dark(j,95-i):dark(i,j)&&dark(95-i,j);
            if(!black)lit++;
          }
          if(lit>2)return i;
        }
        return 0;
      };
      const border=Math.max(margin(true),margin(false));
      if(border<3){say("未识别到稳定的对称黑边，可直接指定特写。");return}
      const zoom=96/(96-2*border);
      each(a=>{if(a===s||!independent)a.view={x:.5,y:.5,zoom}});
      layout();say("已按此帧收黑边，仅改变取景。");
    }
    function reset(){
      tool="";drag=null;each(s=>s.view=blank());independent=false;
      layout();update();
    }
    function sound(){
      each(s=>s.video.muted=true);
      if(playing&&!muted&&active().film.has_audio!==false)active().video.muted=false;
    }
    function update(){
      if(!live())return;
      const s=active(),r=area(s),valid=usable(s),fps=s.clock?.fps;
      const good=linked(),hit=range(s,frame);
      // In a rolling edit identical timeline positions may show different shots.
      // Bind controls to the audible version's own cut, including while scrubbing.
      if(whole&&valid&&hit)index=hit.shot;
      const label="批注到 "+s.letter;
      const noteTitle=label+" · 第 "+index+" 镜";
      if(noteButton.title!==noteTitle){
        noteButton.lastChild.textContent=label;
        noteButton.title=noteTitle;noteButton.setAttribute("aria-label",noteTitle);
      }
      time.textContent=valid?code(frame,fps):"—";
      time.title=valid?"零基第 "+frame+" 帧 · "+(frame/fps).toFixed(4)+" 秒":"未取得可靠时间";
      detail.textContent=valid?((whole?"全片":"第 "+index+" 镜")+" · "+r.start+"–"+(r.stop-1)+" 帧 · "+Number(fps.toFixed(3))+" fps"):"";
      const scopeTitle=whole?"只看第 "+index+" 镜":"查看全片";
      if(scope.title!==scopeTitle){
        scope.lastChild.textContent=whole?scopeTitle:"全片";
        scope.title=scopeTitle;scope.setAttribute("aria-label",scopeTitle);
      }
      scope.disabled=!valid||!cut(s);
      const bad=sides.find(side=>side?.failed||side?.failure);
      alert.textContent=bad?.failure || (unstable?"双路解码不稳定，可分别定位或依次看。":
        !sides[0]?"无可核实来源，仅显示本版。":independent?"两版分别取景，请核对构图。":
        tool==="zoom"?"拖框或点击关注位置 · 两版同步放大":
        tool==="box"?"框选修改区域 · 仅作定位":tool==="path"?"拖动绘制运镜路径 · 仅作指令预演":"");
      alert.hidden=!alert.textContent;
      filters.hidden=!sides[0];
      if(filters.dataset.mode!==mode)filters.dataset.mode=mode;
      pairButton.disabled=!good;pressed(pairButton,mode==="pair");
      dock.hidden=!sides[0]||!!tool;
      const chosen=mode==="solo"?s.letter:mode;
      if(dock.dataset.selected!==chosen)dock.dataset.selected=chosen;
      for(const b of dock.children){
        const key=b.dataset.view;
        b.disabled=key==="wipe"?!good:!usable(sides[key==="A"?0:1]);
        pressed(b,key===chosen);
      }
      const aligning=!playing&&good&&other().target!=null;
      status.textContent=sequence?"依次看 · "+s.letter:
        !valid?"独立原片":playing?(rolling?"成片时间":"镜内同步"):
        aligning? sides.every(a=>a.exact)?"两版已对齐":"等待核帧":
        s.exact?"已核帧":"未核帧";
      status.title=valid?("零基 "+frame+" 帧 · "+(hit?"第 "+hit.shot+" 镜":"")):"";
      each((a,i)=>{
        const visible=usable(a)&&a.target!==null;
        const here=a.shown!=null&&a.clock?range(a,a.shown):null;
        a.pane.dataset.valid=String(visible);
        a.caption.hidden=visible;
        if(!visible)a.caption.textContent=a.failure||(!a.ready?"正在打开原片…":a.target===null?"超出本镜范围":"缺少剪辑回执");
        pressed(a.badge,i===which);
        const soundName=a.film.has_audio===false?"无音轨":muted?"静音":a.film.has_audio===true?"原声":"原声音轨待核";
        const marker=i===which?" · "+soundName:"";
        a.position.textContent=(visible&&here?"第 "+here.shot+" 镜 · "+code(a.shown,a.clock.fps):"—")+marker;
        a.badge.title=sourceName(a)+marker+(here?" · 实显 "+a.shown+" 帧":"");
        a.badge.disabled=!usable(a);
      });
      seq.disabled=!sides.every(a=>usable(a)&&cut(a));pressed(seq,sequence);
      pressed(volume,muted);pressed(zoom,tool==="zoom"||s.view.zoom>1);
      track.min=r.start;track.max=r.stop-1;track.value=frame;track.disabled=!valid;
      track.setAttribute("aria-valuetext",time.textContent+" · 第 "+frame+" 帧");
      playButton.setAttribute("aria-label",playing?"暂停":"播放");
      playButton.title=playing?"暂停":"播放";
      playButton.classList.toggle("sr-paused",playing);playButton.disabled=!valid;
      noteButton.disabled=!valid||!canWrite();
      if(shotSelect.value!==String(index))shotSelect.value=String(index);
    }
    function fail(s,text){
      if(!live())return;
      stop();s.failure=s.letter+" · "+text;s.failed=true;s.exact=false;
      if(active()===s&&usable(other()))which=1-which;
      mode="solo";sequence=false;holding=false;
      if(usable(active()))seek(area(active()).start);
      layout();update();
    }
    // A seeked event alone only acknowledges a timeline target. Confirmation
    // comes from the compositor's reported media timestamp for the new frame.
    function observe(s){
      if(!s.video.requestVideoFrameCallback || signal.aborted)return;
      s.frameId=s.video.requestVideoFrameCallback((_,meta)=>{
        if(!live()||s.failed)return;
        if(s.clock){
          const frameNo=Math.round(meta.mediaTime*s.clock.fps);
          s.shown=frameNo;s.displayed=meta.mediaTime;
          s.exact=!playing&&frameNo===s.target&&Math.abs(meta.mediaTime*s.clock.fps-frameNo)<.02;
          if(!playing){update();draw(s)}
        }
        observe(s);
      });
    }
    function seek(n,settleCut=false){
      stop();const s=active();
      if(!usable(s))return;
      const bound=area(s);
      frame=clamp(Math.round(n),bound.start,bound.stop-1);
      const request=++serial;
      each(a=>{
        const t=a.target=mp(a,frame);
        a.exact=false;
        if(t===null||!usable(a))return;
        const f=a.clock.fps,v=a.video;
        if(!settleCut&&!v.seeking&&a.shown===t&&Math.abs(a.displayed*f-t)<.02&&frameAt(v.currentTime,f)===t){
          a.exact=true;return;
        }
        v.currentTime=(t+.15)/f;
      });
      update();layout();filmstrip();
      clearTimeout(timeout);
      timeout=setTimeout(()=>{
        if(!live()||request!==serial||playing)return;
        const failed=sides.some(a=>usable(a)&&a.target!=null&&!a.exact);
        if(failed) {
          status.textContent="未能核实显示帧";
          if(linked()){unstable=true;setMode("solo");say("无法确认双路画面，请独立查看或依次看。")}
        }
      },2200);
    }
    function stop(){
      playing=false;serial++;cancelAnimationFrame(tick);clearTimeout(timeout);
      wake();
      each(s=>{s.video.muted=true;s.video.pause()});
    }
    function pause(){
      if(playing)seek(frameAt(active().video.currentTime,active().clock.fps));
    }
    function end(){
      const last=area(active()).stop-1;
      stop();
      if(sequence&&which===0){
        which=1;seek(area(active()).start);start();return;
      }
      if(loop&&!sequence){seek(area(active()).start);start();return}
      // A compositor callback for the next cut can already be queued
      // when the clock still reports the last frame. Re-seek both decoders.
      sequence=false;seek(last,true);
    }
    function start(){
      const s=active();if(!usable(s))return;
      const r=area(s);
      if(frame>=r.stop-1)seek(r.start);
      const id=++serial;
      playing=true;tool="";drag=null;holding=false;
      wake();
      let strikes=0,previous=-1;
      const play=a=>{
        if(a.video.playbackRate!==speed)a.video.playbackRate=speed;
        // Pitch compensation can buffer frames and delay the muted side.
        a.video.preservesPitch=a===s;
        a.video.play().catch(()=>{
          if(id!==serial||!live())return;
          if(a!==s){unstable=true;mode="solo";a.video.muted=true;layout();update();return}
          pause();say("原片暂时无法播放，请核对解码状态。");
        });
      };
      const v=s.video,origin=s.target/s.clock.fps;
      sound();
      each(a=>{
        if(!usable(a)||a.target===null||(sequence&&a!==s))return;
        a.video.currentTime=a.target/a.clock.fps;
      });
      // The audio device can take a few frames to wake up. Hold the muted
      // comparison at the verified start until the audible clock advances.
      play(s);layout();update();
      let started=false,nextCorrection=0;
      function run(time){
        if(!live()){refresh();return}
        if(id!==serial||!playing)return;
        const now=v.currentTime,left=r.stop/s.clock.fps-now;
        // Mute before the exclusive cut. Leave the last real frame visible.
        if(v.ended||left<=.018*speed){end();return}
        const n=clamp(frameAt(now,s.clock.fps),r.start,r.stop-1);
        if(!sequence&&linked()){
          const a=other(),p=a.video;
          const target=mappedTime(s.clock,a.clock,now,rolling);
          const prior=a.target;
          a.target=target===null?null:frameAt(target,a.clock.fps);a.exact=false;
          if(target===null){
            if(!p.paused)p.pause();
          }else if(!v.seeking&&v.readyState>=2&&!p.seeking&&p.readyState>=1&&(started||now>origin+.001)){
            started=true;
            const delta=target-p.currentTime;
            if(Math.abs(delta)>Math.max(.1,2/a.clock.fps)||prior===null){
              p.currentTime=target;
              if(++strikes>=7){unstable=true;p.pause();mode="solo";layout()}
            }else{
              if(previous!==n)strikes=Math.max(0,strikes-1);
              if(!p.paused&&time>=nextCorrection){
                const rate=followRate(speed,delta);
                if(Math.abs(p.playbackRate-rate)>.005){
                  p.playbackRate=rate;
                  nextCorrection=time+100;
                }
              }
            }
            if(p.paused&&!unstable)play(a);
          }
        }
        if(n!==previous){
          previous=frame=n;s.target=n;s.exact=false;
          update();
        }
        tick=requestAnimationFrame(run);
      }
      tick=requestAnimationFrame(run);
    }
    function toggle(){
      if(!panel.hidden)hideNotes();
      if(playing)pause();else start();
    }
    function sequential(){
      if(sequence){pause();sequence=false;update();return}
      if(!sides.every(a=>usable(a)&&cut(a)))return;
      hideNotes();whole=false;sequence=true;mode="solo";which=0;speed=1;rateSelect.value=1;
      seek(area(active()).start);start();
    }
    function step(by){
      if(!usable(active()))return;
      sequence=false;hideNotes();pause();seek(frame+by);
    }
    function activate(i){
      if(!usable(sides[i])||which===i)return;
      const resume=playing;
      pause();sequence=false;temporary(false);hideNotes();
      const n=mp(sides[i],frame);
      if(linked()&&n===null){say("另一版在此处没有对应画面，请先移动时间轴。");update();return}
      which=i;
      if(!cut(active()))whole=true;
      if(rolling&&n!=null&&!whole&&range(active(),n)?.shot!==index)whole=true;
      seek(n??area(active()).start);
      if(resume&&n!==null)start();
    }
    function toggleScope(){
      pause();hideNotes();sequence=false;whole=!whole;
      seek(frame);
    }
    shotSelect.onchange=()=>{
      // Pausing repaints the controls using the old frame.
      const wanted=+shotSelect.value;
      pause();hideNotes();sequence=false;index=wanted;whole=false;
      if(!cut(active())&&usable(other())&&cut(other()))which=1-which;
      seek(area(active()).start);track.focus({preventScroll:true});
    };
    function watchOriginal(){
      const s=active(),n=range(s,frame)?.shot||index;
      if(!close())return;
      openViewer("film",s.job,null,"",false,n);
    }
    track.oninput=()=>{sequence=false;hideNotes();seek(+track.value)};
    function readMedia(){
      const r=cut(active());whole=!r;
      if(!linked())mode="solo";
      if(!r&&usable(active()))say("本版没有该镜头，请核对全片。");
      seek(r?.start||0);
      if(usable(active())&&document.activeElement===shotSelect)track.focus({preventScroll:true});
      if(!usable(active())){layout();update()}
      each(s=>{if(usable(s)&&canWrite())readNotes(s)});
    }
    const shotIds=new Set();
    each(s=>s.clock?.ranges.forEach(r=>shotIds.add(r.shot)));
    for(const n of [...shotIds].sort((a,b)=>a-b))shotSelect.add(new Option("第 "+n+" 镜"+(sides[1].version.changed_indices?.includes(n)?" · B 已改":""),n));
    shotSelect.value=String(index);
    function checkLoaded(){
      if(!live()||!sides.every(s=>!s||s.ready||s.failed))return;
      clearTimeout(loadTimer);
      if(!usable(active())&&usable(other()))which=1-which;
      readMedia();
    }
    loadTimer=setTimeout(()=>{each(s=>{if(!s.ready&&!s.failed)fail(s,"载入超时，可从原看片器重试。")});checkLoaded()},12000);
    each(s=>{
      const v=s.video;
      on(v,"error",()=>{fail(s,"文件不可读，请核对本机素材。");checkLoaded()},{once:true});
      on(v,"loadedmetadata",()=>{
        if(s.failed||!live())return;
        if(!s.clock||!Number.isFinite(v.duration)||!v.videoWidth||
            Math.abs(v.duration-s.clock.end/s.clock.fps)>Math.max(.1,1/s.clock.fps)){
          fail(s,"剪辑区间、帧率或片长无法核实，可看原片。");
        }else s.ready=true;
        checkLoaded();
      },{once:true});
      observe(s);v.src=s.asset.url;v.preload="auto";
    });
    layout();update();

    function thumbnail(s,w=96,h=58,region=null){
      const v=s.video,W=v.videoWidth,H=v.videoHeight;
      const c=node("canvas");c.width=w;c.height=h;
      if(W&&H&&v.readyState>=2){
        const box=region||[0,0,W,H],k=Math.min(w/box[2],h/box[3]);
        c.getContext("2d").drawImage(v,...box,(w-box[2]*k)/2,(h-box[3]*k)/2,box[2]*k,box[3]*k);
      }
      return c;
    }
    function filmstrip(){
      const s=active(),r=area(s),fps=s.clock.fps,k=[s.job,r.start,r.stop].join("/");
      if(k===lastStrip)return;
      lastStrip=k;const epoch=++stripEpoch;peek.hidden=true;
      thumbs.replaceChildren();drawPins();
      const count=Math.max(1,Math.min(r.stop-r.start,22,Math.ceil(innerWidth/64)));
      tileCount=count;
      thumbs.style.setProperty("--tiles",count);
      let i=0;
      const seekThumb=()=>{
        if(!live()||epoch!==stripEpoch||i>=count)return;
        decoder.currentTime=(r.start+Math.floor((i+.5)*(r.stop-r.start)/count)+.25)/fps;
      };
      decoder.onloadedmetadata=seekThumb;
      decoder.onseeked=()=>{
        if(!live()||epoch!==stripEpoch||i>=count)return;
        const c=thumbnail({video:decoder});c.dataset.frame=String(frameAt(decoder.currentTime,fps));
        thumbs.append(c);i++;seekThumb();
      };
      decoder.src=s.asset.url;
    }
    track.onpointermove=e=>{
      if(!thumbs.children.length)return;
      const rect=track.getBoundingClientRect(),pos=clamp((e.clientX-rect.left)/rect.width,0,1);
      // Tiles arrive asynchronously. Never stretch the decoded prefix
      // across the timeline or show an earlier shot for a pending tile.
      const c=thumbs.children[Math.min(tileCount-1,Math.floor(pos*tileCount))];
      if(!c){peek.hidden=true;return}
      const tile=node("canvas");tile.width=c.width;tile.height=c.height;tile.getContext("2d").drawImage(c,0,0);
      peek.replaceChildren(tile,node("small",code(+c.dataset.frame,active().clock.fps)));
      peek.style.left=clamp(rect.width*pos,60,rect.width-60)+"px";peek.hidden=false;
    };
    track.onpointerleave=()=>peek.hidden=true;
    function locate(s,n){
      if(!live()||!usable(s)||n.job!==s.job||review.atTime(s.film,n.time)?.shot!==n.shot)return;
      pause();hideNotes();sequence=false;which=sides.indexOf(s);index=n.shot;whole=false;holding=false;
      seek(frameAt(n.time,s.clock.fps));track.focus();
    }
    function drawPins(){
      const s=active(),r=area(s);
      pins.replaceChildren();
      if(!usable(s))return;
      for(const n of review.listed(s.film,s.store.notes())){
        const at=frameAt(n.time,s.clock.fps);
        if(at<r.start||at>=r.stop)continue;
        const b=button("第 "+n.shot+" 镜 · "+code(at,s.clock.fps)+" · "+n.text,()=>locate(s,n),null,true);
        b.style.left=(at-r.start)/Math.max(1,r.stop-r.start-1)*100+"%";pins.append(b);
      }
    }
    // Draw in original image coordinates. The video and overlay always share
    // one transform, including letterbox exclusion and independent reframing.
    function draw(s){
      const canvas=s.overlay,w=s.video.videoWidth,h=s.video.videoHeight;
      const strokes=s.drawings.filter(d=>d.frame===s.shown);
      if(drag?.s===s)strokes.push(drag);
      canvas.hidden=!strokes.length;
      if(!w||!h||canvas.hidden)return;
      canvas.width=w;canvas.height=h;
      const ctx=canvas.getContext("2d");
      ctx.strokeStyle="#a6e3ff";ctx.lineWidth=Math.max(1,2*w/s.rect.width);
      ctx.fillStyle="#92d1ff30";
      for(const stroke of strokes){
        const points=stroke.points, [x,y]=points[0], [u,v]=points.at(-1);
        if(stroke.kind==="path"){
          ctx.beginPath();for(const [a,b] of points)ctx.lineTo(a*w,b*h);ctx.stroke();
          ctx.beginPath();ctx.arc(u*w,v*h,4*w/s.rect.width,0,Math.PI*2);ctx.fillStyle="#a6e3ff";ctx.fill();
        }else{
          ctx.strokeRect(x*w,y*h,(u-x)*w,(v-y)*h);ctx.fillRect(x*w,y*h,(u-x)*w,(v-y)*h);
        }
      }
    }
    function chooseTool(kind){
      if(!usable(active()))return;
      pause();sequence=false;hideNotes();tool=kind;holding=false;
      if(kind!=="zoom")mode="solo";
      if(kind==="zoom"&&active().view.zoom>1){reset();return}
      layout();update();
    }
    function sideAt(e){
      const b=backdrop.getBoundingClientRect(),x=e.clientX-b.left;
      return mode==="solo"?which:Number(x>=(mode==="wipe"?boundary(b.width):b.width/2));
    }
    const position=(s,e)=>point(e.clientX,e.clientY,s.video.getBoundingClientRect());
    backdrop.onpointerdown=e=>{
      if(e.button!==0||!e.isPrimary||holding)return;
      const s=sides[sideAt(e)];
      if(!usable(s)||s.target===null)return;
      if(tool){
        const p=position(s,e);
        if(!s.exact||!p){say("请在画面内操作，等待原片核帧。");return}
        drag={id:e.pointerId,s,frame:s.shown,points:[p],kind:tool};
        backdrop.setPointerCapture(e.pointerId);return;
      }
      if(e.pointerType==="touch"||e.pointerType==="pen"){
        const x=e.clientX,y=e.clientY;
        longPress=setTimeout(()=>{
          if(!live())return;suppress=performance.now()+850;context({clientX:x,clientY:y},sides.indexOf(s));
        },550);
      }
    };
    backdrop.onpointermove=e=>{
      if(Math.hypot(e.movementX,e.movementY)>4)clearTimeout(longPress);
      if(!drag||e.pointerId!==drag.id)return;
      const p=position(drag.s,e);if(!p)return;
      if(drag.kind==="path"&&drag.points.length<128)drag.points.push(p);
      else drag.points[drag.points.length>1?drag.points.length-1:1]=p;
      draw(drag.s);
    };
    backdrop.onpointercancel=()=>{clearTimeout(longPress);drag=null;each(draw)};
    backdrop.onpointerup=e=>{
      clearTimeout(longPress);
      if(!drag||e.pointerId!==drag.id)return;
      const d=drag,s=d.s;drag=null;suppress=performance.now()+330;
      if(s.shown!==d.frame||!s.exact){draw(s);return}
      const [x,y]=d.points[0],[u,v]=d.points.at(-1);
      if(d.kind==="zoom"){
        const view={x:(u+x)/2,y:(v+y)/2,zoom:clamp(.88/Math.max(Math.abs(u-x),Math.abs(v-y),.22),1.2,4)};
        each(a=>{if(!independent||a===s)a.view={...view}});
        stopZoom();
        if(!window.VEAppearance?.reduced()&&!reduced.matches){
          stage.classList.add("sr-zooming");
          zoomTimer=setTimeout(stopZoom,window.VEMotion.ms("morph")+20);
        }
        tool="";layout();update();return;
      }
      if(d.points.length<2||Math.hypot(x-u,y-v)<.01){draw(s);say("请在画面上拖动以标出范围。");return}
      s.drawings.push({kind:d.kind,points:d.points,frame:d.frame});
      tool="";layout();annotate();
    };
    backdrop.onclick=()=>{if(!tool&&!holding&&performance.now()>suppress)toggle()};
    backdrop.oncontextmenu=e=>{e.preventDefault();clearTimeout(longPress);if(!holding)context(e,sideAt(e))};
    function dismiss(restore=false){
      if(!menu)return;
      const {box,origin}=menu;menu=null;box.remove();
      if(restore&&origin?.isConnected)origin.focus({preventScroll:true});
      if(restore&&!root.contains(document.activeElement))track.focus({preventScroll:true});
    }
    function context(e,i){
      const s=sides[i];if(!live()||!s||holding)return;
      pause();
      if(i!==which&&s.target===null){say("此处无对应画面。");return}
      activate(i);hideNotes();dismiss();
      const box=group("sr-menu");box.setAttribute("role","menu");box.setAttribute("aria-label",sourceName(s));
      menu={box,origin:document.activeElement};box.append(node("small",sourceName(s)));
      function item(label,fn){
        const b=button(label,()=>{if(menu?.box===box){dismiss(true);fn()}});
        b.setAttribute("role","menuitem");box.append(b);
      }
      if(usable(s)){
        item("此刻批注  N",()=>annotate());
        item("原意与修改清单",()=>annotate(null,true));
        item("指定特写位置",()=>{tool="zoom";layout();update()});
        item(independent?"恢复联动取景":"分别定位两版",()=>{independent=!independent;if(!independent)reset();update()});
        item("收黑边 · 只改视图",trim);
        item("恢复完整画幅",reset);
        item("圈选修改区域",()=>chooseTool("box"));
        item("绘制运镜路径",()=>chooseTool("path"));
        if(s.drawings.some(d=>d.frame===frame))item("撤销本帧最后一笔",()=>undoDrawing(s));
        item(scope.title,toggleScope);
      }
      item("打开原看片器",watchOriginal);
      if(unstable)item("重试双路同步",()=>{unstable=false;mode="pair";seek(frame)});
      root.append(box);
      const x=clamp(e.clientX,8,innerWidth-box.offsetWidth-8),y=clamp(e.clientY,8,innerHeight-box.offsetHeight-8);
      Object.assign(box.style,{left:x+"px",top:y+"px",transformOrigin:(e.clientX-x)+"px "+(e.clientY-y)+"px"});
      box.querySelector("button").focus({preventScroll:true});
    }
    function undoDrawing(s){
      const i=s.drawings.findLastIndex(d=>d.frame===s.shown);if(i>=0)s.drawings.splice(i,1);draw(s);
    }
    function describe(s){
      const xy=p=>p.map(n=>Math.round(n*100)+"%").join(",");
      return s.drawings.filter(d=>d.frame===s.shown).map(d=>{
        const a=d.points[0],b=d.points.at(-1),x=b[0]-a[0],y=b[1]-a[1];
        if(d.kind==="box")return "画面区域 "+xy(a)+" 至 "+xy(b);
        const direction=Math.abs(x)>Math.abs(y)?(x<0?"向左":"向右"):(y<0?"向上":"向下");
        return "镜头"+direction+"移动，画面路径 "+xy(a)+" 经 "+xy(d.points[Math.floor(d.points.length/2)])+" 至 "+xy(b);
      }).join("。");
    }

    // Notes use the same optimistic token and record as the assistant.
    // A draft belongs to an exact job + frame, even when the drawer is closed.
    const draftKey=(s,n)=>s.job+"/"+n;
    const markKeys={M:"修改",G:"保留",R:"重拍意向",T:"节奏",C:"连续性"};
    async function readNotes(s){
      if(s.loading||!live()||!canWrite())return;
      s.loading=true;s.loaded=false;
      try{await s.store.load();s.loaded=true;s.problem=""}
      catch(e){s.problem=e.message}
      finally{
        s.loading=false;
        if(live()){drawPins();if(!panel.hidden)renderNotes()}
      }
    }
    async function write(s,mark,removeId,submittedKey){
      if(busy||!live()||!canWrite()||!s.loaded||!usable(s))return;
      if(mark&&(!mark.text.trim()||mark.text.length>420)){say("请填写 1 至 420 字。");return}
      busy=true;
      const field=panel.querySelector("textarea");
      if(field)field.disabled=true;
      try{
        const ok=await s.store.save(mark&&review.identified(mark),removeId);
        if(!live()||!ok)return;
        if(submittedKey&&mark.text===drafts.get(submittedKey))drafts.delete(submittedKey);
        say((removeId?"已删除此条":mark?"已保存批注":"已撤销本次标记")+" · "+sourceName(s));
      }catch(e){
        s.loaded=false;s.problem=e.message;say("未确认写入，请重新读取并核对。");
      }finally{
        busy=false;
        if(field)field.disabled=false;
        if(live()){drawPins();if(!panel.hidden)renderNotes()}
      }
    }
    function hideNotes(){
      if(panel.hidden)return;
      panel.hidden=true;panel.replaceChildren();
      if(panelOrigin?.isConnected)panelOrigin.focus({preventScroll:true});
      if(!root.contains(document.activeElement))track.focus({preventScroll:true});
      panelOrigin=null;
    }
    function noteAt(s,n,text){
      const time=n/s.clock.fps,hit=review.atTime(s.film,time);
      if(!hit||!s.exact||s.shown!==n||s.video.seeking||s.video.readyState<2)return null;
      return {job:s.job,shot:hit.shot,time,offset:time-hit.timeline_start,text};
    }
    async function annotate(key=null,list=false){
      if(holding||!live()||drag||!usable(active()))return;
      pause();sequence=false;tool="";layout();update();
      const token=serial,s=active(),n=frame;
      for(let i=0;i<80&&(busy||!s.exact||s.video.seeking||!s.loaded&&s.loading);i++){
        await new Promise(resolve=>setTimeout(resolve,24));
        if(!live()||token!==serial||playing||holding||active()!==s)return;
      }
      if(busy){say("正在核对保存结果，请稍后再试。");return}
      if(!noteAt(s,n,"")){say("显示帧或镜号尚未核实，暂停写入。");return}
      if(key&&s.loaded){
        const mark=review.capture(s.film,n/s.clock.fps,key);
        if(mark)await write(s,mark);
        return;
      }
      if(panel.hidden)panelOrigin=document.activeElement;
      panel.hidden=false;renderNotes();
      if(list)panel.querySelector(".sr-list")?.scrollIntoView({block:"nearest"});
      else panel.querySelector("textarea")?.focus({preventScroll:true});
    }
    function draftToChat(s,shot,text){
      if(!live()||!text||!window.ShotReviewDraft)return;
      if(!close())return;
      window.ShotReviewDraft(s.job,shot,text);
    }
    function renderNotes(){
      const s=active(),n=frame,mark=noteAt(s,n,"");
      if(!mark){hideNotes();return}
      const key=draftKey(s,n),items=s.store.notes();
      const header=group("sr-drawer-head",node("strong",sourceName(s)+" · 第 "+mark.shot+" 镜"),
        button("收起批注",hideNotes,"close",true));
      const label=node("p",code(n,s.clock.fps)+" · 第 "+n+" 帧 · "+mark.time.toFixed(3)+" 秒");
      const w=s.video.videoWidth,h=s.video.videoHeight;
      const latest=s.drawings.findLast(d=>d.frame===n);
      const [x,y]=latest?latest.points[0]:[s.view.x,s.view.y];
      const [u,v]=latest?latest.points.at(-1):[x,y];
      const cx=clamp((x+u)/2,.16,.84),cy=clamp((y+v)/2,.16,.84);
      const fullFrame=thumbnail(s,300,240),region=thumbnail(s,300,240,[(cx-.16)*w,(cy-.16)*h,.32*w,.32*h]);
      function figure(canvas,caption){
        const fig=node("figure");fig.append(canvas,node("figcaption",caption));return fig;
      }
      panel.replaceChildren(header,label,group("sr-pair",figure(fullFrame,"当前帧"),figure(region,"同帧局部 · 3.1×")));
      const field=node("textarea");field.rows=3;field.maxLength=420;field.placeholder="写下这版此刻的意见…";
      field.setAttribute("aria-label","批注文字");
      field.value=drafts.get(key)||"";field.oninput=()=>drafts.set(key,field.value);
      const ink=describe(s);
      if(ink){
        panel.append(node("small",ink+"。范围仅供定位，路径为指令预演。"),
          group("sr-row",button("转成文字",()=>{
            const value=[field.value,ink].filter(Boolean).join("\n");
            if(value.length>420)return say("文字过长，请精简。");
            field.value=value;drafts.set(key,value);field.focus();
          }),button("撤销最后一笔",()=>{undoDrawing(s);renderNotes()})));
      }
      const save=button("保存批注",()=>write(s,{...mark,text:field.value},undefined,key));
      save.className="sr-primary";save.disabled=!s.loaded||busy;
      const undo=button("撤销本次标记",()=>write(s,null));undo.disabled=!s.store.canUndo()||busy;
      const cancel=button("取消草稿",()=>{drafts.delete(key);field.value="";field.focus()});
      const quick=group("sr-row");
      for(const [k,t] of Object.entries(markKeys)){
        const b=button(k+" "+t,()=>annotate(k));b.disabled=!s.loaded||busy;quick.append(b);
      }
      panel.append(quick,field,group("sr-row",save,undo,cancel));
      each(a=>{
        if(a.problem)panel.append(node("p",sourceName(a)+" · "+a.problem),button("重新读取 "+a.letter,()=>readNotes(a)));
      });
      const changed=s.version.changed_indices?.includes(mark.shot);
      if(changed&&s.loaded){
        const lines=clauses(s.version.change_note),seen=assessment(items,mark.shot,lines);
        const section=node("details");section.open=true;
        section.append(node("summary","逐项核对原意 · 本镜有改动"));
        if(!lines.length)section.append(node("p","未找到原话，可在上方手动批注。"));
        for(const line of lines){
          const row=group("sr-row");
          for(const value of ["看到了","没看到","不确定"]){
            const b=button(value,()=>write(s,{...mark,text:"【原意·"+value+"】"+line}));
            pressed(b,seen.get(line)===value);b.disabled=busy;row.append(b);
          }
          section.append(node("p",line),row);
        }
        const filtered=value=>lines.filter(t=>seen.get(t)===value).join("，");
        const missed=filtered("没看到"),keep=filtered("看到了"),later=filtered("不确定");
        if(keep)section.append(node("p","保留 · "+keep));
        if(later)section.append(node("p","待复看 · "+later));
        if(missed&&window.ShotReviewDraft)section.append(button("只将未达到项填入修改草稿",()=>draftToChat(s,mark.shot,missed)));
        panel.append(section);
      }
      const list=group("sr-list");
      list.append(node("h3","修改清单"));
      const selectedText=[];
      let count=0;
      each(a=>{
        if(!usable(a))return;
        const notes=review.listed(a.film,a.store.notes());
        if(!notes.length)return;
        list.append(node("strong",sourceName(a)));count+=notes.length;
        for(const n of notes){
          const item=node("section"),stamp=code(frameAt(n.time,a.clock.fps),a.clock.fps);
          const link=button("第 "+n.shot+" 镜 · "+stamp+" · "+n.text,()=>locate(a,n));
          link.className="sr-locate";const pick=node("input");pick.type="checkbox";
          const unique=n.id&&a.store.notes().filter(t=>t.id===n.id).length===1;
          const ref=unique?a.job+"/"+n.id:n;
          pick.checked=selected.has(ref);
          pick.setAttribute("aria-label","选中导出 "+sourceName(a)+" "+stamp+" "+n.text);
          pick.onchange=()=>pick.checked?selected.add(ref):selected.delete(ref);
          selectedText.push({pick,text:sourceName(a)+" · 第 "+n.shot+" 镜 · "+stamp+" · "+n.text});
          const actions=group("sr-row");
          if(unique)actions.append(button("删除此条",()=>{
            if(!busy&&confirm("删除 "+sourceName(a)+" 第 "+n.shot+" 镜 "+stamp+" 的这一条批注？\n"+n.text))
              write(a,null,n.id);
          }));
          else actions.append(node("small","旧记录缺唯一编号，保留原条目"));
          if(n.text==="【看片标记】重拍"&&window.ShotReviewDraft)
            actions.append(button("预填修改要求",()=>draftToChat(a,n.shot,"仅修改本镜，")));
          if(/^【看片标记】(节奏|连续性)$/.test(n.text)&&a.version.active&&project.continuity?.job===a.job&&window.VECut){
            const left=Math.min(n.shot,a.clock.ranges.length-1);
            const toCut=(i,kind)=>{if(close())window.VECut.open(i,kind)};
            if(left>0)actions.append(button(n.text.endsWith("节奏")?"连线试剪":"检查接点",
              ()=>toCut(left,n.text.endsWith("节奏")?undefined:"visual")));
            if(n.text.endsWith("节奏"))actions.append(button("本镜滑移",()=>toCut(n.shot,"slip")));
          }
          item.append(group("sr-item",pick,link),actions);list.append(item);
        }
      });
      if(!count)list.append(node("p","尚无可核对的批注。"));
      else list.append(button("导出选中的文字",()=>{
        const lines=selectedText.filter(a=>a.pick.checked).map(a=>a.text);
        if(!lines.length)return say("请先勾选要导出的批注。");
        const a=node("a");a.download="看片批注.txt";
        a.href=URL.createObjectURL(new Blob([lines.join("\r\n")],{type:"text/plain;charset=utf-8"}));
        a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
      }));
      panel.append(list);
      if(document.activeElement===document.body||document.activeElement===dialog)header.lastChild.focus({preventScroll:true});
    }
    on(root,"pointerdown",e=>{if(menu&&!menu.box.contains(e.target))dismiss()}, {capture:true});
    on(dialog,"keydown",e=>{
      if(!live()||e.isComposing||e.keyCode===229||e.altKey||e.ctrlKey||e.metaKey)return;
      const k=e.key.toUpperCase(),t=e.target;
      if(menu){
        const buttons=Array.from(menu.box.querySelectorAll("button")),at=buttons.indexOf(document.activeElement);
        if(k==="ESCAPE"||k==="TAB"){e.preventDefault();dismiss(true)}
        else if(["ARROWUP","ARROWDOWN","HOME","END"].includes(k)){
          e.preventDefault();const n=buttons.length;
          buttons[k==="HOME"?0:k==="END"?n-1:(at+(k==="ARROWUP"?-1:1)+n)%n].focus();
        }
        return;
      }
      if(k==="ESCAPE"){
        e.preventDefault();e.stopPropagation();if(!panel.hidden)hideNotes();else if(tool)reset();
        else if(document.fullscreenElement)fullscreen();else close();return;
      }
      if((t===divider&&k.startsWith("ARROW"))||t.closest("textarea,select,input:not(.sr-scrub,.sr-divider),[contenteditable],[role=textbox]"))return;
      if(e.repeat&&!["ARROWLEFT","ARROWRIGHT"].includes(k))return;
      if(k==="Q")temporary(true);
      else if(k==="A"||k==="B")showTake(k);
      else if(k==="W")setMode("wipe");
      else if(k==="P")setMode("pair");
      else if(k==="N")annotate();
      else if(markKeys[k])annotate(k);
      else if(k==="F")fullscreen();
      else if(k==="L")repeat.click();
      else if(k==="Z")chooseTool("zoom");
      else if(k==="ARROWLEFT"||k==="ARROWRIGHT")step(k==="ARROWLEFT"?-1:1);
      else if(k===" "&&!t.closest("button,summary"))toggle();
      else if(k==="CONTEXTMENU"||(k==="F10"&&e.shiftKey)){
        const b=t.getBoundingClientRect();context({clientX:b.left,clientY:b.bottom},menuSide(t.dataset.side,which));
      }else return;
      e.preventDefault();e.stopPropagation();
    });
    on(window,"keyup",e=>{if(e.key.toUpperCase()==="Q")temporary(false)});
    hold.onpointerdown=e=>{hold.setPointerCapture(e.pointerId);temporary(true)};
    hold.onpointerup=hold.onpointercancel=hold.onlostpointercapture=()=>temporary(false);
    on(window,"blur",()=>{temporary(false);dismiss();clearTimeout(longPress);pause()});
    on(window,"resize",()=>dismiss());
    on(document,"visibilitychange",()=>{if(document.hidden){temporary(false);pause()}});
    on(dialog,"cancel",e=>{e.preventDefault();if(menu)dismiss(true);else if(!panel.hidden)hideNotes();else close()});
    on(window,"pagehide",()=>close(true));
    return true;
  }
  function label(job){
    const [a,b]=pair(project,job);
    return b?(a?"单镜对照":"单镜审阅"):"";
  }
  window.ShotReview=Object.freeze({open,close,refresh,label});
})();
