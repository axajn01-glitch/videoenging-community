"use strict";
const el = (id) => document.getElementById(id);
const busyStates = new Set(["discussing", "queued", "planning", "rendering"]);
const uploads = new Map();
const pane = el("scroll");
let followNewest = true;
pane.addEventListener("scroll", () => {
  followNewest = pane.scrollHeight - pane.clientHeight - pane.scrollTop < 110;
}, {passive:true});
const fitThread = new ResizeObserver(() => {
  if (followNewest) pane.scrollTop = pane.scrollHeight;
});
fitThread.observe(pane);
fitThread.observe(el("messages"));
let project = null,
  user = "",
  profiles = [],
  switching = 0,
  sending = false;
let timer = null, readFailures = 0, suspended = false, opening = null;
const reads = new Map(), drafts = new Map();
const publicationDrafts = new Map();
let publicationRequest = null;
const snapshotTags = new WeakMap();
const readTimeout = 12000;
let messageSignature = "",
  reminderSignature = "",
  listSignature = "";
let pageRelease, handoff;
const incoming = new URLSearchParams(location.hash.slice(1));
let arrival = incoming.has("ve-target") ? incoming : null;
let requestedRelease = new URLSearchParams(location.search).get("release");
function releaseName(r) {
  if (!r) return "尚未登记的版本";
  return (r.channel === "preview" ? "测试版 " : "") + r.version +
    (r.manifest ? " · " + r.manifest.slice(0, 8) : "");
}
function changedWorkspace(state) {
  return pageRelease && (pageRelease.workspace_id !== state.workspace_id ||
    (pageRelease.workspace_location && pageRelease.workspace_location !== state.workspace_location));
}
function showHandoff(state, command = "") {
  el("release-handoff").hidden = false;
  if (changedWorkspace(state)) {
    handoff = null;
    el("release-notice").textContent = "此地址已切换到其他工作区。输入仍在当前页，请从原入口打开项目后再提交。";
    el("open-release").disabled = true;
    return;
  }
  handoff = {state, command, id:project?.id || arrival?.get("project") || location.hash.slice(1)};
  el("release-notice").textContent =
    "此页版本 " + releaseName(pageRelease?.running || state.running) + "。本次指定 " + releaseName(state.required) +
    "。输入已保留，切换后可确认提交。";
  el("open-release").disabled = !state.required || !handoff.id;
}
function updateReleaseChoices(state) {
  const menu = el("release-choice");
  const choices = state.choices || [];
  menu.hidden = choices.length < 2 && !requestedRelease;
  if (menu.hidden) return;
  menu.replaceChildren(new Option("跟随已激活版本", ""),
    ...choices.map(r => new Option(releaseName(r), r.manifest)));
  if (requestedRelease && !choices.some(r => r.manifest === requestedRelease))
    menu.add(new Option("指定版本已移除", requestedRelease));
  menu.value = requestedRelease || "";
}
el("release-choice").onchange = async (e) => {
  requestedRelease = e.target.value || null;
  const url = new URL(location.href);
  if (requestedRelease) url.searchParams.set("release", requestedRelease);
  else url.searchParams.delete("release");
  history.replaceState(null, "", url);
  try {
    const state = await api("release" + (requestedRelease ? "?target="+encodeURIComponent(requestedRelease) : ""));
    if (!state.current || changedWorkspace(state)) showHandoff(state);
    else if (handoff && !project) await init();
    else el("release-handoff").hidden = true;
  } catch (e) { error(e.message); }
};
el("open-release").onclick = async () => {
  const button = el("open-release");
  button.disabled = true;
  try {
    const {state, command, id} = handoff;
    const target = await api("release/open", "POST", {
      target:state.required.manifest, workspace_id:state.workspace_id,
    });
    const url = new URL(target.url);
    if (url.protocol !== "http:" || url.hostname !== "127.0.0.1" ||
        target.manifest !== state.required.manifest || target.workspace_id !== state.workspace_id)
      throw Error("目的工作台的版本或工作区不符。");
    url.hash = new URLSearchParams({
      "ve-target":target.manifest, workspace:target.workspace_id, project:id,
      ...(state.workspace_location ? {location:state.workspace_location} : {}),
      draft:el("prompt").value || command,
    }).toString();
    if (url.origin === location.origin && url.pathname === location.pathname && url.search === location.search) {
      history.replaceState(null, "", url);
      location.reload();
    } else location.assign(url);
  } catch (e) {
    error(e.message);
    button.disabled = false;
  }
};
const lastProject = () => "videoengine:last:" + user;
const node = (tag, text, cls) => {
  const result = document.createElement(tag);
  if (text !== undefined) result.textContent = text;
  if (cls) result.className = cls;
  return result;
};
async function api(path, method = "GET", data, signal, previous, disclosure = false) {
  const ticket = switching;
  const options = { method, cache: "no-store" };
  if (signal) options.signal = signal;
  const tag = previous && snapshotTags.get(previous);
  if (tag) options.headers = {"If-None-Match": tag};
  if (data instanceof File) {
    options.body = data;
    options.headers = { "Content-Type": data.type };
  } else if (data !== undefined) {
    options.body = JSON.stringify(data);
    options.headers = { "Content-Type": "application/json" };
  }
  if (user && (path.startsWith("projects") || path === "terms")) {
    options.headers ||= {};
    options.headers["X-VE-Profile"] = user;
  }
  if (disclosure) {
    options.headers ||= {};
    options.headers["X-Videoengine-Disclosure"] = "ai-rights-territory-confirmed";
  }
  if (method !== "GET" && pageRelease?.managed) {
    options.headers ||= {};
    options.headers["X-Videoengine-Page"] = pageRelease.running.manifest;
    if (pageRelease.workspace_id) options.headers["X-Videoengine-Workspace"] = pageRelease.workspace_id;
    if (pageRelease.workspace_location) options.headers["X-Videoengine-Location"] = pageRelease.workspace_location;
    if (requestedRelease) options.headers["X-Videoengine-Target"] = requestedRelease;
  }
  const res = await fetch("/api/" + path, options);
  if (tag && res.status === 304) return previous;
  if (!res.ok) {
    const content = await res.text();
    if (ticket === switching && path.startsWith("projects") &&
        res.headers?.get?.("X-Videoengine-Terms") === "required") {
      leaveWorkspace();
      setTerms({accepted:false, version:termsVersion});
      el("terms-notice").textContent = "访问已暂停。请核对当前用户及协议，若已切换用户请刷新本页。";
    }
    if (res.status === 409 && res.headers.get("content-type")?.includes("application/json")) {
      const state = JSON.parse(content);
      if (state.code === "RELEASE_MISMATCH") {
        updateReleaseChoices(state);
        showHandoff(state, data?.text);
        throw Error("此操作尚未提交。");
      }
    }
    const failure = Error(content || "无法连接本地工作台。");
    failure.status = res.status;
    throw failure;
  }
  const body = await res.json();
  const etag = res.headers?.get?.("ETag");
  if (etag && body && typeof body === "object") snapshotTags.set(body, etag);
  return body;
}
function error(msg) {
  el("error").textContent = msg;
  el("error").hidden = !msg;
}
function action(text, fn, cls = "reply-option") {
  const b = node("button", text, cls);
  b.type = "button";
  b.onclick = () =>
    Promise.resolve()
      .then(fn)
      .catch((e) => error(e.message));
  return b;
}
function nav(open) {
  el("shell").classList.toggle("nav-open", open);
  el("scrim").hidden = !open;
  el("menu-button").setAttribute("aria-expanded", String(open));
}
// A manual open and a progress poll share one read slot. The sidebar has its own.
function cancelRead(slot) {
  const request = reads.get(slot);
  if (!request) return;
  reads.delete(slot);
  clearTimeout(request.limit);
  request.controller.abort();
}
async function projectRead(slot, path, previous) {
  if (suspended) return;
  cancelRead(slot);
  const controller = new AbortController();
  const limit = setTimeout(() => controller.abort(), readTimeout);
  reads.set(slot, {controller, limit});
  const current = () => reads.get(slot)?.controller === controller;
  try {
    const data = await api(path, "GET", undefined, controller.signal, previous);
    if (current()) return data;
  } catch (e) {
    if (current()) throw e;
  } finally {
    clearTimeout(limit);
    if (current()) reads.delete(slot);
  }
}
function drawList(items) {
  const sig = JSON.stringify(items.map((i) => [i.id, i.title])) + project?.id;
  if (sig !== listSignature) {
    el("projects").replaceChildren(
      ...items.map((item) => {
        const b = action(
          item.title,
          () => openProject(item.id),
          "project-link",
        );
        b.setAttribute("aria-current", String(item.id === project?.id));
        return b;
      }),
    );
    listSignature = sig;
  }
}
async function updateList() {
  const ticket = switching;
  const items = await projectRead("list", "projects");
  if (!items || ticket !== switching) return;
  drawList(items);
  return items;
}
function refreshSidebar() {
  // An optional sidebar refresh must not start another progress loop.
  updateList().catch(e => console.warn("暂时无法刷新项目列表。", e.message));
}
let termsAccepted = false, termsVersion = "", savingTerms = false;
function showTerms(visible) {
  el("shell").classList.toggle("reviewing-terms", visible);
  el("terms-panel").hidden = !visible;
  el("new-project").disabled = visible;
  if (visible) {
    nav(false);
    for (const id of ["messages", "selfcheck-preview"])
      for (const player of el(id).querySelectorAll("video")) player.pause();
    el("terms-panel").focus();
  }
}
function setTerms(terms) {
  termsVersion = /^[a-f0-9]{64}$/.test(terms?.version) ? terms.version : "";
  termsAccepted = !!termsVersion && terms.accepted === true;
  el("terms-identity").textContent = el("profile-name").textContent +
    (termsAccepted ? " · 已确认" : " · 待确认") + (termsVersion ? " · " + termsVersion.slice(0,8) : "");
  el("terms-manage").hidden = !termsAccepted;
  el("terms-form").hidden = termsAccepted;
  el("terms-reopen").hidden = true;
  el("terms-agree").checked = el("terms-rights").checked = false;
  el("terms-region").value = "";
  el("terms-accept").disabled = true;
  el("terms-notice").textContent = termsVersion ? "" : "本机协议不可用，请从已校验的版本打开。";
  el("terms-report").open = false;
  showTerms(!termsAccepted);
}
function mayAccept() {
  return !savingTerms && !termsAccepted && !!termsVersion && !el("terms-form").hidden &&
    el("terms-region").value === "allowed" && el("terms-agree").checked && el("terms-rights").checked;
}
el("terms-form").onchange = () => {
  const region = el("terms-region").value;
  el("terms-accept").disabled = !mayAccept();
  if (termsVersion) el("terms-notice").textContent = region && region !== "allowed" ?
    "涉及限制地区或无法确认时，不能进入工作台。可以阅读协议或举报问题。" : "";
};
async function saveTerms(accept) {
  if (savingTerms || (accept ? !mayAccept() : !termsAccepted)) return;
  const profile = user, version = termsVersion;
  const data = {profile, version, accept};
  if (accept) Object.assign(data, {territory:"allowed", rights:true});
  savingTerms = true;
  el("terms-notice").textContent = "正在保存本机设置…";
  const controls = ["terms-user", "terms-region", "terms-rights", "terms-agree",
    "terms-accept", "terms-decline", "terms-return", "terms-revoke"];
  for (const id of controls) el(id).disabled = true;
  try {
    const reply = await api("terms", "POST", data);
    if (suspended || user !== profile) return;
    if (reply.accepted !== accept || reply.version !== version) throw Error("协议或用户已变更，请刷新本页。");
    if (accept) {
      await init();
    } else {
      leaveWorkspace();
      setTerms(reply);
      el("terms-notice").textContent = "已撤回。再次使用前，请核实地区并重新确认。";
    }
  } catch (e) {
    if (suspended || user !== profile) return;
    if (!accept) {
      leaveWorkspace();
      setTerms(null);
    }
    if (termsAccepted) error(e.message);
    else el("terms-notice").textContent = "未能确认当前状态，请刷新本页核对。" + e.message;
  } finally {
    savingTerms = false;
    for (const id of controls) el(id).disabled = false;
    el("terms-accept").disabled = !mayAccept();
  }
}
el("terms-form").onsubmit = (e) => { e.preventDefault(); return saveTerms(true); };
el("terms-decline").onclick = () => {
  setTerms({accepted:false, version:termsVersion});
  el("terms-form").hidden = true;
  el("terms-reopen").hidden = false;
  el("terms-notice").textContent = "未同意，项目未打开。可以切换本地用户、举报问题或关闭此页。";
};
el("terms-reopen").onclick = () => setTerms({accepted:false, version:termsVersion});
el("terms-revoke").onclick = () => saveTerms(false);
el("terms-return").onclick = () => { if (termsAccepted) showTerms(false); };
el("terms-open").onclick = () => showTerms(true);
el("terms-user").onclick = () => el("profile-button").onclick();
el("report-open").onclick = () =>
  window.open("https://github.com/axajn01-glitch/videoenging-community/issues/new", "_blank", "noopener,noreferrer");
