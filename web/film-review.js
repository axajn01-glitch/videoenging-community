// An explicit, version-bound review surface. Persist marks as ordinary timed
// notes, so the existing assistant can edit them without a new storage format.
"use strict";
(() => {
  const keys = {M:"修改", G:"保留", R:"重拍", T:"节奏", C:"连续性"};
  const viewers = new WeakMap();
  const decisions = new WeakMap();
  const stamp = t => Math.floor(t / 60) + "′" + String(Math.floor(t % 60)).padStart(2,"0")
    + "." + String(Math.floor(t * 1000) % 1000).padStart(3,"0") + "″";

  function shortcut(event) {
    if (event.defaultPrevented || event.repeat || event.isComposing || event.keyCode === 229 ||
        event.altKey || event.ctrlKey || event.metaKey || event.target?.isContentEditable ||
        event.target?.closest?.('input,textarea,select,[contenteditable],[role="textbox"],[role="combobox"]')) return "";
    const key = event.key?.toUpperCase();
    return Object.hasOwn(keys,key) ? key : "";
  }
  function atTime(film, time) {
    if (!Number.isFinite(time) || time < 0 || !Array.isArray(film?.cuts)) return null;
    const hits = film.cuts.filter(c => Number.isFinite(c?.timeline_start) && c.timeline_start >= 0 &&
      Number.isFinite(c.timeline_end) && c.timeline_start <= time && time < c.timeline_end);
    const shot = hits[0]?.shot;
    if (hits.length !== 1 || !Number.isInteger(shot) || shot <= 0 ||
        film.cuts.filter(c => c?.shot === shot).length !== 1 ||
        !Array.isArray(film.shots) || film.shots.filter(s => s?.index === shot &&
          (!s.job || s.job === film.job)).length !== 1) return null;
    return hits[0];
  }
  function capture(film, time, key) {
    const hit = atTime(film,time);
    if (!hit || !film.job || !Object.hasOwn(keys,key)) return null;
    return {job:film.job, shot:hit.shot, time, offset:time - hit.timeline_start,
      text:"【看片标记】" + keys[key]};
  }
  const sameNote = (a,b) => !!a && !!b && ["id","job","shot","time","offset","text"].every(k => a[k] === b[k]);
  function identified(note) {
    const random = globalThis.crypto?.getRandomValues?.(new Uint8Array(16));
    return random ? {...note,id:Array.from(random,n=>n.toString(16).padStart(2,"0")).join("")} : note;
  }
  function listed(film, notes) {
    return notes.filter(n => n && n.job === film.job && typeof n.text === "string" &&
      atTime(film,n.time)?.shot === n.shot && Number.isInteger(n.shot))
      .sort((a,b) => a.time-b.time);
  }

  // Each save depends on the preceding receipt. Never reload and silently
  // reapply an edit after a conflict or an ambiguous response.
  function ledger({job,basis,live,request}) {
    let state = null;
    const undo = [];
    function check(next) {
      if (!live() || next?.job !== job || !next.token || JSON.stringify(next.basis) !== basis ||
          !next.data || !Array.isArray(next.data.notes ?? []))
        throw Error("版本或批注记录已变化，请重新读取。");
      return next;
    }
    return {
      notes:() => state?.data.notes || [],
      canUndo:() => !!state && undo.length > 0,
      async load() {
        state = null;
        undo.length = 0;
        if (live()) state = check(await request({action:"read",job}));
      },
      async save(mark, removeId) {
        if (!live() || !state) return false;
        const notes = [...(state.data.notes || [])];
        if (removeId !== undefined) {
          if (mark || !removeId || notes.filter(n=>n.id===removeId).length!==1) return false;
          const index = notes.findIndex(n=>n.id===removeId && n.job===job);
          if (index<0) return false;
          notes.splice(index,1);
        } else if (mark) {
          if (mark.job !== job || (mark.id && notes.some(n=>n.id===mark.id))) return false;
          if (notes.length >= 256) throw Error("本版已有 256 条批注，请先整理。");
          notes.push(mark);
        } else {
          // Undo can only remove this session's last append, never a user's
          // unrelated note with the same text or timestamp.
          const last = undo.at(-1);
          if (!last || last.index !== notes.length-1 || !sameNote(notes.at(-1),last.note)) return false;
          notes.pop();
        }
        const payload = {...state.data, notes};
        const token = state.token;
        state = null;
        const result = check(await request({action:"save",token,payload,job}));
        const echoed = result.data.notes || [];
        if (echoed.length !== notes.length || !notes.every((n,i)=>sameNote(n,echoed[i])))
          throw Error("未能核对保存结果，请重新读取。");
        state = result;
        if (removeId !== undefined) undo.length=0;
        else if (mark) undo.push({index:notes.length-1,note:mark});
        else undo.pop();
        return true;
      }
    };
  }

  function element(tag, text, cls) {
    const n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  function button(label, run, cls) {
    const b = element("button",label,cls);
    b.type = "button";
    b.addEventListener("click",run);
    return b;
  }
  function dispose(dialog) {
    viewers.get(dialog)?.stop();
    viewers.delete(dialog);
  }
  function mount(opts) {
    const {dialog,shell,stage,buttons,current,kind,valid,locked} = opts;
    const film = current?.data, version = current?.version;
    const prior = viewers.get(dialog);
    if (kind !== "film" || !valid() || version?.mode !== "rough_cut" || !film?.job ||
        version.job !== film.job || !film.cuts?.length || !film.shots?.length ||
        project.status !== "completed" || project.resume || project.production) return dispose(dialog);
    if (prior?.job === film.job && prior.live()) {
      buttons.append(prior.launch);
      return;
    }
    dispose(dialog);
    const job = film.job, basis = veBasis(project);
    const abort = new AbortController(), signal = abort.signal;
    const live = () => !signal.aborted && valid() && canUseDesk() && veBasis(project) === basis &&
      project.versions.filter(v => v.job === job && v.mode === "rough_cut").length === 1;
    const editable = () => live() && !locked() && canWrite();
    const endpoint = "projects/" + encodeURIComponent(project.id) + "/assist";
    const store = ledger({job,basis,live:editable,request:body=>api(endpoint,"POST",body,signal)});
    const players = () => Array.from(stage.querySelectorAll("video"));
    const paused = () => players().forEach(v=>v.pause());
    const bar = element("section",null,"fr-bar");
    bar.hidden = true;
    bar.setAttribute("aria-label","第 " + version.number + " 版看片标记");
    const strip = element("div",null,"fr-keys"), message = element("div",null,"fr-feedback");
    message.setAttribute("role","status");
    const list = element("div",null,"fr-list");
    list.hidden = true;
    const launch = button(document.fullscreenEnabled ? "全屏审阅" : "看片审阅",() => {
      if (bar.hidden) begin(true);
      else finish();
    },"viewer-action");
    buttons.append(launch);
    const read = button("重新读取",()=>enqueue(null,true));
    const undo = button("撤销标记",()=>enqueue(null));
    const reveal = button("批注",()=>showList(list.hidden));
    const done = button("结束审阅",()=>{
      if (document.fullscreenElement === shell) {
        document.exitFullscreen().catch(()=>showList(true));
      } else finish();
    });
    const over = element("span","V" + version.number,"fr-version");
    strip.append(over);
    // The stage may replace its player without remounting the review bar.
    // Use the same player and cut validation here as when saving a mark.
    function syncVersion(event) {
      if (bar.hidden || !live()) return;
      const player = players().at(-1);
      if (event && event.target !== player) return;
      const hit = player?.readyState >= 1 && !player.error && atTime(film,player.currentTime);
      const label = "V" + version.number + (hit ? " · 第 " + hit.shot + " 镜" : "");
      if (over.textContent !== label) over.textContent = label;
    }
    for (const type of ["loadedmetadata","seeking","timeupdate","emptied","error"])
      shell.addEventListener(type,syncVersion,{capture:true,signal});
    const marks = Object.entries(keys).map(([k,name]) => {
      const b = button("",()=>mark(k),"fr-mark");
      b.append(element("kbd",k),element("span",name));
      b.setAttribute("aria-label",name+"标记，快捷键 "+k);
      b.setAttribute("aria-keyshortcuts",k);
      strip.append(b);
      return b;
    });
    strip.append(undo,reveal,read,done);
    bar.append(strip,message,list);
    shell.insertBefore(bar,shell.querySelector(".viewer-tools"));
    let queue = Promise.resolve(), pending = 0, failed = false, ownsFullscreen = false;
    function update() {
      const rows = listed(film,store.notes());
      reveal.textContent = "批注 " + rows.length;
      reveal.setAttribute("aria-expanded",String(!list.hidden));
      read.hidden = !failed;
      read.disabled = !!pending;
      undo.disabled = pending > 0 || failed || !store.canUndo();
      marks.forEach(b=>{b.disabled=failed;});
      done.disabled = !!pending;
      launch.disabled = !!pending;
      list.replaceChildren();
      if (!rows.length) list.append(element("span","尚无本版批注"));
      for (const row of rows) {
        const locate = button("",() => {
          if (!live() || !atTime(film,row.time)) return;
          const player = players().at(-1);
          if (!player) return;
          paused();
          player.currentTime = row.time;
          syncVersion();
          message.textContent = "已定位 · 第 " + row.shot + " 镜 · " + stamp(row.time);
        },"fr-locate");
        locate.append(element("time",stamp(row.time)),element("span","第 " + row.shot + " 镜"),
          element("span",row.text));
        list.append(locate);
      }
    }
    function enqueue(note, load=false) {
      if (!editable() || (failed && !load) || (load && pending)) return;
      pending++;
      message.textContent = load ? "正在读取本版批注…" : "正在保存标记…";
      update();
      queue = queue.then(async()=>{
        if (!editable() || (failed && !load)) return;
        if (load) {
          await store.load();
          failed = false;
          message.textContent = "只记录本版批注，按 R 不会开始重拍。";
        } else if (await store.save(note)) {
          message.textContent = note
            ? "已保存 · 第 " + note.shot + " 镜 · " + stamp(note.time) + " · " + note.text.slice(6)
            : "已撤销上次标记。";
        }
      }).catch(e=>{
        failed = true;
        message.textContent = e.name==="TypeError" ? "未收到保存回执，请重新读取后核对。" : e.message;
      }).finally(()=>{
        pending--;
        if (live()) update();
      });
    }
    function mark(k) {
      if (bar.hidden || failed || !editable()) return;
      const player = players().at(-1);
      const note = player?.readyState >= 1 && !player.error && capture(film,player.currentTime,k);
      if (!note) {
        message.textContent = "无法确认当前镜头，请在有效片段内标记。";
        return;
      }
      enqueue(identified(note));
    }
    function showList(open) {
      list.hidden = !open;
      if (open) paused();
      reveal.setAttribute("aria-expanded",String(open));
    }
    function begin(full) {
      if (!editable() || !bar.hidden) return;
      done.textContent = document.fullscreenElement === shell ? "退出看标记" : "结束审阅";
      bar.hidden = false;
      syncVersion();
      launch.setAttribute("aria-pressed","true");
      launch.textContent = "收起审阅";
      shell.classList.add("fr-reviewing");
      if (full && document.fullscreenEnabled && !document.fullscreenElement) {
        shell.requestFullscreen().then(()=>{
          if (live()) ownsFullscreen = true;
        }).catch(()=>{ /* The in-window review remains fully usable. */ });
      }
      if (!store.canUndo() || failed) enqueue(null,true);
      else update();
    }
    function finish() {
      if (pending) return;
      bar.hidden = true;
      showList(false);
      shell.classList.remove("fr-reviewing");
      launch.setAttribute("aria-pressed","false");
      launch.textContent = document.fullscreenEnabled ? "全屏审阅" : "看片审阅";
      if (ownsFullscreen && document.fullscreenElement === shell)
        document.exitFullscreen().catch(()=>{});
      ownsFullscreen = false;
      launch.focus();
    }
    dialog.addEventListener("keydown",event => {
      if (bar.hidden || !live()) return;
      const key = shortcut(event);
      if (!key || !editable()) return;
      event.preventDefault();
      event.stopPropagation();
      mark(key);
    },{signal,capture:true});
    dialog.addEventListener("cancel",event=>{
      if (bar.hidden) return;
      event.preventDefault();
      if (!list.hidden) showList(false);
      else finish();
    },{signal});
    document.addEventListener("fullscreenchange",()=>{
      if (bar.hidden || !live()) return;
      done.textContent = document.fullscreenElement === shell ? "退出看标记" : "结束审阅";
      if (document.fullscreenElement !== shell) {
        ownsFullscreen=false;
        showList(true);
      }
    },{signal});
    viewers.set(dialog,{job,live,launch,stop:()=>{
      abort.abort();
      shell.classList.remove("fr-reviewing");
      bar.remove();
      launch.remove();
    }});
  }

  // Only show words present in both records. Handwritten overrides and the
  // previous phrasing are both relevant when a prop or action is removed.
  const terms = /眼镜|水瓶|花束|钥匙|相机|手机|道具|纸袋|信封|戒指|餐盘|杯|包|书|球|伞|拿起|举起|抬起|接过|递给|放下|放回|握住|松开|转身|转头|回头|伸手|起身|坐下|走向|离开|闭眼|睁眼|喝水|停顿|站起|左手|右手/g;
  function impactRows(shots,index,story,pairs,tools) {
    const {snapshot,fields} = tools;
    const source = shots.find(s=>s.index===index);
    if (!source) return [];
    const snapshotText = (shot,side,records) => {
      const values = snapshot(shot,side,pairs,records).values;
      const manual = records?.[shot.index]?.[side] || {};
      // A guessed person or outfit can repeat the entire source sentence,
      // including a prop the creator has just replaced. Do not count that
      // duplicate as corroboration of the old prop.
      const overrides = Object.keys(fields).filter(key=>manual[key]?.trim());
      const relevant = overrides.some(k=>k==="prop" || k==="action")
        ? overrides : [...overrides, "action"];
      return relevant.map(key => {
        const value = values[key]?.value?.trim();
        return value && {value,manual:!!manual[key],label:fields[key],from:values[key].source};
      }).filter(Boolean);
    };
    const focus = ["end","start"].flatMap(side=>snapshotText(source,side,story));
    const prior = ["end","start"].flatMap(side=>snapshotText(source,side,{}));
    const phrases = [...new Set([...focus,...prior].flatMap(v=>[
      ...(v.value.match(terms)||[]),...(v.manual && v.value.length>=2 ? [v.value] : [])
    ]))];
    const rows = [];
    for (const target of shots.filter(s=>s.index>index)) {
      const links = ["start","end"].flatMap(side=>snapshotText(target,side,story));
      const evidence = phrases.filter(t=>links.some(e=>e.value.includes(t)));
      const first = evidence[0];
      if (!first && target.index!==index+1) continue;
      const related = links.find(e=>first && e.value.includes(first));
      const from = focus.find(e=>e.manual && first && e.value.includes(first)) ||
        focus.find(e=>first && e.value.includes(first));
      const changed = focus.find(e=>e.manual && e.label==="道具与归属") || focus.find(e=>e.manual);
      rows.push({index:target.index,evidence,from:from||changed||focus[0],to:related||links[0],
        priorOnly:!!first && !from, adjacent:target.index===index+1,
        stamp:JSON.stringify([focus,links])});
    }
    return rows;
  }
  function impact(ctx) {
    const {root,shot,model,data,project:p} = ctx;
    if (!shot || !model?.shots?.some(s=>s.index>shot.index) || !ctx.valid()) return;
    const tools = veRevisionTools();
    const pairs = p.continuity && ((p.continuity.job && p.continuity.job===tools.version(ctx)?.job) ||
      (!p.resume && !p.production && p.status==="awaiting" && p.continuity.job===null))
      ? p.continuity.pairs : {};
    const view = element("section",null,"ve-item fr-impact");
    root.children[0]?.after(view);
    if (!decisions.has(data)) decisions.set(data,new Map());
    const selected = decisions.get(data);
    function paint() {
      if (!ctx.valid()) return;
      view.replaceChildren(element("h3","后续镜头 · 文字关联"),
        element("small","根据故事记录与原分镜核对，未分析画面。选择只用于本次审阅，不会改写分镜或提交重拍。","ve-muted"));
      const rows = impactRows(model.shots,shot.index,data.story,pairs,tools);
      for (const row of rows) {
        const item = element("div",null,"fr-relation");
        const title = "第 "+shot.index+" 镜 → 第 "+row.index+" 镜";
        item.append(element("strong",title));
        const reason = row.evidence.length
          ? (row.priorOnly ? "原分镜提及，请核对改动后是否仍需保留" : "共同提及") +
            "「" + row.evidence.slice(0,4).join("、") + "」"
          : "相邻切点，缺少共同动作或道具的文字依据";
        item.append(element("small",reason));
        for (const [n,field] of [[shot.index,row.from],[row.index,row.to]]) {
          if (field) item.append(element("p","第 " + n + " 镜 · " + field.from + " · " + field.value));
        }
        const key = JSON.stringify([model.key,shot.index,row.index]);
        const group = element("div",null,"ve-row");
        group.setAttribute("role","group");
        group.setAttribute("aria-label",title+" 处理方式");
        function sync() {
          const choice = selected.get(key);
          for (const b of group.children) b.setAttribute("aria-pressed",String(
            choice?.stamp===row.stamp && choice.label===b.textContent));
        }
        for (const label of ["保留","修改","有意变化"]) group.append(button(label,()=>{
          if (!ctx.valid()) return;
          const choice = selected.get(key);
          if (choice?.stamp===row.stamp && choice.label===label) selected.delete(key);
          else selected.set(key,{label,stamp:row.stamp});
          sync();
        },"ve-choice"));
        sync();
        const jump = button("查看第 "+row.index+" 镜",()=>{
          if (ctx.valid()) ctx.jump("story",row.index);
        },"ve-choice");
        item.append(group,jump);
        view.append(item);
      }
    }
    // The story editor writes its draft in the field event handler. Bubbling
    // here keeps the evidence current, including a restore or confirmation.
    root.addEventListener("input",paint);
    root.addEventListener("change",paint);
    root.addEventListener("click",e=>{
      if (!view.contains(e.target) && e.target.closest?.("button")) paint();
    });
    paint();
  }

  if (typeof module === "object" && module.exports)
    module.exports = {capture,shortcut,listed,ledger,impactRows,mount,dispose,impact};
  else window.FilmReview = {mount,dispose,impact,atTime,capture,listed,ledger,identified};
})();
