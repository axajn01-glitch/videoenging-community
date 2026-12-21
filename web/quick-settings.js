// Composer controls use the same guarded settings transaction as the advanced desk.
(() => {
  "use strict";
  const ratios = ["1:1", "9:16", "16:9", "3:4", "4:3", "3:2", "2:3", "4:5", "5:4", "21:9"];
  const sizes = {"3:4":[480,640], "4:3":[640,480]};
  // Match the isolated framing samples. Never add preview sizes to the production allowlist.
  const sampleSizes = {"1:1":[480,480], "9:16":[576,1024], "16:9":[1024,576]};
  const sounds = ["环境声", "旁白", "无声"];
  const direction = value => value === "横屏" ? "4:3" : "3:4";
  const options = {aspect_ratio:["横屏","竖屏"], sound:sounds};
  const fallback = {aspect_ratio:"竖屏", sound:"环境声"};
  const pixelText = size => size.join("×");
  function effective(prefs, key, scope="project") {
    return (scope === "project" && prefs.project[key]) || prefs.defaults[key] || fallback[key];
  }
  function source(prefs, key, scope="project") {
    return scope === "project" && prefs.project[key] ? "本片指定" : prefs.defaults[key] ? "个人默认" : "系统预设";
  }
  function reference(p) {
    if (!/^[\w-]+$/.test(p.id)) return null;
    const path = "/api/projects/" + p.id + "/assets/";
    const found = (p.messages || []).findLast(m => {
      const payload = m.payload;
      return m.kind === "reference" && typeof payload?.url === "string" &&
        payload.url.startsWith(path) && /^[\w-]+$/.test(payload.url.slice(path.length)) &&
        (!Object.hasOwn(p,"reference_id") || (p.reference_id && p.reference_id === payload.id &&
          payload.url === path + p.reference_id));
    });
    return found?.payload.url || null;
  }
  function routes(caps) {
    const valid = (Array.isArray(caps.models) ? caps.models : []).filter(m => m && m.available === true &&
      [m.task,m.label,m.id].every(v => typeof v === "string" && v.trim()));
    const video = valid.filter(m => m.task === caps.task && ["粗剪","单镜预览"].includes(m.task) &&
      m.selectable === true && valid.filter(item => item.task === m.task && item.id === m.id).length === 1);
    return {video, fixed:valid.filter(m => m.selectable === false && m.selected === true)};
  }
  // Construct a one-field delta. A preview value can never turn into a setting.
  function delta(snapshot, key, draft) {
    if (!draft || draft.preview || !snapshot?.prefs || snapshot.token !== draft.token) return null;
    const {prefs,caps} = snapshot;
    const body = {project:{}, defaults:{}, muted:[...prefs.muted], forget:[], models:{}};
    const {scope,value} = draft;
    if (key === "models") {
      if (scope !== "project" || !routes(caps).video.some(m => !m.selected && m.id === value)) return null;
      body.models[caps.task] = value;
    } else {
      if (!Object.hasOwn(options,key) || !["project","defaults"].includes(scope) ||
          (value !== "" && !options[key].includes(value)) || (prefs[scope][key] || "") === value) return null;
      body[scope][key] = value;
    }
    return body;
  }
  function placement(rect, width, height, viewport) {
    const left = viewport.offsetLeft || 0, top = viewport.offsetTop || 0;
    const right = left + viewport.width, bottom = top + viewport.height;
    const above = rect.top - top - 16, below = bottom - rect.bottom - 16;
    const up = height <= above || (height > below && above >= below);
    const overlay = Math.max(above,below) < Math.min(280,height);
    const maxHeight = Math.max(0, overlay ? viewport.height - 16 : up ? above : below);
    return {
      x:Math.max(left + 8, Math.min(right - width - 8, rect.left + rect.width / 2 - width / 2)),
      y:overlay ? top + (viewport.height - Math.min(height,maxHeight)) / 2 :
        up ? rect.top - 8 - Math.min(height,maxHeight) : rect.bottom + 8,
      maxHeight
    };
  }
  // media.py prepares uploaded frames with EXIF orientation and centered ImageOps.pad.
  // Browser naturalWidth/Height already include the image orientation.
  function padding(w,h,width,height) {
    if (![w,h,width,height].every(n => Number.isSafeInteger(n) && n > 0)) return null;
    const scale = Math.min(width/w,height/h);
    const evenRound = n => n % 1 === .5 ? Math.round(n / 2) * 2 : Math.round(n);
    const cw = Math.max(1,evenRound(w*scale)), ch = Math.max(1,evenRound(h*scale));
    const left = evenRound((width-cw)/2), top = evenRound((height-ch)/2);
    return {left,top,w:cw,h:ch,right:width-left-cw,bottom:height-top-ch};
  }
  if (typeof module === "object" && module.exports) {
    module.exports = {ratios,sizes,direction,reference,routes,effective,source,delta,padding,placement};
    return;
  }

  const mode = node("button","插入开头","chip");
  mode.type = "button";
  mode.id = "quick-mode";
  el("ve-assist").before(mode);
  const anchors = {mode, models:el("ve-models"), reference:el("attach"),
    aspect_ratio:el("aspect"), sound:el("sound")};
  const titles = {mode:"插入开头", models:"本地模型", reference:"参考图", aspect_ratio:"画幅规格", sound:"声音"};
  const toolbar = anchors.aspect_ratio.parentElement;
  // Keep keyboard order in sync with the visible controls.
  if (toolbar) for (const id of ["attach","aspect","sound","ve-models","quick-mode","ve-assist","direct","send"])
    toolbar.append(el(id));
  const staged = new Map();
  let panel = null, identity = "", currentModel = "";
  const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  let leaving = null;
  function clearExit() {
    if (!leaving) return;
    const s = leaving;
    leaving = null;
    s.root.remove();
    s.motion.cancel();
  }
  reduced?.addEventListener?.("change",e => {
    if (!e.matches) return;
    panel?.motion?.cancel();
    clearExit();
  });
  function timing(kind,curve) {
    return {
      duration:window.VEMotion?.ms(kind) ?? {pop:180,morph:220,out:120}[kind],
      easing:window.VEMotion?.ease(curve) ?? {ease:"ease-out",shift:"ease-in-out",exit:"ease-in"}[curve]
    };
  }
  function folded(dock) {
    const offset = dock === "above" ? 6 : dock === "below" ? -6 : 0;
    return {transform:"translate(0px,"+offset+"px) scale(.94,.91)",opacity:0};
  }
  function context(p) {
    return p && canUseDesk() && p.id === project.id ?
      JSON.stringify([user,switching,termsVersion,p.id,veBasis(p),p.reference_id]) : "";
  }
  function live(s) {
    return s === panel && s.context === context(project) && !s.abort.signal.aborted;
  }
  function close(focus=true,force=false,reuse=false) {
    if (force || reuse) clearExit();
    const s = panel;
    if (!s) return;
    // The server might commit after an aborted write. Wait for the receipt unless
    // the entire user/project context is going away.
    if (s.saving && !force) {s.keepFocus = false; return;}
    panel = null;
    s.abort.abort();
    s.resize.disconnect();
    const exit = !force && !reuse && !window.VEAppearance?.reduced() && !reduced?.matches && s.root.animate;
    const current = exit && s.motion?.playState === "running" && window.getComputedStyle(s.root);
    const start = current ? {transform:current.transform,opacity:current.opacity} : {transform:"none",opacity:1};
    s.motion?.cancel();
    if (reuse) s.root.replaceChildren();
    else if (!exit) s.root.remove();
    else {
      // Close the dialog immediately for input and focus. Its last frame may
      // remain visible until the exit finishes, or until the next open/reset.
      s.root.inert = true;
      s.root.removeAttribute("id");
      delete s.root.dataset.cover;
      leaving = s;
      s.motion = s.root.animate([start,folded(s.root.dataset.dock)],{...timing("out","exit"),fill:"forwards"});
      s.motion.onfinish = s.motion.oncancel = () => {
        if (leaving !== s) return;
        leaving = null;
        s.root.remove();
      };
    }
    s.anchor.setAttribute("aria-expanded","false");
    s.anchor.removeAttribute?.("aria-controls");
    if (focus && !s.anchor.disabled) s.anchor.focus({preventScroll:true});
  }
  // Show the current project's acknowledged reference only. A refresh during
  // polling must not start another decode or request for the same attachment.
  let thumb = null, thumbUrl = null;
  function thumbnail(url) {
    if (thumbUrl === url) return;
    thumb?.remove();
    thumb = null;
    thumbUrl = url;
    if (!url) return;
    const img = node("img",undefined,"qs-thumb");
    img.alt = "";
    img.decoding = "async";
    img.onload = () => { if (thumb === img && thumbUrl === url) anchors.reference.prepend(img); };
    thumb = img;
    img.src = url;
  }
  function reset() {
    close(false,true);
    thumbnail(null);
    identity = currentModel = "";
    staged.clear();
    for (const [key,anchor] of Object.entries(anchors)) {
      delete anchor.dataset.quickDraft;
      anchor.title = titles[key];
      anchor.setAttribute("aria-label",titles[key]);
    }
    anchors.models.textContent = "本地模型";
    el("aspect-label").textContent = "画幅";
    el("sound-label").textContent = "声音";
  }
  function refresh(p) {
    const id = context(p);
    if (id !== identity || !id) reset();
    if (!id) return;
    identity = id;
    thumbnail(reference(p));
    // Only an acknowledged setting may replace the primary label.
    const ratio = direction(p.preferences?.effective?.aspect_ratio);
    el("aspect-label").textContent = ratio;
    el("sound-label").textContent = p.preferences?.effective?.sound || "环境声";
    anchors.models.replaceChildren(node("span",currentModel || "本地模型"));
    for (const key of ["aspect_ratio","models","sound"]) {
      const anchor = anchors[key], d = staged.get(key);
      const pending = d && (d.preview || (key === "aspect_ratio" ? direction(d.effective) : d.label || d.effective));
      const text = d ? pending + (d.preview ? " 仅预览" : d.scope === "defaults" ? " 待设为默认" : " 待应用") : "";
      if (text) anchor.dataset.quickDraft = text;
      else delete anchor.dataset.quickDraft;
      const applied = key === "aspect_ratio" ? ratio+" "+pixelText(sizes[ratio]) :
        key === "sound" ? el("sound-label").textContent : currentModel;
      const summary = [titles[key],applied && "当前 "+applied,text].filter(Boolean).join(" · ");
      anchor.title = summary;
      anchor.setAttribute("aria-label",summary);
    }
    mode.disabled = !canUseDesk();
  }
  function button(s, name, label, fn, selected) {
    const b = node("button",label);
    b.type = "button";
    b.dataset.quick = name;
    if (selected !== undefined) b.setAttribute("aria-pressed",String(selected));
    b.disabled = s.saving;
    b.onclick = () => {
      if (live(s) && !b.disabled && !s.saving && s.root.contains(b)) fn();
    };
    return b;
  }
  function row(...children) {
    const group = node("div",undefined,"qs-row");
    group.append(...children);
    return group;
  }
  const note = text => node("p",text,"qs-hint");
  function displayedBox(s) {
    // A fast local response can land mid-transition. Continue from what is
    // visible, not the destination of an animation that hasn't finished.
    if (s?.motion?.playState !== "running") return s?.box;
    const {left:x,top:y,width:w,height:h} = s.root.getBoundingClientRect();
    return {x,y,w,h,opacity:window.getComputedStyle(s.root).opacity};
  }
  function position(s,animate=false,prev=s.box) {
    if (!live(s)) return;
    const viewport = window.visualViewport || {width:innerWidth,height:innerHeight};
    const style = s.root.style;
    const width = {aspect_ratio:370,models:370,mode:296,sound:334,reference:318}[s.key];
    style.width = Math.max(0,Math.min(width,viewport.width - 16)) + "px";
    const height = s.header.offsetHeight + s.body.scrollHeight + s.foot.offsetHeight + 2;
    const rect = s.anchor.getBoundingClientRect();
    const place = placement(rect,s.root.offsetWidth,height,viewport);
    Object.assign(style,{left:place.x+"px", top:place.y+"px",maxHeight:place.maxHeight+"px"});
    // A clamped panel may no longer be centered on the trigger. Pin the
    // animation to the trigger's actual projection on its nearest edge.
    const target = s.box;
    const box = s.box = {...place,w:s.root.offsetWidth,h:s.root.offsetHeight};
    const dock = box.y + box.h <= rect.top ? "above" : box.y >= rect.bottom ? "below" : "center";
    const x = Math.max(0,Math.min(box.w,rect.left+rect.width/2-box.x));
    const y = dock === "above" ? box.h : dock === "below" ? 0 : box.h/2;
    style.transformOrigin = x+"px "+y+"px";
    s.root.dataset.dock = dock;
    const title = document.querySelector(".is-home #empty h1:not([hidden])")?.getBoundingClientRect();
    if (title && title.width && title.bottom>box.y && title.top<box.y+box.h &&
        title.right>box.x && title.left<box.x+box.w) s.root.dataset.cover = "";
    else delete s.root.dataset.cover;
    if (!animate || !box.h || !box.w || !s.root.animate || window.VEAppearance?.reduced() || reduced?.matches) return;
    // An unchanged destination needs no new animation even when the panel
    // is still travelling there as a read resolves.
    if (target && Math.max(Math.abs(target.x-box.x),Math.abs(target.y-box.y),
        Math.abs(target.w-box.w),Math.abs(target.h-box.h)) < 2) return;
    const moving = prev?.w && prev?.h;
    // FLIP the shared shell, including when the preview tier expands. Avoid
    // moving controls across the composer if the sheet has to flip sides.
    const from = moving && Math.abs(prev.y+prev.h/2-box.y-box.h/2) < Math.max(prev.h,box.h)*.72;
    let start = folded(dock);
    if (from) {
      const sx = prev.w/box.w, sy = Math.max(.75,Math.min(1.25,prev.h/box.h));
      const tx = prev.x-box.x+x*(sx-1), ty = prev.y-box.y+y*(prev.h/box.h-1);
      start = {transform:"translate("+tx+"px,"+ty+"px) scale("+sx+","+sy+")",opacity:prev.opacity ?? 1};
    }
    s.motion?.cancel();
    s.motion = s.root.animate([start,{transform:"none",opacity:1}],
      from ? timing("morph","shift") : timing("pop","ease"));
  }
  function focusItem(s,key,prev) {
    position(s,true,prev);
    const buttons = [...s.root.querySelectorAll("button")];
    const found = buttons.find(b => b.dataset.quick === key && !b.disabled);
    if (found) {
      found.focus({preventScroll:true});
      const rect = found.getBoundingClientRect(), parent = s.body.getBoundingClientRect();
      if (s.body.contains(found) && (rect.top < parent.top || rect.bottom > parent.bottom))
        found.scrollIntoView({block:"nearest"});
    }
  }
  function commitChoice(s, values, key) {
    const prior = selectedRect(s,key);
    const draft = {token:s.data.token,scope:s.scope,...values};
    if (draft.preview || delta(s.data,s.key,draft)) staged.set(s.key,draft);
    else staged.delete(s.key);
    s.notice = "";
    refresh(project);
    paint(s,key);
    glide(s,key,prior);
  }
  // Only move a single selection outline inside its own row. Reflow and
  // changing tiers must not send a highlight through unrelated controls.
  function selectedRect(s,key) {
    const group = key.split("-")[0];
    const selected = [...s.body.querySelectorAll("button")].find(b =>
      b.dataset.quick?.split("-")[0] === group && b.getAttribute?.("aria-pressed") === "true");
    if (!selected || key === selected.dataset.quick) return null;
    return {x:selected.offsetLeft,y:selected.offsetTop,w:selected.offsetWidth};
  }
  function glide(s,key,prior) {
    if (!prior?.w) return;
    const next = [...s.body.querySelectorAll("button")].find(b => b.dataset.quick === key);
    if (!next?.offsetWidth || next.offsetTop !== prior.y || next.offsetLeft === prior.x) return;
    next.style.setProperty("--qs-from-x",prior.x-next.offsetLeft+"px");
    next.style.setProperty("--qs-from-w",String(prior.w/next.offsetWidth));
    next.classList.add("qs-glide");
  }
  function loadReference(s) {
    const url = reference(project);
    if (!url) return;
    const img = node("img");
    img.alt = "本片参考图";
    img.onload = img.onerror = () => {
      if (live(s)) {
        s.loaded = !!img.naturalWidth;
        s.preview?.();
        position(s);
      }
    };
    s.image = img;
    img.src = url;
  }
  function framePreview(s, ratio, size) {
    const info = node("div",undefined,"qs-preview");
    const caption = note("");
    const frame = node("div",undefined,"qs-frame");
    const auto = ratio === "自适应";
    const details = node("div",undefined,"qs-fit");
    info.append(details);
    s.preview = () => {
      details.replaceChildren(caption);
      info.replaceChildren(details);
      if (auto) s.pixels.textContent = "依据参考图 · 仅预览";
      if (!s.image) {
        if (!auto) {info.hidden = true; return;}
        caption.textContent = auto ? "暂无参考图，无法推断比例。" : "尚未添加参考图，无法预估留边。";
        return;
      }
      const img = s.image, w = img.naturalWidth, h = img.naturalHeight;
      if (!w || !h) {
        caption.textContent = s.loaded === false ? "无法读取参考图，原设置不变。" : "读取本机图片中…";
        return;
      }
      const target = auto ? veFormatGeometry(w,h,ratio,1024)?.target : null;
      if (auto && !target) {caption.textContent = "参考图尺寸不可用。"; return;}
      const [W,H] = auto ? [target.width,target.height] : size;
      if (auto) s.pixels.textContent = pixelText([W,H]) + " · 仅预览";
      const k = Math.min(108/W,76/H);
      frame.style.width = W*k + "px";
      frame.style.height = H*k + "px";
      frame.replaceChildren(img);
      info.prepend(frame);
      const {left,right,top,bottom} = padding(w,h,W,H);
      const pad = left || right ? "左右留边 " + left + " / " + right + " px" :
        top || bottom ? "上下留边 " + top + " / " + bottom + " px" : "无留边";
      const dims = w + "×" + h + " → " + W + "×" + H + " · ";
      const fit = (auto ? "依据原图比例，长边 1024，短边取偶数。" : "") + "整图适配，" + pad;
      img.style.objectFit = "contain";
      caption.textContent = dims + fit;
      // A crop is only a local visual comparison; it never changes a draft or its payload.
      if (!auto && !sizes[ratio] && (left || right || top || bottom)) {
        const loss = veParamCrop(w,h,W,H).loss;
        const compare = button(s,"compare-fit","试裁切",() => {
          const crop = img.style.objectFit !== "cover";
          img.style.objectFit = crop ? "cover" : "contain";
          caption.textContent = dims + (crop ? "居中裁切约 " + loss + "% 面积，仅试构图。" : fit);
          compare.textContent = crop ? "还原整图" : "试裁切";
          position(s);
        });
        details.append(compare);
      }
    };
    s.body.append(info);
    s.preview();
  }
  function dimensions(s, selected) {
    const {caps,prefs} = s.data;
    const choice = selected?.preview || direction(selected?.effective || effective(prefs,s.key,s.scope));
    const preview = !sizes[choice];
    const target = preview && !sampleSizes[choice] ? veFormatGeometry(0,0,choice,1024)?.target : null;
    const size = sizes[choice] || sampleSizes[choice] || (target && [target.width,target.height]);
    const saved = sizes[direction(effective(prefs,s.key))];
    s.pixels = node("strong",size ? pixelText(size) + (preview ? " · 仅预览" : "") : "依据参考图");
    s.body.append(row(node("span",preview ? "试构图 · 仅预览" : "可制作画幅"),s.pixels));
    const grid = node("div",undefined,"qs-ratios");
    grid.setAttribute("role","group");
    grid.setAttribute("aria-label","可制作画幅");
    const make = value => {
      const supported = !!sizes[value], key = "ratio-" + value;
      const b = button(s,key,undefined,() => commitChoice(s,supported ?
        {value:value === "4:3" ? "横屏" : "竖屏",effective:value === "4:3" ? "横屏" : "竖屏"} :
        {preview:value},key),choice === value);
      b.setAttribute("aria-label",value + (supported ? " · " + pixelText(sizes[value]) : " · 仅预览"));
      if (value !== "自适应") {
        const [w,h] = value.split(":").map(Number), rect = node("i");
        const scale = 22/Math.max(w,h);
        Object.assign(rect.style,{width:w*scale+"px",height:h*scale+"px"});
        rect.setAttribute("aria-hidden","true");
        b.append(rect);
      }
      b.append(node("span",value),node("small",supported ? "可制作" : "仅预览"));
      return b;
    };
    grid.classList.add("qs-production");
    grid.append(...Object.keys(sizes).map(make));
    s.body.append(grid);
    const auto = make("自适应");
    auto.className = "qs-auto";
    if (preview) s.expanded = true;
    const trial = node("div",undefined,"qs-ratios qs-samples");
    trial.append(...ratios.filter(r => !sizes[r]).map(make));
    trial.id = "qs-samples";
    auto.id = "qs-auto";
    trial.setAttribute("role","group");
    trial.setAttribute("aria-label","仅预览构图");
    const toggle = button(s,"trial","试构图",() => {
      const prev = displayedBox(s);
      s.expanded = !s.expanded;
      displayTrial();
      position(s,true,prev);
      if (s.expanded) trial.scrollIntoView({block:"nearest"});
    });
    const hint = node("span");
    toggle.className = "qs-toggle";
    toggle.setAttribute("aria-controls",trial.id+" "+auto.id);
    toggle.append(hint);
    function displayTrial() {
      trial.hidden = auto.hidden = !s.expanded;
      toggle.setAttribute("aria-expanded",String(!!s.expanded));
      hint.textContent = "其他比例 · 仅预览 " + (s.expanded ? "⌃" : "⌄");
    }
    displayTrial();
    s.body.append(toggle,trial,auto);
    framePreview(s,choice,size);
    const duration = Number.isFinite(caps.seconds) && caps.seconds > 0 ? caps.seconds + " 秒" : "时长待定";
    s.body.append(row(node("span",caps.task || "粗剪"),node("span",duration + " · 单次 1 版")));
    if (preview)
      s.body.append(note("仅预览构图。制作仍按 " + pixelText(saved) + "，不改变原图。重拍沿用来源版规格。"));
    else
      s.body.append(note("只影响新建粗剪。重拍沿用来源版规格。"));
  }
  function soundChoices(s,draft) {
    const chosen = draft?.effective || effective(s.data.prefs,s.key,s.scope);
    const choices = sounds.map(name => button(s,"sound-"+name,name,() =>
      commitChoice(s,{value:name,effective:name},"sound-"+name),chosen === name));
    s.body.append(row(...choices));
    if (chosen === "旁白") s.body.append(note(s.data.caps.narration?.message || "先准备旁白词并核对本机中文语音。"));
  }
  function models(s,draft) {
    const caps = s.data.caps;
    const {video,fixed} = routes(caps);
    const group = node("div",undefined,"qs-models");
    for (const {id,label,selected} of video) {
      const key = "model-" + id;
      group.append(button(s,key,label,() => commitChoice(s,{value:id,label},key),
        draft ? draft.value === id : !!selected));
    }
    s.body.append(row(node("span",caps.task || "粗剪"),node("small","用于本片新拍摄")),group);
    if (!video.length) s.body.append(note("没有已核实的本地视频模型，保留原工作流。"));
    // Use the same live readings and matching history as the advanced desk.
    // Never infer a model's minimum VRAM from a whole-card measurement.
    const free = caps.available_mb, total = caps.total_mb;
    const sampled = Number.isFinite(free) && Number.isFinite(total) && free>=0 && total>=free && total>0;
    if (caps.device || sampled) {
      const hardware = row();
      hardware.classList.add("qs-hardware");
      if (caps.device) hardware.append(node("span",caps.device));
      if (sampled) hardware.append(node("span","打开时可用显存 "+free+" / "+total+" MiB"));
      s.body.append(hardware);
    }
    const id = draft?.value || video.find(m => m.selected)?.id;
    const size = sizes[direction(effective(s.data.prefs,"aspect_ratio"))];
    const estimate = id && typeof veParamEstimate === "function" && veParamEstimate(caps,id,...size);
    if (estimate?.peak) {
      s.body.append(note("同规格 "+estimate.n+" 次记录 · 整卡显存峰值 "+estimate.peak+" MiB，含其他程序。"));
      if (sampled && estimate.rise>free)
        s.body.append(node("p","同规格任务的显存增量曾超过当前余量。","qs-warning"));
    }
    for (const m of fixed) s.body.append(row(node("span",m.task+" · 固定"),node("span",m.label)));
    if (caps.notice) s.body.append(note(caps.notice));
  }
  function paint(s,key) {
    if (!live(s)) return;
    const {prefs} = s.data, d = staged.get(s.key);
    const prev = displayedBox(s);
    const previousScroll = s.body.scrollTop;
    s.body.replaceChildren();
    s.foot.replaceChildren();
    if (s.key === "models") models(s,d);
    else {
      const choices = ["project","defaults"].map((scope,i) => button(s,scope,i?"个人默认":"本片",() => {
        if (scope === s.scope) return;
        if (d && !window.confirm("切换设置范围会放弃此项未应用的草稿，继续吗？")) return;
        staged.delete(s.key);
        s.scope = scope;
        refresh(project);
        paint(s,scope);
      },s.scope === scope));
      const personal = s.scope === "defaults";
      const inherit = personal ? "系统预设" : "跟随默认";
      const base = personal ? fallback[s.key] : effective(prefs,s.key,"defaults");
      const resetValue = button(s,"inherit",inherit,() => commitChoice(s,{value:"",effective:base},"inherit"),
        !(d ? d.value || d.preview : prefs[s.scope][s.key]));
      const scopes = row(...choices,resetValue);
      scopes.classList.add("qs-scopes");
      s.body.append(scopes);
      if (s.key === "aspect_ratio") dimensions(s,d);
      else soundChoices(s,d);
      const label = value => s.key === "aspect_ratio" ? direction(value) : value;
      const actual = label(effective(prefs,s.key,s.scope));
      const hint = personal && prefs.project[s.key] ? " · 本片仍用 " + label(prefs.project[s.key]) : "";
      s.body.append(note("当前 " + actual + " · " + source(prefs,s.key,s.scope) + hint));
    }
    const advanced = button(s,"advanced","高级设置",() => {
      close(false);
      openPreferences(s.key);
    });
    advanced.className = "qs-link";
    const cancel = button(s,"cancel","取消",() => {
      staged.delete(s.key);
      close();
      refresh(project);
    });
    const ok = button(s,"apply",s.saving ? "保存中…" : s.scope === "project" ? "应用本片" : "应用默认",() => save(s));
    ok.className = "qs-apply";
    ok.disabled = s.saving || !canWrite() || !delta(s.data,s.key,d);
    if (d) {
      cancel.textContent = d.preview ? "退出预览" : "放弃草稿";
      if (d.preview) ok.textContent = "仅供预览";
      else if (!s.saving && s.key === "aspect_ratio")
        ok.textContent = (s.scope === "project" ? "应用本片 " : "应用默认 ") + direction(d.effective);
    }
    s.foot.append(advanced,cancel,ok);
    s.noticeBox.textContent = s.notice || (!canWrite() ? "任务处理中，仅可预览。" : "");
    s.body.scrollTop = previousScroll;
    focusItem(s,key,prev);
  }
  function ready(s,data) {
    return data?.token && data.prefs?.project && data.prefs.defaults && Array.isArray(data.prefs.muted) &&
      data.caps && JSON.stringify(data.basis) === s.baseline;
  }
  async function save(s) {
    const payload = delta(s.data,s.key,staged.get(s.key));
    if (!live(s) || s.saving || !canWrite() || !payload) return;
    s.saving = true;
    paint(s);
    try {
      const reply = await api(s.endpoint,"POST",{action:"settings",token:s.data.token,payload},s.abort.signal);
      if (!live(s)) return;
      if (!ready(s,reply) || reply.job !== s.data.job) throw Error("项目有变，请重新打开核对。");
      staged.delete(s.key);
      // Rebase the other, independent, field drafts only on our own acknowledgement.
      for (const [key,other] of staged) {
        const next = {...other,token:reply.token};
        if (other.token === s.data.token && (other.preview || delta(reply,key,next))) staged.set(key,next);
        else staged.delete(key);
      }
      currentModel = routes(reply.caps).video.find(m => m.selected)?.label || "";
      project.preferences = reply.prefs;
      project.suggestion = null;
      s.saving = false;
      close(s.keepFocus !== false);
      updateWorkbench(project);
      refresh(project);
    } catch (e) {
      if (!live(s)) return;
      s.saving = false;
      s.notice = e instanceof TypeError ? "未收到保存回执，请重新打开核对。" : e.message;
      paint(s,s.keepFocus === false ? undefined : "cancel");
    }
  }
  function modeCards(s) {
    const names = {story:"构思故事",shots:"拆解分镜",frame:"设计首帧"};
    const cards = node("div",undefined,"qs-models");
    for (const [id,label] of Object.entries(names)) {
      const starter = document.querySelector('[data-outline="'+id+'"]');
      if (!starter) continue;
      const b = button(s,id,label,() => {
        close(false);
        starter.click();
      });
      if (typeof glyph === "function") b.prepend(glyph({story:"spark",shots:"clap",frame:"focus"}[id]));
      b.append(node("span","↗"));
      cards.append(b);
    }
    s.body.append(cards,note("在光标处插入开头，原文保留。编辑后由你发送。"));
  }
  function attachment(s) {
    if (s.image) s.body.append(s.image);
    else s.body.append(note("暂无参考图。支持 PNG、JPEG 和 WebP。"));
    const upload = button(s,"upload",s.image ? "选择新参考图" : "选择本机图片",() => {
      if (!canWrite()) return;
      close();
      el("file").click();
    });
    upload.disabled = !canWrite();
    upload.className = "qs-auto";
    s.body.append(upload,note("选定一张图片后保存到本片，已有影片不变。"));
  }
  async function open(key) {
    if (!canUseDesk() || anchors[key].disabled || panel?.saving || document.querySelector("dialog[open]")) return;
    if (panel?.key === key) return close();
    refresh(project);
    if (!identity) return;
    const previous = panel;
    const box = displayedBox(previous);
    close(false,false,true);
    const s = panel = {
      key,context:identity,anchor:anchors[key],abort:new AbortController(),
      endpoint:"projects/"+encodeURIComponent(project.id)+"/assist",baseline:veBasis(project),
      root:previous?.root || node("section",undefined,"qs"),box,
      header:node("header"),body:node("div",undefined,"qs-body"),
      foot:node("footer"),noticeBox:node("p",undefined,"qs-notice"),
      scope:"project",saving:false,resize:new ResizeObserver(() => position(s))
    };
    s.anchor.setAttribute("aria-expanded","true");
    s.root.setAttribute("role","dialog");
    s.root.setAttribute("aria-label",titles[key]);
    s.root.dataset.control = key;
    s.root.id = "quick-settings";
    s.anchor.setAttribute("aria-controls",s.root.id);
    s.root.tabIndex = -1;
    s.noticeBox.setAttribute("role","status");
    const dismiss = button(s,"close","×",() => close());
    dismiss.setAttribute("aria-label","收起"+titles[key]);
    s.header.append(node("strong",titles[key]),dismiss,s.noticeBox);
    s.root.append(s.header,s.body,s.foot);
    if (!previous) document.body.append(s.root);
    s.root.scrollTop = 0;
    s.resize.observe(s.root);
    s.resize.observe(s.anchor);
    s.resize.observe(el("composer"));
    const reposition = () => position(s), opts = {passive:true,signal:s.abort.signal};
    el("composer").addEventListener("transitionend",reposition,opts);
    window.addEventListener("resize",reposition,opts);
    window.visualViewport?.addEventListener("resize",reposition,opts);
    window.visualViewport?.addEventListener("scroll",reposition,opts);
    window.addEventListener("scroll",e => {if (!s.root.contains(e.target)) reposition();},{...opts,capture:true});
    if (key === "aspect_ratio" || key === "reference") loadReference(s);
    if (key === "mode") modeCards(s);
    else if (key === "reference") attachment(s);
    else {
      const waiting = note("正在读取本机配置…");
      waiting.classList.add("qs-waiting");
      waiting.setAttribute("role","status");
      s.body.append(waiting);
    }
    position(s,true);
    s.root.focus({preventScroll:true});
    if (key === "reference" || key === "mode") return;
    try {
      const data = await api(s.endpoint,"POST",{action:"read"},s.abort.signal);
      if (!live(s)) return;
      if (!ready(s,data)) throw Error("项目记录已变化，请刷新后重试。");
      s.data = data;
      project.preferences = data.prefs;
      for (const [name,d] of staged) if (d.token !== data.token) {
        staged.delete(name);
        s.notice = "设置已变化，请按当前记录重新选择。";
      }
      s.scope = staged.get(key)?.scope || "project";
      currentModel = routes(data.caps).video.find(m => m.selected)?.label || "";
      refresh(project);
      paint(s);
    } catch (e) {
      if (!live(s)) return;
      s.body.replaceChildren(note(e instanceof TypeError ? "无法连接本机服务。" : e.message));
      s.foot.append(button(s,"retry","刷新项目",() => {close();poll(true);}));
      position(s);
    }
  }

  for (const [key,anchor] of Object.entries(anchors)) {
    anchor.setAttribute("aria-haspopup","dialog");
    anchor.setAttribute("aria-expanded","false");
    anchor.addEventListener("click",e => {
      e.preventDefault();
      e.stopImmediatePropagation();
      open(key);
    },true);
  }
  function inToolbar(target) {
    return Object.values(anchors).some(anchor => !anchor.disabled && anchor.contains(target));
  }
  document.addEventListener("pointerdown",e => {
    if (!panel || panel.root.contains(e.target) || inToolbar(e.target)) return;
    close(!e.target.closest("button,a,input,textarea,select,[contenteditable]"));
  },true);
  document.addEventListener("focusin",e => {
    if (panel && !panel.root.contains(e.target) && !inToolbar(e.target)) close(false);
  },true);
  document.addEventListener("keydown",e => {
    const s = panel;
    if (!s || e.isComposing || e.keyCode === 229 || document.querySelector("dialog[open]")) return;
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopImmediatePropagation();
      close();
    }
    if (s.body.contains(e.target) && ["ArrowRight","ArrowLeft","ArrowUp","ArrowDown","Home","End"].includes(e.key)) {
      const group = e.target.closest(".qs-ratios,.qs-row,.qs-models");
      if (!group) return;
      const buttons = [...group.querySelectorAll("button:not(:disabled)")];
      const at = buttons.indexOf(e.target);
      if (at < 0) return;
      const columns = group.classList.contains("qs-ratios") ?
        getComputedStyle(group).gridTemplateColumns.split(" ").length : 1;
      const change = {ArrowRight:1, ArrowLeft:-1, ArrowDown:columns, ArrowUp:-columns, Home:-at, End:buttons.length-at-1};
      e.preventDefault();
      e.stopImmediatePropagation();
      buttons[Math.max(0,Math.min(buttons.length-1,at+change[e.key]))].focus();
    }
    if (e.key === "Tab" && s.root.contains(e.target)) {
      const choices = [...s.root.querySelectorAll("button:not(:disabled)")];
      if ((!e.shiftKey && e.target === choices.at(-1)) ||
          (e.shiftKey && (e.target === choices[0] || e.target === s.root))) {
        e.preventDefault();
        close();
      }
    }
  },true);
  window.addEventListener("pagehide",reset);
  window.QuickSettings = {refresh,reset,close};
  if (project) refresh(project);
})();

