"use strict";

// The canvas supplies an adjacent pair. Only the server resolves the registered
// media, true frame limits and currently adopted version for this review.
window.VECut = (() => {
  let active;
  const pad = x => String(x).padStart(2, "0");
  const signed = x => (x > 0 ? "+" : "") + x;
  const clamp = (x, min, max) => Math.min(max, Math.max(min, x));
  const box = cls => node("div", undefined, "rc-" + cls);
  const hint = text => node("p", text, "rc-note");
  function button(label, fn, icon, cls = "") {
    const b = node("button", undefined, "rc-button " + cls);
    b.type = "button";
    if (icon) b.append(glyph(icon));
    b.append(label);
    b.onclick = fn;
    return b;
  }
  function range(label, min, max, value) {
    const field = node("input");
    field.type = "range";
    field.setAttribute("aria-label", label);
    field.min = min;
    field.max = max;
    field.step = "1";
    field.value = value;
    return field;
  }
  function fileBytes(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(",")[1]);
      reader.onerror = () => reject(Error("读取失败，请检查本地文件。"));
      reader.readAsDataURL(file);
    });
  }
  function close() {
    active?.dispose();
    active = null;
  }
  function open(left, mode = "trim", preset = {}) {
    if (!canUseDesk() || !Number.isInteger(left) || left < 1) return;
    const {job, token} = project.continuity || {};
    const version = job && project.versions?.find(v => v.active && v.job === job);
    if (!version || !token) return error("请选择已采用粗剪中的相邻两镜。");
    const fixed = mode === "slip" || mode === "assembly";
    const shot = left;
    if (fixed) {
      const film = project.messages?.find(m => m.kind === "video" && m.payload?.job === job)?.payload;
      const count = film?.shots?.length || version.director_shots?.length;
      if (!count || count < 2 || shot > count) return error("请从采用版中选择一个可核实的镜头。");
      left = Math.min(shot, count - 1);
    }
    const pid = project.id, owner = user, ticket = switching, right = left + 1;
    const title = "第 " + pad(shot) + " 镜 · " + (mode === "slip" ? "保时长滑移" : "跨版试排");
    const root = desk(fixed ? title : "第 " + pad(left) + " 镜 → 第 " + pad(right) + " 镜", "rolling");
    if (!root) return;
    const tabs = box("tabs"), pane = box("pane"), status = hint("");
    status.setAttribute("role", "status");
    const trim = button("连线试剪", () => select("trim"), "film");
    const visual = button("画面检查", () => select("visual"), "compare");
    if (!fixed) tabs.append(trim, visual);
    tabs.append(node("small", "已采用 · 第 " + version.number + " 版"));
    root.append(tabs, pane, status);
    const controller = new AbortController();
    const session = active = {dispose() {
      controller.abort();
      editor?.dispose();
    }};
    const sameProject = () => user === owner && switching === ticket && project?.id === pid && canUseDesk();
    const current = () => active === session && sameProject() && el("desk").open &&
      el("desk").dataset.panel === "rolling" && root.contains(pane);
    const valid = () => current() && project.continuity?.token === token && project.continuity.job === job;
    let editor, inspection, versions, busy = false;
    function report(message = "", warning = false) {
      status.textContent = message;
      status.classList.toggle("rc-warn", warning);
    }
    function usable() {
      if (valid() && canWrite()) return true;
      if (current()) report(valid() ? "工作台正在处理其他任务。" : "来源版本已变化，请关闭后重新打开。", true);
      return false;
    }
    async function request(action, extra, success, waiting) {
      if (busy || !usable()) return;
      busy = true;
      report(waiting);
      if (versions) versions.disabled = true;
      trim.disabled = visual.disabled = true;
      pane.inert = true;
      pane.setAttribute("aria-busy", "true");
      try {
        const params = typeof extra === "function" ? await extra() : extra;
        if (!usable()) return;
        // Once confirmed, closing the dialog does not cancel the server's encode.
        const data = await api("projects/" + pid + "/cut-desk", "POST",
          {job, token, left, right, action, ...params}, action === "render" ? undefined : controller.signal);
        if (action === "render") {
          if (sameProject()) await poll(true);
          if (!current()) return;
        } else if (!valid()) {
          if (current()) report("分镜或版本已变化，请重新打开。", true);
          return;
        }
        report();
        success(data);
      } catch (e) {
        const reason = e.message || "操作没有完成，请检查本地素材。";
        if (current()) report(reason, true);
        else if (action === "render" && sameProject()) error(reason);
      } finally {
        busy = false;
        pane.inert = false;
        pane.removeAttribute("aria-busy");
        if (versions) versions.disabled = false;
        trim.disabled = visual.disabled = false;
      }
    }
    function save(values) {
      return request("render", values, result => {
        editor.dispose();
        editor = null;
        tabs.hidden = true;
        const heading = node("h3", "已另存为第 " + result.number + " 版候选");
        const controls = box("row");
        const back = button("回到画布", dismissDesk);
        controls.append(back);
        if (project.versions?.some(v => v.job === result.job && v.number === result.number)) {
          controls.append(button("对比新候选", () => {
            dismissDesk();
            openViewer("film", result.job, null, "", true);
          }, "compare", "rc-primary"));
          controls.append(button("导出候选", () => {
            dismissDesk();
            openExports(result.job);
          }, "export"));
        } else report("候选已保存，请刷新项目后查看，无需重复另存。", true);
        pane.replaceChildren(heading, hint(result.message || "原版仍为当前采用版。"), controls);
        queueMicrotask(() => back.focus());
      }, "正在本机另存候选，关闭窗口不会撤销本次操作。");
    }
    function inspectWindow(source) {
      if (!usable() || busy) return;
      editor?.dispose();
      editor = null;
      pane.replaceChildren();
      const input = {kind:mode, shot};
      if (mode === "assembly") {
        if (!source) return report("选择来源版，先试听接点。只替换同镜号的画面。");
        input.source = source.job;
        input.source_sha256 = source.video_sha256;
      }
      return request("inspect", input, data => {
        editor = trimView(data, left, {
          request, report, save:({offset}) => save({...input, offset, proof:data.proof}),
          valid, signal:controller.signal
        });
        pane.append(editor.view);
        editor.refresh();
      }, "正在核对来源、选段和时间线…");
    }
    function select(which) {
      if (!usable() || busy) return;
      editor?.pause();
      report();
      trim.setAttribute("aria-pressed", String(which === "trim"));
      visual.setAttribute("aria-pressed", String(which === "visual"));
      pane.replaceChildren();
      if (which === "visual") {
        if (inspection) return pane.append(inspection);
        return request("visual", {left_roi:null, right_roi:null}, data => {
          inspection = inspectionView(data, left, request, report);
          pane.append(inspection);
        }, "正在核对采用版切点两侧的实际画面…");
      }
      if (editor) {
        pane.append(editor.view);
        editor.refresh();
        return;
      }
      return request("inspect", {}, data => {
        const initial = preset.offset ?? 0;
        const legal = Number.isInteger(initial) && initial >= data.minimum && initial <= data.maximum;
        if (!legal) report("选择的衔接帧超出可调范围，保留原切点。", true);
        editor = trimView(data, left, {request, report, save, valid, signal:controller.signal, initial:legal ? initial : 0});
        pane.append(editor.view);
        editor.refresh();
      }, "正在核对源片、帧率和可移动范围…");
    }
    for (const video of document.querySelectorAll("video")) video.pause();
    if (mode === "assembly") {
      const others = project.versions.filter(v => v.job !== job && v.mode === "rough_cut" && v.video_sha256);
      if (!others.length) return report("需要同项目的另一版完整粗剪。");
      versions = node("select", undefined, "rc-donor");
      versions.setAttribute("aria-label", "来源版本");
      const empty = node("option", "选择来源版");
      empty.value = "";
      versions.append(empty);
      for (const v of others) {
        const option = node("option", "第 " + v.number + " 版 · 第 " + pad(shot) + " 镜");
        option.value = v.job;
        versions.append(option);
      }
      versions.onchange = () => inspectWindow(others.find(v => v.job === versions.value));
      tabs.append(versions);
      versions.focus();
    }
    if (fixed) return inspectWindow();
    return select(mode);
  }

  // The original film is the master clock and carries the untouched soundtrack.
  // A rolling edit changes only the interval between the two cut positions.
  // Decode the additional frames on the corresponding source, not a frozen image.
  function trimView(data, left, {request, report, save, valid, signal, initial = 0}) {
    const {minimum, maximum, fps} = data;
    const fixed = data.kind === "slip" || data.kind === "assembly";
    const assembly = data.kind === "assembly";
    const cut = fixed ? data.start_frame : data.cut_frame;
    const view = box("editor"), monitor = box("monitor"), stage = box("screen"), tools = box("tools");
    const controls = box("row"), film = node("video"), overlay = node("video"), music = node("audio");
    const shot = node("span", "", "rc-shot"), clock = node("output");
    const waveform = node("canvas"), track = box("track"), head = node("i");
    const seek = range("预览时间", 0, 1, 0);
    waveform.setAttribute("aria-hidden", "true");
    track.append(waveform, head, seek);
    film.playsInline = overlay.playsInline = true;
    film.preload = overlay.preload = music.preload = "auto";
    film.setAttribute("aria-label", "剪接点预览");
    overlay.setAttribute("aria-hidden", "true");
    overlay.muted = true;
    overlay.hidden = true;
    let offset = initial, original = false, loop = true, resume = false;
    let source = "", extra = null, analysis = null, local = null, raf = 0;
    let start, end, disposed = false, failed = false, previewCut = false;
    let revision = 0;
    const current = () => valid() && !disposed;
    const activeOffset = () => original ? 0 : offset;
    const play = button("播放", toggle, "play", "rc-primary");
    const repeat = button("循环", () => {
      loop = !loop;
      repeat.setAttribute("aria-pressed", String(loop));
    }, "repeat");
    repeat.setAttribute("aria-pressed", "true");
    const compare = button("对比原版", () => {
      original = !original;
      restart();
    }, "compare");
    stage.append(film, overlay, shot, clock);
    controls.append(play, repeat, compare);
    monitor.append(stage, track, controls);
    const offsetHeader = box("heading"), value = node("output");
    offsetHeader.append(node("strong", assembly ? "取用来源" : fixed ? "选段偏移" : "切点偏移"), value);
    const slider = range(fixed ? "选段偏移帧数" : "切点偏移帧数", minimum, maximum, 0);
    const presets = box("presets");
    const before = button(fixed ? "前移一帧" : "提前半秒", () => adjust(fixed ? offset-1 : -half));
    const zero = button("归零", () => adjust(0));
    const after = button(fixed ? "后移一帧" : "延后半秒", () => adjust(fixed ? offset+1 : half));
    const half = Math.max(1, Math.round(fps / 2));
    before.disabled = minimum > -half;
    after.disabled = maximum < half;
    slider.disabled = minimum === maximum;
    presets.append(before, zero, after);
    const times = hint("");
    const limits = hint(slider.disabled ? "没有多余画格，切点已锁定。" :
      "可调 " + signed(minimum) + " 至 " + signed(maximum) + " 帧 · 方向键逐帧微调");
    const sound = box("sound"), loader = node("input");
    const pick = button("导入音乐", () => loader.click(), "sound");
    const remove = button("移除", () => {
      pause();
      clearMusic();
      original = false;
      setOverlay();
      refresh();
      sync(true);
      report();
    });
    const snap = button("对齐节拍", () => adjust(analysis.suggestion));
    const musicButtons = box("row"), sourceNote = hint(""), findings = hint("");
    const volumeLine = node("label", undefined, "rc-volume"), volume = range("配乐音量", 1, 100, 35);
    const gain = node("output");
    volumeLine.append("配乐", volume, gain);
    loader.type = "file";
    loader.hidden = true;
    loader.accept = ".mp3,.wav,.flac,.ogg,.m4a";
    musicButtons.append(pick, snap, remove);
    sound.append(loader, musicButtons, sourceNote, volumeLine, findings);
    tools.append(offsetHeader);
    if (!assembly) tools.append(slider, limits, presets);
    tools.append(times);
    if (fixed) {
      const jumps = box("row");
      const locate = frame => { pause(); previewCut = false; seekTo(frame); };
      jumps.append(button("看首帧", () => locate(cut)), button("看末帧", () => locate(data.end_frame-1)),
        button("试听开场", () => { locate(start); playNow(); }),
        button("试听尾部", () => { locate(Math.max(cut, data.end_frame-Math.round(fps))); playNow(); }));
      const mix = data.has_mix ? "及已有配乐" : "";
      const reuse = Array.from({length:data.count}, (_,i) => i+1).filter(i => i !== data.shot).map(pad);
      tools.append(jumps, hint("固定本镜 " + (data.end_frame-cut) + " 帧 · " + fps.toFixed(3).replace(/\.?0+$/, "") +
        " fps · " + data.size.join("×") + (data.flip ? " · 左右镜像" : "") + "。复用第 " + reuse.join("、") + " 镜。"),
        hint("保留采用版的" + data.sound + mix + "，不移动声音。" +
          (data.other_mix ? "来源版的额外配乐不会带入。" : "") + "请试听两端，核对动作接续与口型。"));
    } else tools.append(sound);
    const main = box("grid"), footer = box("footer"), question = box("confirm");
    const commit = button("另存候选", () => {
      pause();
      question.hidden = false;
      footer.hidden = main.hidden = true;
      explanation.textContent = fixed ? ("第 " + data.shot + " 镜取第 " + data.source_version +
        " 版的第 " + (data.take_in+offset) + " 至 " + (data.take_out+offset-1) +
        " 帧。相邻切点、其他镜头和原声不动，首尾接续需复核。另存后不改变采用版。") : "第 " + left + " → " + (left + 1) + " 镜，" + shiftLabel(offset) +
        "。保留原时间线声音" + (local ? "，从片头混入「" + local.name + "」" + volume.value + "%" : "") +
        "。片长保持 " + data.seconds.toFixed(2) + " 秒，已采用版不变。";
      cancel.focus();
    }, null, "rc-primary");
    const explanation = hint("");
    const cancel = button("继续调整", () => {
      question.hidden = true;
      footer.hidden = main.hidden = false;
      refresh();
      commit.focus();
    });
    const confirm = button("确认另存", () => {
      if (!commit.disabled) return save({offset, music:local?.bytes || null, gain:Number(volume.value)/100});
      report("请返回调整，确认画面和配乐均能播放。", true);
    }, null, "rc-primary");
    const choices = box("row");
    choices.append(cancel, confirm);
    question.append(node("h3", "另存剪辑候选？"), explanation, choices);
    question.hidden = true;
    footer.append(hint("原声位置和总时长不变，另存后可对比。"), commit);
    main.append(monitor, tools);
    view.append(main, footer, question);
    function shiftLabel(n) {
      return !n ? "切点未变" : (n < 0 ? "提前 " : "延后 ") + Math.abs(n) + " 帧";
    }
    function clearMusic() {
      music.pause();
      music.removeAttribute("src");
      music.load();
      if (local) URL.revokeObjectURL(local.url);
      local = null;
      analysis = null;
    }
    loader.onchange = () => {
      const file = loader.files?.[0];
      loader.value = "";
      if (!file || data.has_mix || !current()) return;
      if (!/\.(mp3|wav|flac|ogg|m4a)$/i.test(file.name) || !file.size || file.size > 14 * 1024 ** 2)
        return report("请选择不超过 14 MiB 的 MP3、WAV、FLAC、Ogg 或 M4A 文件。", true);
      pause();
      let bytes;
      return request("beats", async () => ({music:bytes = await fileBytes(file)}), result => {
        clearMusic();
        local = {url:URL.createObjectURL(file), name:file.name, bytes};
        analysis = result;
        original = false;
        music.src = local.url;
        setOverlay();
        refresh();
        sync(true);
      }, "正在本地分析音乐节奏…");
    };
    function volumeChange() {
      gain.textContent = volume.value + "%";
      music.volume = Number(volume.value) / 100;
    }
    volume.oninput = volumeChange;
    volumeChange();
    function draw() {
      const pixelRatio = Math.min(2, window.devicePixelRatio || 1);
      const w = waveform.width = Math.max(1, Math.round(track.clientWidth * pixelRatio));
      const h = waveform.height = Math.max(1, Math.round(track.clientHeight * pixelRatio));
      const ctx = waveform.getContext("2d");
      if (!ctx) return;
      const x = frame => w * (frame - start) / (end - start);
      const split = x(fixed ? cut : cut + activeOffset());
      ctx.fillStyle = "#22394d";
      ctx.fillRect(0, 0, split, h);
      ctx.fillStyle = "#403932";
      ctx.fillRect(split, 0, w - split, h);
      if (fixed) {
        ctx.fillStyle = "#294960";
        ctx.fillRect(split, 0, x(data.end_frame)-split, h);
        ctx.fillStyle = "#a7d8ff";
        ctx.fillRect(x(data.end_frame)-1, 0, pixelRatio*2, h);
      }
      if (analysis && !original) {
        const {peaks, duration, beats, accents} = analysis;
        const step = 3 * pixelRatio;
        for (let px=0;px<w;px+=step) {
          const t = (start + (end - start)*px/w) / fps;
          const level = peaks[Math.floor(peaks.length*t/duration)] || 0;
          ctx.fillStyle = px < split ? "#94bfde" : "#e2c5a2";
          const size = Math.min(h*.68, Math.max(1, level*h*.68));
          ctx.fillRect(px,(h-size)/2,step*.62,size);
        }
        const marks = beats.length ? beats : accents;
        ctx.fillStyle = "#e5ebf9a0";
        for (const t of marks) ctx.fillRect(x(t*fps), 0, pixelRatio, h*.21);
      } else {
        ctx.fillStyle = "#f4f6fb55";
        for (let n=Math.ceil(start/fps*4);n*fps/4<end;n++) {
          ctx.fillRect(x(n*fps/4), h*.5, pixelRatio, n%4 ? h*.08 : h*.28);
        }
      }
      ctx.fillStyle = "#f9cb8a";
      ctx.fillRect(x(cut),0,pixelRatio,h);
      ctx.fillStyle = "#a7d8ff";
      ctx.fillRect(split-1,0,pixelRatio*2,h);
    }
    const resize = new ResizeObserver(draw);
    resize.observe(track);
    function refresh() {
      // Keep both cuts within the same audition window when switching A/B.
      if (fixed) {
        start = Math.max(0, cut-Math.round(fps*1.25));
        end = Math.min(Math.round(data.seconds*fps), data.end_frame+Math.round(fps*1.25));
      } else {
        start = Math.max(cut-((data.left_duration??(data.left_out-data.left_in))),cut+Math.min(0,offset)-Math.round(fps*2.5));
        end = Math.min(cut+(data.right_duration??(data.right_out-data.right_in)),cut+Math.max(0,offset)+Math.round(fps*2.5));
      }
      seek.min = start;
      seek.max = end-1;
      compare.disabled = !assembly && !offset && !local;
      compare.lastChild.textContent = original ? "回到调整版" : "对比原版";
      compare.setAttribute("aria-pressed", String(original));
      commit.disabled = failed || original || compare.disabled || !!(local && music.error);
      value.textContent = signed(activeOffset()) + " 帧 / " + (activeOffset()/fps).toFixed(2) + " s";
      slider.value = activeOffset();
      if (!fixed) {
        slider.setAttribute("aria-valuetext", shiftLabel(activeOffset()));
        times.textContent = pad(left) + " 镜  " + (((data.left_duration??(data.left_out-data.left_in))+activeOffset())/fps).toFixed(2) +
          " s　·　" + pad(left+1) + " 镜  " + (((data.right_duration??(data.right_out-data.right_in))-activeOffset())/fps).toFixed(2) + " s";
      } else {
        const a = activeOffset();
        const rangeText = "第 " + (data.take_in+a) + " 至 " + (data.take_out+a-1) + " 帧";
        times.textContent = original ? "正在对照采用版。" :
          "源片 " + data.source_frames + " 帧 · 取 " + rangeText + "（从 0 起算）";
        slider.setAttribute("aria-valuetext", rangeText);
        if (assembly) value.textContent = original ? "采用版" : "第 " + data.source_version + " 版 · " + pad(data.shot) + " 镜";
        before.disabled = original || offset <= minimum;
        after.disabled = original || offset >= maximum;
        slider.disabled = original || minimum === maximum;
      }
      zero.disabled = !offset && !original;
      pick.hidden = data.has_mix;
      pick.lastChild.textContent = local ? "换音乐" : "导入音乐";
      remove.hidden = snap.hidden = volumeLine.hidden = findings.hidden = !local;
      volume.disabled = original;
      snap.disabled = !Number.isInteger(analysis?.suggestion);
      if (local) {
        sourceNote.textContent = local.name;
        findings.textContent = (analysis.message || "") +
          (snap.disabled ? " 当前范围内没有可对齐的拍点。" : analysis.suggestion === 0 ?
            " 原切点已对齐。" : " 建议" + shiftLabel(analysis.suggestion) + "。") +
          (analysis.duration + .001 < data.seconds ? " 配乐不足全片时长，结尾保留原声。" : "");
      } else sourceNote.textContent = data.has_mix ? "本版已有配乐。更换音乐请从混音前的版本另存。" :
        "从片头开始混入，自动分析可对齐的拍点。";
      draw();
      paint();
    }
    function setOverlay() {
      const shift = activeOffset();
      if (fixed) {
        extra = !original && (assembly || shift) ?
          {base:data.mapped&&assembly?cut:data.take_in+shift, from:cut, to:data.end_frame} : null;
        if (extra) {
          overlay.style.transform = data.flip && !data.mapped ? "scaleX(-1)" : "";
          if (source !== data.source_url) overlay.src = source = data.source_url;
        } else overlay.pause();
        return;
      }
      extra = shift ? {
        base: shift > 0 ? data.left_out : data.right_in,
        from: cut + Math.min(0, shift), to: cut + Math.max(0, shift)
      } : null;
      if (extra) {
        const target = shift > 0 ? data.left_url : data.right_url;
        overlay.style.transform = (shift > 0 ? data.left_flip : data.right_flip) ? "scaleX(-1)" : "";
        if (source !== target) {
          source = target;
          overlay.src = source;
        }
      }
    }
    function elapsed(t) {
      return Math.max(0, t/fps);
    }
    function paint() {
      if (disposed) return;
      const frame = clamp(Math.floor(film.currentTime*fps + .0001), start, end-1);
      if (!fixed) {
        shot.textContent = (original ? "原版" : "试剪") + "　" + pad(frame < cut + activeOffset() ? left : left+1) + " 镜";
      } else {
        const label = frame < cut ? "前段" : frame >= data.end_frame ? "后段" : pad(data.shot) + " 镜";
        shot.textContent = (extra ? "试剪" : "原版") + "　" + label;
      }
      clock.textContent = elapsed(frame).toFixed(2) + " s";
      head.style.left = 100*(frame-start)/(end-start) + "%";
      seek.value = frame;
      seek.setAttribute("aria-valuetext", clock.textContent);
      overlay.hidden = !extra || frame < extra.from || frame >= extra.to;
    }
    // All seeks refer to the same film time, including tracks that begin mid-window.
    function sync(force) {
      const t = film.currentTime, frame = t*fps;
      if (extra) {
        const showSoon = frame >= extra.from-fps*.4 && frame < extra.to;
        const expected = elapsed(extra.base + Math.max(extra.from, frame) - cut);
        if (!showSoon || frame < extra.from && extra.base + frame - cut < 0) {
          overlay.pause();
        } else {
          const position = elapsed(extra.base + frame - cut);
          if (force || (!overlay.seeking && Math.abs(overlay.currentTime-position) > .09)) overlay.currentTime = position;
          if (!film.paused && overlay.paused && !overlay.ended) {
            overlay.play().catch(e => { if (e.name !== "AbortError") mediaFailure(); });
          }
        }
        if (force && !showSoon) overlay.currentTime = expected;
      }
      if (local && !original && !music.error) {
        if (t >= music.duration) music.pause();
        else {
          if (force || (!music.seeking && Math.abs(music.currentTime-t) > .09)) music.currentTime = t;
          if (!film.paused && music.paused) music.play().catch(e => {
            if (current() && e.name !== "AbortError") report("浏览器无法播放配乐，请核对格式。", true);
          });
        }
      }
      paint();
    }
    function pause() {
      ++revision;
      cancelAnimationFrame(raf);
      film.pause();
      overlay.pause();
      music.pause();
      play.replaceChildren(glyph("play"), "播放");
    }
    function seekTo(frame) {
      const target = clamp(frame, start, end-1);
      film.currentTime = (target+.01)/fps;
      sync(true);
    }
    function tick() {
      if (!current() || document.hidden || !view.isConnected) return pause();
      if (film.ended || film.currentTime*fps >= end) {
        pause();
        if (loop) {
          seekTo(start);
          playNow();
        } else seekTo(end-1);
        return;
      }
      sync(false);
      raf = requestAnimationFrame(tick);
    }
    function playNow() {
      if (!current() || failed) return;
      const run = ++revision;
      cancelAnimationFrame(raf);
      if (previewCut || film.ended || film.currentTime*fps >= end-1 || film.currentTime*fps < start) seekTo(start);
      previewCut = false;
      play.replaceChildren("暂停");
      film.play().catch(e => {
        if (current() && revision === run && e.name !== "AbortError") {
          pause();
          report("无法播放，请检查媒体文件后重试。", true);
        }
      });
      sync(true);
      raf = requestAnimationFrame(tick);
    }
    function toggle() {
      if (film.paused) playNow();
      else pause();
    }
    function restart() {
      pause();
      setOverlay();
      refresh();
      seekTo(start);
      playNow();
    }
    function adjust(frames) {
      offset = clamp(Math.round(frames), minimum, maximum);
      original = false;
      if (fixed) {
        pause();
        setOverlay();
        refresh();
        seekTo(clamp(Math.floor(film.currentTime*fps), cut, data.end_frame-1));
      } else restart();
    }
    seek.oninput = () => { pause(); previewCut = false; seekTo(Number(seek.value)); };
    slider.oninput = () => {
      if (!film.paused) resume = true;
      pause();
      original = false;
      previewCut = true;
      offset = Number(slider.value);
      setOverlay();
      refresh();
      seekTo(fixed ? cut : cut + offset - (offset > 0 ? 1 : 0));
    };
    slider.onchange = () => { if (resume) restart(); resume = false; };
    function mediaFailure() {
      if (!current()) return;
      failed = true;
      pause();
      play.disabled = commit.disabled = true;
      report("无法播放当前片段，请检查原片能否在浏览器中解码。", true);
    }
    film.onerror = overlay.onerror = mediaFailure;
    music.onerror = () => {
      if (local && current()) {
        commit.disabled = true;
        report("浏览器无法试听此文件。请换用可播放的格式，或移除配乐。", true);
      }
    };
    film.onloadedmetadata = () => { if (current() && !film.currentTime) seekTo(start); };
    film.onseeked = () => { if (current()) sync(true); };
    film.src = data.film_url;
    setOverlay();
    view.onkeydown = e => {
      if (e.key === " " && !e.isComposing && !["BUTTON","INPUT","SELECT","TEXTAREA"].includes(e.target.tagName)) {
        e.preventDefault();
        toggle();
      }
    };
    document.addEventListener("visibilitychange", () => { if (document.hidden) pause(); }, {signal});
    return {view, pause, refresh, dispose() {
      disposed = true;
      pause();
      clearMusic();
      resize.disconnect();
      for (const element of [overlay, film]) {
        element.removeAttribute("src");
        element.load();
      }
    }};
  }

  function inspectionView(data, left, request, report) {
    const view = box("visual"), pair = box("pair"), detail = box("checks");
    const summary = node("p", data.summary, "rc-summary");
    const row = box("row");
    const marks = [null, null];
    let shown = "";
    const compare = button("比较选区", () => {
      if (!marks.every(Boolean)) return;
      request("visual", {left_roi:marks[0],right_roi:marks[1]}, result => {
        shown = JSON.stringify(marks);
        show(result);
        update();
      }, "正在对照两个选区的像素…");
    }, "compare", "rc-primary");
    const clear = button("清除选区", () => {
      marks.fill(null);
      for (const frame of pair.querySelectorAll(".rc-region")) frame.hidden = true;
      update();
    });
    function show(result) {
      summary.textContent = result.summary;
      detail.replaceChildren();
      for (const item of result.checks) {
        const line = box("check");
        line.dataset.state = item.level;
        line.append(node("strong", item.name),
          node("span", {review:"建议复核",ok:"相近",unknown:"依据不足"}[item.level] || "待核对"),
          node("p", item.detail));
        detail.append(line);
      }
    }
    function update() {
      const same = shown === JSON.stringify(marks);
      if (shown && !same) { shown = ""; show(data); }
      clear.disabled = !marks.some(Boolean);
      compare.disabled = !marks.every(Boolean) || same;
      report();
    }
    const selectors = [], spot = data.metrics?.local_change;
    for (const i of [0,1]) {
      const frame = node("figure"), img = node("img"), region = node("span", "", "rc-region");
      const screen = button("", () => {}, null, "rc-select");
      const label = pad(left+i) + " 镜 · " + (i ? "开场" : "收尾");
      frame.append(node("figcaption", label), screen);
      screen.setAttribute("aria-label", label + "，点选或拖动框选，方向键移动，Shift 加方向键调整大小");
      screen.append(img, region);
      img.alt = label;
      img.draggable = false;
      img.src = i ? data.right_image : data.left_image;
      region.hidden = true;
      pair.append(frame);
      let origin;
      function point(e) {
        const rect = img.getBoundingClientRect();
        return [clamp((e.clientX-rect.left)/rect.width, 0, 1),clamp((e.clientY-rect.top)/rect.height, 0, 1)];
      }
      function set(x,y,w,h) {
        w = clamp(w, Math.max(.1, 6/img.naturalWidth), 1);
        h = clamp(h, Math.max(.1, 6/img.naturalHeight), 1);
        x = clamp(x, 0, 1-w);
        y = clamp(y, 0, 1-h);
        marks[i] = [x,y,w,h];
        region.hidden = false;
        Object.assign(region.style, {left:x*100+"%",top:y*100+"%",width:w*100+"%",height:h*100+"%"});
        update();
      }
      selectors.push({img,set});
      screen.onpointerdown = e => {
        if (e.button !== 0 || !img.naturalWidth || origin) return;
        origin = {id:e.pointerId, point:point(e)};
        screen.setPointerCapture(e.pointerId);
      };
      function drag(e) {
        if (origin?.id !== e.pointerId) return;
        const [x,y] = point(e), [a,b] = origin.point;
        if (Math.max(Math.abs(x-a), Math.abs(y-b)) < .02) set(x-.18,y-.18,.36,.36);
        else set(Math.min(x,a),Math.min(y,b),Math.abs(x-a),Math.abs(y-b));
      }
      screen.onpointermove = drag;
      screen.onpointerup = e => {drag(e);origin = null;};
      screen.onlostpointercapture = () => {origin = null;};
      screen.onclick = e => { if (!e.detail && img.naturalWidth) set(.32,.32,.36,.36); };
      screen.onkeydown = e => {
        if (!img.naturalWidth || !["ArrowLeft","ArrowRight","ArrowUp","ArrowDown"].includes(e.key)) return;
        e.preventDefault();
        const dx = e.key === "ArrowLeft" ? -.02 : e.key === "ArrowRight" ? .02 : 0;
        const dy = e.key === "ArrowUp" ? -.02 : e.key === "ArrowDown" ? .02 : 0;
        const [x,y,w,h] = marks[i] || [.32,.32,.36,.36];
        if (e.shiftKey) set(x,y,w+dx,h+dy);
        else set(x+dx,y+dy,w,h);
      };
    }
    row.append(compare, clear);
    if (spot) row.append(button("定位色差", () => {
      if (selectors.some(({img}) => !img.naturalWidth)) return report("请等两幅画面加载完成。", true);
      for (const {set} of selectors) set(spot.x-.12,spot.y-.12,.24,.24);
      report("已定位同一画面坐标。可分别调整两个框，再比较选区。");
    }));
    row.append(hint("在两张图上各框选同一处细节。"));
    view.append(pair, row, summary, detail, hint("按已采用版画面检查，不包含未保存的试剪。差异也可能来自有意换景或运镜。"));
    show(data);
    update();
    return view;
  }
  return {open, close};
})();