el("report-copy").onclick = async () => {
  const field = el("report-template");
  try {
    await navigator.clipboard.writeText(field.value);
    el("report-note").textContent = "已复制模板，请核对隐私后自行提交。";
  } catch {
    field.select();
    el("report-note").textContent = "请按 Ctrl+C 复制模板。";
  }
};
async function init(restoring = false) {
  const ticket = switching;
  // Keep the user's words available even if the target service or project is missing.
  if (arrival) el("prompt").value = arrival.get("draft") || "";
  const release = await api("release" + (requestedRelease ? "?target="+encodeURIComponent(requestedRelease) : ""));
  if (suspended || ticket !== switching) return;
  pageRelease = release;
  updateReleaseChoices(pageRelease);
  el("running-release").textContent = "本地工作台 · " + releaseName(pageRelease.running);
  if (arrival && (arrival.get("ve-target") !== pageRelease.running.manifest ||
                  arrival.get("workspace") !== pageRelease.workspace_id ||
                  (arrival.has("location") && arrival.get("location") !== pageRelease.workspace_location))) {
    throw Error("打开的工作区或程序版本与交接记录不一致。");
  }
  if (pageRelease.managed && !pageRelease.current) {
    showHandoff(pageRelease);
    return;
  }
  const state = await api("profiles");
  if (suspended || ticket !== switching) return;
  user = state.active;
  profiles = state.profiles;
  const name = profiles.find((p) => p.id === user)?.name || "本地用户";
  el("profile-name").textContent = name;
  el("avatar").textContent = Array.from(name)[0];
  setTerms(state.terms);
  if (!termsAccepted) return;
  if (state.selfcheck) {
    const preview = el("selfcheck-preview");
    const link = el("selfcheck-link");
    preview.dataset.src = state.selfcheck;
    link.href = state.selfcheck;
    link.target = "_blank";
    link.rel = "noopener";
    link.hidden = false;
    preview.hidden = false;
  }
  const items = await updateList();
  if (!items) return;
  if (arrival) {
    const id = arrival.get("project");
    if (!items.some(p => p.id === id)) throw Error("当前本地用户中找不到交接的项目。");
    await openProject(id, items);
    if (project?.id !== id || !arrival) return;
    el("prompt").value = arrival.get("draft") || "";
    arrival = null;
    el("prompt").focus();
    return;
  }
  const saved = location.hash.slice(1) || localStorage.getItem(lastProject());
  const match = items.find((i) => i.id === saved) || items[0];
  if (match) await openProject(match.id, items);
  else if (!restoring) await newProject();
}
async function newProject() {
  if (!termsAccepted) return;
  const ticket = switching;
  const created = await api("projects", "POST", {});
  if (suspended || ticket !== switching) return;
  await openProject(created.id);
  el("prompt").focus();
}
function keepDraft() {
  if (!project) return;
  const value = el("prompt").value;
  if (value) drafts.set(project.id, value);
  else drafts.delete(project.id);
}
async function openProject(id, items) {
  if (!termsAccepted || suspended || opening === id) return;
  nav(false);
  if (project?.id === id && !opening) {
    history.replaceState(null, "", "#" + id);
    if (!reads.has("detail")) await poll(true);
    return;
  }
  const ticket = ++switching;
  opening = id;
  publicationRequest?.abort();
  cancelRead("list");
  stopPolling();
  error("");
  let next;
  try {
    next = await projectRead("detail", "projects/" + id);
  } catch (e) {
    if (ticket !== switching) return;
    if (project && busyStates.has(project.status)) schedulePoll();
    throw e;
  } finally {
    if (ticket === switching) opening = null;
  }
  if (!next || ticket !== switching) return;
  if (project?.id !== id) {
    keepDraft();
    if (project || drafts.has(id)) el("prompt").value = drafts.get(id) || "";
    clearThread();
  }
  project = next;
  handoff = null;
  el("release-handoff").hidden = true;
  history.replaceState(null, "", "#" + id);
  localStorage.setItem(lastProject(), id);
  draw(true);
  schedulePoll();
  if (items) drawList(items);
  else refreshSidebar();
}
function shotLine(s) {
  if (typeof s === "string") return s;
  return String(s?.title || s?.action || s?.description || "");
}
function shotList(shots) {
  const list = node("ol");
  for (const shot of shots || []) list.append(node("li", shotLine(shot)));
  return list;
}
function fileLink(item, text, download = false) {
  const a = node("a", text);
  a.href = item.url;
  if (download) a.download = item.name;
  return a;
}
function exportLinks(data) {
  const row = node("div", undefined, "file-links");
  for (const [key, text] of [["video","下载 MP4"], ["cover","下载封面"], ["title_file","下载标题"]]) {
    if (data[key]) row.append(fileLink(data[key], text, true));
  }
  return row;
}
function publicationTools(projectId, messageId, data) {
  const owner = user, version = data.export_receipt?.film_version;
  const base = "projects/" + projectId + "/exports/" + messageId + "/";
  const section = node("section", undefined, "publication");
  const complete = data.job && data.cover && data.title_file;
  const body = node("div");
  const fallback = "可在联网后手动访问 https://creator.douyin.com/ 。本地导出文件不受影响。";
  const authorized = () => !suspended && !opening && project?.id === projectId && owner === user;
  function notice() {
    const p = node("p", "", "publication-status");
    p.setAttribute("role", "status");
    return p;
  }
  // No probes or browser requests on render. One explicit, version-bound action
  // at a time, even when the conversation contains several exported versions.
  async function request(route, status, done, external = false) {
    if (!authorized()) return;
    if (publicationRequest) {
      if (!section.hasAttribute("aria-busy")) status.textContent = "请等待上一项发布辅助操作完成。";
      return;
    }
    if (external && !window.confirm(
      "确认本次发布\n\n我已核实作品内容和素材授权，展示范围不涉及欧盟、英国、韩国和美国，且会显著声明 AI 生成。\n\n仅打开抖音网页，仍需自行登录和上传。"
    )) {
      status.textContent = "已取消，未打开网页。";
      return;
    }
    const controller = publicationRequest = new AbortController(), ticket = switching;
    const limit = setTimeout(() => controller.abort(), route === "save-copy" ? 120000 : 30000);
    const current = () => authorized() && ticket === switching;
    section.setAttribute("aria-busy", "true");
    const buttons = section.querySelectorAll("button");
    for (const button of buttons) button.disabled = true;
    status.textContent = external ? "正在请求系统打开默认浏览器…" :
      route === "save-copy" ? "正在另存发布素材…" : "正在核对本版导出文件…";
    try {
      const result = await api(base + route, "POST", undefined, controller.signal, undefined, external);
      if (!current()) return;
      if (controller.signal.aborted) throw controller.signal.reason;
      if (!route.startsWith("open-") && (!result.paths || result.job !== data.job ||
          (version !== undefined && result.version !== version)))
        throw Error("导出版本不符，请重新核对所选影片。");
      await done(result);
    } catch (e) {
      if (!current()) return;
      // Do not keep displaying a previously verified path after access, file or
      // version checks fail. The draft stays in memory for a successful recheck.
      const invalid = [403,404,409].includes(e.status) || route === "assist" || route === "paths";
      if (invalid) body.hidden = true;
      const reason = controller.signal.aborted ? "未及时收到回执，请先核对本地结果。" :
        e.name === "TypeError" ? "请检查本地工作台是否运行。" : e.message;
      status.textContent = reason + (external && !invalid ? fallback : "");
    } finally {
      clearTimeout(limit);
      if (publicationRequest === controller) publicationRequest = null;
      section.removeAttribute("aria-busy");
      for (const button of buttons) button.disabled = false;
    }
  }
  if (complete) {
    const key = JSON.stringify([pageRelease?.workspace_id, pageRelease?.workspace_location, owner,
      projectId, messageId, data.job]);
    section.append(publicationPanel(key, request, notice(), body));
  }
  const links = node("div", undefined, "publication-row");
  const status = notice();
  function visit(route) {
    return request(route, status, result => {
      if (!result.dispatched) throw Error("未能启动默认浏览器。");
      const name = result.target === "upload" ? "抖音视频投稿页" : "抖音创作者中心";
      status.textContent = "已请求默认浏览器打开" + name + "。如果未打开，" + fallback;
    }, true);
  }
  if (complete) links.append(action("打开抖音投稿页", () => visit("open-upload"), "primary"));
  links.append(action("打开抖音创作者中心", () => visit("open-douyin")));
  section.append(node("p", "AI 生成 · 公开分享时请显著声明 AI 生成内容。", "ai-mark"), links,
    node("p", "需联网。请自行登录、上传并按平台要求声明。", "estimate"), status);
  return section;
}
function publicationPanel(key, request, status, body) {
  const panel = node("details", undefined, "publication-panel");
  const summary = node("summary", "发布辅助");
  summary.append(node("span", "素材位置、视频规格与文案"));
  const retry = action("重新检查", check);
  const heading = node("strong");
  const specs = node("p"), warning = node("p", "", "publication-warning");
  const locations = node("details");
  const folder = node("summary"), files = node("div", "", "publication-paths");
  locations.append(folder, files);
  const tools = node("div", undefined, "publication-row");
  const save = action("另存发布素材", () => request("save-copy", status, result => {
    refresh(result);
    status.textContent = "已另存本版视频、封面和标题。现在可打开文件夹或复制新路径。";
  }));
  const local = node("p", "", "estimate");
  const copy = action("复制标题", () => request("paths", status, result => write(result.title, "标题")));
  const description = editor("作品简介", 3), topics = editor("相关话题建议", 2);
  function editor(label, rows) {
    const field = node("textarea");
    field.setAttribute("aria-label", label);
    field.rows = rows;
    field.oninput = () => publicationDrafts.set(key, {description:description.value, topics:topics.value});
    return field;
  }
  async function write(text, label) {
    if (!text?.trim()) {
      status.textContent = "没有可复制的" + label + "。";
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      status.textContent = "已复制" + label + "。";
    } catch {
      status.textContent = "无法写入剪贴板，请选中下方内容后按 Ctrl+C。";
      const manual = node("textarea");
      manual.readOnly = true;
      manual.value = text;
      manual.setAttribute("aria-label", "手动复制" + label);
      status.append(manual);
      manual.select();
    }
  }
  function pathButton(field, label) {
    return action("复制" + label, () => request("paths", status, result => {
      locate(result);
      return write(result.paths[field], label);
    }));
  }
  function row(label, button) {
    const line = node("div", undefined, "publication-row");
    line.append(label, button);
    return line;
  }
  function locate(result) {
    folder.textContent = (result.copied ? "发布素材" : "视频所在目录") + " · " + result.folder;
    files.textContent = ["video", "cover", "title_file"].map(k => result.paths[k]).join("\n");
    save.hidden = result.copied;
    local.textContent = (result.copied ? "" : "仅在另存时复制三份文件。") + "浏览器下载位置请在下载记录中查看。";
  }
  function refresh(result) {
    const m = result.media;
    heading.textContent = "第 " + result.version + " 版 · " + result.title;
    specs.textContent = m ? [m.format.toUpperCase(), m.video_codec.toUpperCase(),
      m.width + " × " + m.height, Number(m.duration.toFixed(2)) + " 秒",
      m.audio_tracks ? (m.audio_codec || "未知编码").toUpperCase() + " · " + m.audio_tracks + " 条音轨" : "无音轨",
      (m.bytes / 1048576).toFixed(2) + " MiB"].join("  /  ") : "";
    warning.textContent = m ? m.warnings.join("\n") : result.media_error || "未能读取视频规格。";
    locate(result);
    const draft = publicationDrafts.get(key) || result;
    description.value = draft === result ? disclose(draft.description) : draft.description;
    topics.value = draft.topics;
    body.hidden = false;
  }
  function disclose(text) {
    const label = "【AI 生成】";
    return text.startsWith(label) ? text : label + text;
  }
  function check() {
    return request("assist", status, result => {
      refresh(result);
      status.textContent = "已读取本地文件。投稿要求以平台为准。";
    });
  }
  body.hidden = true;
  panel.ontoggle = () => {
    if (panel.open) {
      followNewest = false;
      return check();
    }
  };
  tools.append(action("打开导出文件夹", () => request("open-folder", status, result => {
    if (!result.dispatched) throw Error("无法打开导出文件夹。");
    status.textContent = "已请求系统打开导出文件夹。";
  })), pathButton("video","视频路径"), pathButton("cover","封面路径"), save);
  const compose = node("div", undefined, "publication-compose");
  compose.append(
    row(node("strong", "作品简介"), action("复制简介", () => write(disclose(description.value), "简介"))),
    description,
    row(node("strong", "相关话题建议"), action("复制话题", () => write(topics.value, "话题"))),
    topics,
    node("p", "复制简介时保留 AI 标识。文案仅暂存在本页，话题不含实时热度。", "estimate"),
  );
  body.append(row(heading, copy), specs, warning, locations, tools, local, compose);
  panel.append(summary, body, row(status, retry));
  return panel;
}
function frameDetails(data) {
  const details = node("details");
  details.append(node("summary", "查看参考图与实际首帧"));
  for (const [title, item] of [
    ["采用的参考图", data.reference],
    ...(data.model_first_frame ? [["成片方向的开场", data.first_frame]] : []),
    ["送入视频模型的首帧", data.model_first_frame || data.first_frame],
  ]) {
    const fig = node("figure");
    const img = node("img");
    img.src = item.url;
    img.alt = title;
    img.loading = "lazy";
    fig.append(img, node("figcaption", title));
    details.append(fig);
  }
  if (data.receipt) details.append(fileLink(data.receipt, "查看镜头制作回执"));
  return details;
}
function releaseMedia(root) {
  for (const player of root.querySelectorAll("video")) {
    player.pause();
    player.ontimeupdate = null;
    player.removeAttribute("poster");
    player.removeAttribute("src");
    player.load();
  }
  for (const img of root.querySelectorAll("img")) img.removeAttribute("src");
}
function clearThread() {
  releaseMedia(el("messages"));
  el("messages").replaceChildren();
  el("live").replaceChildren();
  el("reminder").replaceChildren();
  el("reminder").hidden = true;
  messageSignature = reminderSignature = "";
}
function revisionComparison(version, film) {
  const parent = project.messages.find(m => m.kind === "video" && m.payload.job === version.source_job);
  if (!parent || !version.changed_indices?.length) return null;
  const details = node("details");
  details.append(node("summary", "与重拍前对比"));
  details.addEventListener("toggle", () => {
    if (!details.open) {
      releaseMedia(details);
      details.replaceChildren(details.firstElementChild);
      return;
    }
    if (details.querySelector("video")) return;
    const row = node("div", undefined, "revision-pair");
    const films = [parent.payload, film];
    const players = films.map((item, i) => {
      const figure = node("figure");
      const player = node("video");
      player.controls = true;
      player.playsInline = true;
      player.preload = "metadata";
      player.src = item.video.url;
      player.muted = i === 0;
      figure.append(node("figcaption", i ? "重拍后" : "重拍前"), player);
      row.append(figure);
      return player;
    });
    details.append(row);
    for (const index of version.changed_indices) {
      details.append(action("同时播放第 " + index + " 镜", async () => {
        await Promise.all(players.map(async (player, i) => {
          const cut = films[i].cuts.find(c => c.shot === index);
          player.currentTime = cut.timeline_start;
          player.ontimeupdate = () => {
            if (player.currentTime >= cut.timeline_end) {
              player.pause();
              player.ontimeupdate = null;
            }
          };
          await player.play();
        }));
      }));
    }
  });
  return details;
}
function selectedFrame(data) {
  return project.first_frames?.some(item =>
    item.shot === data.shot && item.version === data.version && item.selected);
}
function renderMsg(m, isLastProposal) {
  const box = node(
    "article",
    undefined,
    "msg " + m.role + (m.kind === "error" ? " error-message" : ""),
  );
  box.dataset.kind = m.kind;
  const label = m.role === "user" ? "你" : (m.kind === "proposal" ? "拍摄安排" : "VIDEOENGINE");
  const byline = node("div", label, "label");
  if (["proposal", "video", "saved_video", "shot_ready", "frame_candidate", "export"].includes(m.kind))
    byline.append(node("span", " · AI 生成", "ai-mark"));
  box.append(byline);
  const data = m.payload;
  if (m.kind === "proposal") {
    box.append(node("p", data.outline));
    if (data.shots.length > 1 || shotLine(data.shots[0]) !== data.outline) box.append(shotList(data.shots));
    box.append(node("p", data.estimate, "estimate"));
    if (isLastProposal && project.status === "awaiting") {
      box.append(action("按这个拍", () => send("按这个拍"), "primary"));
      box.append(action("制作第一镜首帧", () => send("生成第1镜首帧")));
    }
  } else if (m.kind === "plan" || m.kind === "saved_plan") {
    box.append(node("p", m.text));
    const detail = node("details");
    detail.open = m.kind === "saved_plan";
    detail.append(node("summary", "查看剧本和分镜"));
    detail.append(
      node("p", typeof data.script === "string" ? data.script : ""),
    );
    const list = node("ol");
    for (const s of data.shots || []) {
      const item = node("li", [s.title, s.action].filter(Boolean).join(" · "));
      if (s.start_state) item.append(node("p", "开场 · " + s.start_state));
      if (s.end_state) item.append(node("p", "收尾 · " + s.end_state));
      list.append(item);
    }
    detail.append(list);
    box.append(detail);
  } else if (m.kind === "video" || m.kind === "saved_video") {
    box.append(node("p", m.text));
    const version = project.versions?.find(item => item.job === data.job);
    const versionLine = node("p");
    if (version) box.append(versionLine);
    const f = node("figure");
    const v = node("video");
    v.dataset.job = data.job;
    v.controls = true;
    v.playsInline = true;
    v.preload = "metadata";
    const resolution = node("figcaption");
    resolution.hidden = true;
    v.addEventListener("loadedmetadata", () => {
      const { videoWidth: width, videoHeight: height } = v;
      if (!width || !height) return;
      const label = Math.min(width, height) === 480 ? "480p 档 · " : "";
      resolution.textContent = label + width + " × " + height + " 像素";
      resolution.hidden = false;
    });
    v.src = data.video.url;
    v.poster = (data.cover || data.first_frame).url;
    v.setAttribute("aria-label", data.title + (data.shots ? " 粗剪" : " 单镜预览"));
    f.append(v, resolution);
    box.append(f);
    if (data.shots) {
      const details = node("details");
      details.append(node("summary", "按镜头看片"));
      for (const [i, shot] of data.shots.entries()) {
        const cut = data.cuts[i];
        details.append(action("第 " + shot.index + " 镜 · " + shot.title, async () => {
          v.currentTime = cut.timeline_start;
          await v.play();
        }));
      }
      box.append(details, exportLinks(data));
      if (version?.targeted_retake) {
        const compare = revisionComparison(version, data);
        if (compare) box.append(compare);
      }
    } else box.append(frameDetails(data), fileLink(data.video, "下载 MP4", true));
    if (version) {
      const adopt = action("采用第 " + version.number + " 版", () => send("采用第" + version.number + "版成片"));
      if (data.shots) box.append(adopt);
      box.updateVersion = () => {
        const active = project.versions?.find(item => item.job === data.job)?.active;
        versionLine.textContent = "第 " + version.number + " 版" +
          (active ? " · 当前采用" : version.targeted_retake ? " · 重拍版本" : "");
        adopt.hidden = active || busyStates.has(project.status);
      };
      box.updateVersion();
      const command = "导出第 " + version.number + " 版";
      box.append(action(command, () => send(command)));
    }
  } else if (m.kind === "shot_ready") {
    const details = node("details");
    details.append(node("summary", m.text), fileLink(data.video, "打开本镜源片"), frameDetails(data));
    box.append(details);
  } else if (m.kind === "export") {
    box.dataset.job = data.job;
    box.append(node("p", m.text), exportLinks(data));
    if (data.video) box.append(publicationTools(project.id, m.id, data));
  } else if (m.kind === "frame_candidate") {
    const {shot,version,image,source} = data;
    const selected = selectedFrame(data);
    box.dataset.frameJob = data.job;
    const fig = node("figure"), img = node("img");
    img.src = image.url;
    img.alt = "第 " + shot + " 镜首帧第 " + version + " 版";
    const origin = source?.version
      ? " · 来源" + (source.shot === shot ? "" : "第 " + source.shot + " 镜") + "第 " + source.version + " 版"
      : "";
    const caption = img.alt + (selected ? " · 当前采用" : "") + origin;
    fig.append(img, node("figcaption", caption));
    const links = node("div", undefined, "file-links");
    links.append(fileLink(image, "查看原图"), fileLink(image, "下载首帧", true));
    box.append(fig, links);
    if (!busyStates.has(project.status)) {
      const frameName = "第" + shot + "镜首帧第" + version + "版";
      box.append(selected ? action("拍动这张首帧", () => send("用" + frameName + "拍动")) :
        action("采用这张首帧", () => send("确认" + frameName)));
    }
  } else if (m.kind === "reference" || m.kind === "saved_reference") {
    box.append(node("p", m.text));
    const img = node("img");
    img.src = data.url;
    img.alt = "采用的用户参考图";
    box.append(img);
  } else box.append(node("p", m.text));
  return box;
}
// Messages are append-only. Keep existing players connected while new shots arrive.
function drawMessages(p) {
  const thread = el("messages");
  const last = p.messages.filter(m => m.kind === "proposal").at(-1)?.id;
  p.messages.forEach((m, i) => {
    let key = m.id + ":" + m.kind;
    if (m.kind === "proposal") key += ":" + (m.id === last && p.status === "awaiting");
    if (m.kind === "frame_candidate") key += ":" + selectedFrame(m.payload) + ":" + busyStates.has(p.status);
    const old = thread.children[i];
    if (old?.dataset.key === key) {
      old.updateVersion?.();
      return;
    }
    const card = renderMsg(m, m.id === last);
    card.dataset.key = key;
    if (old) {
      releaseMedia(old);
      old.replaceWith(card);
    } else thread.append(card);
  });
  while (thread.children.length > p.messages.length) {
    releaseMedia(thread.lastElementChild);
    thread.lastElementChild.remove();
  }
}
function draw(forceScroll = false) {
  if (suspended) return;
  const p = project,
    scroll = el("scroll");
  const nearBottom =
    scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < 110;
  el("title").textContent = p.title;
  document.title = p.title + " · VIDEOENGINE";
  el("empty").hidden = p.messages.length > 0;
  const preview = el("selfcheck-preview");
  if (preview.dataset.src) {
    const player = preview.querySelector("video");
    if (el("empty").hidden && player.hasAttribute("src")) releaseMedia(preview);
    if (!el("empty").hidden && !player.hasAttribute("src")) player.src = preview.dataset.src;
  }
  const signature =
    p.id + "|" + p.status + "|" + (p.active_version_job || "") + "|" + p.messages.map((m) => m.id).join(",");
  if (signature !== messageSignature) {
    drawMessages(p);
    messageSignature = signature;
  }
  const live = el("live");
  if (busyStates.has(p.status)) {
    if (live.textContent !== p.phase) {
      const status = node("div", undefined, "progress");
      status.append(node("i"), node("span", p.phase));
      live.replaceChildren(status);
    }
  } else if (p.status === "failed") {
    if (p.resume) {
      const { completed, total, next_shot } = p.resume;
      const progress = "已有 " + completed.length + "/" + total + " 镜的保存记录。";
      const next = next_shot ? "校验后从第 " + next_shot + " 镜接着做。" : "校验后继续剪辑和导出。";
      live.replaceChildren(node("p", progress + next), action("继续制作", () => send("继续制作")));
    } else {
      live.replaceChildren(action("重试制作", () => send("再试一次")));
    }
  } else if (p.status === "discussion_failed") {
    live.replaceChildren(action("重试对话", () => send("重试对话")));
  } else live.replaceChildren();
  const suggestion = p.suggestion;
  const rs = p.id + "|" + JSON.stringify(suggestion);
  if (rs !== reminderSignature) {
    const reminder = el("reminder");
    reminder.replaceChildren();
    reminder.hidden = !suggestion;
    if (suggestion) {
      reminder.append(node("p", suggestion.text));
      for (const t of ["只用这次", "以后默认这样", "这次略过"])
        reminder.append(action(t, () => send(t)));
    }
    reminderSignature = rs;
  }
  el("send").disabled = sending;
  el("attach").disabled = sending || uploads.has(p.id) || busyStates.has(p.status);
  el("attach").title = uploads.has(p.id) ? "正在保存参考图" : "采用一张参考图";
  if (forceScroll || nearBottom) {
    followNewest = true;
    scroll.scrollTop = scroll.scrollHeight;
  }
}
function syncNote(text) {
  const note = el("sync-note");
  if (note.textContent !== text) note.textContent = text;
  note.hidden = !text;
}
function stopPolling() {
  clearTimeout(timer);
  cancelRead("detail");
  readFailures = 0;
  syncNote("");
}
function schedulePoll() {
  clearTimeout(timer);
  if (suspended || !project || (!readFailures && !busyStates.has(project.status))) return;
  const delay = readFailures ? Math.min(15000, 2000 * 2 ** (readFailures - 1))
    : project.status === "rendering" ? 3000 : 1000;
  timer = setTimeout(poll, document.hidden ? Math.max(10000, delay) : delay);
}
// Retry reads only. A confirmed write supersedes a pending progress snapshot.
async function poll(refresh = false) {
  if (suspended || opening || !project || (reads.has("detail") && !refresh)) return;
  if (refresh) stopPolling();
  clearTimeout(timer);
  const {id} = project, ticket = switching;
  const current = () => ticket === switching && project?.id === id;
  let next;
  try {
    next = await projectRead("detail", "projects/" + id, refresh ? undefined : project);
    if (!next || !current()) return;
  } catch (e) {
    if (!current()) return;
    if (e.status >= 400 && e.status < 500 && ![408, 429].includes(e.status)) {
      stopPolling();
      error(e.message);
      return;
    }
    readFailures++;
    syncNote("暂时无法读取最新进度，正在自动重连。后台可能仍在制作，请勿重复提交。");
    schedulePoll();
    return;
  }
  readFailures = 0;
  syncNote("");
  if (next === project) {
    schedulePoll();
    return;
  }
  const updateSidebar = project.title !== next.title || !busyStates.has(next.status);
  project = next;
  draw();
  schedulePoll();
  if (updateSidebar) refreshSidebar();
}
async function send(text) {
  text = text.trim();
  if (!text || suspended || opening || sending || !project) return;
  const id = project.id, ticket = switching;
  let submitting = false;
  sending = true;
  error("");
  draw();
  try {
    if (uploads.has(id)) await uploads.get(id);
    if (ticket !== switching || project?.id !== id) return;
    submitting = true;
    await api("projects/" + id + "/messages", "POST", {
      text,
      request_id: crypto.randomUUID(),
    });
    submitting = false;
    if (drafts.get(id)?.trim() === text) drafts.delete(id);
    if (ticket === switching && project?.id === id) {
      if (el("prompt").value.trim() === text) el("prompt").value = "";
      await poll(true);
    }
  } catch (e) {
    if (ticket !== switching || project?.id !== id) return;
    if (submitting && e.name === "TypeError") {
      error("没有收到提交回执。输入已保留，请先核对对话和制作进度，避免重复发送。");
      await poll(true);
    } else error(e.message);
  } finally {
    sending = false;
    if (project) draw(project.id === id);
  }
}
el("composer").onsubmit = (e) => {
  e.preventDefault();
  send(el("prompt").value);
};
el("prompt").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    if (!el("send").disabled) send(el("prompt").value);
  }
};
el("attach").onclick = () => el("file").click();
el("file").onchange = async () => {
  const file = el("file").files[0];
  el("file").value = "";
  if (!file || !project || opening || suspended) return;
  const id = project.id, ticket = switching;
  error("");
  const transfer = api("projects/" + id + "/reference", "POST", file);
  uploads.set(id, transfer);
  draw();
  try {
    await transfer;
    if (ticket === switching && project?.id === id) await poll(true);
  } catch (e) {
    if (ticket === switching && project?.id === id) error(e.message);
  } finally {
    if (uploads.get(id) === transfer) uploads.delete(id);
    if (project?.id === id) draw();
  }
};
el("new-project").onclick = () => newProject().catch((e) => error(e.message));
el("menu-button").onclick = () => nav(true);
el("scrim").onclick = () => nav(false);
el("close-profiles").onclick = () => el("profiles").close();
function leaveWorkspace() {
  ++switching;
  publicationRequest?.abort();
  opening = null;
  keepDraft();
  stopPolling();
  cancelRead("list");
  clearThread();
  releaseMedia(el("selfcheck-preview"));
  delete el("selfcheck-preview").dataset.src;
  el("selfcheck-preview").hidden = el("selfcheck-link").hidden = true;
  el("selfcheck-link").removeAttribute("href");
  el("title").textContent = "新项目";
  document.title = "VIDEOENGINE · 本地创作工作台";
  termsAccepted = false;
  el("projects").replaceChildren();
  el("prompt").value = "";
  project = null;
  listSignature = "";
}
async function switchTo(data) {
  if (savingTerms) return;
  await api("profiles", "POST", data);
  if (suspended) return;
  leaveWorkspace();
  history.replaceState(null, "", location.pathname);
  el("profiles").close();
  await init();
}
el("profile-button").onclick = () => {
  el("profile-list").replaceChildren(
    ...profiles.map((p) =>
      action(p.name + (p.id === user ? " · 当前" : ""), () =>
        switchTo({ id: p.id }),
      ),
    ),
  );
  el("profiles").showModal();
};
el("new-profile").onsubmit = (e) => {
  e.preventDefault();
  const input = el("new-profile").querySelector("input");
  switchTo({ name: input.value.trim() })
    .then(() => {
      input.value = "";
    })
    .catch((e) => {
      el("profiles").close();
      error(e.message);
    });
};
init().catch((e) => error(e.message));
window.addEventListener("pagehide", () => {
  suspended = true;
  leaveWorkspace();
});
window.addEventListener("pageshow", () => {
  if (!suspended) return;
  suspended = false;
  init(true).catch(e => error(e.message));
});
window.addEventListener("visibilitychange", () => {
  if (suspended || !project || reads.has("detail") || (!readFailures && !busyStates.has(project.status))) return;
  if (document.hidden) schedulePoll();
  else poll();
});
window.addEventListener("hashchange", () => {
  const id = location.hash.slice(1);
  if (id && id !== project?.id) openProject(id).catch(e => error(e.message));
});