// Appearance belongs to a viewer, never to the project, model or output media.
(() => {
  "use strict";
  const palettes = [
    ["glacier","岩灰 · 冰蓝","0E1218 1A212B EFF3F8 AEC8E4 A1BEBF A8B5C3 242E3A 323F4E","F3F6F9 315E8A 376C74"],
    ["champagne","炭黑 · 香槟","101112 1C1D1F F3F1EC D9C3A2 99A9B9 B6B4AF 282828 323335","F8F6F1 88632D 5E7086"],
    ["celadon","松墨 · 青瓷","0C1211 192320 EAF1ED A4CDBD BAC1A1 A7BAB3 22312D 30403A","F1F6F3 246650 757D52"],
    ["iris","石墨 · 雾紫","131219 211F2A F1EFF6 C2B5E1 C29CA8 B6B1C1 2E2A39 383441","F7F5FA 684C96 9C596E"],
    ["terra","胡桃 · 陶土","171311 261F1B F4EEE8 E1A489 CBB596 C1B2AA 332824 40332D","F9F5F1 954D30 937753"],
    ["lichen","墨蓝 · 苔绿","10141B 1C232D EFF1EC C8D7A1 83ACAD B0BAC2 28323C 35404B","F4F7F2 526925 387679"]
  ].map(([id,name,d,l])=>({id,name,dark:d.split(" ").map(s=>"#"+s),light:l.split(" ").map(s=>"#"+s)}));
  const fonts = new Map([
    ["system",["系统","system-ui, 'Microsoft YaHei UI', sans-serif"]],
    ["yahei",["微软雅黑","'Microsoft YaHei UI', 'Microsoft YaHei', sans-serif"]],
    ["song",["宋体","SimSun, 'Songti SC', serif"]],
    ["mono",["等宽","Consolas, 'Microsoft YaHei UI', monospace"]]
  ]);
  const valid = v => typeof v==="string" && /^#[a-f0-9]{6}$/i.test(v);
  const rgb = v => [1,3,5].map(i=>parseInt(v.slice(i,i+2),16));
  function mix(a,b,amount) {
    const end=rgb(b);
    return "#"+rgb(a).map((x,i)=>Math.round(x+(end[i]-x)*amount).toString(16).padStart(2,"0")).join("").toUpperCase();
  }
  function lum(v) {
    const [r,g,b]=rgb(v).map(x=>x/255).map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4);
    return .2126*r+.7152*g+.0722*b;
  }
  const contrast=(a,b)=>(Math.max(lum(a),lum(b))+.05)/(Math.min(lum(a),lum(b))+.05);
  const readable=(a,b)=>contrast(a,b)>=4.5;
  const fields=["accent","bg","fg"];
  function sanitize(input) {
    const p=input||{};
    const clean={theme:palettes.some(x=>x.id===p.theme)?p.theme:"glacier",
      mode:["system","light","dark"].includes(p.mode)?p.mode:"dark",
      font:fonts.has(p.font)?p.font:"system", glow:p.glow!==false,
      strength:Number.isFinite(p.strength)?Math.max(0,Math.min(100,Math.round(p.strength))):72,
      reduce:p.reduce===true,auto:typeof p.auto==="boolean"?p.auto:null,dark:{},light:{}};
    for(const mode of ["dark","light"]) for(const key of fields)
      if(valid(p[mode]?.[key]))clean[mode][key]=p[mode][key].toUpperCase();
    return clean;
  }
  function resolve(p,systemLight) {
    const mode=p.mode==="system"?(systemLight?"light":"dark"):p.mode;
    const dark=mode==="dark", selected=palettes.find(x=>x.id===p.theme);
    let [bg,panel,fg,accent,glow,muted,soft,line]=selected.dark;
    if(!dark) {
      [bg,accent,glow]=selected.light;
      fg=panel;
      panel="#FFFFFF";
      soft=mix(bg,fg,.052);line=mix(bg,fg,.17);muted=mix(bg,fg,.68);
    }
    const edit=p[mode], fill=edit.bg||bg, ink=edit.fg||fg;
    // Keep the preset usable even if browser storage has been edited.
    const safe=readable(fill,ink) && (dark?lum(fill)<lum(ink):lum(fill)>lum(ink));
    if(safe&&(edit.bg||edit.fg)) {
      bg=fill;fg=ink;
      panel=mix(bg,fg,dark ? .059 : .025);
      soft=mix(bg,fg,dark ? .103 : .07);
      line=mix(bg,fg,.17);muted=mix(bg,fg,.7);
      if(!readable(fg,panel))panel=bg;
      if(!readable(fg,soft))soft=panel;
    }
    function ensure(color) {
      for(let i=0;i<=20;i++){
        const candidate=mix(color,fg,i/20);
        if([bg,panel,soft].every(surface=>readable(candidate,surface)))return candidate;
      }
      return fg;
    }
    const intended=edit.accent||accent;
    accent=ensure(intended);
    const on=readable("#080D13",accent)?"#080D13":readable("#FFFFFF",accent)?"#FFFFFF":"#000000";
    const colors={bg,fg,accent,glow:edit.accent?mix(glow,accent,.38):glow,
      "panel-bg":panel,soft,line,muted:ensure(muted),"on-accent":on,
      ready:ensure(dark?"#98CFBA":"#207254"),busy:accent,
      pending:ensure(dark?"#E4BE8C":"#85570E"),error:ensure(dark?"#F2ABA7":"#A13537")};
    return {colors,mode,safe,intended};
  }
  function scope(workspace,profile) {
    let id=2166136261;
    for(const c of JSON.stringify([workspace||"local",profile]))id=Math.imul(id^c.charCodeAt(0),16777619);
    return "ve_view_v1_"+(id>>>0).toString(36);
  }
  // Loopback ports can change on restart. Only this compact allowlist crosses ports.
  function storage(doc,local) {
    const cache=new Map();
    function read(key) {
      try {return doc.cookie.split(/;\s*/).find(v=>v.startsWith(key+"="))?.slice(key.length+1);} catch {return null;}
    }
    return {
      load(key) {
        if(cache.has(key))return sanitize(cache.get(key));
        try {
          const data=read(key);
          if(data)return sanitize(JSON.parse(decodeURIComponent(data)));
        }catch { /* fall through to this origin */ }
        try{return sanitize(JSON.parse(local().getItem(key)));}catch {return sanitize();}
      },
      save(key,value) {
        const p=sanitize(value), data=JSON.stringify(p), encoded=encodeURIComponent(data);
        cache.set(key,p);
        try {
          doc.cookie=key+"="+encoded+"; Path=/; SameSite=Strict; Max-Age=31536000";
          if(read(key)===encoded){
            try{local().removeItem(key);}catch{ /* cookie already persisted */ }
            return "";
          }
        }catch { /* no cookie support */ }
        try{ local().setItem(key,data);return "仅保存在当前浏览器地址，换端口后可能重置。"; }
        catch{return "浏览器禁止保存，设置仅在当前页面生效。";}
      }
    };
  }
  if(typeof module==="object"&&module.exports){
    module.exports.appearance={palettes,resolve,sanitize,scope,storage,contrast};return;
  }
  if(typeof document==="undefined"||!document.documentElement?.style?.setProperty||!document.querySelector?.(".topbar"))return;
  const root=document.documentElement, light=matchMedia("(prefers-color-scheme: light)");
  const reduced=matchMedia("(prefers-reduced-motion: reduce)"), store=storage(document,()=>window.localStorage);
  let owner, prefs=sanitize(), panel, refresh, warning="", undo=null;
  function apply() {
    const {colors,mode}=resolve(prefs,light.matches);
    for(const [key,value] of Object.entries(colors))root.style.setProperty("--ve-"+key,value);
    root.style.setProperty("--ve-font",fonts.get(prefs.font)[1]);
    root.style.setProperty("--ve-glo-strength",String(prefs.strength/100));
    Object.assign(root.dataset,{veTheme:prefs.theme,veMode:mode,veCustom:Object.keys(prefs[mode]).length?"yes":"no",
      veMotion:reduced.matches||prefs.reduce?"reduced":"full",veGlo:prefs.glow&&prefs.strength?"on":"off"});
    document.dispatchEvent(new CustomEvent("ve-appearance-change"));
    refresh?.();
  }
  function bind(workspace,profile) {
    close();
    owner=scope(workspace,profile);
    prefs=store.load(owner);warning="";undo=null;
    apply();
  }
  function change(diff) {
    prefs=sanitize({...prefs,...diff});
    warning=store.save(owner,prefs);undo=null;apply();
  }
  function close() {
    if(panel)window.ParticleHome?.preview?.(null);
    if(panel?.open)panel.close();
    const painted=!!panel;
    panel?.remove();panel=null;refresh=null;
    if(painted)apply();
  }
  const make=(tag,cls,text)=>node(tag,text,cls);
  function button(cls,label,icon,handler,iconOnly=false) {
    const b=make("button",cls);b.type="button";
    if(icon)b.append(glyph(icon));
    if(iconOnly)b.setAttribute("aria-label",label);
    else b.append(document.createTextNode(label));
    b.onclick=handler;
    return b;
  }
  function swatches(p) {
    const wrap=make("span","va-swatches");
    wrap.setAttribute("aria-hidden","true");
    for(const color of p){
      const s=make("i");s.style.backgroundColor=color;wrap.append(s);
    }
    return wrap;
  }
  function open() {
    if(!owner||panel?.open||document.querySelector("dialog[open]")||!canUseDesk())return;
    window.QuickSettings?.close();window.SceneMenu?.reset();
    if(el("shell").classList.contains("nav-open"))nav(false);
    panel=make("dialog");panel.id="ve-settings";panel.setAttribute("aria-label","设置");
    const rail=make("nav","va-rail"), main=make("section","va-main");
    const back=button("va-back","返回应用","chevronLeft",close), title=make("h2","","外观");
    rail.append(back,make("strong","","设置"));
    const notice=make("p","va-notice"), hint=make("span","va-caption","更改自动保存至本机");
    notice.setAttribute("role","status");
    const footer=make("div","va-bottom");
    const reset=button("va-reset","恢复默认","restore",()=>{
      error="";
      const last={...prefs,auto:window.FirstFrame?.autoEnabled()??null};
      if(undo)change(undo);
      else {change({...sanitize(),auto:true});undo=last;refresh();}
    });
    const body=make("div","va-page"),head=make("header","va-head");
    head.append(title,hint);footer.append(reset,button("va-done","完成",null,close));
    main.append(head,body,footer);footer.insertBefore(notice,footer.lastChild);panel.append(rail,main);
    const preview=make("div","va-preview");
    const sample=make("div","va-sample"),trial=make("input","va-trial");
    trial.type="text";trial.autocomplete="off";trial.spellcheck=false;
    trial.placeholder="在这里试打，文字不会发送";
    trial.setAttribute("aria-label","试打动效");
    const play=()=>{lights?.bloom(true);trial.focus({preventScroll:true});};
    const send=button("va-send","预览发送光波","arrow",play,true);
    send.title="预览发送光波";
    sample.append(glyph("spark"),trial,send);
    preview.append(sample);
    const lights=window.ParticleHome?.preview?.(preview,sample);
    trial.oninput=()=>lights?.bloom();
    trial.onkeydown=e=>{
      if(e.key==="Escape"||e.key==="Tab")return;
      e.stopPropagation();
      if(e.key==="Enter"&&!e.isComposing&&e.keyCode!==229){
        e.preventDefault();if(!e.repeat)play();
      }
    };
    const looks=make("section","va-section"),motion=make("section","va-section");
    body.append(preview,looks,motion);
    let error="";
    const tabs=[["外观","sun",looks],["交互动效","spark",motion]];
    function show(current){
      title.textContent=tabs[current][0];error="";
      tabs.forEach(([, ,page,b],i)=>{
        page.hidden=i!==current;b.setAttribute("aria-pressed",String(current===i));
      });
      main.scrollTop=0;refresh?.();
    }
    tabs.forEach((t,i)=>{t[3]=button("va-tab",t[0],t[1],()=>show(i));rail.append(t[3]);});
    function row(container,label,desc,control) {
      const r=make("div","va-row"),text=make("div","va-info");
      text.append(make("b","",label));
      if(desc)text.append(make("small","",desc));
      r.append(text,control);container.append(r);
      return text;
    }
    function combo(label,choices,handler) {
      const s=make("select","va-select");s.setAttribute("aria-label",label);
      for(const [id,name] of choices)s.append(new Option(name,id));
      s.onchange=()=>{error="";handler(s.value);};return s;
    }
    const modes=make("div","va-modes"),tiles=[];
    for(const [id,label] of [["system","跟随系统"],["light","浅色"],["dark","深色"]]){
      const tile=button("va-tile",label,null,()=>{error="";change({mode:id});});
      const img=make("span","va-mini "+id);
      img.setAttribute("aria-hidden","true");img.append(make("i"),make("i"));
      tile.prepend(img);modes.append(tile);tiles.push([id,tile]);
    }
    row(looks,"颜色模式","深浅模式分别保留自选色",modes);
    const theme=combo("主题",palettes.map(p=>[p.id,p.name]),value=>change({theme:value,dark:{},light:{}}));
    const preset=make("div","va-preset");
    preset.append(make("span"),theme);
    row(looks,"主题","切换会重置自选色",preset);
    const controls={};
    for(const [key,name,desc] of [["accent","强调色","高亮、选中与柔光"],["bg","背景","工作台底色"],["fg","前景","主要文字和图标"]]) {
      const picker=make("input"),hex=make("input"),chip=make("div","va-chip");
      picker.type="color";picker.setAttribute("aria-label",name+"取色");
      hex.type="text";hex.maxLength=7;hex.spellcheck=false;hex.autocomplete="off";hex.setAttribute("aria-label",name+" HEX");
      chip.append(picker,hex);
      function update(raw) {
        const v=(raw.startsWith("#")?raw:"#"+raw).toUpperCase();
        const mode=root.dataset.veMode;
        const edit={...prefs[mode],[key]:v};
        if(!valid(v))error="请输入六位十六进制颜色，如 #AEC8E4。";
        else if(!resolve({...prefs,[mode]:edit},light.matches).safe)
          error="文字与背景过于接近或明暗相反，请换一个颜色。";
        else {error="";change({[mode]:edit});return;}
        refresh();
      }
      picker.onchange=()=>update(picker.value);hex.onchange=()=>update(hex.value.trim());
      hex.onkeydown=e=>{if(e.key==="Enter"&&!e.isComposing)hex.blur();};
      controls[key]={picker,hex,info:row(looks,name,desc,chip)};
    }
    const font=combo("字体",[...fonts].map(([k,[s]])=>[k,s]),value=>change({font:value}));
    row(looks,"界面字体","使用本机可用字体",font);
    function toggle(label,desc,key,handler){
      const input=make("input","va-toggle");input.type="checkbox";input.role="switch";
      input.setAttribute("aria-label",label);
      input.onchange=()=>{error="";if(handler)handler(input.checked);else change({[key]:input.checked});};
      row(motion,label,desc,input);return input;
    }
    const glow=toggle("输入框与底部柔光","聚焦时边缘提亮，聊天时底光随输入起伏","glow");
    const strength=make("input"),meter=make("div","va-meter"),amount=make("output");
    strength.type="range";strength.min=0;strength.max=100;strength.setAttribute("aria-label","柔光强度");
    // A slider drag updates only the paint layer on each tick. A single
    // committed change persists the value and notifies the rest of the UI.
    strength.oninput=()=>{
      const v=Number(strength.value);
      root.style.setProperty("--ve-glo-strength",String(v/100));
      root.dataset.veGlo=prefs.glow&&v?"on":"off";
      lights?.update();
      amount.textContent=v+"%";
    };
    strength.onchange=()=>{error="";change({strength:Number(strength.value)});};
    meter.append(strength,amount);
    row(motion,"柔光强度","同时调节输入框边缘和聊天底光",meter);
    const less=toggle("减少动效","保留静态柔光，停用跟随和过渡","reduce");
    let intro;
    if(window.FirstFrame?.autoEnabled)intro=toggle("自动播放开场","仅在打开空白项目时播放",null,checked=>{
      window.FirstFrame.setAuto(checked);refresh();
    });
    refresh=()=>{
      const {colors,mode,intended}=resolve(prefs,light.matches);
      theme.value=prefs.theme;font.value=prefs.font;
      preset.firstChild.replaceWith(swatches([colors.bg,colors["panel-bg"],colors.accent,colors.glow]));
      for(const [id,b] of tiles)b.setAttribute("aria-pressed",String(id===prefs.mode));
      for(const [key,{picker,hex}] of Object.entries(controls)){
        picker.value=hex.value=key==="accent"?intended:colors[key];
      }
      controls.accent.info.lastChild.textContent=intended===colors.accent?"高亮、选中与柔光":"已适配对比度，显示为 "+colors.accent;
      glow.checked=prefs.glow;strength.disabled=!prefs.glow;
      send.disabled=!(prefs.glow&&prefs.strength)||prefs.reduce||reduced.matches;
      strength.value=prefs.strength;amount.textContent=prefs.strength+"%";
      less.checked=prefs.reduce||reduced.matches;less.disabled=reduced.matches;
      if(intro){intro.checked=!less.checked&&window.FirstFrame.autoEnabled();intro.disabled=less.checked;}
      reset.lastChild.textContent=undo?"撤销恢复":"恢复默认";
      hint.textContent=warning?"本次更改已预览":"配色与动效自动保存";
      notice.textContent=error||warning||(reduced.matches?"系统已启用减少动效。":"");
      notice.hidden=!notice.textContent;
      panel.dataset.mode=mode;
    };
    show(0);panel.addEventListener("cancel",e=>{e.preventDefault();close();});
    document.body.append(panel);panel.showModal();
    window.ParticleHome?.sync();
  }
  const gear=button("tool","设置","gear",open,true);
  gear.id="ve-settings-open";gear.setAttribute("aria-haspopup","dialog");
  el("software").before(gear);
  const mobile=button("recovery-link","外观设置","gear",open);mobile.id="ve-settings-mobile";
  el("software-mobile")?.before(mobile);
  window.VEAppearance={open,close,bind,auto:()=>prefs.auto,
    saveAuto:enabled=>{change({auto:!!enabled});return !warning;},reduced:()=>root.dataset.veMotion==="reduced"};
  light.addEventListener("change",apply);reduced.addEventListener("change",apply);
  apply();
})();
