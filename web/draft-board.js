// Draft-only controls. Changes go through the editor's preview, never a production job.
(function (root) {
  "use strict";
  const boards = new Map();
  const pad = n => String(n).padStart(2, "0");
  const seconds = ms => String(ms / 1000);
  const clock = ms => pad(Math.floor(ms / 60000)) + ":" + pad(Math.floor(ms / 1000) % 60) +
    "." + String(ms % 1000).padStart(3, "0");
  const signature = shots => JSON.stringify(shots.map(s => [s.id, s.text, s.origin, s.duration, s.locks]));
  function timeline(shots) {
    let total = 0;
    const cuts = shots.map(s => {
      const start = total;
      total += Math.round((s.duration > 0 && s.duration <= 600 ? s.duration : 5) * 1000);
      return {start, end: total};
    });
    // A cut itself is the first instant of the following shot. The end holds the last frame.
    function index(ms) {
      const found = cuts.findIndex(c => ms < c.end);
      return found < 0 ? cuts.length - 1 : found;
    }
    return {cuts, total, index};
  }
  function splitPoints(text) {
    const offsets = globalThis.Intl?.Segmenter ?
      Array.from(new Intl.Segmenter("zh").segment(text), s => s.index) :
      Array.from(text).reduce((a, c) => a.concat(a[a.length - 1] + c.length), [0]);
    const content = /[\p{L}\p{N}\p{So}]/u;
    return offsets.filter(i => content.test(text.slice(0, i)) && content.test(text.slice(i)));
  }
  function asset(ctx, shot) {
    const src = shot.origin != null && ctx.image?.(shot);
    return typeof src === "string" && /^\/api\/projects\/[\w-]+\/assets\/[\w-]+$/.test(src) ? src : "";
  }
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = "db-" + cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function button(title, listener, cls = "button", label = title) {
    const b = el("button", cls, title);
    b.type = "button";
    b.setAttribute("aria-label", label);
    b.addEventListener("click", listener);
    return b;
  }
  function input(type, label, value) {
    const node = el("input", "input");
    node.type = type;
    node.setAttribute("aria-label", label);
    if (value !== undefined) node.value = value;
    return node;
  }
  function frame(src, alt, fallback) {
    const holder = el("span", "image");
    if (!src) holder.append(fallback);
    else {
      const image = el("img");
      image.alt = alt;
      image.draggable = false;
      image.addEventListener("error", () => holder.replaceChildren(fallback));
      image.src = src;
      holder.append(image);
    }
    return holder;
  }
  function row(...children) {
    const box = el("div", "row");
    box.append(...children);
    return box;
  }
  function option(label, n) {
    const item = el("option", null, label);
    item.value = String(n);
    return item;
  }
  function warn(view, message) {
    view.note.textContent = message;
  }
  function preview(view, label, mutate) {
    if (boards.get(view.key) !== view) return;
    view.stop?.();
    warn(view, "");
    try {
      const shots = mutate();
      view.ctx.preview(shots, label);
      return shots;
    } catch (error) {
      warn(view, error.message || "请核对分镜后重试。");
    }
  }

  // Keep the preview clock separate from the draft history, including on precise seeks.
  function player(view) {
    const {ctx, root: panel} = view;
    const {shots} = ctx;
    const {cuts, total, index} = timeline(shots);
    let at = Math.min(view.position || 0, total), current = -1, running = false, raf, start;
    const area = el("div", "player");
    const still = el("div", "still");
    const info = el("div", "info");
    const title = el("strong", "time");
    const caption = el("div", "caption");
    const camera = el("div", "camera");
    const length = input("number", "本镜预演时长（秒）");
    length.min = "0.1"; length.max = "600"; length.step = "any";
    const save = button("预览调时", () => {
      stop();
      const duration = Number(length.value);
      if (!(duration >= .1 && duration <= 600)) {
        warn(view, "预演时长应在 0.1 到 600 秒之间。");
        return;
      }
      const target = shots[current];
      preview(view, "调整第 " + (current + 1) + " 镜预演时长",
        () => root.DraftCore.edit(shots, target.id, "duration", duration));
    });
    length.addEventListener("focus", () => stop());
    length.addEventListener("input", () => stop());
    info.append(title, caption, camera, row(length, el("span", "muted", "秒"), save));
    const screen = el("div", "screen");
    screen.append(still, info);
    const play = button("播放", () => running ? stop() : run(), "primary", "播放分镜预演");
    const prev = button("‹", () => jump(current - 1), "step", "上一镜");
    const next = button("›", () => jump(current + 1), "step", "下一镜");
    const stamp = el("span", "time");
    const seek = input("range", "预演播放位置");
    seek.min = "0"; seek.max = String(total); seek.step = "1";
    seek.addEventListener("input", () => { stop(); show(Number(seek.value)); });
    const track = el("div", "track");
    const segments = cuts.map((cut, i) => {
      const text = "第 " + (i + 1) + " 镜 · " + seconds(cut.start) + "–" + seconds(cut.end) + " 秒";
      const b = button(pad(i + 1), () => jump(i), "segment", text);
      b.title = text;
      b.style.flexGrow = String(cut.end - cut.start);
      track.append(b);
      return b;
    });
    const range = el("div", "range");
    range.append(seek);
    for (const {start} of cuts.slice(1)) {
      const tick = el("i", "tick");
      tick.style.left = 100 * start / total + "%";
      range.append(tick);
    }
    area.append(row(el("strong", null, "分镜预演"), el("span", "muted", "仅用已有首帧 · 不改成片")),
      screen, range, track, row(prev, play, next, stamp));
    function show(ms) {
      at = view.position = Math.min(total, Math.max(0, Math.round(ms)));
      const i = index(at);
      seek.value = String(at);
      stamp.textContent = clock(at) + " / " + clock(total);
      seek.setAttribute("aria-valuetext", stamp.textContent);
      if (current === i) return;
      current = i;
      const shot = shots[i], cut = cuts[i];
      const src = asset(ctx, shot);
      still.replaceChildren(frame(src, "第 " + (i + 1) + " 镜参考首帧", el("span", "empty", "文字占位 · " + pad(i + 1))));
      title.textContent = "第 " + (i + 1) + " 镜　" + seconds(cut.start) + "–" + seconds(cut.end) + " 秒";
      caption.textContent = shot.text;
      const movement = root.DraftCore.fields(shot.text)["运镜"];
      camera.textContent = movement ? "运镜 · " + movement : "运镜未指定";
      length.value = seconds(cut.end - cut.start);
      segments.forEach((seg, n) => seg.setAttribute("aria-current", String(n === i)));
      prev.disabled = !i;
      next.disabled = i === shots.length - 1;
    }
    function stop() {
      if (!running) return;
      running = false;
      cancelAnimationFrame(raf);
      play.textContent = "播放";
      play.setAttribute("aria-label", "播放分镜预演");
    }
    function jump(i) { stop(); if (cuts[i]) show(cuts[i].start); }
    function step(now) {
      if (!running) return;
      if (!panel.isConnected || area.hidden || document.hidden || !area.getClientRects().length) return stop();
      show(now - start);
      if (at === total) stop();
      else raf = requestAnimationFrame(step);
    }
    function run() {
      if (at === total) show(0);
      running = true;
      play.textContent = "暂停";
      play.setAttribute("aria-label", "暂停分镜预演");
      start = performance.now() - at;
      raf = requestAnimationFrame(step);
    }
    view.stop = stop;
    show(at);
    return area;
  }

  function editForm(view, shot, action, anchor) {
    const {shots} = view.ctx, i = shots.indexOf(shot), form = view.form;
    const number = "第 " + (i + 1) + " 镜";
    const text = shot.text;
    const structure = (op, arg, target = shot.id) => root.DraftCore.structure(shots, op, target, arg);
    const close = () => { form.replaceChildren(); anchor.focus(); };
    const go = (label, fn) => row(button("预览" + label, () => preview(view, label + " · " + number, fn), "primary"),
      button("取消", close));
    warn(view, "");
    form.replaceChildren();
    if (action === "insert") {
      const where = el("select", "input");
      where.setAttribute("aria-label", "插入位置");
      where.append(option(number + "之后", i), option(number + "之前", i - 1));
      const field = el("textarea", "text");
      field.rows = 2;
      field.placeholder = "写下新镜头里的动作…";
      field.setAttribute("aria-label", "新分镜内容");
      form.append(where, field, go("插入", () => structure("insert", field.value, shots[+where.value]?.id ?? null)));
      field.focus();
    } else if (action === "move") {
      const target = el("select", "input");
      target.setAttribute("aria-label", "调整后的镜号");
      shots.forEach((_, j) => {
        if (j !== i) target.append(option("第 " + (j + 1) + " 镜", j + 1));
      });
      form.append(row(el("span", "muted", number + "移至"), target,
        go("改序", () => structure("move", Number(target.value)))));
      target.focus();
    } else if (action === "split") {
      const offsets = splitPoints(text);
      if (!offsets.length) return warn(view, "这条分镜太短，无法拆成两镜。");
      const slider = input("range", "拆分位置");
      slider.min = "0"; slider.max = String(offsets.length - 1); slider.step = "1";
      const initial = offsets.findIndex(n => n >= text.length / 2 && /[。！？；，、]/u.test(text[n - 1]));
      slider.value = String(initial === -1 ? Math.floor(offsets.length / 2) : initial);
      const first = el("div", "piece"), second = el("div", "piece");
      function paint() {
        const at = offsets[+slider.value];
        first.textContent = "① " + text.slice(0, at).trim();
        second.textContent = "② " + text.slice(at).trim();
        slider.setAttribute("aria-valuetext", "在“" + text.slice(0, at).slice(-8) + "”后拆分");
      }
      paint();
      slider.addEventListener("input", paint);
      form.append(el("span", "muted", "调整 " + number + " 的拆分位置"), slider, first, second,
        go("拆分", () => structure("split", offsets[+slider.value])));
      slider.focus();
    }
  }

  // Text candidates stay local to this draft. Selecting a descendant keeps its path intact.
  function choose(candidates, item, on) {
    item.chosen = on;
    if (on) {
      for (let prev = item.parent; prev; prev = prev.parent) prev.chosen = true;
    } else {
      for (const candidate of candidates) {
        if (candidate.parent && !candidate.parent.chosen) candidate.chosen = false;
      }
    }
    return candidates.filter(c => c.chosen);
  }
  function discard(view) {
    view.branch = null;
    view.candidates.replaceChildren();
    view.strip.querySelector("[data-branch]")?.removeAttribute("data-branch");
    warn(view, "");
  }
  async function continueFrom(view, shot, parent) {
    const {ctx} = view;
    if (view.branch && view.branch.id !== shot.id) {
      return warn(view, "请先选用或放弃已有候选，再从另一镜续写。");
    }
    const branch = view.branch ??= {id: shot.id, source: shot.text, nodes: []};
    if (branch.busy) return;
    const chain = [];
    for (let p = parent; p; p = p.parent) chain.unshift(p.text.trim());
    if (chain.some(t => !t || [...t].length > 800)) return warn(view, "请先补全上游候选，每镜不超过 800 字。");
    branch.busy = true;
    warn(view, "");
    drawCandidates(view);
    try {
      const result = await ctx.continueShot(shot, chain);
      const list = result?.choices ?? result;
      if (boards.get(view.key) !== view || branch !== view.branch) return;
      const texts = [...new Set((Array.isArray(list) ? list : [list])
        .filter(t => typeof t === "string").map(t => t.trim()).filter(Boolean))].slice(0, 3);
      if (!texts.length) throw Error("未收到可用的文字建议，可重试或手动插入。");
      const children = texts.map((text, i) => ({
        name: parent ? parent.name + "." + (i + 1) : String.fromCharCode(65 + i),
        text, parent, chosen: false
      }));
      branch.nodes.splice(branch.nodes.indexOf(parent) + 1, 0, ...children);
      if (parent) parent.hasChildren = true;
      branch.focus = children[0];
    } catch (error) {
      if (branch === view.branch && boards.get(view.key) === view)
        warn(view, error.message || "续写未完成，已保留草稿。");
    } finally {
      if (branch === view.branch && boards.get(view.key) === view) {
        branch.busy = false;
        if (!branch.nodes.length) view.branch = null;
        drawCandidates(view);
      }
    }
  }
  function drawCandidates(view) {
    const panel = view.candidates;
    const {branch, ctx} = view;
    panel.replaceChildren();
    if (!branch) return;
    const index = ctx.shots.findIndex(s => s.id === branch.id);
    const source = ctx.shots[index];
    const stale = !source || source.text !== branch.source || branch.stale;
    const quit = button("全部放弃", () => {
      discard(view);
      view.strip.children[Math.max(0, index)]?.focus();
    });
    const title = stale ? "来源已变更 · 仅供查看" : "接在第 " + (index + 1) + " 镜之后";
    panel.append(row(el("strong", null, title), el("span", "muted", "文字候选 · 尚未加入"), quit));
    if (!stale) view.cards[index].dataset.branch = "true";
    if (branch.busy) {
      const progress = el("div", "muted", "正在本机续写…");
      progress.setAttribute("role", "status");
      panel.append(progress);
    }
    if (!branch.nodes.length) return;
    const selected = () => branch.nodes.filter(c => c.chosen);
    const picks = el("span", "muted");
    const adopt = button("预览组合", () => {
      const texts = selected().map(n => n.text.trim());
      if (texts.some(t => !t)) return warn(view, "有空白候选，请先补写或取消勾选。");
      preview(view, "选用续写 · 第 " + (index + 1) + " 镜后", () => {
        const next = root.DraftCore.structure(ctx.shots, "insert", source.id, texts);
        branch.adopting = signature(next);
        return next;
      });
    }, "primary");
    const grid = el("div", "options");
    const checks = [];
    let autofocus;
    function update() {
      const choices = selected(), available = 12 - ctx.shots.length;
      checks.forEach((box, i) => { box.checked = branch.nodes[i].chosen; });
      adopt.disabled = stale || branch.busy || !choices.length || choices.length > available;
      picks.textContent = choices.length > available ? "最多再加入 " + available + " 镜" :
        choices.length ? "按顺序加入 " + choices.map(n => n.name).join(" → ") : "可多选，选择分支会一并保留上游候选";
    }
    for (const item of branch.nodes) {
      const card = el("div", "option");
      const check = input("checkbox", "选用候选 " + item.name);
      check.disabled = stale || branch.busy;
      checks.push(check);
      const label = el("label", "check");
      label.append(check, el("span", null, "候选 " + item.name));
      check.addEventListener("change", () => { choose(branch.nodes, item, check.checked); update(); });
      const text = el("textarea", "text");
      text.rows = 3;
      text.value = item.text;
      text.readOnly = stale || branch.busy;
      text.setAttribute("aria-label", "改写候选 " + item.name);
      text.addEventListener("input", () => { item.text = text.value; });
      if (item === branch.focus) autofocus = text;
      const extend = button(item.hasChildren ? "已展开" : "接着写", () => continueFrom(view, source, item),
        "button", "从候选 " + item.name + " 接着写");
      extend.disabled = stale || item.hasChildren || branch.busy ||
        item.name.split(".").length >= 12 - ctx.shots.length;
      card.append(row(label, extend), text);
      grid.append(card);
    }
    update();
    panel.append(grid, row(adopt, picks));
    if (autofocus) {
      branch.focus = null;
      autofocus.focus();
    }
  }

  function actions(view) {
    const {shots} = view.ctx;
    const active = view.selected;
    const shot = shots.find(s => active.includes(s.id));
    view.tools.replaceChildren();
    view.form.replaceChildren();
    view.cards.forEach((card, i) => {
      const pressed = active.includes(shots[i].id);
      card.setAttribute("aria-pressed", String(pressed));
      card.tabIndex = shot ? shot === shots[i] ? 0 : -1 : i ? -1 : 0;
    });
    if (active.length !== 1) {
      view.tools.append(el("span", "muted", active.length ?
        "已选第 " + shots.flatMap((s, i) => active.includes(s.id) ? [i + 1] : []).join("、") +
        " 镜 · 可一起在对话中修改" : "选一镜编辑，也可以多选后一起修改。"));
      if (active.length) view.tools.append(button("清空选择", () => select(view, [])));
      return;
    }
    const i = shots.indexOf(shot), full = shots.length >= 12, single = shots.length === 1;
    const label = "第 " + (i + 1) + " 镜";
    function direct(name, op, disabled) {
      const b = button(name, () => preview(view, name + " · " + label,
        () => root.DraftCore.structure(shots, op, shot.id)), op === "delete" ? "warn" : "button");
      b.disabled = disabled;
      return b;
    }
    function form(name, op, disabled) {
      const b = button(name, () => editForm(view, shot, op, b));
      b.disabled = disabled;
      return b;
    }
    const extend = button("续写", () => {
      if (view.branch?.id === shot.id) {
        view.candidates.querySelector("textarea,button")?.focus();
        return;
      }
      view.form.replaceChildren();
      continueFrom(view, shot);
    }, "primary", "从" + label + "续写");
    extend.disabled = full || !view.ctx.continueShot;
    view.tools.append(el("strong", "time", label), extend,
      form("插入", "insert", full), form("拆分", "split", full),
      direct("与下镜合并", "merge", i === shots.length - 1), direct("复制", "copy", full),
      form("改序", "move", single), direct("删除", "delete", single));
  }
  function select(view, ids) {
    view.stop?.();
    view.selected = ids;
    warn(view, "");
    actions(view);
    view.ctx.select(ids.slice());
  }
  function cards(view) {
    const {shots, insertAfter} = view.ctx;
    view.cards = shots.map((shot, i) => {
      const marked = insertAfter === shot.id;
      const source = shot.origin ? "来源 " + pad(shot.origin) : "素材待核对";
      const title = "第 " + (i + 1) + " 镜 · " + shot.text + " · " + source;
      const b = button("", e => {
        const many = view.multi || e.ctrlKey || e.metaKey || e.shiftKey;
        if (many) view.multi = true;
        view.multiple.setAttribute("aria-pressed", String(view.multi));
        const ids = new Set(many ? view.selected : []);
        if (ids.has(shot.id)) ids.delete(shot.id); else ids.add(shot.id);
        select(view, shots.filter(s => ids.has(s.id)).map(s => s.id));
      }, "card", title);
      b.title = title;
      b.addEventListener("keydown", event => {
        const position = {ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: shots.length - 1}[event.key];
        if (!Number.isInteger(position)) return;
        event.preventDefault();
        const target = view.cards[position];
        if (target) { b.tabIndex = -1; target.tabIndex = 0; target.focus(); }
      });
      const count = el("strong", "no", pad(i + 1));
      const timing = el("span", "time", (shot.duration || 5) + "s");
      const head = row(count, timing, el("i", "mark"));
      const body = el("span", "summary");
      const src = asset(view.ctx, shot);
      if (src) body.append(frame(src, "", el("span", "empty", "缺帧")));
      body.append(el("span", "line", shot.text));
      const note = el("span", "origin", source + (shot.locks?.length ? " · 有锁定项" : ""));
      b.append(head, body, note);
      if (marked) {
        b.dataset.insert = "true";
        note.textContent = "在此镜之后插入";
      }
      return b;
    });
    view.strip.replaceChildren(...view.cards);
  }
  function build(view) {
    const {shots} = view.ctx;
    const header = el("div", "head");
    const multiple = view.multiple = button("多选", () => {
      view.multi = !view.multi;
      multiple.setAttribute("aria-pressed", String(view.multi));
      if (!view.multi && view.selected.length > 1) select(view, view.selected.slice(0, 1));
    });
    multiple.setAttribute("aria-pressed", String(view.multi));
    const playerToggle = button("分镜预演", () => {
      view.open = !view.open;
      view.stop?.();
      if (view.open) view.player.replaceChildren(player(view));
      else view.player.replaceChildren();
      playerToggle.setAttribute("aria-expanded", String(view.open));
      playerToggle.textContent = view.open ? "收起预演" : "分镜预演";
    });
    playerToggle.setAttribute("aria-expanded", String(view.open));
    if (view.open) playerToggle.textContent = "收起预演";
    header.append(el("strong", null, "草稿镜序"),
      el("span", "muted", shots.length + " 镜 · " + seconds(timeline(shots).total) + " 秒"), multiple, playerToggle);
    root.VeCadence?.attach(header, {
      shots,
      live:()=>boards.get(view.key)===view && view.signature===signature(shots) && (view.ctx.canTap?.() ?? true),
      stop:()=>view.stop?.(),
      preview:next=>view.ctx.preview(next,'节奏输入 · 仅预演')
    });
    view.strip = el("div", "strip");
    view.strip.setAttribute("role", "group");
    view.strip.setAttribute("aria-label", "分镜草稿，方向键浏览，回车选择");
    view.tools = el("div", "tools");
    view.form = el("div", "form");
    view.candidates = el("div", "branches");
    view.note = el("div", "note");
    view.note.setAttribute("role", "status");
    view.player = el("div", "screening");
    view.root.replaceChildren(header, view.player, view.strip, view.tools, view.form, view.candidates, view.note);
    cards(view);
    actions(view);
    drawCandidates(view);
    if (view.open) view.player.append(player(view));
  }
  function unmount(view) {
    view.stop?.();
    view.branch = null;
    view.root.remove();
    boards.delete(view.key);
  }
  function destroy(host) {
    for (const view of boards.values()) {
      if (!host || view.host === host) unmount(view);
    }
  }
  function render(host, ctx) {
    if (!ctx?.shots?.length) { destroy(); return; }
    // One draft surface, which can be remounted as the surrounding dialogue is refreshed.
    const key = ctx.key ?? host;
    for (const old of boards.values()) if (old.key !== key) unmount(old);
    let view = boards.get(key);
    const nextSignature = signature(ctx.shots);
    const selection = ctx.shots.filter(s => ctx.selected?.includes(s.id)).map(s => s.id);
    if (!view) {
      view = {key, root: el("section", "board"), open: false, multi: false};
      boards.set(key, view);
    }
    const fresh = view.signature !== nextSignature;
    const before = view.ctx?.shots;
    const newSelect = JSON.stringify(view.selected) !== JSON.stringify(selection);
    const insertChanged = view.ctx?.insertAfter !== ctx.insertAfter;
    const images = JSON.stringify(ctx.shots.map(s => asset(ctx, s)));
    const rebuild = fresh || images !== view.images || insertChanged;
    const focus = view.host?.contains(document.activeElement) ? document.activeElement : null;
    view.host = host;
    view.ctx = ctx;
    view.selected = selection;
    if (selection.length > 1) view.multi = true;
    view.images = images;
    if (!host.contains(view.root)) {
      host.replaceChildren(view.root);
      if (focus && !rebuild && view.root.contains(focus)) focus.focus({preventScroll: true});
    }
    if (rebuild) {
      view.stop?.();
      if (fresh) {
        if (view.branch?.adopting === nextSignature) view.branch = null;
        if (view.branch) view.branch.stale = true;
        // Keep the same shot in view after a duration edit or reordering.
        let position = 0;
        if (view.open && before) {
          const old = timeline(before), i = old.index(view.position);
          const now = ctx.shots.findIndex(s => s.id === before[i].id);
          if (now !== -1) {
            const cut = timeline(ctx.shots).cuts[now];
            position = Math.min(cut.end - 1, cut.start + view.position - old.cuts[i].start);
          }
        }
        view.position = position;
      }
      view.signature = nextSignature;
      build(view);
    } else if (newSelect) {
      view.multiple.setAttribute("aria-pressed", String(view.multi));
      actions(view);
    }
    if (newSelect || rebuild) {
      const idx = ctx.shots.findIndex(s => s.id === (ctx.insertAfter || selection[0]));
      const target = view.cards[idx];
      if (target) {
        view.strip.scrollLeft = Math.max(0, target.offsetLeft - (view.strip.clientWidth - target.offsetWidth) / 2);
        if (focus && rebuild) target.focus({preventScroll: true});
      }
    }
    return () => { if (view.host === host) destroy(host); };
  }
  root.DraftBoard = {render, destroy};
  if (typeof module !== "undefined" && module.exports) module.exports = {render, destroy, timeline, splitPoints, choose};
})(typeof window === "undefined" ? globalThis : window);
