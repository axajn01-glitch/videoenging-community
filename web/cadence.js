// Tap a rhythm against one draft. No global keyboard handler, clock or storage.
(function (root) {
  "use strict";

  const sum = parts => parts.reduce((a, b) => a + b, 0);
  const seconds = ms => String(ms / 1000);
  const valid = ms => Number.isInteger(ms) && ms >= 100 && ms <= 600000;
  const number = n => String(n).padStart(2, "0");
  const numbers = xs => xs.map(number).join("、") || "无";
  const make = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  function button(text, fn, cls = "db-button") {
    const b = make("button", text, cls);
    b.type = "button";
    b.onclick = fn;
    return b;
  }

  // Absolute timestamps quantized once. Repeatedly rounding elapsed seconds
  // would cause the sum of adjacent intervals to drift away from the final tap.
  function recorder(count) {
    if (!Number.isInteger(count) || count < 1 || count > 12) throw Error("需要 1 至 12 镜。");
    let anchor = null, parts = [];
    const history = [];
    const remember = () => {
      history.push(parts.slice());
      if (history.length > 64) history.shift();
    };
    return {
      get parts() { return parts.slice(); },
      get recording() { return anchor !== null; },
      get canUndo() { return history.length > 0 || anchor !== null; },
      pause() { anchor = null; },
      tap(stamp) {
        if (!Number.isFinite(stamp) || stamp < 0) throw Error("计时不可用，请重新起拍。");
        if (parts.length >= count) throw Error("已录完所有镜头，可修订或重新敲击。");
        const now = Math.round(stamp);
        if (anchor === null) { anchor = now; return; }
        const delta = now - anchor;
        if (delta < 100) throw Error("两次敲击至少间隔 0.1 秒。");
        if (delta > 600000) {
          anchor = null;
          throw Error("单镜超过 600 秒，请重新起拍。已录各段保持不变。");
        }
        remember();
        parts.push(delta);
        anchor = parts.length === count ? null : now;
      },
      edit(i, ms) {
        if (!Number.isInteger(i) || i < 0 || i >= parts.length || !valid(ms))
          throw Error("每段 0.1 至 600 秒，最多三位小数。");
        if (parts[i] === ms) return;
        remember();
        parts[i] = ms;
        anchor = null;
      },
      undo() {
        anchor = null;
        if (history.length) parts = history.pop();
      },
      reset() {
        if (parts.length) remember();
        anchor = null;
        parts = [];
      }
    };
  }

  function retime(shots, parts) {
    if (!parts.length || parts.length > shots.length || !parts.every(valid))
      throw Error("请先为每一段节奏指定有效时长。");
    const next = structuredClone(shots);
    parts.forEach((v, i) => { next[i].duration = v / 1000; });
    return next;
  }

  function attach(header, ctx) {
    const {shots} = ctx;
    const launch = button("敲节奏", toggle);
    launch.setAttribute("aria-expanded", "false");
    header.append(launch);
    let panel;
    function close() {
      panel?.remove();
      panel = null;
      launch.setAttribute("aria-expanded", "false");
      launch.focus({preventScroll:true});
    }
    function toggle() {
      if (panel) { close(); return; }
      ctx.stop();
      const count = shots.length, take = recorder(count);
      const base = shots.map(s => Math.round(s.duration * 1000));
      const session = panel = make("section", null, "cd-tap");
      const caption = make("strong");
      const hint = make("span", null, "db-muted");
      const top = make("div", null, "db-row");
      const pad = button("", mark, "cd-pad");
      const trace = make("span", null, "cd-trace");
      const guide = make("span");
      const rows = make("div", null, "cd-rows");
      const info = make("span", "", "db-muted");
      info.setAttribute("role", "status");
      const controls = make("div", null, "db-row");
      const undo = button("撤销", () => { take.undo(); draw(); pad.focus(); });
      const reset = button("重新敲击", () => { take.reset(); draw(); pad.focus(); });
      const cancel = button("退出", close);
      const apply = button("用于预演", applyToDraft, "db-primary");
      function ready() {
        if (panel !== session || !session.isConnected) return false;
        if (ctx.live()) return true;
        info.textContent = "先处理未保存的修改。如分镜已变化，请重新打开。";
        return false;
      }
      function applyToDraft() {
        if (!ready() || apply.disabled) return;
        try {
          ctx.preview(retime(shots, take.parts));
          close();
        } catch (error) { info.textContent = error.message; }
      }
      function mark(e) {
        if (!ready()) return;
        try {
          take.tap(e.timeStamp);
          draw();
          if (!root.VEAppearance?.reduced() && !root.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
            trace.animate?.([{opacity:1, transform:"scale(.5)"}, {opacity:0, transform:"scale(1.5)"}],
              {duration:root.VEMotion?.ms("morph") ?? 220, easing:root.VEMotion?.ease("ease") ?? "ease-out"});
          }
        } catch (error) { draw(); info.textContent = error.message; }
      }
      pad.onkeydown = e => {
        if (e.key !== " " || e.isComposing || e.altKey || e.metaKey || e.ctrlKey || e.shiftKey) return;
        e.preventDefault();
        if (!e.repeat) mark(e);
      };
      // Leaving the pad suspends timing. Time spent typing must never stretch the next shot.
      pad.onblur = () => { take.pause(); summary(); };
      session.onkeydown = e => {
        if (e.key === "Escape" && !e.isComposing) {
          e.preventDefault(); e.stopPropagation(); close();
        }
      };
      function summary() {
        const parts = take.parts, n = parts.length, full = n === count;
        const total = sum(parts) + sum(base.slice(n));
        caption.textContent = "已录 " + n + " / " + count + " 镜";
        hint.textContent = "预演共 " + seconds(total) + " 秒" + (full ? "" : " · 未录镜头保留原时长");
        guide.textContent = full ? "录入完成，可直接修订秒数" :
          (take.recording ? "敲击结束第 " + number(n + 1) + " 镜" :
            "点击或按空格，开始第 " + number(n + 1) + " 镜");
        pad.setAttribute("aria-disabled", String(full));
        undo.disabled = !take.canUndo;
        reset.disabled = !n && !take.recording;
        apply.disabled = !parts.some((t, i) => t !== base[i]);
        if (!n) info.textContent = "每次敲击结束上一镜，同时开始下一镜。仅影响预演。";
        else info.textContent = "已录 " + seconds(sum(parts)) + " 秒 · " +
          (apply.disabled ? "与原时长一致。" : "预览改动后可取消，保存草稿才会留存。");
      }
      function draw() {
        summary();
        const parts = take.parts;
        rows.replaceChildren(...parts.map((ms, i) => {
          const label = make("label");
          const input = make("input");
          input.type = "number";
          input.step = "0.001";
          input.min = "0.1";
          input.max = "600";
          input.value = seconds(ms);
          input.setAttribute("aria-label", "第 " + (i + 1) + " 镜预演秒数");
          input.onchange = () => {
            try {
              if (!input.validity.valid) throw Error("每段 0.1 至 600 秒，最多三位小数。");
              take.edit(i, Math.round(Number(input.value) * 1000));
              summary();
            } catch (error) {
              input.value = seconds(take.parts[i]);
              info.textContent = error.message + " 已恢复原值。";
            }
          };
          label.append(make("span", number(i + 1)), input, make("span", "秒"));
          return label;
        }));
      }
      top.append(caption, hint);
      pad.append(trace, guide);
      controls.append(undo, reset, cancel, apply);
      session.append(top, pad, rows, info, controls);
      header.append(session);
      launch.setAttribute("aria-expanded", "true");
      draw();
      if (ready()) pad.focus();
      else { pad.disabled = true; cancel.focus(); }
    }
  }

  // Read from the same per-user, device-filtered receipts as the advanced
  // settings panel. A two-hour film is never a time sample for a one-shot pickup.
  function scopeOf(ctx) {
    const all = ctx.shots.map((_, i) => i + 1);
    if (!ctx.job) return "新拍 " + numbers(all) + " · 不复用源片";
    return "重拍 " + number(ctx.retake) + " · 复用 " + numbers(all.filter(i => i !== ctx.retake));
  }
  function report(ctx, caps, estimate) {
    const {project:p, shots, film, job, retake} = ctx;
    const rows = [];
    const add = (key, value, warn = false) => rows.push({key, value, warn});
    const pick = Boolean(job);
    const available = (caps.models || []).filter(m => m?.available === true &&
      m.task === caps.task && ["h3", "wan", "auto"].includes(m.id));
    const source = pick && p.versions?.find(v => v.job === job);
    const models = available.filter(m => pick ? m.id === source?.video_model : m.selected === true);
    const model = models.length === 1 ? models[0] : null;
    const prefix = pick ? "来源版" : "新拍";
    if (!model) add("模型", prefix + "模型未核实，请检查本机组件。", true);
    else if (model.id === "auto") add("模型", prefix + "使用自动选型，实际模型以制作检查为准。");
    else add("模型", prefix + " · " + model.label + " 在本机有记录，开拍时核验权重。");

    const free = Number.isFinite(caps.available_mb) && caps.available_mb >= 0 &&
      Number.isFinite(caps.total_mb) && caps.total_mb > 0 && caps.available_mb <= caps.total_mb;
    add("显存", (caps.device ? caps.device + " · " : "") +
      (free ? "打开时可用 " + caps.available_mb + " / " + caps.total_mb + " MiB" : "暂无可用显存读数。"));
    if (pick) {
      const target = shots.find(s => s.index === retake);
      const cuts = film?.cuts;
      const cut = cuts?.find(c => c.shot === retake);
      const frame = target?.frame_version;
      const missing = frame && !p.first_frames?.some(f => f.shot === retake && f.version === frame);
      if (!target || !cut || film.job !== job || cuts.length !== shots.length)
        add("素材", "来源版剪辑记录不完整，请先核对源片。", true);
      else if (missing) add("素材", "找不到来源版首帧记录，请核对素材。", true);
      else add("素材", (frame ? "沿用来源版首帧 V" + frame : "来源版未绑定独立首帧") +
        "。请保留源片和剪辑记录。");
      if (source?.music_mix) add("声音", "本次重拍会重建声音，额外配乐不会继承。", true);
    } else {
      const marked = (p.first_frames || []).filter(f => f.selected).map(f => f.shot);
      const missing = marked.some(i => !Number.isInteger(i) || i < 1 || i > shots.length) ||
        new Set(marked).size !== marked.length;
      const reference = p.reference_id;
      const lost = reference && !p.messages?.some(m =>
        m.kind === "reference" && m.payload?.id === reference &&
        m.payload.url === "/api/projects/" + p.id + "/assets/" + reference);
      if (missing || lost) add("素材", "参考图或首帧记录不完整，请核对后再拍。", true);
      else add("素材", (reference ? "有本片参考图" : "未指定本片参考图") +
        (marked.length ? " · 第 " + numbers(marked) + " 镜已选首帧" : " · 未单独选用首帧"));
    }
    const ratio = p.preferences?.effective?.aspect_ratio;
    const size = ratio === "横屏" ? [640,480] : ratio === "竖屏" ? [480,640] : null;
    const timing = !pick && size && model && model.id !== "auto" && caps.task === "粗剪" &&
      shots.length > 1 && estimate(caps, model.id, ...size);
    if (!timing) add("耗时", "暂时无法估算。" +
      (pick ? "单镜重拍不能套用全片工单。" : "没有同设备、模型、尺寸和时长的可比工单。"));
    else {
      const {low, high, n, rise, peak} = timing;
      const span = low === high ? low : low + "–" + high;
      add("耗时", (n === 1 ? "上次 " : "预计 ") + span + " 秒 · 本机同规格 " + n +
        " 次，" + size.join(" × ") + "，" + caps.seconds + " 秒");
      if (peak) add("整卡峰值", "历史采样 " + peak + " MiB，含其他程序。");
      if (free && rise > caps.available_mb) add("留意", "历史显存增量超过当前余量，建议关闭闲置程序。", true);
    }
    if (caps.notice) add("提示", caps.notice);
    return rows;
  }

  function resources(host, ctx) {
    if (!ctx.shots?.length) return;
    const details = make("details", null, "cd-budget");
    const list = make("dl");
    list.setAttribute("aria-live", "polite");
    const brief = make("summary", scopeOf(ctx) + "　·　核对制作资源");
    const {id} = ctx.project, epoch = switching, account = user, basis = veBasis(ctx.project);
    let pending;
    const live = () => details.isConnected && details.open && canUseDesk() &&
      account === user && epoch === switching && project?.id === id &&
      veBasis(project) === basis && (!ctx.live || ctx.live());
    details.ontoggle = async () => {
      pending?.abort();
      list.replaceChildren();
      if (!live()) return;
      const req = pending = new AbortController();
      list.append(make("dt", "正在读取本机记录…"));
      try {
        const result = await api("projects/" + encodeURIComponent(id) + "/assist",
          "POST", {action:"read"}, req.signal);
        if (!live() || req.signal.aborted) return;
        if (!result?.token || !result.caps || JSON.stringify(result.basis) !== basis)
          throw Error("stale");
        const rows = report(ctx, result.caps, veParamEstimate);
        list.replaceChildren();
        for (const {key, value, warn} of rows)
          list.append(make("dt", key), make("dd", value, warn ? "cd-note" : ""));
      } catch {
        if (live() && !req.signal.aborted)
          list.replaceChildren(make("dt", "未核实"), make("dd", "暂时无法估算。请刷新本机记录后重试。", "cd-note"));
      }
    };
    details.append(brief, list);
    host.append(details);
  }

  root.VeCadence = {attach, resources};
  if (typeof module !== "undefined" && module.exports)
    module.exports = {recorder, retime, attach, resources, report, scopeOf};
})(typeof window !== "undefined" ? window : globalThis);
