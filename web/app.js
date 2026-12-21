"use strict";
// One timing source for CSS and Web Animations. Keep a deterministic fallback
// for the isolated UI harness and a stylesheet that hasn't loaded.
window.VEMotion = (() => {
  const style = document.documentElement && window.getComputedStyle?.(document.documentElement);
  const read = key => style?.getPropertyValue("--ve-"+key)?.trim() || "";
  const times = {hover:120,icon:150,pop:180,morph:220,panel:260,card:300,review:420,return:360,intro:900,out:120};
  const curves = {ease:"cubic-bezier(.19,.82,.24,1)",shift:"cubic-bezier(.4,0,.2,1)",exit:"cubic-bezier(.4,0,1,1)"};
  for (const key of Object.keys(times)) {
    const raw = read(key);
    if (/^\d+ms$/.test(raw)) times[key] = parseInt(raw,10);
  }
  for (const key of Object.keys(curves)) curves[key] = read(key) || curves[key];
  return Object.freeze({ms:key=>times[key],ease:key=>curves[key]});
})();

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
let pageRelease, handoff, releaseChoice = 0;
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
  const resumeInit = !!handoff && !project;
  const ticket = switching, choice = ++releaseChoice;
  const current = () => !suspended && ticket === switching && choice === releaseChoice;
  handoff = null;
  el("release-handoff").hidden = true;
  requestedRelease = e.target.value || null;
  const url = new URL(location.href);
  if (requestedRelease) url.searchParams.set("release", requestedRelease);
  else url.searchParams.delete("release");
  history.replaceState(null, "", url);
  try {
    const state = await api("release" + (requestedRelease ? "?target="+encodeURIComponent(requestedRelease) : ""));
    if (!current()) return;
    if (!state.current || changedWorkspace(state)) showHandoff(state);
    else if (resumeInit) await init();
  } catch (e) { if (current()) error(e.message); }
};
el("open-release").onclick = async () => {
  const button = el("open-release");
  if (suspended || !handoff || button.disabled) return;
  const pending = handoff, ticket = switching;
  const current = () => !suspended && ticket === switching && pending === handoff;
  button.disabled = true;
  try {
    const {state, command, id} = pending;
    const target = await api("release/open", "POST", {
      target:state.required.manifest, workspace_id:state.workspace_id,
    });
    if (!current()) return;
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
    if (!current()) return;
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
  const ticket = switching, choice = releaseChoice;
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
        if (!suspended && ticket === switching && choice === releaseChoice) {
          updateReleaseChoices(state);
          showHandoff(state, data?.director || path.endsWith("/director") ? "" : data?.text);
        }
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
  if (open) el("shell").classList.toggle("compact", false);
  const drawer = open && (!window.matchMedia || window.matchMedia("(max-width: 800px)").matches);
  el("shell").classList.toggle("nav-open", drawer);
  el("scrim").hidden = !drawer;
  el("menu-button").setAttribute("aria-expanded", String(drawer));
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
// Icons are drawn locally. Names and keyboard labels remain accessible without hover.
const strokes = {
  gear:"M10 2h4l.6 2.4 1.8.8 2.1-1.3 2.6 2.7L20 8.7l.7 1.8 2.1.6v2.5l-2.3.6-.8 1.8 1.1 2-2.8 2.8-2-1.2-1.8.7-.6 2.1h-3.2l-.6-2.2-1.8-.8-2 1.2-2.8-2.8 1.1-2.1-.8-1.8-2.2-.6v-2.8l2.3-.6.8-1.8-1.1-2 2.8-2.8 2 1.2 1.5-.6ZM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0",
  sun:"M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4M17.6 17.6 19 19M5 19l1.4-1.4M17.6 6.4 19 5M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0",
  scissors:"M9 7a3 3 0 1 1-6 0 3 3 0 1 1 6 0M9 17a3 3 0 1 1-6 0 3 3 0 1 1 6 0M8.3 8.8 20 19M8.3 15.2 20 5",
  new:"M12 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-7M9 15l1-4L19 2l3 3-9 9zM17 4l3 3",
  board:"M3 4h18v16H3zM3 10h18M10 10v10",
  panel:"M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM9 4v16",
  plus:"M12 5v14M5 12h14", close:"M6 6l12 12M18 6 6 18",
  shield:"M12 3 4 6v5q0 6 8 10 8-4 8-10V6ZM9 12l2 2 4-4",
  restore:"M3 5v5h5M3.5 10a8.5 8.5 0 1 1 1 7M12 7v5l3 2",
  switch:"m9 9 3-3 3 3m-6 6 3 3 3-3",
  sliders:"M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 0 4 0 2 2 0 0 0-4 0m6 10a2 2 0 1 0 4 0 2 2 0 0 0-4 0",
  image:"M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM3 17l6-6 4 4 3-3 5 5M15 8h.1",
  imagePlus:"M13 4H5q-2 0-2 2v12q0 2 2 2h14q2 0 2-2v-7M3 17l6-6 4 4 3-3 5 5M16 5h6m-3-3v6",
  search:"M16.5 16.5 21 21M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Z",
  film:"M3 4h18v16H3zM7 4v16M17 4v16M7 12h10M3 9h4m10 0h4M3 15h4m10 0h4",
  export:"M4 14v6h16v-6M12 16V3m-5 5 5-5 5 5",
  keyboard:"M4 5h16q2 0 2 2v10q0 2-2 2H4q-2 0-2-2V7q0-2 2-2ZM6 9h.1m3.9 0h.1m3.9 0h.1m3.9 0h.1M6 12h.1m3.9 0h.1m3.9 0h.1m3.9 0h.1M9 15h6",
  aspect:"M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM7 8h3M7 8v3m10 5h-3m3 0v-3",
  sound:"M3 10v4m4-7v10m5-14v18m5-14v10m4-7v4",
  arrow:"M12 20V4M5 11l7-7 7 7",
  spark:"M11 3q.75 8 8 9-7.25 1-8 9-1-8-8-9 7-1 8-9Zm8-1v5m-2.5-2.5h5",
  clap:"M3 10h18v10H3zM3 10 2 6l17-4 1 4ZM7 5l3 3m3-4 3 3M7 10l-2 4m8-4-2 4m8-4-2 4",
  focus:"M3 9V4h6m6 0h6v5M3 15v5h6m6 0h6v-5M8 12a4 4 0 1 0 8 0 4 4 0 1 0-8 0",
  zoomIn:"M17 17l4 4M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0ZM7 10.5h7M10.5 7v7",
  zoomOut:"M17 17l4 4M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0ZM7 10.5h7",
  expand:"M4 9V4h5m6 0h5v5M4 15v5h5m6 0h5v-5",
  repeat:"m16 2 4 4-4 4M4 11V9q0-3 3-3h13M8 22l-4-4 4-4m12-1v2q0 3-3 3H4",
  chevronLeft:"m15 5-7 7 7 7",chevronRight:"m9 5 7 7-7 7",
  download:"M4 16v4h16v-4M12 3v13m-5-5 5 5 5-5",
  compare:"M12 2v20M8 5H3v14h5m8 0h5V5h-5",play:"M6 4v16l14-8z",
};
function glyph(name) {
  if (!document.createElementNS) return node("i");
  const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
  const path = document.createElementNS(svg.namespaceURI, "path");
  svg.setAttribute("viewBox","0 0 24 24");
  svg.setAttribute("aria-hidden","true");
  svg.setAttribute("class","glyph");
  path.setAttribute("d",strokes[name]);
  svg.append(path);
  return svg;
}

// A still point cloud made from depth slices. Only resize and first entry
// redraw it. The short focus transition runs on the composited layer.
function drawSignal() {
  const canvas = el("wave");
  if (!canvas.getContext || !canvas.clientWidth || !canvas.clientHeight) return;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  const scale = Math.min(window.devicePixelRatio || 1, 2, 2160 / w, 1100 / h);
  if (canvas.width === Math.round(w*scale) && canvas.height === Math.round(h*scale)) return;
  canvas.width = Math.round(w*scale);
  canvas.height = Math.round(h*scale);
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.scale(scale,scale);
  let seed = 39117;
  function random() {
    seed = Math.imul(seed,1664525) + 1013904223 >>> 0;
    return seed/4294967296;
  }
  const {sin,cos,exp,pow} = Math;
  const bell = x => exp(-x*x);
  function surface(u,z) {
    const ridge = bell((u-.055-z*.12)/.22)*bell((z-.34)/.24)
      + 1.05*bell((u-1.01+z*.20)/.23)*bell((z-.53)/.23);
    const fold = .23*sin(15*u+7*z) + .13*sin(31*u-4*z+cos(13*z)) + .065*sin(53*u+21*z)
      + .017*cos(109*u-50*z)+.006*sin(270*u+30*z);
    const height = (.66+fold)*ridge + .14*sin(9*u+z*5)*z + .085*cos(14*u-z*7)
      + .042*sin(22*u+z*13) + .014*sin(55*u-z*28) + .007*cos(105*u+51*z);
    return .54+.74*pow(z,1.7)-height*.62;
  }
  for (let i=0;i<w*.55;i++) {
    const y=random();
    ctx.fillStyle="rgba(183,218,255,"+random()*y*.7+")";
    ctx.fillRect(random()*w,y*h,.9,.9);
  }
  const layers = 110, step = Math.max(2.7,w/530);
  for (let row=0;row<layers;row++) {
    const z=row/layers;
    const base=ctx.createLinearGradient(0,h*.14,0,h);
    base.addColorStop(0,"rgb(55,93,134)");
    base.addColorStop(.52,"rgb(17,33,56)");
    base.addColorStop(1,"rgb(7,12,21)");
    const field = new Path2D();
    field.moveTo(0,h);
    for (let x=0;x<w+step;x+=step) field.lineTo(x,surface(x/w,z)*h);
    field.lineTo(w,h);
    field.closePath();
    ctx.globalAlpha=.15+z*.13;
    ctx.fillStyle=base;
    ctx.fill(field);
    ctx.globalAlpha=1;
    ctx.fillStyle="#b7dcff";
    for (let x=0;x<w+step;x+=step) {
      const u=x/w, y=surface(u,z);
      if (y>=1.01) continue;
      const slope=surface(u,z+.006)-y;
      const light = .17+.76*bell((slope-.001)/.006)+.13*sin(9*u+z*14);
      const edge = .55+.45*Math.abs(2*u-1);
      const r=(.72+z*.83)*(.7+random()*.56);
      ctx.globalAlpha=Math.min(.95,Math.max(.015,light*edge*(.45+random()*.69)*(.55+z)));
      const px=x+sin(z*7+u*3)*step, py=y*h;
      ctx.fillRect(px,py,r,r);
      if (random()>.82) {
        ctx.globalAlpha*=.58;
        ctx.fillRect(px+random()*5,py-random()**3*h*.1,r*.7,r*.7);
      }
    }
  }
  ctx.globalAlpha=1;
}


const statusNames = {draft:"草稿", awaiting:"待确认", planning:"分镜中", queued:"已排队",
  rendering:"制作中", discussing:"构思中", failed:"可恢复", discussion_failed:"对话中断", completed:"已完成"};
function projectDate(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return "";
  const digits = n => String(n).padStart(2,"0");
  return d.toDateString() === new Date().toDateString()
    ? digits(d.getHours()) + ":" + digits(d.getMinutes())
    : (d.getFullYear() !== new Date().getFullYear() ? d.getFullYear()+"/" : "") +
      digits(d.getMonth()+1)+"/"+digits(d.getDate());
}
let sidebarItems = [];
function drawList(items) {
  sidebarItems = items;
  window.FirstFrame?.sync();
  const filter = el("search").value.trim().toLowerCase();
  const sig = JSON.stringify([items,project?.id,filter]);
  if (sig === listSignature) return;
  listSignature = sig;
  const found = items.filter(item => item.title.toLowerCase().includes(filter));
  const buttons = found.map(item => {
    const b = action("", () => openProject(item.id), "project-link");
    b.title = item.title;
    const pic = node("span",undefined,"project-pic");
    pic.append(glyph("film"));
    if (item.cover_url) {
      const img = node("img");
      img.alt = "";
      img.loading = "lazy";
      img.onerror = () => img.remove();
      img.src = item.cover_url;
      pic.append(img);
    }
    const copy = node("span",undefined,"project-copy");
    const version = item.active_version ? "V"+item.active_version : "";
    const detail = [statusNames[item.status], version, projectDate(item.updated)].filter(Boolean);
    copy.append(node("strong",item.title),node("small",detail.join(" · ")));
    b.append(pic,copy);
    b.setAttribute("aria-current",String(item.id===project?.id));
    b.dataset.state = item.status;
    return b;
  });
  el("projects").replaceChildren(...(buttons.length || !filter ? buttons : [node("p","没有匹配的项目","muted")]));
}
function searchProjects() {
  const field = el("search");
  field.hidden = !field.hidden;
  if (field.hidden) { field.value = ""; drawList(sidebarItems); }
  else field.focus();
}

// Composition-only geometry. None of these estimates are supported render sizes.
function veFormatGeometry(width,height,ratio,longEdge,x=.5,y=.5) {
  const positive=n=>Number.isSafeInteger(n) && n>0 && n<=65535;
  const loaded=positive(width) && positive(height);
  const parts=ratio==="自适应" ? (loaded?[width,height]:[]) : String(ratio).split(":").map(Number);
  if (parts.length!==2 || !parts.every(positive) || ![1024,2048,4096].includes(longEdge)) return null;
  const [a,b]=parts, scale=longEdge/Math.max(a,b);
  const even=n=>Math.max(2,Math.round(n/2)*2);
  const target={width:even(a*scale),height:even(b*scale)};
  if (!loaded) return {target,crop:null};
  const fit=Math.min(width/a,height/b);
  const w=Math.min(width,a*fit),h=Math.min(height,b*fit);
  const clamp=v=>Number.isFinite(v)?Math.max(0,Math.min(1,v)):.5;
  return {target,crop:{
    x:(width-w)*clamp(x),y:(height-h)*clamp(y),w,h,
    kept:Math.round(1000*w*h/(width*height))/10,
    enlargement:Math.max(1,target.width/w,target.height/h)
  }};
}

function veFormats(parent,{image,orientation,source}) {
  const make=(tag,text,cls)=>{
    const n=document.createElement(tag);
    if (text!==undefined) n.textContent=text;
    if (cls) n.className=cls;
    return n;
  };
  const landscape=orientation==="横屏";
  const ratios=["自适应","1:1","9:16","16:9","3:4","4:3","3:2","2:3","4:5","5:4","21:9"];
  let ratio=landscape?"4:3":"3:4",longEdge=1024,x=.5,y=.5,drag=null;
  const panel=make("details");
  panel.append(make("summary","试构图 · 比例与像素预览"),
    make("p","只预览取景范围，不修改素材或制作设置。应用上方参数后，新粗剪将按"+(landscape?"横屏 640 × 480":"竖屏 480 × 640")+"制作。","ve-muted"));
  const group=make("div",undefined,"ve-row"),buttons=[];
  group.setAttribute("role","group");
  group.setAttribute("aria-label","预览比例");
  for (const label of ratios) {
    const b=make("button",label);
    b.type="button";
    if (label!=="自适应") {
      const shape=make("span"), [a,h]=label.split(":").map(Number);
      const scale=16/Math.max(a,h);
      shape.setAttribute("aria-hidden","true");
      Object.assign(shape.style,{display:"inline-block",verticalAlign:"middle",marginInlineStart:"6px",
        width:Math.round(a*scale)+"px",height:Math.round(h*scale)+"px",border:"1px solid currentColor",borderRadius:"2px"});
      b.append(shape);
    }
    b.addEventListener("click",()=>{ratio=label;reset();});
    group.append(b);
    buttons.push(b);
  }
  const controls=make("div",undefined,"ve-row");
  const select=make("select");
  select.setAttribute("aria-label","估算长边像素");
  for (const px of [1024,2048,4096]) {
    const opt=make("option","长边 "+px+" px");
    opt.value=String(px);
    select.append(opt);
  }
  select.addEventListener("change",()=>{longEdge=Number(select.value);paint();});
  const center=make("button","取景框居中");
  center.type="button";
  center.addEventListener("click",reset);
  controls.append(select,center);
  const canvas=make("canvas"),summary=make("p"),hint=make("p",undefined,"ve-muted");
  canvas.tabIndex=0;
  canvas.setAttribute("role","group");
  canvas.setAttribute("aria-label","取景框，拖动或按方向键平移，按 Home 居中");
  Object.assign(canvas.style,{display:"block",maxWidth:"100%",height:"auto",margin:"12px auto",borderRadius:"6px"});
  summary.setAttribute("role","status");
  panel.append(group,controls,canvas,summary,hint);
  parent.append(panel);

  // The caller checks project ownership. Only accept the workbench's own asset route.
  const allowed=typeof image==="string" && /^\/api\/projects\/[\w-]+\/assets\/[\w-]+$/.test(image);
  let img=null,W=0,H=0,loading=false;
  function loaded() {
    if (!parent.contains(panel)) return;
    loading=false;
    W=img.naturalWidth;H=img.naturalHeight;
    paint();
  }
  panel.addEventListener("toggle",()=>{
    if (!panel.open) {drag=null;return;}
    if (allowed && !img) {
      loading=true;
      const reuse=source?.getAttribute?.("src")===image;
      img=reuse ? source : make("img");
      if (reuse && img.complete) {loaded();return;}
      img.addEventListener("load",loaded,{once:true});
      img.addEventListener("error",loaded,{once:true});
      if (!reuse) img.src=image;
    }
    paint();
  });
  const geometry=()=>veFormatGeometry(W,H,ratio,longEdge,x,y);
  function reset() {
    drag=null;x=.5;y=.5;
    paint();
  }
  function paint() {
    buttons.forEach((b,i)=>b.setAttribute("aria-pressed",String(ratios[i]===ratio)));
    const g=geometry(),r=g?.crop;
    const movable=!!r && (W-r.w>.01 || H-r.h>.01);
    center.disabled=!movable;
    canvas.style.display=r?"block":"none";
    canvas.style.cursor=movable?"move":"default";
    canvas.style.touchAction=movable?"none":"auto";
    canvas.tabIndex=movable?0:-1;
    const estimate=g?"参考尺寸约 "+g.target.width+" × "+g.target.height+"，短边取偶数。":"自适应需读取参考图的原始比例。";
    if (!r) {
      summary.textContent=estimate;
      hint.textContent=loading?"正在读取本机图片…":allowed?"无法读取这张图片，暂时不能取景。":"选择本片参考图或首帧后可预览取景范围。";
      return;
    }
    const resize=r.enlargement>1.001?" 达到此尺寸需放大约 "+r.enlargement.toFixed(2)+" 倍，无法增加原图细节。":"";
    summary.textContent="原图 "+W+" × "+H+"，保留约 "+Math.round(r.w)+" × "+Math.round(r.h)+
      "（"+r.kept+"%）。"+estimate+resize;
    hint.textContent=movable?"明亮区域为保留范围。拖动取景框或使用方向键平移。":"此比例可保留完整画面。";
    const scale=Math.min(1,540/W,290/H);
    canvas.width=Math.max(1,Math.round(W*scale));
    canvas.height=Math.max(1,Math.round(H*scale));
    const c=canvas.getContext("2d");
    if (!c) {canvas.style.display="none";center.disabled=true;hint.textContent="此设备只能显示构图数值。";return;}
    const sx=canvas.width/W,sy=canvas.height/H;
    const X=r.x*sx,Y=r.y*sy,w=r.w*sx,h=r.h*sy;
    c.fillStyle="#11161b";
    c.fillRect(0,0,canvas.width,canvas.height);
    c.globalAlpha=.28;
    c.drawImage(img,0,0,canvas.width,canvas.height);
    c.globalAlpha=1;
    c.drawImage(img,r.x,r.y,r.w,r.h,X,Y,w,h);
    c.strokeStyle="#a6d9ff"; c.lineWidth=2;
    c.strokeRect(X+1,Y+1,Math.max(0,w-2),Math.max(0,h-2));
  }
  function move(px,py) {
    x=Math.min(1,Math.max(0,px));y=Math.min(1,Math.max(0,py));
    paint();
  }
  canvas.addEventListener("pointerdown",e=>{
    const r=geometry()?.crop;
    if (!r || drag || center.disabled || e.button!==0) return;
    const box=canvas.getBoundingClientRect();
    if (!box.width || !box.height) return;
    const dx=box.width*(W-r.w)/W,dy=box.height*(H-r.h)/H;
    drag={id:e.pointerId,px:e.clientX,py:e.clientY,x,y,dx,dy};
    canvas.setPointerCapture(e.pointerId);
  });
  canvas.addEventListener("pointermove",e=>{
    if (!drag || e.pointerId!==drag.id) return;
    const d=drag;
    move(d.dx>.01?d.x+(e.clientX-d.px)/d.dx:.5,d.dy>.01?d.y+(e.clientY-d.py)/d.dy:.5);
  });
  for (const event of ["pointerup","pointercancel","lostpointercapture"])
    canvas.addEventListener(event,e=>{if (e.pointerId===drag?.id) drag=null;});
  canvas.addEventListener("keydown",e=>{
    const delta={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[e.key];
    if (center.disabled || e.altKey || e.metaKey || e.ctrlKey || (!delta && e.key!=="Home")) return;
    e.preventDefault();e.stopPropagation();
    if (!delta) reset();
    else move(x+delta[0]*.05,y+delta[1]*.05);
  });
  paint();
}


// Stage 8.4. Never infer a device, model, or render profile from a file name.
function veParamCrop(w,h,width,height) {
  if (![w,h,width,height].every(x=>Number.isFinite(x)&&x>0)) return null;
  const scale=Math.min(w/width,h/height);
  const cw=scale*width, ch=scale*height;
  return {x:(w-cw)/2,y:(h-ch)/2,w:cw,h:ch,loss:Math.round(100*(1-cw*ch/(w*h)))};
}
function veParamEstimate(caps,model,width,height) {
  const {device,seconds,task="粗剪",history}=caps;
  const positive=n=>Number.isFinite(n)&&n>0;
  if (!model || !device || !positive(seconds) || !Array.isArray(history)) return null;
  const rows=history.filter(r=>r && r.task===task && r.device===device && r.model===model &&
    r.width===width && r.height===height && r.seconds===seconds && positive(r.elapsed));
  if (!rows.length) return null;
  const elapsed=rows.map(r=>r.elapsed), peaks=rows.map(r=>r.peak_mb).filter(positive);
  const rises=rows.map(r=>r.rise_mb).filter(positive);
  return {n:rows.length,low:Math.floor(Math.min(...elapsed)),high:Math.ceil(Math.max(...elapsed)),
    peak:peaks.length?Math.ceil(Math.max(...peaks)):null,
    ...(rises.length?{rise:Math.ceil(Math.max(...rises))}:{})};
}
function veParamHints(raw) {
  // Only explicit, unambiguous choices. Never translate a request for 9:16 to 3:4.
  const s=String(raw||"").replace(/\s/g,"");
  const hints=[];
  const wants=(key,options)=>{
    const hits=options.filter(([,re])=>re.test(s));
    if (hits.length>1) hints.push({key,note:key==="sound"?"草稿提到多种声音，请自行选择。":"草稿有多个画幅方向，请自行选择。"});
    else if (hits.length===1) hints.push({key,value:hits[0][0],note:"草稿中提到「"+s.match(hits[0][1])[0]+"」"});
  };
  if (/\d+[:：×xX*]\d+|\d+(?:k|K|p|P)\b|方形|正方|超宽屏/.test(s))
    hints.push({key:"aspect_ratio",note:"草稿指定了尺寸或比例，请核对实际粗剪规格。不会自动换算画幅。"});
  else if (!/(?:不|拒绝|别|取消|避免|禁止|勿)[^，。；]{0,5}[横竖]/.test(s))
    wants("aspect_ratio",[["竖屏",/竖屏|竖版|竖画幅/],["横屏",/横屏|横版|横画幅/]]);
  if (!/(?:不|拒绝|别|取消|避免|禁止|勿)[^，。；]{0,5}(?:环境声|旁白|静音|无声)/.test(s))
    wants("sound",[["无声",/静音|无声|不要声音|不要音轨/],["环境声",/环境声|环境音/],["旁白",/旁白/]]);
  return hints;
}
function veParams(ctx) {
  const {root,project,caps={},prefs}=ctx;
  const keys=["aspect_ratio","sound"], topics={aspect_ratio:"画幅",sound:"声音"};
  const system={aspect_ratio:"竖屏",sound:"环境声"};
  const options={aspect_ratio:["竖屏","横屏"],sound:["环境声","旁白","无声"]};
  function node(tag,text,cls) {
    const el=document.createElement(tag);
    if (text!==undefined) el.textContent=text;
    if (cls) el.className=cls;
    return el;
  }
  const desc=t=>node("p",t,"ve-muted");
  const row=(...items)=>{const el=node("div",undefined,"ve-row");el.append(...items);return el;};
  const page=node("div");
  root.replaceChildren(page);
  if (!prefs?.project || !prefs.defaults || !Array.isArray(prefs.muted)) {
    page.append(desc("未取得当前用户的创作偏好。请重新打开，或在对话中输入「查看偏好」。"));
    return;
  }
  const original={project:{...prefs.project},defaults:{...prefs.defaults}};
  const draft={project:{...original.project},defaults:{...original.defaults}};
  const muted=new Set(prefs.muted),forget=new Set(),dismissed=new Set();
  const groups=new Map(),selected=new Map();
  const taskName=caps.task||"粗剪";
  for(const m of (Array.isArray(caps.models)?caps.models:[])) {
    if (!m || ![m.id,m.task,m.label].every(v=>typeof v==="string"&&v.trim()) || m.available!==true) continue;
    if (m.selectable===true && (m.task!==taskName || !["粗剪","单镜预览"].includes(taskName))) continue;
    if (!groups.has(m.task)) groups.set(m.task,[]);
    const list=groups.get(m.task);
    if (!list.some(x=>x.id===m.id)) list.push(m);
  }
  function restoreModels() {
    selected.clear();
    for(const [task,list] of groups) {
      const active=list.filter(x=>x.selected===true);
      if(active.length===1) selected.set(task,active[0].id);
    }
  }
  restoreModels();
  let scope="project", pending="", saving=false, notice="", keepOpen=ctx.focus==="models", memoryOpen=false;
  const live=()=>ctx.valid() && root.contains(page);
  function choice(text,run,id,pressed,cls) {
    const b=node("button",text,cls);
    b.type="button";
    b.dataset.param=id;
    if (typeof pressed==="boolean") b.setAttribute("aria-pressed",String(pressed));
    b.disabled=saving;
    b.addEventListener("click",()=>{
      if (saving || !live() || b.disabled || !page.contains(b)) return;
      notice="";
      return run();
    });
    return b;
  }
  const effective=(s,k)=>(s==="project" && draft.project[k]) || draft.defaults[k] || system[k];
  const source=(s,k)=>s==="project" && draft.project[k]?"本片指定":draft.defaults[k]?"个人默认":"系统预设";
  function changes() {
    const out={project:{},defaults:{},muted:[...muted],forget:[...forget],models:{}};
    const names=[];
    for(const k of keys) {
      for(const s of ["project","defaults"]) {
        if (s==="defaults" && forget.has(k)) continue;
        const v=draft[s][k]||"";
        if ((original[s][k]||"")!==v) {
          out[s][k]=v;
          names.push((s==="project"?"本片":"默认")+topics[k]+" → "+(v||(s==="project"?"跟随默认":"系统预设")));
        }
      }
      if (muted.has(k)!==prefs.muted.includes(k)) names.push((muted.has(k)?"关闭":"恢复")+topics[k]+"提醒");
      if (forget.has(k)) names.push("忘掉"+topics[k]+"偏好");
    }
    const replacements=[];
    for(const [task,list] of groups) {
      const model=list.find(m=>m.id===selected.get(task));
      if (model?.selectable===true && !model.selected) {
        replacements.push([task,model.id]);
        names.push(task+" → "+model.label);
      }
    }
    out.models=Object.fromEntries(replacements);
    return {out,names};
  }
  ctx.paramsDirty?.(()=>saving || changes().names.length>0);
  const image=node("img"), canvas=node("canvas"), cropInfo=desc(""), conflict=row();
  const ref=(project.messages||[]).findLast(m=>m.kind==="reference" && m.payload?.url &&
    (!Object.hasOwn(project,"reference_id") || (project.reference_id && project.reference_id===m.payload.id &&
      m.payload.url==="/api/projects/"+project.id+"/assets/"+project.reference_id)))?.payload;
  const local=v=>typeof v==="string" && /^\/api\/projects\/[\w-]+\/assets\/[\w-]+$/.test(v) &&
    v.split("/")[3]===String(project.id);
  const url=local(ref?.url)?ref.url:local(ctx.shot?.image)?ctx.shot.image:null;
  let imageState="waiting";
  function dimensions(s) {return effective(s,"aspect_ratio")==="横屏"?[640,480]:[480,640];}
  function paint() {
    if (!live() || !url || scope!=="project") return;
    conflict.replaceChildren();
    conflict.hidden=true;
    const [w,h]=dimensions("project"), W=image.naturalWidth, H=image.naturalHeight;
    const rect=veParamCrop(W,H,w,h);
    canvas.hidden=true;
    if (imageState!=="ready" || !rect) {
      cropInfo.textContent=imageState==="waiting"?"正在读取本机图片…":"无法读取图片，保留当前设置。";
      return;
    }
    const scale=Math.min(1,400/W,228/H);
    canvas.width=Math.max(1,Math.round(W*scale));
    canvas.height=Math.max(1,Math.round(H*scale));
    canvas.style.maxWidth="100%";
    canvas.style.height="auto";
    const c=canvas.getContext("2d");
    if (!c) {cropInfo.textContent="当前环境不支持裁切预览。";return;}
    const x=rect.x*scale,y=rect.y*scale,a=rect.w*scale,b=rect.h*scale;
    c.globalAlpha=0.36;
    c.drawImage(image,0,0,canvas.width,canvas.height);
    c.globalAlpha=1;
    c.drawImage(image,rect.x,rect.y,rect.w,rect.h,x,y,a,b);
    c.lineWidth=2;c.strokeStyle="#a8dcff";c.strokeRect(x+1,y+1,Math.max(0,a-2),Math.max(0,b-2));
    canvas.hidden=false;
    const info=(url===ref?.url?"本片参考图":"当前镜头首帧")+" "+W+" × "+H+
      "，按 "+(w>h?"4:3":"3:4")+" 居中取景"+(rect.loss?"约裁去 "+rect.loss+"% 面积。":"可保留原构图。");
    canvas.setAttribute("role","img");canvas.setAttribute("aria-label",info);
    cropInfo.textContent=info+" 亮区为构图参考，不修改素材。";
    if (W!==H && (W>H)!==(w>h) && !dismissed.has("crop")) {
      const direction=W>H?"横屏":"竖屏";
      const note="图片方向和本片画幅不同。居中裁切约损失 "+rect.loss+"%，可在下方预览。";
      conflict.hidden=false;
      conflict.append(node("small",note,"ve-warn"));
      if (!muted.has("aspect_ratio") && ctx.writable && !saving) {
        conflict.append(choice("随图改为"+direction,()=>pick("aspect_ratio",direction),"hint-crop"));
      }
      conflict.append(choice("保留当前画幅",()=>{dismissed.add("crop");conflict.hidden=true;},"keep-crop"));
    }
  }
  if (url) {
    image.onload=()=>{imageState="ready";paint();};
    image.onerror=()=>{imageState="failed";paint();};
    image.src=url;
  }
  async function apply() {
    const {out,names}=changes();
    if (!live() || saving || !ctx.writable || !names.length || pending) return;
    saving=true;
    draw();
    let ok=false;
    try {ok=await ctx.applyParams(out);}
    catch {ok=false;}
    // The parent reloads the canonical server snapshot on success.
    if (ok || !live()) return;
    saving=false;
    notice="未确认应用成功。草稿仍保留，请核对当前项目和设备。";
    draw("apply");
  }
  function pick(k,v) {
    draft[scope][k]=v;
    if (scope==="defaults") forget.delete(k);
    pending="";
    draw(k+"-"+v);
  }
  function reset() {
    for (const s of ["project","defaults"]) draft[s]={...original[s]};
    muted.clear();for(const key of prefs.muted) muted.add(key);
    pending="";forget.clear();dismissed.clear();
    restoreModels();
    draw(scope);
  }
  let asking=false, proposals=[], adviceStatus="";
  function suggestionControls() {
    const area=node("section",undefined,"ve-item");
    const input=String(ctx.prompt||"").trim();
    const choices=groups.get(taskName)||[];
    const model=()=>selected.get(taskName)||"";
    const ready=(caps.models||[]).some(m=>m?.available===true && m.id==="qwen");
    const reason=!ctx.writable?"当前只读。":!ready?"本机没有可用的文字模型，请手动选择。":
      !input?"先在对话框写下创作想法，无需发送。":Array.from(input).length>800?"请将草稿精简到 800 字以内。":"";
    const hint=node("p",reason || adviceStatus || "只分析这段草稿，逐项采纳后再应用。","ve-muted");
    hint.setAttribute("role","status");
    const payload=()=>({
      text:input,aspect_ratio:effective("project","aspect_ratio"),sound:effective("project","sound"),model:model(),
      ...(imageState==="ready"&&image.naturalWidth&&image.naturalHeight?
        {reference:image.naturalWidth===image.naturalHeight?"方形":image.naturalWidth>image.naturalHeight?"横屏":"竖屏"}:{})
    });
    const run=choice(asking?"正在分析…":"本地 AI 参数建议",async()=>{
      if(asking||reason||!ctx.writable)return;
      const request=payload();
      asking=true;proposals=[];adviceStatus="正在本机读取草稿，仍可手动修改。";draw();
      try {
        const reply=await ctx.advise(request);
        if(!live()) return;
        if(JSON.stringify(request)!==JSON.stringify(payload())||!reply){
          adviceStatus="参数或项目已变化，已保留手动选择。";
          return;
        }
        const used=new Set();
        for(const item of Array.isArray(reply.advice)?reply.advice:[]){
          if(!item||!["aspect_ratio","sound","model"].includes(item.key)||typeof item.reason!=="string"||
             used.has(item.key)||muted.has(item.key)||item.value===request[item.key])continue;
          if(item.key==="model"){
            if(!["","auto"].includes(request.model)||!choices.some(v=>v.id===item.value&&v.selectable))continue;
          }else if(!options[item.key].includes(item.value))continue;
          used.add(item.key);
          proposals.push({...item,from:request[item.key]});
        }
        adviceStatus=reply.notice||"没有需要更改的项目。";
      }catch(e){
        adviceStatus=e?.name==="TypeError"?"暂时连不上本机服务，请手动选择。":e?.message||"暂时无法给出建议，请手动选择。";
      }finally{
        asking=false;
        if(live())draw("advice");
      }
    },"advice");
    run.disabled=!!reason||asking||saving;
    area.append(run,hint);
    proposals=proposals.filter(item=>payload()[item.key]===item.from);
    const label=(k,v)=>k==="model"?choices.find(m=>m.id===v)?.label||"未指定":v;
    for(const item of proposals){
      const k=item.key, v=item.value;
      const accept=choice("采用"+label(k,v),()=>{
        if(payload()[k]!==item.from)return;
        proposals=proposals.filter(p=>p!==item);
        if(k==="model"){selected.set(taskName,v);keepOpen=true;}
        else draft.project[k]=v;
        notice="已填入本片，核对后点「应用更改」。";
        draw("apply");
      },"adopt-"+k);
      const skip=choice("忽略此项",()=>{
        proposals=proposals.filter(p=>p!==item);
        draw("advice");
      },"ignore-"+k);
      area.append(node("h4",(topics[k]||"视频模型")+" · "+label(k,item.from)+" → "+label(k,v)),
                  desc(item.reason),row(accept,skip));
    }
    return area;
  }
  function presetControls() {
    const menu=node("details"), saved=ctx.preset;
    const route=id=>(groups.get(taskName)||[]).find(m=>m.selectable===true&&m.id===id);
    const model=route(selected.get(taskName));
    menu.append(node("summary","个人预设"));
    async function persist(value) {
      if (!ctx.writable || !live() || saving) return;
      if ((saved || value) && !window.confirm(value?
          "将当前画幅、声音和视频模型保存到本机个人预设？仅保存组合，不会应用到项目。":
          "删除本机个人预设？已应用的设置和作品保持不变。")) return;
      saving=true;
      let ok=false;
      try {ok=await ctx.savePreset(value);}
      finally {saving=false;}
      if (!live()) return;
      if (ok) {
        ctx.preset=value;
        notice=value?"已保存个人预设。":"已删除个人预设。";
        draw("preset");
      }
    }
    if (saved) {
      const available=route(saved.model);
      menu.append(desc([saved.aspect_ratio,saved.sound,available?.label||"原视频模型当前不可用"].join(" · ")));
      const load=choice("填入本片",()=>{
        if (!route(saved.model)) return;
        draft.project.aspect_ratio=saved.aspect_ratio;
        draft.project.sound=saved.sound;
        selected.set(taskName,saved.model);
        notice="已填入预设。核对后点击「应用更改」。";
        draw("apply");
      },"load-preset");
      load.disabled=saving||!available;
      menu.append(row(load,choice("删除预设",()=>persist(null),"remove-preset")));
    }
    if (model) {
      menu.append(choice(saved?"覆盖个人预设":"保存为个人预设",()=>persist({
        aspect_ratio:effective("project","aspect_ratio"),sound:effective("project","sound"),model:model.id
      }),"store-preset"));
    } else menu.append(desc("请先选择本机可用的视频模型。"));
    return menu;
  }
  function draw(focus) {
    const film=scope==="project",[width,height]=dimensions(scope);
    const localName=film?"本片下次新建粗剪":"未单独指定的新粗剪";
    const scopeBar=row(...["project","defaults"].map(s=>choice(s==="project"?"本片":"个人默认",()=>{
      scope=s;pending="";draw(s);
    },s,s===scope)));
    scopeBar.setAttribute("role","group");scopeBar.setAttribute("aria-label","设置范围");
    const preview=node("section",undefined,"ve-item");
    preview.setAttribute("aria-live","polite");
    preview.append(node("small",localName+" · "+width+" × "+height),
      node("h3",effective(scope,"aspect_ratio")+" · "+(width>height?"4:3":"3:4")+" · "+effective(scope,"sound")),
      desc("画幅来自"+source(scope,"aspect_ratio")+"，声音来自"+source(scope,"sound")+"。"));
    if (!film) preview.append(desc("本片将使用"+effective("project","aspect_ratio")+"和"+effective("project","sound")+"。本片指定优先。"));
    page.replaceChildren(scopeBar,preview);
    for(const k of keys) {
      const group=node("section");
      const unset=film?"跟随默认":"系统预设";
      const buttons=options[k].map(val=>{
        const text=k==="sound"?val:val==="横屏"?"横屏 4:3":"竖屏 3:4";
        return choice(text,()=>pick(k,val),k+"-"+val,draft[scope][k]===val);
      });
      const clear=choice(unset,()=>pick(k,""),k+"-",!draft[scope][k]);
      const bar=row(clear,...buttons);
      bar.setAttribute("role","group");bar.setAttribute("aria-label",topics[k]);
      group.append(node("h4",topics[k]),bar);
      if (k==="sound" && effective(scope,k)==="旁白") group.append(desc(caps.narration?.message||"旁白保留环境声。请准备旁白词，并确认本机可用中文语音。"));
      page.append(group);
    }
    if (film) {
      page.append(desc("分辨率随方向固定。仅影响新建粗剪，重拍沿用来源版本，已有成片不变。"));
      const text=ctx.prompt?.trim() || (project.messages||[]).findLast(m=>m.role==="user" && m.kind==="text" && m.text)?.text;
      for(const hint of veParamHints(text)) {
        const {key:k,note,value}=hint;
        if (muted.has(k) || dismissed.has(k) || (value && value===effective(scope,k))) continue;
        const line=row(node("small",note+(value?"，可将本片"+topics[k]+"改为"+value+"。":"")));
        if(value) line.append(choice("采纳"+value,()=>pick(k,value),"hint-"+k));
        line.append(choice("忽略",()=>{dismissed.add(k);draw(scope);},"skip-"+k));
        page.append(line);
      }
      if (typeof ctx.advise==="function") page.append(suggestionControls());
      if (typeof ctx.savePreset==="function") page.append(presetControls());
      if (url) page.append(conflict);
      const details=node("details");
      details.open=keepOpen;
      details.ontoggle=()=>{if (page.contains(details)) keepOpen=details.open;};
      details.append(node("summary","本地模型、参考图与耗时"));
      if (caps.device) details.append(desc("设备 · "+caps.device));
      if (Number.isFinite(caps.available_mb) && Number.isFinite(caps.total_mb) &&
          caps.available_mb>=0 && caps.total_mb>=caps.available_mb && caps.total_mb>0)
        details.append(desc("打开时可用显存 "+caps.available_mb+" / "+caps.total_mb+" MiB。"));
      if (caps.notice) page.append(node("p",caps.notice,"ve-warn"));
      if (!groups.size) details.append(desc("没有已核实的本机可用模型。保留现有工作流。"));
      for(const [task,list] of groups) {
        const block=node("section");
        block.append(node("h4",task));
        const active=list.find(m=>m.selected) || (list.length===1 && list[0].selectable!==true ? list[0]:null);
        const locked=active && active.selectable!==true;
        if (locked) block.append(desc(active.label+" · "+(active.reason||"当前任务固定使用")));
        else {
          const bar=row();
          for(const model of list.filter(m=>m.selectable===true)) {
            bar.append(choice(model.label,()=>{
              selected.set(task,model.id);keepOpen=true;draw("model-"+task+"-"+model.id);
            },"model-"+task+"-"+model.id,selected.get(task)===model.id));
          }
          if (!bar.childElementCount) block.append(desc("当前任务未开放模型切换。"));
          else {
            block.append(bar);
            if (!active && selected.has(task)) block.append(choice("撤销选择",()=>{
              selected.delete(task);keepOpen=true;draw(scope);
            },"unpick-"+task));
          }
        }
        details.append(block);
      }
      const estimate=veParamEstimate(caps,selected.get(taskName),width,height);
      if (!estimate) details.append(desc("暂无估计。缺少本机同任务、模型、尺寸与时长的可比记录。"));
      else {
        const {n,low,high,peak,rise}=estimate;
        const time=low===high?low+" 秒":low+"–"+high+" 秒";
        details.append(desc((n===1?"仅有一次同规格记录，耗时 ":"根据 "+n+" 次同规格工单，预计耗时 ")+time+
          (peak?"，历史整卡显存采样峰值 "+peak+" MiB，包含其他程序。":"，暂无资源记录。")));
        details.append(desc("耗时受镜头内容和本机负载影响，仅供参考。"));
        if (rise && Number.isFinite(caps.available_mb) && rise>caps.available_mb)
          details.append(node("p","同规格任务的整卡显存增量曾超过当前余量。建议先释放显存。","ve-warn"));
      }
      if (url) details.append(node("h4","参考图裁切预览"),canvas,cropInfo);
      else details.append(desc("有本片参考图或镜头首帧后可预览裁切范围。"));
      page.append(details);
      if (ctx.focus==="models" && details.open) {
        ctx.focus=null;details.scrollIntoView?.({block:"start"});
      }
      paint();
      if (typeof veFormats==="function")
        veFormats(page,{image:url,orientation:effective("project","aspect_ratio"),source:url?image:null});
    } else {
      const memory=node("details");
      memory.open=memoryOpen;
      memory.ontoggle=()=>{
        if (!page.contains(memory)) return;
        memoryOpen=memory.open;
        if (!memoryOpen && pending) {pending="";draw();}
      };
      memory.append(node("summary","提醒与偏好记忆"));
      for(const k of keys) {
        const flag=muted.has(k);
        const notify=choice((flag?"恢复":"关闭")+topics[k]+"提醒",()=>{
          if(flag) muted.delete(k);else muted.add(k);
          memoryOpen=true;draw("mute-"+k);
        },"mute-"+k);
        const remove=choice((forget.has(k)?"撤销忘掉":"忘掉")+topics[k]+"偏好",()=>{
          memoryOpen=true;
          if (forget.has(k)) {
            forget.delete(k);
            draft.defaults[k]=original.defaults[k]||"";
            pending="";draw("forget-"+k);
          } else {pending=k;draw("keep");}
        },"forget-"+k);
        memory.append(row(notify,remove));
      }
      if(pending) {
        const k=pending;
        memory.append(desc("忘掉当前用户的"+topics[k]+"默认值及推荐依据？本片单独设置会保留，应用后才生效。"),
          row(choice("保留",()=>{pending="";draw("forget-"+k);},"keep"),choice("确认忘掉",()=>{
            forget.add(k);draft.defaults[k]="";pending="";draw("forget-"+k);
          },"forget")));
      }
      page.append(memory);
    }
    const {names}=changes();
    const delta=node("section");
    const status=node("p",saving?"正在应用…":notice || (!ctx.writable?"正在处理任务，完成后可修改。":
      names.length?"待应用 · "+names.join("、"):"没有待应用的改动。"),notice?"ve-warn":"ve-muted");
    status.setAttribute("role","status");
    const undo=choice("撤销更改",reset,"reset"),save=choice("应用更改",apply,"apply",undefined,"ve-primary");
    undo.disabled=saving || !(names.length || pending);
    save.disabled=saving || !ctx.writable || !!pending || !names.length;
    if(!ctx.writable) for (const b of page.querySelectorAll("button")) {
      if (!["project","defaults"].includes(b.dataset.param)) b.disabled=true;
    }
    delta.append(status,row(undo,save));
    page.append(delta);
    if (focus) Array.from(page.querySelectorAll("button")).find(b=>b.dataset.param===focus)?.focus({preventScroll:true});
  }
  draw();
}


// Inspect only the selected storyboard and the creator's text. Recommendations
// are editorial heuristics; they never write a plan, start a job or score art.
function veDirectionRules(ctx) {
  const {project:p,shot:s,cut,film}=ctx;
  const str=x=>typeof x==="string"?x.trim():"";
  const clean=x=>str(x).split(/[\n；;]+/).map(t=>t.trim()).filter(Boolean);
  const userText=p.messages?.find(m=>m.role==="user" && str(m.text))?.text;
  const subject=str(s?.action)||str(s?.title)||str(ctx.prompt)||str(userText);
  const prefs=ctx.prefs || {};
  const setting=k=>prefs.project?.[k]||prefs.defaults?.[k]||"";
  const positive=t=>t.replace(/(?:不要|不可|禁止|避免|取消|不用|不能|不许|不使用|不得|别用|不加|去掉)[^，,。；\n]*/g,"");
  const raw=[str(ctx.prompt),str(userText),str(s?.start),subject,str(s?.end)].join("\n");
  const phrases=raw.split(/[。！？；\n]+/).map(v=>v.trim()).filter(Boolean);
  const candidates=[...new Set(phrases.filter(v=>v.length<=120 &&
    /不要|不能|保留|必须|始终|保持|锁定|避免|[左右]手|最后|放回|原样|只用|不变/.test(v)))].slice(0,6);
  const knownCut=!!(s && film?.job && p.status==="completed" && !p.resume && !p.production && cut?.shot===s.index &&
    film.cuts?.filter(c=>c?.shot===s.index).length===1 &&
    film.cuts.some(c=>c?.shot===s.index&&c.timeline_start===cut.timeline_start&&c.timeline_end===cut.timeline_end) &&
    (!p.active_version_job || p.active_version_job===film.job) &&
    Number.isFinite(cut.timeline_start) && cut.timeline_start>=0 &&
    Number.isFinite(cut.timeline_end) && cut.timeline_end>cut.timeline_start);
  const planned=p.status==="awaiting"?p.shots?.[s?.index-1]?.duration:null;
  const length=knownCut?cut.timeline_end-cut.timeline_start:
    Number.isFinite(planned)&&planned>0?planned:null;
  const ms=t=>Math.round(t*1000)/1000;
  const memory=ctx.memory?.values||{};
  const locks=()=>str(ctx.data.intent);
  const scope=s?"第"+s.index+"镜":"本片";
  const splitActions=text=>str(text).split(/(?:[。；，,、\n]+|然后|随后|接着|最后|再(?=伸|看|拿|走|转|抬|放|回|停|望))+/)
    .map(t=>t.trim()).filter(Boolean);
  function ideas(brief) {
    const t=positive(brief);
    const hands=/手|指尖|握|拿起|放回|触碰|接过/.test(t);
    const travel=/走|跑|穿过|靠近|越过|移动|离开/.test(t);
    const face=/脸|笑|转头|回头|抬头|眼|看|目光|犹豫/.test(t);
    const fixed=/固定机位|固定镜头|不要运镜|不移动镜头|静止镜头/.test(locks()+brief);
    const movement=fixed?"固定机位":travel?"侧向跟拍":face?"缓慢推近":"小幅前移";
    const vertical=setting("aspect_ratio")==="竖屏";
    const wide=vertical?"用前后景交代纵深":"给动作方向留出空间";
    const items=[
      {title:"交代空间",size:"全景",move:"固定机位",pace:"先交代环境，再让主体动作完整发生",
       detail:wide+"。适合看清起点和落点，表情细节会偏小。"},
      {title:hands?"看清手部":face?"读出反应":"突出细节",size:hands?"手部特写":"近景",
       move:hands?"固定机位":movement,pace:hands?"接触前稍停，完成后保留手部状态":face?
       "在视线变化前留一点停顿，变化后稍作停留":"在主要动作的转折处稍停",
       detail:hands?"接触和松开的瞬间更清楚，需注意道具别出画。":face?
       "更容易看清神情，背景关系会变弱。":"更容易看清变化，但环境线索较少。"},
      {title:"衔接动作",size:"中景",move:movement,pace:"从起势连续拍到落点，收尾给下一镜留出衔接",
       detail:travel?"保持运动方向，核对入画与出画位置。":"兼顾姿态与动作，需让主体轮廓清楚。"}
    ];
    const pref=["景别","运镜","节奏","风格"].filter(k=>str(memory[k]));
    if(pref.length) items.push({title:"沿用已确认偏好",size:str(memory.景别)||"中景",
      move:fixed?"固定机位":str(memory.运镜)||"固定机位",pace:str(memory.节奏)||"自然完成动作",
      detail:"取自个人记忆中的"+pref.join("、")+"。本镜约束优先。",style:str(memory.风格)});
    return items.map(o=>({...o,text:[brief,o.size+"，"+o.move,o.pace,o.style].filter(Boolean).join("。").replace(/。+/g,"。")}));
  }
  function check(brief,choice="") {
    const warnings=[];
    const add=(level,msg)=>warnings.push({level,msg});
    const target=positive(brief+"\n"+choice),keep=positive(locks());
    if(!str(brief)) add("先补充","写下要拍的内容，再选方案。");
    for(const [a,b] of [["横屏","竖屏"],["无声","旁白"],["无声","环境声"],["左手","右手"],["白天","夜晚"]]) {
      const pair=t=>t.includes(a)&&t.includes(b);
      if(pair([target,keep].join(" "))) add("核对","同时出现「"+a+"」和「"+b+"」，确认是否有意切换。");
      const current=setting("aspect_ratio")||"";
      const sound=setting("sound")||"";
      if([current,sound].includes(a) && (target+keep).includes(b) ||
         [current,sound].includes(b) && (target+keep).includes(a))
        add("核对","当前参数与文字中的「"+a+" / "+b+"」不一致。");
    }
    if(/(?:固定机位|固定镜头|不要运镜|不移动镜头|静止镜头)/.test(brief+"\n"+locks()) &&
       /跟拍|推近|拉远|摇摄|环绕|横移/.test(target)) add("核对","锁定机位和运镜要求同时出现。");
    for(const m of locks().matchAll(/(?:不要|禁止|不许|避免|不得)([^，。；,\n]{2,40})/g))
      if(target.includes(m[1])) add("核对","方案含有明确要求避免的「"+m[1]+"」。");
    const scenes=ctx.model?.shots?.length ? ctx.model.shots : s?[s]:[];
    if(!scenes.length && /首帧|参考图|参照图/.test(target+keep))
      add("核对","未见可绑定的分镜。确认分镜后再核对参考图与首帧。");
    for (const shot of scenes) {
      const focused=shot.index===s?.index;
      const source=focused?brief:shot.action||shot.title||"";
      const required=positive(source+"\n"+(focused?choice:"")+"\n"+locks());
      const bound=film?.shots?.find(row=>row.index===shot.index);
      if(/首帧|起始图/.test(required)&&!shot.image&&!bound?.first_frame?.url)
        add("先补充","第 "+shot.index+" 镜提到首帧，未发现选定的首帧。请核对素材。");
      if(/参考图|参照图/.test(required)&&!bound?.reference?.url&&!film?.reference?.url)
        add("核对","第 "+shot.index+" 镜需要参考图，未核实此镜的绑定关系。");
      const seconds=focused?length:shot.seconds;
      const count=positive(source).match(/伸手|拿起|握住|放下|放回|回头|转身|走向|走到|离开|抬头|低头|坐下|站起|跑向|打开|关上|捡起|推开|回望|看向|停顿|接过|递给/g)?.length||0;
      if(count>=3 && (!seconds||count>seconds*0.8))
        add("建议","第 "+shot.index+" 镜约 "+count+" 个动作"+(seconds?"，时长 "+ms(seconds)+" 秒":"，时长待定")+"。先保留主要动作，再考虑拆镜。");
    }
    for(const m of ctx.caps?.models||[]) if(m.selected&&m.available===false)
      add("先补充",(m.label||m.task||"所选模型")+" 当前不可用。"+(m.reason||"请检查本机资源。"));
    if(/4K|8K|超高清|60\s*fps|120\s*fps/i.test(target+keep))
      add("核对","高规格要求需核对现有输出尺寸、帧率及显存。不会自动调整规格。");
    return warnings;
  }
  function initialRows(text,duration) {
    // A duration is an intention. Only saved cut boundaries locate actual frames.
    const actions=splitActions(text);
    const pieces=actions.length>1?actions.slice(0,5):[str(s?.start)||"准备动作",str(text)||"主要动作",str(s?.end)||"保持收尾"];
    if(actions.length>5) pieces[4]=actions.slice(4).join("，");
    if(duration<0.01*pieces.length) return [{text:str(text),end:duration}];
    return pieces.map((text,i)=>({text,end:ms((i+1)*duration/pieces.length)}));
  }
  function withIntent(text) {
    return scope+"，"+text.trim()+(locks()?"\n必须保留："+clean(locks()).join("；"):"");
  }
  return {str,clean,subject,candidates,knownCut,length,ms,ideas,check,initialRows,withIntent};
}

function vePlanControls(ctx) {
  function make(tag,text="",cls="") {
    const node=document.createElement(tag);
    if(cls) node.className=cls;
    if(text) node.textContent=text;
    return node;
  }
  const group=(...children)=>{const r=make("div","","ve-row"); r.append(...children); return r;};
  const field=(title,input)=>{const label=make("label",title); label.append(input);return label;};
  function button(text,fn,primary=false,readOnly=false) {
    const b=make("button",text,primary?"ve-primary":"");
    b.type="button";
    b.disabled=!readOnly&&!ctx.writable;
    b.addEventListener("click",async()=>{
      if(!ctx.valid() || !ctx.root.contains(b) || b.disabled) return;
      b.disabled=true;
      try {await fn();}
      catch {if(ctx.valid()) ctx.notify("操作没有完成，请核对当前版本后重试。");}
      finally {if(ctx.root.contains(b)) b.disabled=!readOnly&&!ctx.writable;}
    });
    return b;
  }
  function input(value,change,max=600) {
    const el=make(max<=160?"input":"textarea");
    el.value=value??""; el.maxLength=max; el.readOnly=!ctx.writable;
    if(max>160) el.rows=3;
    el.addEventListener("input",()=>{
      if(ctx.valid()&&ctx.writable&&ctx.root.contains(el)) change(el.value);
    });
    return el;
  }
  return {make,group,field,button,input};
}

function vePlan(ctx) {
  const {root,data,shot:s}=ctx;
  const {make,group,field,button,input}=vePlanControls(ctx);
  const {str,clean,subject,candidates,ideas,check,withIntent}=veDirectionRules(ctx);
  const key=s?.index||"project";
  const state={brief:subject,text:"",...data.plan?.[key]};
  const update=delta=>{
    Object.assign(state,delta);
    data.plan={...data.plan,[key]:{...state}};
    preflight();
  };
  const keep=input(data.intent||"",value=>{data.intent=value; refresh();},500);
  keep.placeholder="例如，左手拿红杯。结尾放回桌上。";
  const pins=group(), options=make("div","","ve-grid");
  const warnings=make("section");
  const brief=input(state.brief,value=>{update({brief:value});refresh();},8000);
  brief.placeholder="写下谁在什么场景里完成什么动作";
  const chosen=input(state.text,value=>{
    delete state.choices;
    update({text:value}); refresh();
  },8000);
  chosen.placeholder="选一个方向，或直接写下你的拍法";
  const hint=make("p","","ve-muted");
  function preflight() {
    warnings.replaceChildren(make("h4","开拍前预检"));
    const checks=check(state.brief,state.text);
    for(const x of checks)
      warnings.append(make("p",x.level+" · "+x.msg,x.level==="先补充"?"ve-warn":""));
    if(!checks.length) warnings.append(make("p","现有文字未发现明确冲突。"));
    warnings.append(make("small","按当前文字与素材记录提示。模型、磁盘和显存以实际开拍检查为准。"));
    hint.textContent=data.intent?"草稿将一并写入保留项。":"尚未锁定保留项。";
  }
  function refresh() {
    pins.replaceChildren();
    for(const candidate of candidates.filter(x=>!clean(data.intent).includes(x))){
      pins.append(button("＋ "+candidate,()=>{
        const next=[str(data.intent),candidate].filter(Boolean).join("\n");
        if(next.length>keep.maxLength) return ctx.notify("保留项过长，请精简后再添加。");
        keep.value=data.intent=next; refresh();
      }));
    }
    options.replaceChildren();
    if(str(state.brief)) for(const idea of ideas(str(state.brief))) {
      const card=make("section","","ve-item");
      const choose=button("采用此方案",()=>{
        if(idea.text.length>8000) return ctx.notify("方案超过输入上限，请先精简动作描述。");
        if(state.text && state.text!==idea.text && !window.confirm("用这个方案替换当前的拍法草稿？")) return;
        const choices={景别:idea.size,运镜:idea.move,节奏:idea.pace};
        if(idea.style) choices.风格=idea.style;
        chosen.value=idea.text; update({text:idea.text,choices});
        refresh();
      });
      choose.setAttribute("aria-pressed",String(!!state.choices&&idea.text===state.text));
      card.append(make("h4",idea.title),make("strong",idea.size+" · "+idea.move),
        make("p",idea.pace),make("small",idea.detail),group(choose));
      if(idea.style) card.append(make("p",idea.style));
      if(state.choices && idea.text===state.text && ctx.remember) {
        card.append(group(button("记住景别",()=>ctx.remember("景别",idea.size)),
          button("记住运镜",()=>ctx.remember("运镜",idea.move))));
      }
      options.append(card);
    }
    preflight();
  }
  root.append(make("h3","创作意图"),field("本版保留项 · 每行一项",keep),
    make("small","点选原文片段加入锁定，也可直接编辑。删除对应文字即可解除。"),pins,
    field(s?"第 "+s.index+" 镜 · 要拍的动作":"本片意图",brief),
    make("h3","导演方案"),make("small","依据动作、画幅与保留项在本机对照拍法。切换建议前可先保存。"),
    options,field("采用的拍法 · 可修改",chosen),hint,warnings,
    group(button("保存意图与方案",()=>ctx.save()),button("放入对话草稿",()=>{
      if(!str(state.text)) return ctx.notify("请先选择或填写拍法。");
      if(check(state.brief,state.text).length && !window.confirm("预检仍有提示，继续放入草稿核对？")) return;
      ctx.draft(withIntent(state.text));
    },true)));
  refresh();
}

function veBeats(ctx) {
  const {root,data,film,cut,shot:s}=ctx;
  const {make,group,field,button,input}=vePlanControls(ctx);
  const {str,ms,subject,length,knownCut,initialRows,withIntent}=veDirectionRules(ctx);
  if(!s) {
    root.append(make("p","有分镜后可选择单镜，安排动作节奏。完成粗剪后可在看片时记录批注。"));
    return;
  }
  const old=data.beats?.[s.index];
  const seconds=length?ms(length):Number(old?.duration)||0;
  const source=knownCut?"本版剪辑区间":length?"分镜计划时长":"手动估计";
  const validLength=n=>Number.isFinite(n)&&n>0&&n<=86400;
  let duration=seconds;
  let rows=old?.duration===duration&&old?.rows?.length
    ?old.rows.map(r=>({...r})):initialRows(subject,duration);
  const panel=make("section");
  if(!length) {
    const estimate=input(duration||"",()=>{},10); estimate.type="number"; estimate.step="0.01";
    root.append(group(field("预计秒数",estimate),button("按预计时长安排",()=>{
      const n=Number(estimate.value);
      if(!validLength(n)||ms(n)<=0) return ctx.notify("请输入有效秒数。");
      if(duration&& !window.confirm("重新分配本镜动作和时间？")) return;
      duration=ms(n);rows=initialRows(subject,duration);store();paint();
    })));
  }
  root.append(panel);
  function store(){
    data.beats={...data.beats,[s.index]:{duration,rows:rows.map(row=>({...row}))}};
  }
  const start=i=>i?rows[i-1].end:0;
  const line=(r,i)=>start(i)+"–"+r.end+" 秒 "+r.text.trim();
  const complete=()=>rows.every((r,i)=>str(r.text)&&r.text.length<=500&&r.end>start(i));
  function paint() {
    panel.replaceChildren(make("h3","第 "+s.index+" 镜 · 动作节奏"));
    if(!validLength(duration)) {
      panel.append(make("p","没有可靠的时长记录，先手动填写估计时长。"));
      return;
    }
    panel.append(make("p",source+" · "+duration+" 秒　"+subject),
      make("small","改每段结束时刻或前移停顿。分段只表达意图，原片与剪辑区间保持不变。"));
    if(data.intent) panel.append(make("p","保留 · "+data.intent,"ve-muted"));
    const labels=[];
    rows.forEach((row,i)=>{
      const desc=input(row.text,t=>{row.text=t;store();},500);
      const controls=group();
      if(i<rows.length-1) {
        const point=input(row.end,()=>{},12);point.type="number";point.step="0.01";
        point.addEventListener("change",()=>{
          if(!ctx.valid()||!ctx.writable||!panel.contains(point)) return;
          const end=ms(Number(point.value));
          if(!(end>start(i)&&end<rows[i+1].end)) {
            point.value=row.end;ctx.notify("结束时刻要在前后两处分界之间。");return;
          }
          row.end=end;point.value=end;store();
          // Keep the focus target in the DOM when tabbing out of a boundary.
          labels[i].textContent=start(i)+"–"+row.end+" 秒";
          labels[i+1].textContent=end+"–"+rows[i+1].end+" 秒";
        });
        controls.append(field("结束秒数",point));
      }
      if(i>0) controls.append(button("前移",()=>{
        [row.text,rows[i-1].text]=[rows[i-1].text,row.text];store();paint();
      }));
      if(rows.length<64&&row.end-start(i)>=0.02)
        controls.append(button("之前加停顿",()=>{
          const end=ms(start(i)+Math.min(.5,(row.end-start(i))/2));
          rows.splice(i,0,{end,text:"停顿"});store();paint();
        }));
      if(rows.length>1) controls.append(button("移除此段",()=>{
        rows.splice(i,1);rows.at(-1).end=duration;store();paint();
      }));
      const cell=make("div","","ve-item");
      labels[i]=make("span",start(i)+"–"+row.end+" 秒");
      const label=make("label");
      label.append(labels[i],desc);cell.append(label,controls);panel.append(cell);
    });
    const rhythm=str(ctx.memory?.values?.节奏);
    if(rhythm) panel.append(make("small","已确认的节奏偏好 · "+rhythm));
    panel.append(group(button("保存节奏",()=>{
      if(!complete()) return ctx.notify("请为每一段写下不超过 500 字的动作。");
      store();return ctx.save();
    }),...(ctx.reviewJob?[]:[button("放入对话草稿",()=>{
      if(!complete()) return ctx.notify("请为每一段写下不超过 500 字的动作。");
      return ctx.draft(withIntent(rows.map(line).join("；")));
    },true)])));
  }
  paint();
  root.append(make("h3","时间点批注"));
  if(!knownCut) {
    root.append(make("p","缺少本版的准确剪辑区间。节奏草稿不会作为真实看片时间。"));
    return;
  }
  const lo=cut.timeline_start, hi=cut.timeline_end;
  const inside=t=>Number.isFinite(t)&&t>=lo&&t<hi;
  let edit=null;
  const captured=inside(ctx.time)?ctx.time:null;
  const pending=()=>ctx.memoryDirty?.("note",Boolean(note.value.trim())||!!edit);
  const stamp=input(captured??lo,pending,16);
  stamp.type="number"; stamp.step="any";stamp.min=lo;
  const note=input("",pending,420);
  note.placeholder="例如，碰到杯柄前停一下";
  const list=make("section");
  const save=button("添加批注",async()=>{
    const time=Number(stamp.value),text=note.value.trim();
    if(!stamp.value||!inside(time)) return ctx.notify("请输入本镜区间内的成片秒数，不含下一镜开场。");
    if(!text) return ctx.notify("写下这个时刻需要调整的地方。");
    const next={job:film.job,shot:s.index,time,offset:ms(time-lo),text};
    if(edit?.id) next.id=edit.id;
    else if(!edit && globalThis.crypto?.randomUUID) next.id=crypto.randomUUID().replaceAll("-","");
    const before=data.notes||[];
    if(!edit&&before.length>=256) return ctx.notify("本版批注已满，请先整理旧批注。");
    if(edit&&!before.includes(edit)) return ctx.notify("批注已变更，请重新打开。");
    data.notes=edit?before.map(n=>n===edit?next:n):[...before,next];
    let saved=false;
    try {saved=await ctx.save();}
    finally {
      if(ctx.valid() && !saved) data.notes=before;
    }
    if(saved && ctx.valid()){reset();refresh();}
  },true);
  const cancel=button("取消编辑",reset);
  function reset(){edit=null;save.textContent="添加批注";cancel.hidden=true;note.value="";stamp.value=captured??lo;pending();}
  function refresh(){
    list.replaceChildren();
    const notes=(data.notes||[]).filter(n=>n.shot===s.index&&(!n.job||n.job===film.job)&&inside(n.time)).sort((a,b)=>a.time-b.time);
    for(const n of notes) {
      const item=make("div","","ve-item");
      item.append(make("strong","成片 "+ms(n.time)+" 秒 · 镜内 "+ms(n.time-lo)+" 秒"),
        make("p",n.text),group(
          button("回看",()=>ctx.view(film.job,s.index,n.time),false,true),
          button("编辑",()=>{
            if(note.value.trim()&&!window.confirm("替换当前未保存的批注？")) return;
            edit=n;note.value=n.text;stamp.value=n.time;pending();save.textContent="保存修改";cancel.hidden=false;note.focus();
          }),
          ...(ctx.reviewJob?[]:[button("打开本镜诊断",()=>ctx.jump("revision",s.index),false,true)]),
          button("删除",async()=>{
            if(!window.confirm("删除这条批注？")) return;
            const old=data.notes;
            data.notes=old.filter(x=>x!==n);
            let saved=false;
            try {saved=await ctx.save();}
            finally {
              if(ctx.valid() && !saved) data.notes=old;
            }
            if(saved&&ctx.valid()){if(edit===n)reset();refresh();}
          })));
      list.append(item);
    }
  }
  root.append(make("small",(captured!==null?"已取看片暂停位置。":"可从看片时暂停的位置进入，或手动输入。")+
    "本镜成片区间 "+ms(lo)+"–"+ms(hi)+" 秒，不含结束时刻。"),
    field("成片秒数",stamp),field("看片意见",note),group(save,cancel),list);
  reset();refresh();
}


// Evidence only. A request for a change describes intention, never a measured result.
function veRevisionTools() {
  const text=x=>typeof x==="string"?x.trim():"";
  const secs=x=>Number(x.toFixed(3))+" 秒";
  const validIndex=n=>Number.isInteger(n)&&n>0;
  const unique=(list,test)=>{
    const hits=Array.isArray(list)?list.filter(test):[];
    return hits.length===1?hits[0]:null;
  };
  const cut=(film,i)=>unique(film?.cuts,c=>c?.shot===i);
  const interval=c=>Number.isFinite(c?.timeline_start)&&Number.isFinite(c?.timeline_end)&&
    c.timeline_start>=0&&c.timeline_end>c.timeline_start;
  function handles(c) {
    if (!/^\d+(?:\.\d+|\/\d+)?$/.test(String(c?.fps??""))) return null;
    const [n,d=1]=String(c?.fps??"").split("/").map(Number);
    if (!interval(c)||!Number.isFinite(n/d)||n<=0||d<=0||!Number.isInteger(c.source_frames)||
        !Number.isInteger(c.in_frame)||!Number.isInteger(c.out_frame_exclusive)||c.in_frame<0||
        c.out_frame_exclusive<=c.in_frame||c.out_frame_exclusive>c.source_frames) return null;
    if ((c.speed!=null&&c.speed!==1)||Math.abs((c.out_frame_exclusive-c.in_frame)*d/n-
       (c.timeline_end-c.timeline_start))>.002) return null;
    return [c.in_frame*d/n,(c.source_frames-c.out_frame_exclusive)*d/n];
  }
  function version(ctx) {
    const p=ctx.project;
    if (!ctx.film?.job || p.status!=="completed" || p.resume || p.production) return null;
    const v=unique(p.versions,v=>p.active_version_job?v.job===p.active_version_job:v.active);
    return v?.job===ctx.film.job&&v.mode==="rough_cut"&&v.active?v:null;
  }
  function shotAt(film,i) {
    const s=unique(film?.shots,x=>x?.index===i);
    return s&&(!s.job||s.job===film.job)?s:null;
  }
  const sha=x=>typeof x==="string"&&/^[a-f\d]{64}$/i.test(x)?x.toLowerCase():"";
  function compare(a,b,oldV,newV) {
    const indices=[...new Set([...(a.shots||[]),...(b.shots||[])].map(s=>s?.index).filter(validIndex))].sort((x,y)=>x-y);
    return indices.map(i=>{
      const x=shotAt(a,i),y=shotAt(b,i);
      const changed=[],same=[],unknown=[],details=[];
      const pickup=newV.source_job===oldV.job&&newV.changed_indices?.includes(i);
      if (!x||!y) return {i,pickup,changed,same,unknown:["镜号缺失、重复或不属于该版"],details};
      const l=cut(a,i),r=cut(b,i);
      function diff(title,from,to,format) {
        if (from==null||to==null||from===""||to==="") unknown.push(title);
        else if (from===to) same.push(title);
        else {
          changed.push(title);
          if (format) details.push(title+" · "+format(from)+" → "+format(to));
        }
      }
      function digest(shot,c) {
        const src=sha(c?.source_sha256),asset=sha(shot.video?.sha256);
        if (src&&asset&&src!==asset) return "";
        return src||asset;
      }
      const action=(v,s)=>text(unique(v.director_shots,d=>d.index===i)?.action)||text(s.action);
      const window=c=>Number.isInteger(c?.in_frame)&&Number.isInteger(c.out_frame_exclusive)&&
        c.in_frame>=0&&c.out_frame_exclusive>c.in_frame?c.in_frame+"–"+(c.out_frame_exclusive-1)+" 帧":null;
      const sound=c=>text(c?.sound?.mode);
      diff("源片",digest(x,l),digest(y,r));
      diff("首帧",sha(x.first_frame?.sha256),sha(y.first_frame?.sha256));
      diff("参考图",sha(x.reference?.sha256),sha(y.reference?.sha256));
      diff("动作记录",action(oldV,x),action(newV,y),String);
      diff("取用范围",window(l),window(r),String);
      const duration=c=>interval(c)?secs(c.timeline_end-c.timeline_start):null;
      diff("时长",duration(l),duration(r),String);
      diff("起点",interval(l)?l.timeline_start:null,interval(r)?r.timeline_start:null,secs);
      diff("声音模式",sound(l),sound(r),String);
      return {i,pickup,changed,same,unknown,details};
    });
  }
  function category(note) {
    if (/声音|旁白|音量|音乐|配音|音效|人声|静音|听不清/.test(note)) return "声音";
    if (/接不上|跳切|突变|换手|前镜|后镜|上[一个]镜|跨镜|穿帮|衔接|连贯/.test(note)) return "衔接";
    if (/首帧|脸|换人|长相|服装|衣服|人物不一致|身份/.test(note)) return "人物与首帧";
    if (/太[急快慢]|节奏|停顿|犹豫|拖沓|太短|太长|慢点|停一下|停一停/.test(note)) return "节奏";
    if (/动作|朝向|表情|姿势|手势|拿|转头|抬头|伸手|放回|松手|松开|放开|走出|放杯|截断|剪掉|提前切/.test(note)) return "动作";
    return "待定位";
  }
  function diagnose(i,c,problem,intent) {
    const {note,kind,source}=problem, h=handles(c);
    const area=kind==="按描述分析"?category(note):kind;
    const scope=/全片|全部镜头|所有镜头|整片|整段|[上下]一?镜也|第[一二三四五六七八九十]+镜|第?\d+\s*[、和至到与-]\s*第?\d+\s*镜/.test(note)||
      [...note.matchAll(/第\s*(\d+)\s*镜/g)].some(m=>Number(m[1])!==i);
    const action=area==="节奏"||area==="动作";
    const trim=action&&source==="已有"&&h&&h.some(t=>t>0);
    let idea,step,route="review";
    const blockRetake=/(?:不要|禁止|不能|不得|不许|无需|不想|不)(?:重新拍摄|重拍|补拍)|只(?:能|做)?(?:重剪|剪辑)/.test(note+"\n"+text(intent));
    if (scope) {
      idea="描述包含其他镜头或更大范围。";step="先拆成单镜意见，逐镜确认。";
    } else if (area==="声音") {
      idea="先分清原声、旁白和画面节拍。";step="单独试听这一段，优先核对声音设置，保留画面。";
    } else if (area==="人物与首帧") {
      idea="先比较确认的参考图、送入模型的首帧与成片。";step="首帧已有偏差时只更正该首帧，首帧正确时再检查动作变化。";
    } else if (area==="衔接") {
      idea="可能是相邻镜头的起止状态或切点不同。";step="对照前镜末帧与后镜首帧，先确认是否为有意变化。";route="story";
    } else if (action&&source==="缺少") {
      idea="你已确认源片没有目标动作，调整取用区间无法补出动作。";
      if (blockRetake) step="按不重拍的要求先保留源片。可以改用已有动作，或调整原定节奏。";
      else {step="保留其余镜头，建议只重拍第 "+i+" 镜，重拍结果先作为候选。";route="retake";}
    } else if (trim) {
      idea="你已确认源片有目标动作，剪辑记录还留有可用画面。";
      step="先查看源片的"+(h[0]&&h[1]?"前后":h[0]?"开头":"结尾")+"，尝试移动同长度取用区间，核对动作是否完整。";route="trim";
    } else if (action) {
      idea=source!=="已有"?"尚未确认目标动作是否已经拍到。":h?"当前取用区间已覆盖全部源片。":"剪辑记录不足，无法确定还有多少未用画面。";
      step="先核对源片和成片的动作落点，再决定是否只改本镜。";
    } else {
      idea="还无法定位原因。";step="补充出现问题的动作、声音或剪接时刻。";
    }
    const keep=text(intent);
    const seed=route==="retake"?[text(note),keep&&"保留要求："+keep].filter(Boolean).join("\n"):"";
    return {area,idea,step,route,h,seed};
  }
  const fields={person:"人物与位置",outfit:"服装",prop:"道具与归属",action:"动作状态"};
  // Keep the original phrase as evidence. Never infer that the same person or object persisted.
  function snapshot(shot,side,pairs,story) {
    const i=shot.index, item=story?.[i], saved=item?.[side]||{};
    const pair=side==="start"?pairs?.[i-1]:pairs?.[i];
    const manual=text(pair?.[side]), original=text(shot[side]);
    const sample=manual||original||text(shot.action)||text(shot.title);
    const basis=manual?"跨镜记录":original?"分镜约定":sample?"动作参考":"无记录";
    const guess={
      person:/女孩|男孩|女人|男人|孩子|老人|店员|顾客|她|他|画面[左右]|窗[前边旁]|门口|桌[边旁前]/,
      outfit:/穿|外套|衣|帽|裙|裤|衫|鞋|围巾|校服|礼服/,
      prop:/杯|包|书|球|花束|眼镜|伞|钥匙|水瓶|相机|手机|道具|纸袋|信封|戒指|餐盘/
    };
    const values={};
    for (const key of Object.keys(fields)) {
      const corrected=text(saved[key]);
      if (corrected) values[key]={value:corrected,source:item.confirmed?"本人确认":"手动记录"};
      else if (key==="action") values[key]={value:sample,source:basis};
      else {
        const value=sample.split(/[，,。；;！？\n]/).filter(x=>guess[key].test(x)).join("，");
        values[key]={value,source:value?"文字推测":"未记录"};
      }
    }
    return {values,basis,sample};
  }
  function edges(shots,i,story,pairs) {
    return [i-1,i].flatMap(n=>{
      const a=unique(shots,s=>s.index===n),b=unique(shots,s=>s.index===n+1);
      if (!a||!b) return [];
      const left=snapshot(a,"end",pairs,story),right=snapshot(b,"start",pairs,story);
      const decision=({confirmed:"跨镜已核对",intentional:"有意变化",ignore:"跨镜已忽略"})[pairs?.[n]?.decision]||"";
      const edited=side=>Object.values(side).some(t=>text(t));
      const affected=!!(a.changed||b.changed||edited(story?.[n]?.end||{})||edited(story?.[n+1]?.start||{}));
      const diffs=Object.keys(fields).filter(k=>left.values[k].value&&right.values[k].value&&
        left.values[k].value!==right.values[k].value);
      return [{n,left,right,decision,affected,diffs}];
    });
  }
  return {secs,version,shotAt,cut,interval,handles,compare,diagnose,fields,snapshot,edges};
}

function veRevisionUI(ctx) {
  const add=(root,tag,label,style)=>{
    const el=document.createElement(tag);
    if (label!=null) el.textContent=label;
    if (style) el.className=style;
    root.append(el);
    return el;
  };
  function button(root,label,fn,primary=false) {
    const b=add(root,"button",label,primary?"ve-primary":"");
    b.type="button";
    b.addEventListener("click",async()=>{
      if (!ctx.valid()||b.disabled) return;
      b.disabled=true;
      try {await fn();}
      catch {if (ctx.valid()) ctx.notify("操作未完成，请重新核对版本和素材。");}
      finally {b.disabled=false;}
    });
    return b;
  }
  function select(root,title,items,value) {
    const sel=add(add(root,"label",title),"select");
    for (const item of items) add(sel,"option",item).value=item;
    sel.value=items.includes(value)?value:items[0];
    return sel;
  }
  function write(map,index,value) {
    if (!ctx.valid()||!ctx.writable) return;
    const copy={...ctx.data[map]};
    if (value) copy[index]=value;
    else delete copy[index];
    if (Object.keys(copy).length) ctx.data[map]=copy;
    else delete ctx.data[map];
  }
  return {add,button,select,write};
}

function veRevision(ctx) {
  const {project:p,film,root,shot:s,data}=ctx;
  const {add,button,select,write}=veRevisionUI(ctx);
  const {version,shotAt,cut,interval,diagnose,compare,secs}=veRevisionTools();
  if (!s) {
    add(root,"p","先选一镜，再填写想改的地方。");
    return;
  }
  const v=version(ctx), i=s.index;
  const current=v&&shotAt(film,i);
  const c=current&&cut(film,i);
  const video=!!(current&&film.video?.url);
  const existing=data.problem?.[i]||{};
  const box=add(root,"section",null,"ve-item");
  add(box,"h3","第 "+i+" 镜 · 修改前先定位");
  add(box,"p",s.action||s.title||"无动作记录");
  const note=add(add(box,"label","想改哪里"),"textarea");
  note.rows=2;
  note.maxLength=420;
  note.placeholder="例如，手还没碰到杯柄就切走了";
  note.value=existing.note||"";
  const grid=add(box,"div",null,"ve-grid");
  const kind=select(grid,"问题类型",["按描述分析","节奏","动作","衔接","人物与首帧","声音"],existing.kind);
  const source=select(grid,"源片有目标动作吗",["还没看","已有","缺少"],existing.source);
  for (const el of [note,kind,source]) el.disabled=!ctx.writable;
  let at=interval(c)&&existing.at>=c.timeline_start&&existing.at<c.timeline_end&&Number.isFinite(existing.at)?existing.at:null;
  if (interval(c)&&Array.isArray(data.notes)) {
    const markers=data.notes.filter(n=>n?.shot===i&&Number.isFinite(n.time)&&n.time>=c.timeline_start&&n.time<c.timeline_end&&
      (!n.job||n.job===v.job)&&typeof n.text==="string"&&n.text.trim());
    if (markers.length) {
      const list=add(box,"details");
      add(list,"summary","引用本镜批注 · "+markers.length+" 条");
      markers.forEach(n=>{
        const row=add(list,"div",null,"ve-row");
        add(row,"p",secs(n.time)+" · "+n.text);
        button(row,"加入意见",()=>{
          const next=[note.value,n.text].filter(Boolean).join("\n");
          if (next.length>note.maxLength) return ctx.notify("意见超过 420 字，请精简后再添加。");
          note.value=next; at=n.time; update();
        }).disabled=!ctx.writable;
      });
    }
  }
  const report=add(root,"section",null,"ve-item");
  function update(edit=true) {
    if (!ctx.valid()) return;
    const problem={note:note.value,kind:kind.value,source:source.value,at};
    if (edit) write("problem",i,problem);
    const result=diagnose(i,c,current?problem:{...problem,source:"还没看"},data.intent);
    report.replaceChildren();
    add(report,"h3","建议 · "+result.area);
    add(report,"small","依据本镜意见和本地记录，未识别画面内容。","ve-muted");
    if (interval(c)) add(report,"p","成片区间 "+secs(c.timeline_start)+" – "+secs(c.timeline_end)+
      (at!=null?"　批注 "+secs(at):""));
    if (result.h) add(report,"small","源片未取用的时长　前 "+secs(result.h[0])+" · 后 "+secs(result.h[1]));
    if (c?.sound?.mode) add(report,"small","声音记录 · "+c.sound.mode);
    add(report,"p",result.idea);
    add(report,"p",result.step);
    if (data.intent) add(report,"p","保留要求 · "+data.intent);
    if (!current) add(report,"small","缺少采用版粗剪记录，只保留本镜意见。","ve-warn");
    if (result.route==="retake") {
      const affected=ctx.model.shots.filter(x=>x.index!==i).map(x=>x.index);
      if (affected.length) add(report,"p","沿用第 "+affected.join("、")+" 镜。时长改变时需复核后续切点和声音。");
    }
    const row=add(report,"div",null,"ve-row");
    button(row,"保存本镜意见",()=>ctx.save(),true).disabled=!ctx.writable;
    if (current&&s.mediaId!=null&&typeof ctx.source==="function")
      button(row,"查看本镜源片",()=>ctx.source(i));
    if (video) button(row,"查看成片",()=>ctx.view(v.job,i,at));
    if (result.route==="story") button(row,"核对前后镜",()=>ctx.jump("story",i));
    if (result.route==="trim") {
      const span=c.out_frame_exclusive-c.in_frame, shift=c.source_frames-span;
      add(report,"small","保持 "+span+" 帧不变，入点可在源片第 0–"+shift+
        " 帧间选择，当前从第 "+c.in_frame+" 帧开始。这里只提供建议，未改动时间线。","ve-muted");
    }
    if (at!=null) button(row,"取消时间关联",()=>{at=null;update();});
    if (result.route==="retake"&&video&&s.directorJob===v.job&&s.directorToken&&ctx.model?.canRetake) {
      if (note.value.trim()&&result.seed.length<=800) {
        button(row,"带入单镜修改",()=>{
          if (version(ctx)!==v || !v.director_shots?.some(d=>d.index===i&&d.token===s.directorToken))
            return ctx.notify("版本或首帧已变化，请重新打开分镜。");
          ctx.view(v.job,i,at,false,result.seed);
        }).disabled=!ctx.writable;
        add(report,"small","只带入本镜意见与保留要求。若已有导演草稿，将优先保留原稿。");
      } else add(report,"small","请填写具体意见，并将意见和保留要求合计控制在 800 字内。");
    }
  }
  for (const el of [note,kind,source]) el.addEventListener("input",()=>update());
  update(false);

  const diff=add(root,"section",null,"ve-item");
  add(diff,"h3","版本差异");
  if (!v||!Array.isArray(film.shots)||!film.shots.length) {
    add(diff,"p","采用完整粗剪后，可按镜号核对版本。");return;
  }
  const peers=p.versions.filter(old=>old.job&&old.job!==v.job&&old.mode==="rough_cut").flatMap(old=>{
    const records=p.messages.filter(m=>m.kind==="video"&&m.payload?.job===old.job&&Array.isArray(m.payload.shots));
    return records.length===1?[{old,base:records[0].payload}]:[];
  });
  const parent=peers.find(a=>a.old.job===v.source_job);
  if (!parent&&v.source_job) add(diff,"small","缺少指定来源版，不能判定实际修改范围。","ve-warn");
  if (!peers.length) {
    add(diff,"p","暂无其他含分镜记录的粗剪。");return;
  }
  const placeholder="手动选择对照版本";
  const labels=peers.map(({old})=>"第 "+old.number+" 版"+(old.job===v.source_job?" · 来源版":""));
  const peer=select(diff,"与第 "+v.number+" 版对照",[placeholder,...labels],parent?labels[peers.indexOf(parent)]:placeholder);
  const list=add(diff,"div");
  function paint() {
    if (!ctx.valid()) return;
    list.replaceChildren();
    const selection=peers[labels.indexOf(peer.value)];
    if (!selection) return;
    const {base,old}=selection;
    add(list,"p","第 "+old.number+" 版 → 第 "+v.number+" 版。"+(selection===parent?
      "源片与图片按登记摘要比较，动作和声音按文字记录比较。":"手动对照相同镜号，不推断版本继承关系。"));
    if (selection===parent&&v.change_note) add(list,"small","修改要求 · "+v.change_note);
    const rows=compare(base,film,old,v);
    for (const item of rows) {
      const line=add(list,"details");
      line.open=item.i===i;
      add(line,"summary","第 "+item.i+" 镜"+(item.pickup?(v.auto_edit?" · 自动重剪记录":v.rolling_cut?" · 试剪记录":" · 重拍记录"):"")+" · "+
        (item.changed.length?item.changed.join("、")+"有变":item.same.length?"可核项相同":"证据不足"));
      for (const msg of item.details) add(line,"p",msg);
      if (item.same.length) add(line,"p","相同 · "+item.same.join("、"));
      if (item.unknown.length) add(line,"small","无法核实 · "+item.unknown.join("、"),"ve-muted");
    }
    if (video&&base.video?.url&&shotAt(base,i)) {
      const row=add(list,"div",null,"ve-row");
      if (selection===parent) button(row,"并排看片",()=>ctx.view(v.job,i,null,true));
      else button(row,"只看第 "+old.number+" 版",()=>ctx.view(old.job,i));
    }
    add(list,"small","素材记录无法判断表演是否更好，请以实际看片为准。","ve-muted");
  }
  peer.addEventListener("change",paint);
  paint();
}

function veStory(ctx) {
  const {root,model,shot:s,data,project:p}=ctx;
  const {add,button,write}=veRevisionUI(ctx);
  const {version,snapshot,fields,edges}=veRevisionTools();
  if (!s||!model?.shots?.length) {
    add(root,"p","分镜就绪后，可记录每一镜的人物、服装、道具与起止动作。");return;
  }
  const active=version(ctx),review=p.continuity;
  const usePairs=review&&((active&&review.job===active.job)||
    (p.status==="awaiting"&&!p.resume&&!p.production&&review.job===null));
  const pairs=usePairs?review.pairs:{};
  const i=s.index, shots=model.shots, here=data.story?.[i]||{};
  const sides={start:"开场",end:"收尾"};
  const card=add(root,"section",null,"ve-item");
  add(card,"h3","第 "+i+" 镜 · "+s.title);
  add(card,"p","按镜记录人物、衣着和道具。文字推测仅摘取相关短句，请看片后纠正。留空沿用原记录。","ve-muted");
  const grid=add(card,"div",null,"ve-grid"),inputs={},labels={};
  const confirmed=add(card,"label","本人已核对所填内容 ");
  const tick=add(confirmed,"input");
  tick.type="checkbox";tick.checked=!!here.confirmed;tick.disabled=!ctx.writable;
  for (const [side,title] of Object.entries(sides)) {
    const col=add(grid,"section");
    add(col,"h4",title);
    const raw=snapshot(s,side,pairs,{});
    add(col,"small",raw.basis+" · "+(raw.sample||"暂无描述"));
    inputs[side]={};labels[side]={};
    for (const [k,label] of Object.entries(fields)) {
      const container=add(col,"label",label);
      const field=inputs[side][k]=add(container,"input");
      field.type="text";field.maxLength=160;field.disabled=!ctx.writable;
      field.setAttribute("aria-label",title+" · "+label);
      field.value=here[side]?.[k]||"";
      field.placeholder=raw.values[k].value||"补充"+label;
      labels[side][k]=add(container,"small","","ve-muted");
      field.addEventListener("input",()=>{tick.checked=false;update();});
    }
  }
  const commands=add(card,"div",null,"ve-row");
  const save=button(commands,"保存本镜记录",()=>ctx.save(),true);
  save.disabled=!ctx.writable;
  button(commands,"恢复分镜原记录",()=>{
    for (const fields of Object.values(inputs)) for (const input of Object.values(fields)) input.value="";
    tick.checked=false;update();
  }).disabled=!ctx.writable;
  if (active&&ctx.film.video?.url) button(commands,"看片核对",()=>ctx.view(active.job,i));
  add(card,"small","仅修改本版故事记录，不回写原片、分镜或已保存的跨镜核对结果。","ve-muted");
  const adjacent=add(root,"section",null,"ve-item");
  const full=add(root,"section",null,"ve-item");
  tick.addEventListener("change",()=>update());
  function update(edit=true) {
    if (!ctx.valid()) return;
    if (edit) {
      const row={confirmed:tick.checked},set=[];
      for (const [side,map] of Object.entries(inputs)) {
        row[side]={};
        for (const [k,el] of Object.entries(map)) {
          const v=el.value.trim();
          if (v) {row[side][k]=v;set.push(k);}
        }
      }
      if (!set.length) tick.checked=false;
      write("story",i,set.length?row:null);
    }
    for (const [side,map] of Object.entries(labels)) {
      const values=snapshot(s,side,pairs,data.story).values;
      for (const [k,label] of Object.entries(map)) label.textContent=values[k].source;
    }
    adjacent.replaceChildren();
    add(adjacent,"h3","相邻影响");
    const nearby=edges(shots,i,data.story,pairs);
    if (!nearby.length) add(adjacent,"p","还没有相邻镜头。");
    for (const e of nearby) {
      const other=e.n===i?i+1:i-1;
      const title="第 "+e.n+" 镜收尾 → 第 "+(e.n+1)+" 镜开场";
      add(adjacent,"h4",title+(e.affected?" · 有改动，请复核":""),e.affected?"ve-warn":"");
      if (e.decision) add(adjacent,"small","跨镜检查标记 · "+e.decision);
      for (const k of e.diffs) add(adjacent,"p",fields[k]+" · "+e.left.values[k].value+" → "+e.right.values[k].value);
      if (!e.diffs.length) add(adjacent,"p","可比字段中未发现文字差异。缺失信息需手动核对。","ve-muted");
      button(adjacent,"查看第 "+other+" 镜",()=>ctx.jump("story",other));
    }
    full.replaceChildren();
    add(full,"h3","全片记录 · "+model.label);
    add(full,"small","展开任意镜头查看两端状态。不同表述有可能描述同一状态。");
    for (const shot of shots) {
      const line=add(full,"details");
      const n=shot.index;
      const flags=[shot.changed?"本版改动":"",data.story?.[n]?.confirmed?"已核对":data.story?.[n]?"手动记录":""];
      add(line,"summary",["第 "+n+" 镜",shot.title,...flags].filter(Boolean).join(" · "));
      const cells=add(line,"div",null,"ve-grid");
      for (const [side,title] of Object.entries(sides)) {
        const col=add(cells,"section");
        add(col,"h4",title);
        const values=snapshot(shot,side,pairs,data.story).values;
        for (const [key,label] of Object.entries(fields)) {
          const entry=values[key];
          add(col,"p",label+" · "+(entry.value||"—")+"（"+entry.source+"）");
        }
      }
      if (n!==i) button(line,"编辑第 "+n+" 镜",()=>ctx.jump("story",n));
    }
  }
  update(false);
  globalThis.FilmReview?.impact(ctx);
}


// Workbench extensions. Actor, edition and request lifetime are checked at both ends.
let veInstance=null;

function veBasis(p) {
  return JSON.stringify([p.status,p.updated,p.messages.at(-1)?.id,p.active_version_job,p.continuity?.token]);
}
function veDestroy() {
  const v=veInstance;
  veInstance=null;
  v?.abort.abort();
}
function veRefresh(p) {
  window.VEBranches?.refresh();
  if (veInstance && !veInstance.live()) dismissDesk();
  const launch=el("ve-assist");
  if (launch) launch.disabled=!canUseDesk();
  const wide=p.preferences?.effective?.aspect_ratio==="横屏";
  el("aspect-label").textContent=wide?"横屏 4:3":"竖屏 3:4";
  el("sound-label").textContent=p.preferences?.effective?.sound || "环境声";
  el("aspect").title=wide?"横屏 · 4:3 · 640×480":"竖屏 · 3:4 · 480×640";
  window.QuickSettings?.refresh(p);
}
function veGuardClose(event) {
  const v=veInstance;
  if (v && v.live() && !v.leave()) {
    event.preventDefault();
    event.stopImmediatePropagation();
  }
}
function veMarkMoment(job,stage,notice) {
  const video=Array.from(stage.querySelectorAll("video")).at(-1);
  const time=video?.currentTime;
  const film=project?.messages?.find(m=>m.kind==="video" && m.payload.job===job)?.payload;
  const hits=film?.cuts?.filter(c=>c && Number.isFinite(c.timeline_start) && Number.isFinite(c.timeline_end)
     && c.timeline_start<=time && time<c.timeline_end);
  const versions=project?.versions?.filter(v=>v.job===job&&v.mode==="rough_cut");
  if (!canUseDesk() || versions?.length!==1 || project.status!=="completed" ||
      project.production || project.resume || !video || !Number.isFinite(time) || hits?.length!==1) {
    notice.textContent="请在当前版本的有效镜头范围内暂停后再批注。";
    return;
  }
  video.pause();
  // Leave the viewer mounted under the modal to keep the paused frame and unsent notes.
  return veOpen("beats",hits[0].shot,time,null,job===project.active_version_job?null:job);
}
function veMemory(ctx,edit) {
  const {root,memory:m}=ctx;
  const btn=(label,fn)=>{
    const b=action(label,fn,"ve-choice");b.disabled=!ctx.writable;return b;
  };
  root.append(node("h3","个人创作记忆"),
    node("p","个人偏好只在本机当前用户下使用。已记住的选择会在导演方案中单独列出，是否采用由你决定。"),
    btn(m.paused?"恢复建议":"暂停建议",()=>edit({mode:"pause",paused:!m.paused})));
  if (m.paused) root.append(node("p","已暂停收集和推荐，已保存的偏好会保留。","ve-muted"));
  const grid=node("div",undefined,"ve-grid");
  root.append(grid);
  for (const key of ["景别","运镜","节奏","风格"]) {
    const box=node("section",undefined,"ve-item"), label=node("label",key);
    const input=node("input");
    input.value=m.values[key]||""; input.placeholder="暂未记住"; input.maxLength=120;
    input.oninput=()=>ctx.memoryDirty(key,input.value!==(m.values[key]||""));
    label.append(input);
    const row=node("div",undefined,"ve-row");
    row.append(btn("记住",()=>ctx.remember(key,input.value)),btn("仅用于本片",()=>ctx.once(key,input.value)));
    if (m.values[key] || m.hints.some(h=>h.key===key)) row.append(btn("忘掉",()=>{
      if (window.confirm("清除个人"+key+"记忆和对应的建议依据？原项目记录会保留。")) return edit({mode:"forget",key});
    }));
    box.append(label,row);
    for (const h of m.hints.filter(t=>t.key===key)) {
      const items=node("div",undefined,"ve-row");
      items.append(btn("填入建议",()=>{input.value=h.value;input.oninput();input.focus();}),
        btn("仅用这次",()=>ctx.once(key,h.value)));
      box.append(node("p","已在 "+h.count+" 处采用 · "+h.value),items);
    }
    grid.append(box);
  }
  root.append(node("small","相同选择在不同镜头或方案中被采用并保存两次后，才会出现记忆建议。遗忘不会删除你的作品。"));
}

async function veOpen(tab="plan",shotNumber=null,time=null,focus=null,reviewJob=null) {
  if (!canUseDesk() || (reviewJob && tab!=="beats")) return;
  const target=reviewJob?{job:reviewJob}:{};
  const root=desk("创作助手","assist");
  if (!root) return;
  const dialog=el("desk"),who=user,id=project.id,ticket=switching,baseline=veBasis(project);
  const abort=new AbortController(), endpoint="projects/"+encodeURIComponent(id)+"/assist";
  const live=()=>veInstance===session && ticket===switching && who===user && canUseDesk() &&
    project.id===id && baseline===veBasis(project) && dialog.open && dialog.dataset.panel==="assist";
  const session=veInstance={abort,live,leave:()=>true};
  const notify=text=>{if(live()) status.textContent=text;};
  const status=node("p","正在读取本机记录…","ve-note");
  status.setAttribute("role","status");
  root.append(status);
  let result;
  try {
    result=await api(endpoint,"POST",{action:"read",...target},abort.signal);
    if (!live()) return;
    if (!result?.token || baseline!==JSON.stringify(result.basis))
      throw Error("项目已变化，请刷新工作台后再打开。");
  } catch (e) {
    if (live()) {
      notify(e.name==="TypeError"?"未连上本机服务。":e.message);
      root.append(action("刷新项目",async()=>{if(live()){dismissDesk();await poll(true);}}));
    }
    return;
  }
  // Scope the storyboard to the film being reviewed, without changing the adopted project.
  if (reviewJob && (result.job!==reviewJob || project.status!=="completed" ||
      project.production || project.resume || project.versions?.filter(v=>v.job===reviewJob&&v.mode==="rough_cut").length!==1))
    return notify("无法核对当前影片版本，已停止批注。");
  const sourceProject=reviewJob?{...project,active_version_job:reviewJob,continuity:null}:project;
  const model=storyboardModel(sourceProject);
  const shots=model?.shots||[];
  const film=result.job?project.messages.find(m=>m.kind==="video"&&m.payload?.job===result.job)?.payload:null;
  if (result.job && (!film || result.job!==sourceProject.active_version_job)) return notify("采用版已变化，请重新打开。");
  let i=shots.findIndex(s=>s.index===shotNumber);
  if (i<0 && boardState?.model?.key===model?.key && boardState)
    i=boardState.position>=0?boardState.position:boardState.cursor;
  if(!shots[i]) i=0;
  let data=result.data, saved=JSON.stringify(data), saving=false, paramsDirty=null, page=null;
  const changed=new Set(), local={};
  const dirty=()=>saved!==JSON.stringify(data);
  const others=(except)=>Array.from(changed).some(s=>s!==except);
  const allow=()=>live() && !saving && canWrite();
  session.leave=()=>!saving && (!(dirty() || paramsDirty?.() || changed.size) ||
    window.confirm("离开将放弃未保存的修改，继续吗？"));
  const nav=node("div",undefined,"ve-nav"), bar=node("div",undefined,"ve-scope");
  const body=node("div",undefined,"ve-body"),footer=node("div",undefined,"ve-footer");
  root.replaceChildren(nav,bar,body,footer);
  footer.append(status);
  const handlers={params:veParams,plan:vePlan,beats:veBeats,revision:veRevision,story:veStory,
    memory:ctx=>veMemory(ctx,editMemory)};
  const names=reviewJob?{beats:"节奏与批注"}:{params:"创作参数",plan:"导演方案",beats:"节奏与批注",revision:"诊断与对比",story:"故事状态",memory:"创作记忆"};
  const navButtons={};
  for (const [key,name] of Object.entries(names)) {
    navButtons[key]=action(name,()=>jump(key),"ve-choice");
    nav.append(navButtons[key]);
  }
  const save=action("保存本版记录",()=>storeData(),"ve-primary");
  footer.append(save);
  function stamp() {
    if (!live()) return;
    save.disabled=!allow()||!dirty();
    save.hidden=tab==="params"||tab==="memory";
    root.setAttribute("aria-busy",String(saving));
    body.inert=saving;
    for (const b of Object.values(navButtons)) b.disabled=saving;
  }
  async function write(action,payload) {
    if (!allow()) return false;
    saving=true;stamp();notify("正在保存…");
    try {
      const next=await api(endpoint,"POST",{action,payload,token:result.token,...target},abort.signal);
      if (!live()) return false;
      if (!next?.token || next.job!==result.job || baseline!==JSON.stringify(next.basis))
        throw Error("记录发生变化，请重新打开核对。");
      result=next;
      notify("已保存在本机。");
      return true;
    } catch(e) {
      notify(e.name==="TypeError"?"未收到回执，请重新打开核对。":e.message);
      return false;
    } finally {
      saving=false;stamp();
    }
  }
  async function storeData(){
    const submitted=JSON.stringify(data);
    if (!await write("save",data)) return false;
    saved=submitted;stamp();return true;
  }
  async function editMemory(item){
    if (!allow() || (others(item.key)&&!window.confirm("其他未保存的记忆将被放弃，继续吗？"))) return false;
    if (!await write("memory",item)) return false;
    changed.clear();render("个人记忆已更新。");return true;
  }
  function jump(next,index){
    if (!live()||saving||!Object.hasOwn(names,next)) return;
    if ((paramsDirty?.() || changed.size) && !window.confirm("离开会放弃本页尚未提交的输入，继续吗？")) return false;
    const pos=shots.findIndex(s=>s.index===index);
    if (pos>=0) i=pos;
    tab=next;
    render();
    return true;
  }
  function exit(){
    if(!live()||!session.leave()) return false;
    dismissDesk();return true;
  }
  function view(job,n,t=null,compare=false,seed="") {
    const item=viewerItems(project).film.find(x=>x.data.job===job);
    if (!item || !item.video || (seed && (!item.active || !item.version.director_shots?.some(s=>s.index===n)))) {
      notify("无法核对该版素材或修改权限。");return;
    }
    const cut=item.data.cuts?.find(c=>c?.shot===n);
    if(t!=null && (!Number.isFinite(t)||!cut||!(t>=cut.timeline_start && t<cut.timeline_end))) return;
    if(!exit())return;
    openViewer("film",job,seed?n:null,seed,compare);
    const owner=mediaViewer,player=Array.from(owner?.dialog.querySelectorAll("video")||[]).at(-1);
    const target=t??cut?.timeline_start;
    const seek=()=>{
      if(player?.isConnected && owner===mediaViewer && Number.isFinite(target) && target>=0) player.currentTime=target;
    };
    if(player?.readyState) seek(); else player?.addEventListener("loadedmetadata",seek,{once:true});
  }
  function source(n) {
    const list=viewerItems(project).shot.filter(x=>x.data.job===film?.job&&x.data.index===n);
    if(list.length!==1) return notify("未找到唯一匹配的源片。");
    if(exit()) openViewer("shot",list[0].id);
  }
  function draft(value) {
    if(!allow() || !value?.trim()) return false;
    const prompt=el("prompt"), next=[prompt.value,value.trim()].filter(Boolean).join("\n");
    if(next.length>prompt.maxLength){notify("超过对话输入上限，请先精简草稿。");return false;}
    if(!window.confirm("将建议追加到对话草稿？保留原有文字，不会发送。") || !exit())return false;
    closeViewer();
    if(boardState) hideBoard();
    prompt.value=next;keepDraft();prompt.dispatchEvent(new Event("input",{bubbles:true}));prompt.focus();
    return true;
  }
  function render(message){
    if (!live()) return;
    paramsDirty=null;changed.clear();
    const shot=shots[i]||null;
    const cut=film?.cuts?.find(c=>c?.shot===shot?.index)||null;
    const elPage=page=node("div",undefined,"ve-page");
    const here=()=>page===elPage && live();
    const label=node("span",(model?.label||"项目草稿")+(reviewJob?" · 未采用":""),"ve-tag");
    bar.replaceChildren(label);
    if(shot && tab!=="memory" && tab!=="params"){
      const sel=node("select");sel.setAttribute("aria-label","当前镜头");
      for (const s of shots) {
        const option=node("option","第 "+s.index+" 镜 · "+s.title);
        option.value=String(s.index);option.selected=shot===s;sel.append(option);
      }
      sel.onchange=()=>{if(!jump(tab,Number(sel.value)))sel.value=String(shot.index);};
      bar.append(sel);
    }
    if(!reviewJob && film && typeof openContinuity==="function" && project.continuity?.token && shot && shots.length>1){
      bar.append(action("跨镜核对",()=>{
        if(!here()||!exit())return;
        closeViewer();
        if(!boardState) toggleBoard();
        if(boardState?.model.key===model.key){selectShot(i);openContinuity();}
      },"ve-choice"));
    }
    for (const [k,b] of Object.entries(navButtons)) b.setAttribute("aria-pressed",String(tab===k));
    body.replaceChildren(page);body.scrollTop=0;
    const ctx={project:sourceProject,reviewJob,root:page,data,model,shot,film,cut,time,prompt:el("prompt").value,
      memory:{...result.memory,values:{...result.memory.values,...local}},prefs:result.prefs,caps:result.caps,
      paramsDirty:fn=>{if(here())paramsDirty=fn;},
      memoryDirty:(k,dirty)=>dirty?changed.add(k):changed.delete(k),
      remember:(key,value)=>{
        if(!here()||!value?.trim()) {notify("请先填写偏好。");return false;}
        if(!window.confirm("在本机记住「"+value.trim()+"」作为个人"+key+"偏好？"))return false;
        return editMemory({mode:"remember",key,value:value.trim()});
      },
      once:(k,v)=>{
        if(!here()||!v?.trim()) return notify("请先填写偏好。");
        if(others(k)&&!window.confirm("离开会放弃其他未保存的输入，继续吗？"))return;
        const next=[data.intent,k+" · "+v.trim()].filter(Boolean).join("\n");
        if (next.length>500)return notify("请先精简本片意图。");
        local[k]=v.trim();changed.clear();data.intent=next;
        jump("plan");notify("已加入本版保留项。保存后生效，个人偏好不变。");
      },
      writable:canWrite(),valid:here,save:()=>here()?storeData():Promise.resolve(false),
      advise:async payload=>{
        if (!here()||!allow()||reviewJob||el("prompt").value.trim()!==payload.text) return null;
        const token=result.token;
        const reply=await api(endpoint,"POST",{action:"advise",token,payload},abort.signal);
        if(!here()||!allow()||token!==result.token||reply?.token!==token||
           reply.job!==result.job||JSON.stringify(reply.basis)!==baseline||el("prompt").value.trim()!==payload.text)return null;
        return reply;
      },
      preset:result.preset,
      savePreset:value=>here()?write("preset",value):Promise.resolve(false),
      applyParams:async opts=>{
        if(!here() || !await write("settings",opts))return false;
        window.QuickSettings?.reset();
        project.preferences=result.prefs;project.suggestion=null;
        updateWorkbench(project);
        render("设置已应用。使用新参数时仍需确认制作。");
        return true;
      },
      view,source,jump,draft,notify};
    ctx.focus=focus;focus=null;
    handlers[tab](ctx);
    notify(message || (!canWrite()?"任务正在处理，暂时只读。":dirty()?"本版有未保存的记录。":
       "本地分析 · 不自动启动制作"));
    stamp();
  }
  root.addEventListener("input",()=>queueMicrotask(stamp),{signal:abort.signal});
  root.addEventListener("click",()=>setTimeout(stamp,0),{signal:abort.signal});
  render();
}


function canUseDesk() {
  return !!project && termsAccepted && !suspended && !opening && el("terms-panel").hidden;
}
function canWrite() {
  return canUseDesk() && !sending && !uploads.has(project.id) && !busyStates.has(project.status);
}
function dismissDesk() {
  window.Handoff?.close();
  window.VEBranches?.close();
  window.VECut?.close();
  veDestroy();
  stopContinuity();
  if (el("desk").open) el("desk").close();
  if (el("desk").dataset.panel === "exports") publicationRequest?.abort();
  el("desk-body").replaceChildren();
  el("desk").dataset.panel = "";
}
function closeSurfaces() {
  window.VEAppearance?.close();
  window.FirstFrame?.close();
  window.ShotReview?.close(true);
  window.Creator?.close();
  window.QuickSettings?.reset();
  window.SceneMenu?.reset();
  window.DraftEditor?.close();
  if (boardState) hideBoard();
  closeViewer();
  if (el("desk").open) dismissDesk();
  for (const id of ["software-dialog","selfcheck-preview"]) if (el(id).open) el(id).close();
  el("tip").hidden = true;
}
function desk(title, type) {
  window.Handoff?.close();
  window.VEBranches?.close();
  window.VECut?.close();
  veDestroy();
  stopContinuity();
  if (!canUseDesk()) return null;
  nav(false);
  const dialog = el("desk"), body = el("desk-body");
  if (dialog.dataset.panel === "exports") publicationRequest?.abort();
  body.replaceChildren();
  dialog.dataset.panel = type;
  el("desk-title").textContent = title;
  if (!dialog.open) dialog.showModal();
  return body;
}
function openPreferences(focus) { return veOpen("params",null,null,focus); }

function filmsForExport(p) {
  const films = new Map(p.messages.filter(m => m.kind==="video" && m.payload?.video?.url)
    .map(m => [m.payload.job,m.payload]));
  return (p.versions||[]).filter(v => films.has(v.job)).map(v => ({...v,film:films.get(v.job)}));
}
function openExports(job) {
  const root = desk("导出与发布","exports");
  if (!root) return;
  const films = filmsForExport(project);
  const done = project.messages.filter(m => m.kind==="export" && m.payload?.video);
  const selected = films.find(v=>v.job===job) || films.find(v=>v.active) || films.at(-1);
  if (films.length) {
    const list = node("div",undefined,"version-tabs");
    for (const v of films) {
      const b = action("第 "+v.number+" 版"+(v.active ? " · 当前采用":""),()=>openExports(v.job));
      b.setAttribute("aria-pressed",String(v===selected));
      list.append(b);
    }
    const summary = node("div",undefined,"export-preview");
    const cover = selected.film.cover || selected.film.first_frame;
    if (cover?.url) {
      const img=node("img");
      img.src=cover.url;
      img.alt="第 "+selected.number+" 版预览";
      summary.append(img);
    }
    const info = node("div");
    info.append(node("strong",selected.film.title || project.title),node("p","第 "+selected.number+" 版 · AI 生成","ai-mark"));
    info.append(action("先看片",()=>{ dismissDesk(); openViewer("film",selected.job); }));
    const label = "导出第 "+selected.number+" 版";
    const exp = action(label,()=>{
      if (!canWrite()) return;
      dismissDesk();
      return send(label);
    },"primary");
    exp.disabled = !canWrite();
    info.append(exp);
    summary.append(info);
    root.append(list,summary);
  }
  const saved = selected ? done.filter(m=>m.payload.job===selected.job) : done;
  if (saved.length) {
    const {id,payload} = saved.at(-1);
    root.append(node("h3","已导出文件"),exportLinks(payload),publicationTools(project.id,id,payload));
  } else {
    root.append(node("p","本版尚未导出。导出后可在这里查看视频、封面与文案。","muted"));
  }
}
function noticeOfProgress(p) {
  const active = p.production;
  const state = p.resume || active;
  if (!state || !Number.isInteger(state.total) || state.total < 1) return null;
  const done = new Set(state.completed);
  const current = p.resume ? state.next_shot : Number(/第\s*(\d+)\s*\/\s*\d+\s*镜/.exec(p.phase||"")?.[1]);
  return {total:state.total,done,current,interrupted:!!p.resume};
}
// A progress number only navigates. Recheck both the project and the job
// so a late click cannot select a different take or restart production.
function locateTake(id,job,number) {
  if (!canUseDesk() || project.id!==id || !job ||
      (project.resume||project.production)?.job!==job || document.querySelector("dialog[open]")) return;
  const model=storyboardModel(project);
  const position=model?.shots.findIndex(s=>s.index===number)??-1;
  if (position<0) return;
  if (!boardState) toggleBoard();
  if (boardState?.model.key===model.key && boardState.model.shots[position]?.index===number)
    selectShot(position,true);
}
function drawTakes(p) {
  const bar = el("takes"), state = noticeOfProgress(p);
  bar.hidden = !state;
  if (!state) { if(bar.childElementCount)bar.replaceChildren(); delete bar.dataset.scope; return; }
  const {total,done,current,interrupted} = state;
  const job=(p.resume||p.production).job,id=p.id;
  const scope=JSON.stringify([user,id,job,total]);
  const same=bar.dataset.scope===scope && bar.childElementCount===2;
  const steps=same?bar.children[1]:node("div",undefined,"steps");
  const message=same?bar.firstElementChild:node("span");
  const count=String(done.size);
  if (!same || message.dataset.count!==count) {
    const value=node("b",count);
    message.replaceChildren(node("span","已保存 "),value,node("span"," / "+total+" 镜"));
    if (same && Number(message.dataset.count)<done.size && !window.VEAppearance?.reduced() && !window.matchMedia?.("(prefers-reduced-motion:reduce)").matches)
      value.animate?.([{transform:"translateY(-45%)",opacity:.2},{transform:"none",opacity:1}],{duration:window.VEMotion.ms("icon"),easing:window.VEMotion.ease("ease")});
    message.dataset.count=count;
  }
  for (let i=1;i<=total;i++) {
    const status = done.has(i) ? "已保存" : current===i ? (interrupted?"待续做":"制作中") : "等待中";
    const step=same?steps.children[i-1]:node("button",String(i));
    if (!same) {
      step.type="button";
      step.disabled=!job||!id;
      step.onclick=()=>locateTake(id,job,i);
      steps.append(step);
    }
    if (step.dataset.state===status) continue;
    step.dataset.state=status;
    step.title="第 "+i+" 镜 · "+status;
    step.setAttribute("aria-label",step.title+(step.disabled?"":"，查看分镜"));
  }
  if(!same){ bar.dataset.scope=scope; bar.replaceChildren(message,steps); }
}
// A plan has no reliable version identifier. Bind finished takes and cuts to
// the adopted film, and unfinished ones to their own production receipt.
// Compare facts stated at a cut. Free-form actions are weaker evidence than
// start/end records. This does not recognise objects or people in the footage.
function continuityCheck(left, right) {
  const clean = s => typeof s === "string" ? s.trim().slice(0,1600).replace(/[ \t]/g,"") : "";
  function read(shot, outgoing) {
    const record = clean(outgoing ? shot?.end : shot?.start);
    const action = clean(shot?.action) || clean(shot?.title);
    const text = record || action;
    const facts = new Map();
    const prop = /([红橙黄绿青蓝紫粉黑白灰棕金银])?(?:色的?)?(?:玻璃|陶瓷|马克|咖啡|塑料)?(杯子?|瓶子?|茶壶|水壶|手机|相机|钥匙|书本?|手提包|书包|背包|箱子|行李箱|钱包|雨伞|信封|戒指|眼镜|帽子|笔记本|报纸|纸袋|花束|盘子|碗|球)/g;
    const noun = m => ({杯:"杯子",瓶:"瓶子",书本:"书"})[m[2]] || m[2];
    const props = str => new Set(Array.from(str.matchAll(prop), noun));
    const objects = props(text);
    const primary = objects.size ? objects : props(action);
    const single = primary.size === 1 ? primary.values().next().value : "";
    const people = new Set(text.match(/女孩|男孩|女人|男人|小孩|店员|顾客|妈妈|爸爸|哥哥|姐姐|弟弟|妹妹|老人/g));
    const actor = people.size === 1 ? people.values().next().value : "";
    const ambiguous = people.size > 1 || /两人|多人|两位|两名|另一个|另一只|两只|他们|她们|两件|两种|互换|她和他|他和她/.test(text);
    const change = /换手|换装|换衣|换上|换了|换成|换到|换至|转到[左右]手|移[至到][左右]手|改穿|交给|递给|转交|跳切|闪回|转场|次日|第二天|故意|有意/.test(text);
    const clothes = new Set();
    // Read the last known state on exit, and the first on entry.
    function put(key, value) {
      if (value && (outgoing || !facts.has(key))) facts.set(key,value);
    }
    for (const part of text.split(/[，。！；,;!\n]|然后|随后|接着|最后|再(?=放|拿|站|坐)/)) {
      if (!part || /未|没|并非|不|可能|或|打算|准备|将要|将会|即将|想要|[?？]/.test(part)) continue;
      const wear = part.match(/([红橙黄绿青蓝紫粉黑白灰棕])色?的?(外套|上衣|衬衣|衬衫|毛衣|西装|裙子|连衣裙|大衣|长裤|衣服|夹克)/);
      if (wear) { clothes.add(wear[2]); put(wear[2]+"颜色",wear[1]+"色"); }
      const pose = part.match(/(坐|站|躺|蹲)(?:在|着|于|立)/);
      if (pose) put("姿态",pose[1]+"姿");
      if (outgoing && /站起|起身|坐下|落座/.test(part))
        put("姿态",/站起|起身/.test(part) ? "站姿" : "坐姿");
      const where = part.match(/(?:坐|站|躺|蹲|她|他|人物|主角|女孩|男孩|女人|男人)(?:位于|在|于)(?:画面)?(门口|窗边|窗前|桌边|桌前|桌旁|左侧|右侧|中央|中间)/);
      if (where) put("人物位置",where[1].replace("中间","中央").replace("桌旁","桌边"));
      const found = Array.from(part.matchAll(prop));
      if (found.length > 1) continue;
      const item = found.length ? noun(found[0]) : /放回|放下|留在|仍在|松开|搁在/.test(part) ? single : "";
      if (!item) continue;
      if (found[0]?.[1]) put(item+"颜色",found[0][1]+"色");
      const key = item+"位置";
      const resting = part.match(/(?:在|于|从|放回|放到|落到|留在|置于|放下|回到|摆在|^)(?:了)?(桌上|桌面|地上|地面|椅子上|口袋里|包里|柜台上|床上)/);
      const place = resting?.[1].replace("桌面","桌上").replace("地面","地上");
      const hand = part.match(/[左右]手/);
      const held = /握着|拿着|捧着|提着|手持|手中|手里|手上|握在|拿在|抱着|抓着|握住|[左右]手(?:握|持|拿|捧|提)|(?:在|于)[左右]手/.test(part);
      const pickup = /拿起|捧起|举起|拾起|提起|抓起|抱起/.test(part);
      const release = /放回|放到|放下|松开|放在|留在|搁在/.test(part);
      if (outgoing && release) {
        if (place) put(key,place);
        else facts.delete(key);
      } else if ((outgoing && pickup) || (held && !pickup && !release)) {
        put(key,hand ? hand[0] : "手中");
      } else if (place && (!release || /放在|留在|搁在/.test(part))) {
        put(key,place);
      }
    }
    const garment = clothes.size === 1 ? clothes.values().next().value : "";
    return {facts,record,ambiguous,change,actor,garment};
  }
  const a = read(left,true), b = read(right,false);
  const notes = [], matches = [];
  let status = "unknown";
  for (const [key,from] of a.facts) {
    const to = b.facts.get(key);
    if (!to) continue;
    if (from === to) matches.push(key+"均为"+to);
    else if (/手/.test(from) && /手/.test(to) && [from,to].includes("手中"))
      matches.push(key+"均为手中，左右手未核实");
    else notes.push(key+"从「"+from+"」变为「"+to+"」");
  }
  if (a.actor && b.actor && a.actor !== b.actor) {
    status = "review";
    notes.push("人物称谓从「"+a.actor+"」变为「"+b.actor+"」，请核对主体和道具归属。");
  } else if (a.ambiguous || b.ambiguous || a.change || b.change) {
    status = "review";
    notes.push(a.change || b.change ? "文字提到主动变化或转场，请核对衔接意图。" : "涉及多个对象，请确认是否为同一主体。");
  } else if (notes.length) {
    status = a.record && b.record ? "conflict" : "review";
  } else if (a.garment && b.garment && a.garment !== b.garment) {
    status = "review";
    notes.push("两镜分别提到「"+a.garment+"」和「"+b.garment+"」，请核对服装。");
  } else if (matches.length) status = "ok";
  if (status === "unknown") notes.push("缺少可对照的状态，请补充前镜结束与后镜开始时的记录。");
  else if (!a.record || !b.record) notes.push("部分状态从分镜文字推测，请以画面为准。");
  return {status,notes,matches};
}

// Compare only neighbouring shots on the same storyboard. A visual cue never
// overrides the record comparison or decides whether a cut was intentional.
let continuityPanel = null;
function stopContinuity() {
  continuityPanel?.request?.abort();
  continuityPanel = null;
}
const reviewLabels = {conflict:"记录冲突", review:"建议复核", ok:"记录相符", unknown:"依据不足",
  confirmed:"已核对", intentional:"有意变化", ignore:"已忽略"};
function continuityPairs(model) {
  const pairs = [];
  for (let i=1;i<model.shots.length;i++) {
    const a=model.shots[i-1], b=model.shots[i];
    if (b.index===a.index+1) pairs.push({a,b,position:i-1});
  }
  return pairs;
}
function openContinuity() {
  if (!project) return;
  const model = storyboardModel(project);
  const records = project.continuity;
  if (!boardState || !model || model.key!==boardState.model.key || !records?.token || !canUseDesk()) return;
  const pairs = continuityPairs(model);
  if (!pairs.length) return;
  const root = desk("跨镜连续性检查","continuity");
  if (!root) return;
  const pid=project.id, owner=user, ticket=switching;
  const source=records.job, path="projects/"+pid+"/continuity";
  const session=continuityPanel={key:model.key,token:records.token,request:null};
  const valid=()=>continuityPanel===session && ticket===switching && owner===user &&
    canUseDesk() && el("desk").open && boardState?.model.key===session.key && project.id===pid &&
    project.continuity?.token===session.token && project.continuity.job===source;
  const tabs=node("div",undefined,"continuity-tabs");
  tabs.setAttribute("role","group");
  tabs.setAttribute("aria-label","选择相邻镜头");
  const pane=node("div",undefined,"cut-pane");
  root.append(node("p",model.label+" · "+model.shots.length+" 镜　选择剪接点，对照前镜收尾与后镜开场。","cut-lead"),tabs,pane);
  let current=null, saving=false;
  for (const pair of pairs) {
    const {a,b}=pair;
    const saved=records.pairs?.[a.index] || {};
    pair.saved={end:saved.end || "",start:saved.start || "",decision:saved.decision || ""};
    pair.draft={...pair.saved};
    pair.tab=action("",()=>select(pair),"cut-tab");
    pair.tab.setAttribute("aria-label","第 "+a.index+" 镜到第 "+b.index+" 镜");
    tabs.append(pair.tab);
    check(pair);
  }
  function dirty(pair) {
    return ["end","start","decision"].some(key=>pair.saved[key]!==pair.draft[key]);
  }
  function check(pair) {
    const {a,b,draft,tab}=pair;
    const result=continuityCheck({...a,end:draft.end.trim()||a.end},{...b,start:draft.start.trim()||b.start});
    const status=draft.decision || result.status;
    tab.dataset.state=status;
    tab.replaceChildren(node("strong",a.index+" → "+b.index+(a.changed || b.changed?" · 本版改动":"")),
      node("span",reviewLabels[status]+(dirty(pair)?" · 未保存":"")));
    return result;
  }
  function select(pair) {
    if (!valid() || saving || current===pair) return;
    session.request?.abort();
    session.request=null;
    current=pair;
    const {a,b,draft}=pair;
    const target={job:source,left:a.index,right:b.index,token:session.token};
    for (const p of pairs) p.tab.setAttribute("aria-pressed",String(p===pair));
    const alive=()=>valid() && current===pair && pane.contains(images);
    const images=node("div",undefined,"cut-pair");
    const summary=node("div",undefined,"cut-summary");
    const metrics=node("p","","cut-metrics");
    metrics.setAttribute("role","status");
    const details=node("details",undefined,"cut-edit");
    const fields=node("div",undefined,"cut-fields");
    const controls=node("div",undefined,"cut-actions");
    const message=node("p","","cut-feedback");
    message.setAttribute("role","status");
    const save=action("保存本处",savePair,"primary");
    const reset=action("撤销更改",()=>{
      if (!alive() || saving) return;
      Object.assign(draft,pair.saved);
      for (const [key,input] of Object.entries(inputs)) input.value=draft[key];
      changed();
    });
    const marks=[];
    for (const name of ["confirmed","intentional","ignore"]) {
      const btn=action(reviewLabels[name],()=>{
        if (!alive() || saving) return;
        draft.decision=draft.decision===name?"":name;
        changed();
      },"cut-mark");
      marks.push([name,btn]);
      controls.append(btn);
    }
    controls.append(reset,save);
    const inputs={}, pictures=[];
    for (const [shot,key,side] of [[a,"end","收尾"],[b,"start","开场"]]) {
      const col=node("section",undefined,"cut-side");
      const name="第 "+shot.index+" 镜 · "+side;
      const head=node("div",undefined,"cut-name");
      head.append(node("h3",name));
      if (shot.directorJob===source && shot.directorToken) {
        const edit=action("修改此镜",()=>{
          if (!alive() || saving) return;
          if (pairs.some(dirty)) {
            message.textContent="请先保存或撤销带有“未保存”的记录。";
            return;
          }
          dismissDesk();
          selectShot(model.shots.indexOf(shot),true);
          openViewer("film",source,shot.index);
        },"cut-link");
        edit.setAttribute("aria-label","修改第 "+shot.index+" 镜");
        head.append(edit);
      }
      const figure=node("figure");
      const picture=node("div",undefined,"cut-image");
      const caption=node("figcaption");
      const value=node("p","","cut-state");
      const original=shot[key] || shot.action || shot.title;
      function display(url,text) {
        picture.replaceChildren();
        caption.textContent=text;
        if (!url) { picture.append(node("span",source?"暂无画面":"分镜草案")); return; }
        const img=node("img");
        img.alt=name+" · "+text;
        img.onerror=()=>{if (picture.contains(img)) picture.replaceChildren(node("span","画面不可用"));};
        img.src=url;
        picture.append(img);
      }
      display(shot.image,shot.image?"首帧参考 · 非剪接帧":"尚无参考图");
      pictures.push({display,value,key,original,explicit:!!shot[key]});
      figure.append(picture,caption);
      col.append(head,figure,value);
      images.append(col);
      const label=node("label",name);
      const input=inputs[key]=node("textarea");
      input.maxLength=240; input.rows=2; input.value=draft[key];
      input.placeholder=original || "补充人物位置、服装或道具状态";
      input.setAttribute("aria-label",name+"记录");
      input.oninput=()=>{
        if (!alive() || saving) return;
        draft[key]=input.value;
        draft.decision="";
        changed();
      };
      label.append(input);
      fields.append(label);
    }
    details.append(node("summary","补充或纠正分镜记录"),fields,
      node("p","留空沿用原记录。只保存到当前版本的检查记录，不改原分镜和影片。","cut-help"));
    pane.replaceChildren(images,metrics,summary,details,controls,message);
    function changed() {
      const result=check(pair);
      for (const p of pictures) {
        const corrected=draft[p.key].trim();
        const from=corrected?"手动记录":p.explicit?"分镜记录":"动作参考";
        p.value.textContent=from+" · "+(corrected || p.original || "暂无描述");
      }
      summary.dataset.state=result.status;
      summary.replaceChildren(node("b",reviewLabels[result.status]));
      for (const text of [...result.notes,...result.matches]) summary.append(node("p",text));
      if (!result.notes.length && !result.matches.length)
        summary.append(node("p","两侧缺少可直接对照的状态。可补充记录，或查看实际画面。"));
      for (const [name,btn] of marks) {
        btn.setAttribute("aria-pressed",String(draft.decision===name));
        btn.disabled=saving;
      }
      for (const input of Object.values(inputs)) input.readOnly=saving;
      save.disabled=saving || !canWrite() || !dirty(pair);
      reset.disabled=saving || !dirty(pair);
      message.textContent=saving?"正在保存…":dirty(pair)?"尚未保存。关闭面板将放弃未保存的改动。":
        draft.decision?"已标记为「"+reviewLabels[draft.decision]+"」。再次点选可取消标记。":"仅检查记录与画面变化，请自行判断衔接是否合理。";
    }
    async function savePair() {
      if (!alive() || saving || !canWrite() || !dirty(pair)) return;
      saving=true;
      changed();
      let notice;
      try {
        const result=await api(path,"POST",{...target,token:session.token,action:"save",
          end:draft.end.trim(),start:draft.start.trim(),decision:draft.decision});
        if (!alive()) return;
        const info=result.continuity;
        if (!info?.token || info.job!==source) throw Error("版本已变化，请重新打开分镜画布。");
        project.continuity=info;
        session.token=info.token;
        pair.saved={...draft,end:draft.end.trim(),start:draft.start.trim()};
        Object.assign(draft,pair.saved);
        notice="已保存本处记录。其他镜头和原片保持不变。";
      } catch (e) {
        notice=e.name==="TypeError"?"未收到保存回执，请重新核对本版记录。":e.message;
        if (alive() && e.status===409) await poll(true);
      } finally {
        saving=false;
        if (alive()) {changed(); message.textContent=notice;}
      }
    }
    changed();
    if (!source) {metrics.textContent="草案仅检查分镜记录，完成粗剪后可查看实际剪接帧。";return;}
    const req=session.request=new AbortController();
    metrics.textContent="正在从本机成片读取相邻两帧…";
    return api(path,"POST",{...target,action:"frames"},req.signal).then(data=>{
      if (!alive() || session.request!==req) return;
      const frames=[data.before,data.after];
      if (!frames.every(f=>f?.image?.startsWith("data:image/jpeg;base64,") && Number.isFinite(f.time)))
        throw Error("无法核对剪接画面，请查看原片。");
      frames.forEach((f,i)=>pictures[i].display(f.image,(i?"首帧":"末帧")+" · 成片 "+f.time.toFixed(3)+" 秒"));
      const values=["亮度差 "+data.brightness_delta+"%","平均色差 "+data.color_delta+"%"];
      if (data.color_position) {
        const c=data.color_position;
        values.push(c.color+"色块中心 "+[c.before,c.after].map(v=>v.map(n=>Math.round(n)+"%").join(", ")).join(" → "));
      }
      metrics.textContent=values.join("　·　")+(data.flags?.length?"　"+data.flags.join("，"):"")+"。仅供看片参考。";
    }).catch(async e=>{
      if (!alive() || session.request!==req) return;
      if (e.status===409 && target.token===session.token) {
        await poll(true);
        if (!alive() || session.request!==req) return;
      }
      metrics.textContent=(e.name==="TypeError"?"本机连接中断。":e.message)+" 未取得剪接帧，可查看原片。";
      metrics.append(action("重新读取",()=>{
        if (!alive() || saving) return;
        current=null;
        return select(pair);
      },"cut-link"));
    });
  }
  // Without a selection, inspect the cut leading into the focused shot.
  const from=boardState.position>=0?boardState.position:Math.max(0,boardState.cursor-1);
  return select(pairs.find(p=>p.position===from) || pairs.at(-1));
}


function storyboardModel(p) {
  const messages = p.messages || [], progress = p.resume || p.production;
  const proposal = !progress && p.status === "awaiting";
  const version = p.versions?.find(v => p.active_version_job ? v.job === p.active_version_job : v.active);
  const job = proposal ? null : progress ? progress.job : version?.job;
  let rows, label, key, cuts = [];
  if (proposal) {
    const latest = messages.findLast(m => m.kind === "proposal");
    rows = p.shots?.length ? p.shots : latest?.payload?.shots;
    label = "待确认";
    key = "proposal/" + (latest?.id ?? p.updated ?? "");
  } else if (progress) {
    if (!job || !Number.isInteger(progress.total) || progress.total < 1) return null;
    // A retake may belong to a different proposal from the one in p.shots.
    const firstCut = !p.versions?.length && p.shots?.length === progress.total;
    rows = Array.from({length:progress.total}, (_, i) => firstCut ? p.shots[i] : null);
    label = p.resume ? "待续做" : "制作中";
    key = "job/" + job;
  } else {
    if (!job) return null;
    const film = messages.find(m => m.kind === "video" && m.payload?.job === job)?.payload;
    if (!film) return null;
    rows = film.shots;
    if (!rows && (version.mode === "preview" || film.selected_frame?.shot)) {
      rows = [{...film, index:film.selected_frame?.shot ?? 1}];
    }
    cuts = film.cuts || [];
    label = "第 " + version.number + " 版";
    key = "film/" + job;
  }
  if (!Array.isArray(rows) || !rows.length) return null;

  const takes = new Map(), frames = new Map();
  for (const m of messages) {
    const d = m.payload;
    if (!d) continue;
    if (proposal && m.kind === "proposal") frames.clear();
    if (job && m.kind === "shot_ready" && d.job === job) takes.set(d.index, m);
    if (m.kind !== "frame_candidate" || !d.image?.url || (!proposal && !progress)) continue;
    if (progress && (!job || d.job !== job)) continue;
    if (p.first_frames?.some(f => f.selected && f.shot === d.shot && f.version === d.version))
      frames.set(d.shot, m);
  }
  const current = noticeOfProgress(p)?.current;
  const shots = [];
  for (const [i, row] of rows.entries()) {
    const index = proposal || progress ? i + 1 : row?.index;
    if (!Number.isInteger(index) || index < 1 || (row?.job && row.job !== job)) continue;
    // Trial cuts reuse registered originals, including the original shot viewer.
    const take = takes.get(index) || (version?.rolling_cut && !proposal && !progress && row?.video?.id
      ? messages.find(m=>m.kind==="shot_ready" && m.payload?.video?.id===row.video.id && m.payload.index===index) : null);
    const shot = progress && take ? take.payload : row;
    const frame = take ? null : frames.get(index);
    const cut = cuts.find(c => c.shot === index);
    const seconds = Number.isFinite(cut?.timeline_start) && Number.isFinite(cut?.timeline_end)
      && cut.timeline_end > cut.timeline_start ? cut.timeline_end - cut.timeline_start : null;
    let status = proposal ? "待确认" : "已完成";
    if (progress) {
      status = take ? "已保存" : current === index ? label : "等待中";
      if (frame && current !== index) status = "首帧就绪";
    } else if (frame) status = "已选首帧";
    const direction = !progress && !proposal && version?.director_shots?.find(s=>s.index===index);
    shots.push({
      directorJob:direction?.token ? job : null, directorToken:direction?.token || "",
      index, title: (typeof shot === "string" ? shot : shot?.title) || "第 " + index + " 镜",
      action:direction?.action || shot?.action || "", start:shot?.start_state || "", end:shot?.end_state || "",
      image:shot?.first_frame?.url || frame?.payload.image.url || "",
      seconds, status, changed:!!(!proposal && !progress && version?.changed_indices?.includes(index)),
      mediaId:take?.payload.video?.url ? take.id : null, frameId:frame?.id ?? null,
    });
  }
  const canRetake = !proposal && !progress && version?.mode === "rough_cut" && version.active && p.status === "completed";
  return shots.length ? {key:p.id + "/" + key, label, shots, canRetake} : null;
}

// A second view of the current project. Keep the conversation DOM, players,
// draft and live status intact when switching between the two views.
let boardState = null;
// A pointer menu and the detail panel share the same version-bound commands.
function shotTools(state, position, onPin=false) {
  const items=[], shot=state.model.shots[position];
  if (!shot) return items;
  if (onPin && window.Handoff?.available(position+1))
    items.push(["镜头接续",()=>window.Handoff.open(position+1)]);
  if (!state.model.canRetake) return items;
  const job=project.continuity?.job;
  if (window.VECut && project.continuity?.token && job && state.model.key===project.id+"/film/"+job &&
      state.model.shots.length>1) {
    const left=Math.min(position+1,state.model.shots.length-1);
    if (state.model.shots[left-1].index===left && state.model.shots[left].index===left+1) {
      if (!onPin) {
        items.push(["滑移选段",()=>window.VECut.open(shot.index,"slip")]);
        if (project.versions?.some(v=>v.job!==job && v.mode==="rough_cut" && v.video_sha256))
          items.push(["跨版试排",()=>window.VECut.open(shot.index,"assembly")]);
      }
      items.push(["试剪 "+left+" → "+(left+1),()=>window.VECut.open(left)],
                 ["画面检查",()=>window.VECut.open(left,"visual")]);
    }
  }
  if (!onPin && window.VEBranches && shot.directorJob && shot.directorToken)
    items.push(["影像分支",()=>window.VEBranches.open(shot.directorJob,shot.index)]);
  return items;
}

let dismissShotMenu=null;
function shotMenu(e,state,pos,onPin) {
  if (state!==boardState || !canUseDesk()) return;
  const items=shotTools(state,pos,onPin);
  if (!items.length) return;
  e.preventDefault();e.stopPropagation();
  dismissShotMenu?.();
  const origin=e.currentTarget, rect=origin.getBoundingClientRect();
  const menu=node("div",undefined,"shot-tools-menu"), abort=new AbortController();
  menu.setAttribute("role","menu");
  const close=dismissShotMenu=()=>{
    abort.abort();menu.remove();dismissShotMenu=null;
  };
  for(const [text,run] of items){
    const b=action(text,()=>{
      close();
      if (state===boardState && canUseDesk()) return run();
    });
    b.setAttribute("role","menuitem");menu.append(b);
  }
  document.body.append(menu);
  const keyboard=!e.clientX && !e.clientY;
  menu.style.left=Math.max(8,Math.min(keyboard?rect.left:e.clientX,innerWidth-menu.offsetWidth-8))+"px";
  menu.style.top=Math.max(8,Math.min(keyboard?rect.bottom:e.clientY,innerHeight-menu.offsetHeight-8))+"px";
  const cfg={capture:true,signal:abort.signal};
  document.addEventListener("pointerdown",ev=>{if(!menu.contains(ev.target))close()},cfg);
  for(const event of ["resize","blur","wheel"])window.addEventListener(event,close,cfg);
  document.addEventListener("keydown",ev=>{
    if (ev.key==="Escape" || ev.key==="Tab"){
      ev.stopPropagation();ev.preventDefault();close();origin.focus({preventScroll:true});
    } else if (["ArrowDown","ArrowUp"].includes(ev.key)) {
      ev.preventDefault();ev.stopPropagation();
      const index=[...menu.children].indexOf(document.activeElement), n=menu.children.length;
      menu.children[(index+n+(ev.key==="ArrowUp"?-1:1))%n].focus();
    }
  },cfg);
  menu.firstElementChild.focus({preventScroll:true});
}

const spatial = (() => {
  const stage=el("plane"), rack=el("board-track"), scene=el("board-space"),
    links=el("shot-links"), detail=el("shot-info"), dock=el("info-dock");
  const W=242, pitch=305, cache=new Map();
  let H=296, pendingReveal=0;
  let pins=[];
  let pose=null, drag=null, preventClick=false, tick=0, nodes=[], paths=[], observer;
  const size=()=>({w:Math.max(1,stage.clientWidth),h:Math.max(1,stage.clientHeight)});
  const clamp=(x,a,b)=>Math.max(a,Math.min(b,x));
  const indexOfShot=t=>nodes.findIndex(c=>c===t || c.contains(t));
  const moved=(dx,dy)=>dx*dx+dy*dy>25;
  const visible=()=>!!pose && !!boardState && !el("storyboard").hidden;
  // Use the actual bound still, never the preferences for the next production.
  // Keep one height per board so links, centres and hit targets agree.
  function measure(state,img){
    if(!visible()||state!==boardState||drag||!img.naturalWidth||!img.naturalHeight)return;
    const height=clamp(Math.round(240*img.naturalHeight/img.naturalWidth)+68,203,296);
    if(height===H)return;
    H=pose.height=height;
    for(const card of nodes)card.style.height=H+"px";
    if(pose.auto)fit(pose.overview);
    else paint();
  }
  function clearReveal(){if(pendingReveal){clearTimeout(pendingReveal);pendingReveal=0}}
  function area(){
    const {w,h}=size();
    return {w,h:Math.max(12,h-(dock.hidden?0:dock.offsetHeight+16))};
  }
  function edge(a,b){
    const dx=b.x-a.x,dy=b.y-a.y;
    const horizontal=Math.abs(dx)*H>=Math.abs(dy)*W,dir=horizontal?Math.sign(dx)||1:Math.sign(dy)||1;
    const x=horizontal?dir*W/2:0,y=horizontal?0:dir*H/2;
    const x1=a.x+W/2+x,y1=a.y+H/2+y,x2=b.x+W/2-x,y2=b.y+H/2-y;
    const bend=clamp(Math.abs(horizontal?x2-x1:y2-y1)*.52,22,162)*dir;
    const mx=horizontal?bend:0, my=horizontal?0:bend;
    return 'M'+x1+' '+y1+' C'+(x1+mx)+' '+(y1+my)+' '+(x2-mx)+' '+(y2-my)+' '+x2+' '+y2;
  }
  function paint(){
    if(!visible())return;
    const {x,y,z,points}=pose;
    scene.style.transform='translate3d('+x+'px,'+y+'px,0) scale('+z+')';
    const dots=z<.55?44*z:22*z;
    stage.style.backgroundSize=dots+'px '+dots+'px';
    stage.style.backgroundPosition=x+'px '+y+'px';
    nodes.forEach((c,i)=>{c.style.left=points[i].x+'px';c.style.top=points[i].y+'px'});
    paths.forEach((p,i)=>{
      p.setAttribute('d',edge(points[i],points[i+1]));
      const pin=pins[i];
      if(pin){
        const cx=(points[i].x+points[i+1].x+W)/2,cy=(points[i].y+points[i+1].y+H)/2;
        pin.style.left=cx+"px";pin.style.top=cy+"px";
        pin.hidden=z<.5 || points.some(a=>cx>a.x-10 && cx<a.x+W+10 && cy>a.y-10 && cy<a.y+H+10);
      }
      const chosen=boardState.position;
      p.setAttribute("class",chosen===i||chosen===i+1?"lit":"");
    });
    el("mag").textContent=Math.round(z*100)+'%';
    el("zoom-out").disabled=z<=.15;
    el("zoom-in").disabled=z>=2.5;
  }
  function frame(){
    if(!window.requestAnimationFrame) return paint();
    if(!tick) tick=window.requestAnimationFrame(()=>{tick=0;paint()});
  }
  // Preserve legibility on a small viewport. The explicit "fit all" button
  // can still show every node together, regardless of the current zoom.
  function fit(overview=true){
    if(!visible()||drag)return;
    const {w,h}=area(),ps=pose.points;
    const x0=Math.min(...ps.map(p=>p.x)),y0=Math.min(...ps.map(p=>p.y));
    const rw=Math.max(...ps.map(p=>p.x))+W-x0,rh=Math.max(...ps.map(p=>p.y))+H-y0;
    const scale=overview?0:Math.min(.85,(h-28)/H,(w-28)/W);
    const z=clamp(Math.max(scale,Math.min((w-52)/rw,(h-50)/rh)),.15,1.12);
    Object.assign(pose,{z,x:(w-rw*z)/2-x0*z,y:(h-rh*z)/2-y0*z,auto:true,overview});
    if(!overview && rw*z>w-25) {
      const point=ps[boardState.cursor] || ps[0];
      pose.x=clamp(w/2-(point.x+W/2)*z,w-14-(x0+rw)*z,14-x0*z);
    }
    paint();
  }
  function reset(){
    if(!visible()||drag)return;
    pose.points=nodes.map((c,i)=>({x:pitch*i,y:0}));
    fit(false);
  }
  function zoom(factor,x,y){
    if(!visible()||drag)return;
    clearReveal();
    const s=area();
    x=x??s.w/2; y=y??s.h/2;
    const next=clamp(pose.z*factor,.15,2.5),q=next/pose.z;
    Object.assign(pose,{x:x+(pose.x-x)*q,y:y+(pose.y-y)*q,z:next,auto:false});
    paint();
  }
  function reveal(i){
    if(!visible()||!pose.points[i])return;
    const {w,h}=area(), p=pose.points[i],z=pose.z;
    const inset=(coord,long,room)=>long+24>=room ? (room-long)/2-coord : clamp(coord,12,room-12-long)-coord;
    const dx=inset(pose.x+p.x*z,W*z,w),dy=inset(pose.y+p.y*z,H*z,h);
    if(dx||dy){pose.x+=dx;pose.y+=dy}
    paint();
  }
  function reflect(i,focus=false){
    clearReveal();
    boardState.position=i;
    const on=i>=0;
    dock.hidden=detail.hidden=!on;
    if(!on){ detail.replaceChildren();el('board-note').textContent=''; }
    nodes.forEach((c,j)=>{
      c.tabIndex=j===(on?i:boardState.cursor)?0:-1;
      c.setAttribute('aria-pressed',String(j===i));
      c.setAttribute('aria-expanded',String(j===i));
    });
    el('board-position').textContent=on?(i+1)+' / '+nodes.length:'– / '+nodes.length;
    el('board-back').disabled=boardState.cursor===0;
    el('board-next').disabled=boardState.cursor===nodes.length-1;
    if(focus)nodes[boardState.cursor]?.focus({preventScroll:true});
    paint();
  }
  function close(focus=false){
    if(!visible()||boardState.position<0)return false;
    reflect(-1,focus);
    return true;
  }
  function show(i,focus=false,scroll=true){
    if(!visible()||!nodes[i])return;
    boardState.cursor=i;
    reflect(i,focus);
    if(scroll) {
      dock.scrollTop=0;
      // Preserve zoom and pointer position. Pan only enough to uncover this shot.
      reveal(i);
    }
  }
  function activate(i,e){
    if(!visible()||!canUseDesk()||!nodes[i]||drag)return;
    if(preventClick && e?.detail!==0){preventClick=false;return}
    if(e?.detail===2 && nodes[i].dataset.watch)return;
    if(boardState.position===i)close(true);
    else if(e?.detail===1 && nodes[i].dataset.watch){
      // Opening the dock must not jump the thumbnail out from under a double-click.
      selectShot(i,true,false);
      dock.scrollTop=0;
      const owner=boardState;
      pendingReveal=setTimeout(()=>{
        pendingReveal=0;
        if(!visible()||owner!==boardState||owner.position!==i||drag||document.querySelector("dialog[open]"))return;
        reveal(i);
      },420);
    }
    else selectShot(i,true);
  }
  function watch(i,e){
    if(!visible()||!canUseDesk()||!nodes[i]?.dataset.watch||drag||preventClick||
      e?.ctrlKey||e?.metaKey||e?.altKey||e?.shiftKey||e?.target?.closest?.(".sm-card-more,.creator-handle")||
      document.querySelector("dialog[open]"))return;
    const state=boardState,shot=state.model.shots[i],model=storyboardModel(project);
    if(model?.key!==state.model.key||model.shots[i]?.index!==shot.index)return;
    clearReveal();
    if(state.position!==i)selectShot(i,true,false);
    const v=project.versions?.find(row=>model.key===project.id+"/film/"+row.job);
    if(v&&window.ShotReview?.label?.(v.job))return window.ShotReview.open(v.job,shot.index,nodes[i]);
    if(shot.mediaId!=null && model.shots[i].mediaId===shot.mediaId)return openViewer("shot",shot.mediaId);
    if(shot.frameId!=null && model.shots[i].frameId===shot.frameId)return openViewer("frame",shot.frameId);
    if(v&&viewerItems(project).film.some(row=>row.version?.job===v.job))
      openViewer("film",v.job,null,"",false,shot.index);
  }
  function step(by,focus){
    if(!visible()||!canUseDesk()||drag)return;
    const idx=clamp(boardState.cursor+by,0,nodes.length-1);
    if(boardState.position<0){boardState.cursor=idx;reflect(-1,true);reveal(idx)}
    else selectShot(idx,focus);
  }
  function cancel(e,undo=false){
    if(!drag||e&&e.pointerId!==drag.id)return;
    const d=drag;drag=null;
    if(undo){
      if(d.index>=0) Object.assign(pose.points[d.index],d.start);
      else Object.assign(pose,d.start);
      pose.auto=d.auto;paint();
    }
    preventClick=d.moving||undo;
    stage.removeAttribute("data-moving");
    if(d.index>=0)nodes[d.index].removeAttribute("data-drag");
    if(d.owner.hasPointerCapture?.(d.id))d.owner.releasePointerCapture(d.id);
    if(!undo&&!d.moving&&d.index<0)close();
  }
  function move(e){
    if(!drag||e.pointerId!==drag.id)return;
    const d=drag,dx=e.clientX-d.cx,dy=e.clientY-d.cy;
    if(!d.moving&&!moved(dx,dy))return;
    if(!d.moving){
      d.moving=true;
      stage.setAttribute('data-moving','');
      if(d.index>=0)nodes[d.index].setAttribute('data-drag','');
    }
    pose.auto=false;
    const target=d.index>=0?pose.points[d.index]:pose,k=d.index>=0?pose.z:1;
    target.x=d.start.x+dx/k;target.y=d.start.y+dy/k;
    frame();
  }
  stage.onpointerdown=e=>{
    if(!visible()||drag||e.button!==0||e.isPrimary===false)return;
    clearReveal();
    const index=indexOfShot(e.target),owner=nodes[index]||stage;
    const p=index<0?pose:pose.points[index];
    preventClick=false;
    drag={id:e.pointerId,owner,index,cx:e.clientX,cy:e.clientY,auto:pose.auto,start:{x:p.x,y:p.y},moving:false};
    try {owner.setPointerCapture?.(e.pointerId)}
    catch {cancel(e,true)}
  };
  stage.onpointermove=move;
  stage.onpointerup=e=>{if(drag?.id===e.pointerId){move(e);cancel(e)}};
  stage.onpointercancel=e=>cancel(e,true);
  stage.onlostpointercapture=e=>cancel(e,true);
  window.addEventListener("blur",()=>cancel(null,true));
  stage.ondragstart=e=>{if(!e.target.closest?.(".creator-handle"))e.preventDefault()};
  stage.addEventListener("wheel",e=>{
    if(!visible()||e.altKey||e.metaKey||e.ctrlKey)return;
    e.preventDefault();
    const r=stage.getBoundingClientRect();
    const d=e.deltaY*(e.deltaMode===1?15:e.deltaMode===2?r.height:1);
    zoom(Math.exp(-clamp(d,-220,220)*.00155),e.clientX-r.left,e.clientY-r.top);
  },{passive:false});
  el("zoom-in").onclick=()=>zoom(1.2);
  el("zoom-out").onclick=()=>zoom(1/1.2);
  el("mag").onclick=()=>{if(pose)zoom(1/pose.z)};
  el("frame-all").onclick=()=>fit(true);
  el("arrange").onclick=reset;
  el("detail-close").onclick=()=>close(true);
  function unmount(){
    clearReveal();
    window.SceneMenu?.unmount();
    cancel(null,true);preventClick=false;
    dock.hidden=detail.hidden=true;
    dismissShotMenu?.();pins=[];el("splice-pins")?.replaceChildren();
    links.replaceChildren();nodes=[];paths=[];pose=null;
  }
  function mount(state,keep,position){
    clearReveal();
    cancel(null,true);
    preventClick=false;
    nodes=Array.from(rack.children);
    // Coordinates are local to this signed-in user's project and version.
    // No user data is persisted by this view or sent to the job queue.
    const key=JSON.stringify([user,project.id,state.model.key,state.model.shots.map(s=>s.index)]);
    pose=cache.get(key);
    if(!pose){
      pose={x:0,y:0,z:1,auto:true,overview:false,points:nodes.map((_,i)=>({x:i*pitch,y:0}))};
      cache.set(key,pose);
      if(cache.size>20)cache.delete(cache.keys().next().value);
    }
    H=pose.height||296;
    for(const card of nodes)card.style.height=H+"px";
    paths=nodes.slice(1).map(()=>document.createElementNS?.("http://www.w3.org/2000/svg","path") || document.createElement("path"));
    links.replaceChildren(...paths);
    dismissShotMenu?.();
    pins=paths.map((path,i)=>{
      const link=window.Handoff?.available(i+1) && window.Handoff.link(i+1);
      const cut=shotTools(state,i,true).some(([name])=>name.startsWith("试剪 "));
      if (!link && !cut) return null;
      const open=()=>{if(state===boardState && canUseDesk()) {
        if(link) window.Handoff.open(i+1);
        else window.VECut.open(i+1);
      }};
      const pin=node("button",undefined,"splice-pin");
      pin.type="button";
      pin.title="试剪第 "+(i+1)+"、"+(i+2)+" 镜 · 右键检查画面";
      if(link){
        pin.dataset.mode=path.dataset.mode=link.review?"review":link.mode;
        pin.title="第 "+(i+1)+" → "+(i+2)+" 镜 · "+link.label+(link.review?" · "+link.review:"")+" · 右键查看更多";
        pin.append(node("span",link.review?"待复查":link.label,"join-tag"));
      }else pin.append(glyph("scissors"));
      pin.setAttribute("aria-label",pin.title);
      path.style.pointerEvents="stroke";path.style.cursor="pointer";
      for(const target of [pin,path]){
        target.onpointerdown=e=>e.stopPropagation();
        target.onclick=open;
        target.oncontextmenu=e=>shotMenu(e,state,i,true);
      }
      return pin;
    });
    el("splice-pins")?.replaceChildren(...pins.filter(Boolean));
    state.cursor=keep?clamp(state.cursor||0,0,nodes.length-1):Math.max(0,state.model.shots.findIndex(s=>s.changed));
    if(position<0)reflect(-1);
    if(pose.auto)fit(pose.overview);else paint();
    if(!observer){
      // Expanding the shot inspector changes the available space. Do not
      // resize the stage or its neighbours in the same observation cycle.
      let resizePending=false;
      observer=new ResizeObserver(()=>{
        if(resizePending||!visible()||drag)return;
        resizePending=true;
        const owner=boardState;
        requestAnimationFrame(()=>{
          resizePending=false;
          if(!visible()||drag||boardState!==owner||!pose)return;
          if(pose.auto) fit(pose.overview);
          else if(owner.position>=0) reveal(owner.position);
          else paint();
        });
      });
      observer.observe(stage);
    }
    window.SceneMenu?.mount(state,pins);
  }
  return {unmount,mount,step,activate,show,close,watch,measure,
    sceneLayout:()=>pose,scenePaint:frame,sceneCancel:()=>cancel(null,true),
    escape:()=>{
    if(drag){cancel(null,true);return true}
    return close(true);
  }};
})();
function hideBoard() {
  if (!boardState) return;
  if (continuityPanel) dismissDesk();
  const {scrollTop, follow} = boardState;
  spatial.unmount();
  boardState = null;
  el("shell").classList.toggle("on-board",false);
  el("switch-board").setAttribute("aria-pressed","false");
  el("switch-label").textContent = "分镜画布";
  el("storyboard").hidden = true;
  el("board-track").replaceChildren();
  el("board-note").textContent = "";
  el("shot-info").replaceChildren();
  el("board-caption").textContent = el("board-position").textContent = "";
  followNewest = follow;
  pane.scrollTop = follow ? pane.scrollHeight : scrollTop;
}
function toggleBoard() {
  if (boardState) return hideBoard();
  if (!canUseDesk() || el("switch-board").hidden) return;
  const model = storyboardModel(project);
  if (!model) return;
  boardState = {scrollTop:pane.scrollTop, follow:followNewest};
  for (const player of el("messages").querySelectorAll("video")) player.pause();
  el("shell").classList.toggle("on-board",true);
  el("storyboard").hidden = false;
  el("switch-label").textContent = "返回对话";
  el("switch-board").setAttribute("aria-pressed","true");
  renderBoard(model);
}
function updateBoard(p) {
  const model = storyboardModel(p);
  el("switch-board").hidden = !model;
  if (!boardState) return;
  if (!model) return hideBoard();
  renderBoard(model);
}
function stepShot(by,focus=false) {
  if (!boardState || !canUseDesk()) return;
  spatial.step(by,focus);
}
function renderBoard(model) {
  const editStory=el("edit-story");
  if(editStory)editStory.hidden=!project.draft_token || !window.DraftEditor;
  if (continuityPanel && (model.key!==continuityPanel.key || project.continuity?.token!==continuityPanel.token))
    dismissDesk();
  el("continuity").hidden=!project.continuity?.token || !continuityPairs(model).length;
  const signature = JSON.stringify([model,project.handoffs]);
  if (boardState.signature === signature) return;
  const track = el("board-track");
  const keep = boardState.model?.key === model.key;
  const selected = keep ? boardState.model.shots[boardState.position] : null;
  const position = selected ? model.shots.findIndex(s=>s.index===selected.index) : -1;
  const active = document.activeElement;
  const refocus = !!active && track.contains(active);
  const detailFocus = active && el("shot-info").contains(active) ? active.textContent : "";
  const prior=boardState.model;
  const state = boardState = {...boardState, signature, model};
  const version=project.versions?.find(v=>model.key===project.id+"/film/"+v.job);
  const review=version && window.ShotReview?.label?.(version.job);
  const film=version && !review && viewerItems(project).film.some(item=>item.version?.job===version.job);
  const probe=model.shots.findIndex(s=>s.image);
  el("board-caption").textContent = model.label+"  ·  "+model.shots.length+" 镜  ·  AI 生成";
  const cards = model.shots.map((s,i)=>{
    const card = node("button",undefined,"shot-card");
    card.type = "button";
    card.dataset.shot=String(s.index);
    const watch=review || (s.mediaId!=null?"看源片":s.frameId!=null?"看首帧":film?"看成片":"");
    if(watch){
      card.dataset.watch=watch;
      card.setAttribute("aria-description","双击或按 Shift + Enter "+watch);
      card.ondblclick=e=>{if(state===boardState)spatial.watch(i,e)};
      card.onkeydown=e=>{
        if(state!==boardState||e.isComposing||!e.shiftKey||e.key!=="Enter"||e.ctrlKey||e.metaKey||e.altKey)return;
        e.preventDefault();
        if(!e.repeat)spatial.watch(i);
      };
    }
    if(s.status==="制作中")card.dataset.rendering="true";
    if(s.status==="已完成"||s.status==="已保存"){
      card.dataset.ready="true";
      if(keep && prior.shots.some(p=>p.index===s.index && p.status==="制作中"))card.dataset.arrived="true";
    }
    card.setAttribute("aria-label","第 "+s.index+" 镜，"+s.title+"，"+s.status+(s.changed?"，本版改动":""));
    card.setAttribute("aria-controls","shot-info");
    card.onclick = e => { if (state===boardState) spatial.activate(i,e); };
    card.oncontextmenu = e=>shotMenu(e,state,i,false);
    const top = node("span",undefined,"shot-meta");
    top.append(node("b",String(s.index).padStart(2,"0")),
      node("span",s.changed ? "本版改动" : s.status, s.changed ? "changed" : ""));
    const thumb = node("span",undefined,"shot-thumb");
    if(watch)thumb.dataset.watch=watch;
    thumb.append(glyph("clap"));
    if (s.image) {
      const img=node("img");
      img.alt="";
      img.draggable=false;
      img.loading="lazy";
      if(i===probe)img.onload=()=>spatial.measure(state,img);
      img.onerror=()=>img.remove();
      img.src=s.image;
      thumb.append(img);
    }
    if (s.seconds != null)
      thumb.append(node("span",String(Number(s.seconds.toFixed(2)))+" s","shot-time"));
    card.append(top,thumb,node("strong",s.title));
    card.title=s.title+(watch?" · 双击"+watch:"");
    return card;
  });
  track.replaceChildren(...cards);
  spatial.mount(state,keep,position);
  if (position>=0) selectShot(position,refocus,false);
  else if (refocus) cards[state.cursor].focus({preventScroll:true});
  if (detailFocus) {
    const actions = Array.from(el("shot-info").querySelectorAll("button"));
    const control = actions.find(b => b.textContent === detailFocus) || actions.at(-1);
    control?.focus({preventScroll:true});
  }
}
function selectShot(position,focus=false,scroll=true) {
  const state = boardState;
  const shot = state?.model.shots[position];
  if (!shot) return;
  const panel = el("shot-info"), detail = node("div",undefined,"shot-copy");
  detail.append(node("h3","第 "+shot.index+" 镜 · "+shot.title));
  if (shot.action && shot.action !== shot.title) detail.append(node("p",shot.action));
  if (shot.start || shot.end) {
    const ends=node("details");
    ends.append(node("summary","起止画面"),
      node("p",[shot.start && "开场　"+shot.start, shot.end && "收尾　"+shot.end].filter(Boolean).join("　→　"),"muted"));
    detail.append(ends);
  }
  const controls = node("div",undefined,"shot-actions");
  const valid = () => state===boardState && state.position===position && canUseDesk()
    && storyboardModel(project)?.key===state.model.key;
  if (shot.mediaId != null || shot.frameId != null) {
    controls.append(action(shot.mediaId != null ? "看源片" : "看首帧",()=>{
      if (valid()) openViewer(shot.mediaId != null ? "shot" : "frame",shot.mediaId ?? shot.frameId);
    }));
  }
  const version=project.versions?.find(v=>state.model.key===project.id+"/film/"+v.job);
  const job=version?.job || null;
  const label=job && window.ShotReview?.label?.(job);
  const compare=shot.changed && label==="单镜对照";
  if(label) {
    const review=action(label,()=>{
      if(!valid())return;
      review.focus({preventScroll:true});
      window.ShotReview.open(job,shot.index,el("board-track").children[position]);
    },compare?"primary":"reply-option");
    controls.append(review);
  }
  if (shot.directorJob) {
    const edit = action("修改此镜",()=>{
      if (!valid()) return;
      const current = storyboardModel(project)?.shots[position];
      if (current?.directorJob !== shot.directorJob || current.directorToken !== shot.directorToken) return;
      openViewer("film",shot.directorJob,shot.index);
    },compare?"reply-option":"primary");
    edit.title = "在原版对应镜头上打开分镜修改";
    controls.append(edit);
  } else if (state.model.canRetake) {
    const retake = action("写重拍要求",()=>{
      if (!valid() || !canWrite()) return;
      const input = el("prompt");
      if (input.value.trim()) {
        el("board-note").textContent = "已保留草稿。请先处理草稿，或选择「引用到对话」。";
        input.focus();
        return;
      }
      input.value = "只重拍第"+shot.index+"镜，";
      hideBoard();
      input.focus();
    });
    retake.title="在空白草稿中写入重拍开头，补充要求后再发送";
    controls.append(retake);
  }
  const insert = action("引用到对话",()=>{
    if (!valid()) return;
    if (window.Creator) return window.Creator.quote(shot);
    const input = el("prompt");
    const text = "第"+shot.index+"镜，";
    if (input.value.length + text.length > input.maxLength) {
      el("board-note").textContent = "输入已达到长度上限，请先缩短草稿再引用镜头。";
      return;
    }
    input.setRangeText(text,input.selectionEnd,input.selectionEnd,"end");
    hideBoard();
    input.focus();
  },shot.directorJob ? "reply-option" : "primary");
  insert.title="仅在草稿中插入镜号";
  const extras=[];
  if(controls.childElementCount)extras.push(insert);
  else controls.append(insert);
  for(const [text,run] of shotTools(state,position))
    extras.push(action(text,()=>{ if(valid()) return run(); }));
  if (window.Creator) {
    extras.push(action("逐项校对与预演",()=>{if(valid()) window.Creator.open(shot.index);}));
    window.Creator.dependencies(detail,shot.index,job,true);
  }
  if(extras.length && window.SceneMenu?.overflow)controls.append(window.SceneMenu.overflow(shot,extras));
  else controls.append(...extras);
  panel.replaceChildren(detail,controls);
  el("board-note").textContent = "";
  spatial.show(position,focus,scroll);
}


function updateWorkbench(p) {
  const empty = !p.messages.length && !busyStates.has(p.status) && !p.resume && p.status!=="discussion_failed" && p.status!=="failed";
  el("shell").classList.toggle("is-home", empty);
  el("empty").hidden = el("starters").hidden = !empty;
  if (empty) drawSignal();
  const ready = p.messages.some(m=>m.kind==="shot_ready" || m.kind==="video" || m.kind==="saved_video");
  el("direct").hidden = !ready || !p.versions?.some(v => v.director_shots?.length &&
    p.messages.some(m => (m.kind === "video" || m.kind === "saved_video") && m.payload?.job === v.job && m.payload.video?.url));
  el("watch").hidden = !ready;
  el("gallery").hidden = !p.messages.some(m=>["reference","saved_reference","frame_candidate"].includes(m.kind));
  el("export-open").hidden = !(p.versions?.length || p.messages.some(m=>m.kind==="export"));
  el("aspect-label").textContent=p.preferences?.effective?.aspect_ratio || "画幅";
  el("sound-label").textContent=p.preferences?.effective?.sound || "声音";
  veRefresh(p);
  el("prompt").placeholder = empty ? "描述一个故事、镜头或动作…" : "继续对话，或描述你想改动的镜头…";
  updateBoard(p);
  drawTakes(p);
  updateViewer();
}
function quickActions() {
  const root = desk("快捷操作","palette");
  if (!root) return;
  const options = [
    ["plus","新建项目","Ctrl I",()=>el("new-project").click()],
    ["search","搜索项目","",()=>{nav(true); if(el("search").hidden) searchProjects(); else el("search").focus();}],
    ["imagePlus","添加参考图","",()=>el("attach").click(),el("attach").disabled],
    ["spark","创作助手","",()=>veOpen()],
    ["sliders","创作偏好","",()=>openPreferences()],
    ["gear","外观设置","",()=>window.VEAppearance?.open()],
    ["image","首帧与参考图","",()=>openViewer("frame"),el("gallery").hidden],
    ["spark","分镜修改","",directorEntry,el("direct").hidden],
    ["board",boardState?"返回创作对话":"分镜画布","",toggleBoard,el("switch-board").hidden],
    ["film","看片与版本","",()=>openViewer(),el("watch").hidden],
    ["export","导出与发布","",()=>openExports(),el("export-open").hidden],
    ["shield","协议、地区与举报","",()=>showTerms(true)],
  ];
  for (const [icon,label,key,fn,hidden] of options) {
    if (hidden) continue;
    const b = action("",()=>{dismissDesk(); return fn();},"command");
    b.append(glyph(icon),node("span",label),node("kbd",key));
    root.append(b);
  }
  root.append(node("p","Ctrl K 快捷操作　·　Enter 发送　·　Shift Enter 换行","muted"));
}
function viewAsset(btn, kind, id) {
  if (btn.dataset) { btn.dataset.assetKind=kind; btn.dataset.assetId=id; }
  btn.addEventListener("click",()=>openViewer(kind,id));
  btn.addEventListener("contextmenu",e=>{
    if (!canUseDesk()) return;
    e.preventDefault();
    const root=desk("素材操作","asset");
    root.append(action("打开查看器",()=>{dismissDesk(); openViewer(kind,id);}));
    const item=viewerItems(project)[kind]?.find(item=>item.id===id || item.aliases?.includes(id));
    if (kind==="film" && item?.version?.director_shots?.length)
      root.append(action("分镜修改",()=>{dismissDesk(); openViewer(kind,id,0);}));
    const compare = kind==="frame" ? viewerItems(project).frame.some(v => v.id!==id && v.data.shot===item?.data.shot)
      : kind==="film" && item?.version?.source_job;
    if (compare) root.append(action(kind==="frame"?"对比首帧":"对照来源",()=>{
      dismissDesk(); openViewer(kind,id,null,"",true);
    }));
    const file=item?.video || item?.image;
    if (file) root.append(fileLink(file,"下载原文件",true));
    else root.append(node("p","素材缺失，请检查本地项目。"));
  });
}
function assetPreview(img,kind,id) {
  const btn=node("button",undefined,"picture-button");
  btn.type="button";
  btn.setAttribute("aria-label","放大查看"+img.alt);
  btn.append(img);
  viewAsset(btn,kind,id);
  return btn;
}
function wireWorkbench() {
  for (const e of document.querySelectorAll("[data-icon]")) e.append(glyph(e.dataset.icon));
  for (const e of document.querySelectorAll("[data-dismiss]")) e.onclick=()=>e.closest("dialog").close();
  for (const e of document.querySelectorAll("[data-outline]")) e.onclick=()=>{
    const field=el("prompt");
    const sample = {story:"我想拍一个关于",shots:"请把这个故事拆成分镜：",frame:"我想要这样的开场画面："}[e.dataset.outline];
    if (field.value.length+sample.length<=field.maxLength) {
      field.setRangeText(sample,field.selectionEnd,field.selectionEnd,"end");
      field.dispatchEvent(new Event("input",{bubbles:true}));
    }
    field.focus();
  };
  el("desk").addEventListener("close",()=>{ if (!el("desk").open) dismissDesk(); });
  el("software").onclick=()=>el("software-dialog").showModal();
  el("software-mobile").onclick=()=>{nav(false);el("software-dialog").showModal();};
  el("release-choice").addEventListener("change",()=>el("software-dialog").close());
  el("collapse").onclick=()=>{nav(false);el("shell").classList.toggle("compact",true);el("menu-button").focus();};
  el("search-toggle").onclick=searchProjects;
  el("search").oninput=()=>drawList(sidebarItems);
  el("search").onkeydown=e=>{if (e.key==="Escape") {e.stopPropagation();searchProjects();el("search-toggle").focus();}};
  el("palette-open").onclick=quickActions;
  el("direct").onclick=directorEntry;
  el("quick-new").onclick=()=>el("new-project").click();
  el("switch-board").onclick=toggleBoard;
  el("continuity").onclick=openContinuity;
  if(el("edit-story")) el("edit-story").onclick=()=>editStoryboard().catch(e=>error(e.message));
  el("board-back").onclick=()=>stepShot(-1);
  el("board-next").onclick=()=>stepShot(1);
  const input=el("prompt");
  input.onfocus=()=>el("composer").classList.toggle("writing",true);
  el("composer").addEventListener("focusout",e=>{
    if (!e.relatedTarget || !el("composer").contains(e.relatedTarget))
      el("composer").classList.toggle("writing",false);
  });
  el("board-track").onkeydown=e=>{
    if (e.altKey || e.ctrlKey || e.metaKey || !["ArrowLeft","ArrowRight"].includes(e.key)) return;
    e.preventDefault();
    stepShot(e.key==="ArrowRight" ? 1 : -1,true);
  };
  el("gallery").onclick=()=>openViewer("frame");
  el("watch").onclick=()=>openViewer("film");
  el("export-open").onclick=()=>openExports();
  el("aspect").onclick=()=>openPreferences("aspect_ratio");
  el("sound").onclick=()=>openPreferences("sound");
  el("preferences-open").onclick=()=>openPreferences();
  el("ve-assist").onclick=()=>veOpen();
  el("ve-models").onclick=()=>veOpen("params",null,null,"models");
  el("desk").addEventListener("cancel", veGuardClose);
  el("desk").querySelector("[data-dismiss]")?.addEventListener("click",veGuardClose,true);
  el("selfcheck-link").onclick=e=>{
    e.preventDefault();
    if (!canUseDesk() || !el("selfcheck-preview").dataset.src) return;
    const modal=el("selfcheck-preview");
    modal.hidden=false;
    modal.showModal();
    modal.querySelector("video").src=modal.dataset.src;
    modal.onclose=()=>releaseMedia(modal);
  };
  new ResizeObserver(drawSignal).observe(el("wave"));
  const tip=el("tip");
  function hideTip() { tip.hidden=true; }
  function labelTool(e) {
    const b=e.target.closest?.(".tool, .viewer-icon, #send, .local-status");
    if (!b || b.disabled) return hideTip();
    const layer=b.closest("dialog")||document.body;
    if (tip.parentElement!==layer) layer.append(tip);
    tip.textContent=b.getAttribute("aria-label");
    tip.hidden=false;
    const r=b.getBoundingClientRect(), parent=b.closest("dialog");
    const origin=parent?.getBoundingClientRect();
    const left=(origin?.left || 0)+6, right=(origin?.right || innerWidth)-6;
    const x=Math.max(left,Math.min(right-tip.offsetWidth,r.left+(r.width-tip.offsetWidth)/2));
    const y=r.bottom+9+tip.offsetHeight<(origin?.bottom || innerHeight)?r.bottom+9:r.top-tip.offsetHeight-9;
    tip.style.left=(x-(origin?.left||0)+(parent?.scrollLeft||0))+"px";
    tip.style.top=(y-(origin?.top||0)+(parent?.scrollTop||0))+"px";
  }
  document.addEventListener("pointerover",labelTool);
  document.addEventListener("focusin",labelTool);
  for (const name of ["focusout","pointerout","pointerdown","scroll","keydown"]) document.addEventListener(name,hideTip,true);
  document.addEventListener("keydown",e=>{
    if (e.isComposing || e.repeat || e.altKey || e.shiftKey || document.querySelector("dialog[open]")) return;
    if (e.key==="Escape") {
      if (!el("scrim").hidden) {nav(false);el("menu-button").focus();}
      else if (boardState) {if (!spatial.escape()) {hideBoard();el("switch-board").focus();}}
      else if (document.activeElement===el("prompt")) el("prompt").blur();
      return;
    }
    if (!canUseDesk() || !(e.ctrlKey||e.metaKey)) return;
    if (e.code==="KeyK") {e.preventDefault();quickActions();}
    if (e.code==="KeyI") {e.preventDefault();el("new-project").click();}
  });
}

// The collection is a view of existing messages. Opening or browsing never submits a command.
// Use the actual edit for each cut. Never infer timecodes from the shot number.
function filmCut(data, index) {
  return data.cuts?.find(c => c.shot === index && Number.isFinite(c.timeline_start) &&
    c.timeline_start >= 0 && Number.isFinite(c.timeline_end) && c.timeline_end > c.timeline_start);
}
function peerTime(film, source, time) {
  const a = film.cuts?.find(c => c.timeline_start <= time && time < c.timeline_end);
  const b = a && filmCut(source, a.shot);
  if (!b || !filmCut(film, a.shot)) return null;
  return b.timeline_start + (time - a.timeline_start) / (a.timeline_end - a.timeline_start) *
    (b.timeline_end - b.timeline_start);
}
function changeSummary(v, versions) {
  if (v?.rolling_cut) {
    const from=versions.find(other=>other.job===v.source_job);
    return (from ? "源自第 "+from.number+" 版 · " : "")+"试剪 · "+v.change_note;
  }
  if (!v?.targeted_retake && !v?.changed_indices?.length) return "";
  const from = versions.find(other => other.job === v.source_job);
  const origin = from ? "源自第 " + from.number + " 版" : "来源版本未知";
  if (v.auto_edit) return origin + " · 用原素材自动重剪第 " + v.changed_indices.join("、") + " 镜";
  const range = v.changed_indices?.length ? "重拍第 " + v.changed_indices.join("、") + " 镜" : "重拍镜号未知";
  return origin + " · " + range + (v.change_note ? "　修改要求「" + v.change_note + "」" : "");
}
function directorEntry() {
  if (!canUseDesk()) return;
  const films = viewerItems(project).film.map(it => it.version).filter(v => v?.director_shots?.length);
  const v = films?.find(v => v.active) || films?.at(-1);
  if (v) openViewer("film", v.job, 0, el("prompt").value);
}
const shotDrafts = new Map();

const viewerKinds = {film:"成片", frame:"首帧", shot:"源片", reference:"参考图"};
function viewerItems(p) {
  const groups = {film:[], frame:[], shot:[], reference:[]};
  const versions = new Map((p.versions || []).map(v => [v.job, v]));
  const selected = new Set((p.first_frames || []).filter(f => f.selected).map(f => f.shot + "/" + f.version));
  const seen = new Map();
  function reused(file, item) {
    const key = item.version && item.video ? "film:" + item.version.job : file.url;
    const first = seen.get(key);
    if (first) { first.aliases.push(item.id); return true; }
    item.aliases = [];
    seen.set(key, item);
    return false;
  }
  for (const {id, kind, payload:d} of p.messages) {
    if (!d) continue;
    const version = versions.get(d.job);
    const item = {id, data:d, version, image:d.cover || d.first_frame, video:d.video};
    if ((kind === "video" || kind === "saved_video") && d.video?.url) {
      if (reused(d.video,item)) continue;
      item.label = version ? "第 " + version.number + " 版" : (d.title || "成片");
      item.active = !!version?.active;
      item.detail = version?.changed_indices?.length
        ? "改动第 " + version.changed_indices.join("、") + " 镜" : (d.shots ? d.shots.length + " 镜" : "单镜预览");
      groups.film.push(item);
    } else if (kind === "shot_ready" && d.video?.url) {
      item.label = "第 " + d.index + " 镜";
      item.detail = (version ? "第 " + version.number + " 版 · " : "") + (d.title || "源片");
      groups.shot.push(item);
    } else if (kind === "frame_candidate" && d.image?.url) {
      groups.frame.push({...item, image:d.image, label:"第 " + d.shot + " 镜 · V" + d.version,
        active:selected.has(d.shot + "/" + d.version),
        detail:d.source?.version ? "来自第 " + (d.source.shot || d.shot) + " 镜 · V" + d.source.version : ""});
    } else if ((kind === "reference" || kind === "saved_reference") && d.url && !reused(d,item)) {
      groups.reference.push({...item, image:d, label:"参考图 " + (groups.reference.length + 1)});
    }
  }
  return groups;
}

let mediaViewer = null;
function closeViewer() {
  if (!mediaViewer) return;
  const dialog = mediaViewer.dialog;
  window.FilmReview?.dispose(dialog);
  mediaViewer.dispose();
  mediaViewer = null;
  const tip = el("tip");
  if (tip && dialog.contains(tip)) {
    tip.hidden = true;
    document.body.append(tip);
  }
  releaseMedia(dialog);
  if (dialog.open) dialog.close();
  dialog.remove();
}
function updateViewer() {
  mediaViewer?.refresh();
}
// One view of the selected film's source, never an implicit switch to the adopted version.
function mountShotTools({panel,film,version,selection,draft,alive,locked,stage,manual,confirmRecut}) {
  const {job,shot:index,token}=selection;
  const tools=veRevisionTools(), cut=tools.cut(film,index), item=tools.shotAt(film,index);
  if (!cut?.source_sha256 || !item?.video?.url || !film.receipt?.id) return null;
  const hub=node("section",undefined,"shot-tools");
  hub.setAttribute("aria-label","本镜诊断与修改");
  const head=node("div",undefined,"shot-tools-head");
  const tag=node("span","核查中");
  head.append(node("strong","本镜诊断"),tag);
  const evidence=node("p");
  evidence.setAttribute("role","status");
  const clip=node("video");
  clip.controls=true;clip.playsInline=true;clip.preload="none";clip.hidden=true;
  clip.setAttribute("aria-label","第 "+version.number+" 版第 "+index+" 镜完整源片");
  const pause=()=>{for(const v of stage.querySelectorAll("video"))v.pause()};
  const stopSource=()=>clip.pause();
  clip.onplay=pause;
  stage.addEventListener("play",stopSource,true);
  const viewer=action("看完整源片",()=>{
    if(!alive())return;
    if(clip.hidden){
      pause();
      clip.src=item.video.url;clip.hidden=false;viewer.textContent="收起源片";
      clip.play().catch(()=>{if(alive()&&!clip.hidden)clip.focus()});
    }else hideClip();
  },"viewer-action");
  function hideClip(){
    if(!clip.hidden){releaseMedia(hub);clip.hidden=true;viewer.textContent="看完整源片"}
  }
  const controls=node("div",undefined,"director-row");
  const source=node("select");
  source.setAttribute("aria-label","原片动作判断");
  for(const [value,label] of [["还没看","按检测结果"],["已有","原片有这个动作"],["缺少","原片也缺动作"]]){
    const opt=node("option",label);opt.value=value;source.append(opt);
  }
  source.value=draft.source||"还没看";
  const advice=node("p",undefined,"shot-tools-advice");
  const routes=node("div",undefined,"director-row");
  const confirm=node("div",undefined,"shot-tools-confirm");confirm.hidden=true;
  const cancel=action("取消重剪",()=>{
    confirm.hidden=true;routes.hidden=false;routes.querySelector("button")?.focus();
  },"viewer-action");
  const submit=action("确认只重剪第 "+index+" 镜",async()=>{
    if(!alive()||locked()||confirm.hidden||submit.disabled||!result)return;
    submit.disabled=cancel.disabled=true;
    try{await confirmRecut()}finally{submit.disabled=cancel.disabled=false}
  },"viewer-main");
  const count=version.director_shots.length;
  confirm.append(node("p","只重剪第 "+version.number+" 版第 "+index+" 镜，沿用其余镜头和声音。另存候选，不重新生成画面。"),cancel,submit);
  controls.append(viewer,source);
  hub.append(head,evidence,controls,clip,advice,routes,confirm);
  panel.append(hub);
  let result=null, request=null, failed="";
  const allowed=()=>alive()&&!locked()&&project.versions?.some(v=>v.job===job&&
    v.number===version.number&&v.director_shots?.some(s=>s.index===index&&s.token===token));
  function trial(n,mode){
    if(!allowed()||!project.versions.some(v=>v.active&&v.job===job)||project.continuity?.job!==job)return;
    pause();hideClip();
    window.VECut.open(n,mode);
  }
  function update(){
    if(!alive())return;
    hub.hidden=!!draft.action;
    if(hub.hidden){hideClip();return}
    source.disabled=!allowed();
    confirm.hidden=true;routes.hidden=false;routes.replaceChildren();
    function add(label,fn,emphasis=false){
      const b=action(label,()=>{if(allowed())return fn()},emphasis?"viewer-main":"viewer-action");
      b.disabled=!allowed();
      routes.append(b);
    }
    const text=(draft.note||"").trim(), missing=source.value==="缺少";
    const problem={note:text,kind:missing||source.value==="已有"?"动作":"按描述分析",source:source.value};
    const diag=tools.diagnose(index,cut,problem,"");
    const active=version.active&&project.continuity?.job===job&&window.VECut;
    const outside=result?.finding==="outside";
    const measured=result?.kind==="cup"?"落杯":"运动";
    tag.textContent=missing?"原片缺动作":outside?"动作在选段外":result?"已核对":request?"核查中":"未核实";
    tag.classList.toggle("needs-attention",missing||outside);
    evidence.textContent=failed||"正在核对本版源片和剪辑记录…";
    if(result){
      const r=result;
      evidence.textContent="源片 "+r.source_frames+" 帧 · 取用 "+r.first+"–"+r.last+" 帧"+(r.frames!==r.last-r.first+1?" 中的 "+r.frames+" 帧":"")+"（从 0 算）。";
      if(r.finding==="outside"||r.finding==="inside")
        evidence.textContent+=r.kind==="cup"?"测到落杯在源帧 "+r.contact+"，收尾到 "+r.end+"。":"测到局部运动在源帧 "+r.start+"–"+r.end+"。";
      else if(r.finding==="excluded")evidence.textContent+="动作接近不可用尾帧。";
      else evidence.textContent+="未能确认动作落点，可对照完整源片。";
    }
    if(failed&&allowed())add("重新核查",check);
    if(missing){
      advice.textContent=diag.route==="retake"?
        "你标记了原片缺动作，移动切点无法补出。只改第 "+index+" 镜，其余 "+(count-1)+" 镜沿用。":diag.step;
      if(diag.route==="retake")add("准备修改第 "+index+" 镜",()=>{
        hideClip();manual();
      },true);
      return;
    }
    if(!result){advice.textContent="";return}
    const canRecut=!version.rolling_cut&&!version.music_mix&&!film.music_mix&&!film.cuts.some(c=>c.prop_match);
    const offerEdit=()=>{if(canRecut)add("只重剪本镜",()=>{
      pause();hideClip();routes.hidden=true;confirm.hidden=false;cancel.focus();
    },outside)};
    if(outside)offerEdit();
    if(active){
      if(result.slip)add("滑移试剪",()=>trial(index,"slip"),!outside&&source.value==="已有");
      for(const left of result.trims)add("试剪 "+left+" → "+(left+1),()=>trial(left,"trim"));
      if(count>1)add("检查接点",()=>trial(Math.min(index,count-1),"visual"));
    }
    if(!outside)offerEdit();
    if(!canRecut)advice.textContent="本版有人工剪辑、配乐或道具校正，请从处理前的版本重剪。";
    else if(outside)advice.textContent=measured+"没有完整进入成片。优先用原素材重剪，保留当前版。";
    else if(diag.route==="story"||diag.area==="声音"||diag.area==="人物与首帧")advice.textContent=diag.step;
    else if(source.value==="已有")advice.textContent=active&&result.slip?"先滑移试听，镜长和原声位置保持。":"可先重剪本镜，检查是否保住动作。";
    else advice.textContent="先核对原片。若缺少所需动作，可在下方只改这一镜。";
    if(!active&&version.active===false)advice.textContent+=" 滑移和移切只对采用版开放。";
  }
  async function check(){
    if(request||result||!allowed())return;
    const controller=request=new AbortController();
    failed="";update();
    try{
      const data=await api("projects/"+project.id+"/cut-desk","POST",{...selection,action:"diagnose"},controller.signal);
      if(!alive()||request!==controller)return;
      if(data.job!==job||data.shot!==index||data.token!==token||data.source_sha256!==cut.source_sha256)
        throw Error("核查结果与当前镜头不一致。");
      result=data;
    }catch(e){
      if(!controller.signal.aborted)failed=e.message||"核查失败，原片未改动。";
    }finally{
      if(request===controller){request=null;update()}
    }
  }
  source.onchange=()=>{if(alive()){draft.source=source.value;update()}};
  update();
  if(!draft.action)check();
  return {update,check,dispose(){
    request?.abort();request=null;
    stage.removeEventListener("play",stopSource,true);
    hideClip();
  }};
}

function openViewer(kind = "film", job = "", initialShot = null, seedNote = "", compare = false, locateShot = null) {
  if (!project || !termsAccepted || suspended || opening || !el("terms-panel").hidden) return;
  closeViewer();
  const owner = user, pid = project.id, ticket = switching;
  const dialog = node("dialog", undefined, "viewer-dialog");
  const box = cls => node("div", undefined, "viewer-" + cls);
  const shell = box("shell"), head = box("head"), tabs = box("tabs"), stage = box("stage");
  const tools = box("tools"), buttons = box("buttons"), strip = box("strip"), info = box("info");
  const notice = node("span", "", "viewer-notice");
  dialog.setAttribute("aria-label", "项目看片");
  info.setAttribute("aria-live", "polite");
  notice.setAttribute("role", "status");
  let groups, current, position, pair = compare, zoom = 1, repeat = false;
  let lastKey = "", lastStage = "", stripItems, zoomLabel;
  const valid = () => mediaViewer?.dialog === dialog && ticket === switching && user === owner &&
    !suspended && termsAccepted && el("terms-panel").hidden && project?.id === pid;
  const locked = () => !valid() || opening || sending || uploads.has(pid) || busyStates.has(project.status);
  // Shot notes are kept in this page only. Each draft belongs to a specific source and frame.
  const body = box("body"), panel = node("section", undefined, "director");
  panel.setAttribute("aria-label", "分镜修改");
  const returnButton = action("", restoreShot, "viewer-action");
  returnButton.hidden = panel.hidden = true;
  let editing = initialShot !== null, shotIndex = initialShot || 0, bookmark = null;
  let revision = 0, suggestionRequest = null, lastPanel = "", shotTools = null;
  function discardResponse() {
    revision++;
    shotTools?.dispose();
    shotTools = null;
    suggestionRequest?.abort();
    suggestionRequest = null;
  }
  function goToShot(index) {
    const videos = stage.querySelectorAll("video");
    const cut = filmCut(current.data, index);
    for (const v of videos) v.pause();
    if (cut && videos.length) videos[videos.length-1].currentTime = cut.timeline_start;
  }
  function viewOpening(item, index) {
    const film = stage.querySelectorAll("video");
    bookmark = {job:current.data.job, index, pair, time:film[film.length-1]?.currentTime};
    returnButton.textContent = "返回第 " + index + " 镜";
    returnButton.hidden = false;
    choose("frame", groups.frame.indexOf(item));
    returnButton.focus();
  }
  function restoreShot() {
    if (!bookmark || !valid()) return;
    const b = bookmark;
    const i = groups.film.findIndex(v => v.data.job === b.job);
    if (i < 0) return;
    bookmark = null;
    returnButton.hidden = true;
    editing = true;
    shotIndex = b.index;
    kind = "film"; position = i; pair = b.pair;
    render();
    const videos = stage.querySelectorAll("video");
    if (Number.isFinite(b.time) && videos.length) videos[videos.length-1].currentTime = b.time;
    Array.from(panel.querySelectorAll("button")).find(btn => btn.getAttribute("aria-pressed")==="true")?.focus();
  }
  function renderDirector() {
    const v = current.version;
    const shots = v?.director_shots;
    const visible = editing && kind === "film" && shots?.length;
    const key = [kind,current.id,visible,shotIndex,locked(),shots?.[0]?.token,shots?.[shotIndex-1]?.token].join("/");
    if (key === lastPanel) return;
    lastPanel = key;
    discardResponse();
    panel.replaceChildren();
    panel.scrollTop=0;
    panel.hidden = !visible;
    if (!visible) return;
    const epoch = revision;
    const alive = () => valid() && epoch === revision && !panel.hidden;
    const shot = shots.find(s => s.index === shotIndex);
    const tabs = node("div",undefined,"director-shots");
    tabs.setAttribute("role","group");
    tabs.setAttribute("aria-label","选择分镜");
    function selectShot(s) {
      if (!alive() || !s) return;
      shotIndex = s.index;
      goToShot(shotIndex);
      renderDirector();
      panel.querySelectorAll("button")[shots.indexOf(s)]?.focus();
    }
    for (const s of shots) {
      const btn = action("第 " + s.index + " 镜", () => selectShot(s), "director-shot");
      btn.onkeydown = e => {
        if (e.altKey || e.ctrlKey || e.metaKey || !["ArrowLeft","ArrowRight"].includes(e.key)) return;
        e.preventDefault();
        selectShot(shots[shots.indexOf(s) + (e.key === "ArrowLeft" ? -1 : 1)]);
      };
      btn.setAttribute("aria-pressed", String(s === shot));
      btn.title = s.action;
      tabs.append(btn);
    }
    panel.append(node("h3", current.label + " · 分镜修改"), tabs);
    const summary = changeSummary(v,project.versions);
    if (summary) panel.append(node("p",summary,"change-note"));
    if (!shot) {
      panel.append(node("p","选择要修改的镜头，查看原动作。","director-hint"));
      return;
    }
    const index = shot.index;
    const selection = {job:v.job,shot:index,token:shot.token};
    const draftKey = JSON.stringify([owner,pid,v.job,index]);
    const saved = shotDrafts.get(draftKey);
    // A changed frame or project invalidates the suggestion, never silently retarget it.
    const draft = saved?.token === shot.token ? saved : {note:saved?.note || "",token:shot.token};
    if (seedNote && !draft.note) draft.note = seedNote;
    seedNote = "";
    shotDrafts.set(draftKey,draft);
    const frame = groups.frame.find(it => it.data.shot === index && it.data.version === shot.frame_version);
    const original = node("section",undefined,"director-original");
    original.append(node("strong","第 " + index + " 镜 · 原动作"),node("p",shot.action));
    if (frame) original.append(action("查看首帧 V" + shot.frame_version, () => {
      if (alive()) viewOpening(frame,index);
    }, "viewer-action"));
    else if (shot.frame_version) original.append(node("small","首帧 V" + shot.frame_version + " 不可用，请检查项目素材。"));
    else if(veRevisionTools().shotAt(current.data,index)?.handoff?.mode==="continuous")
      original.append(node("small","本镜从前镜实际剪出帧接拍。"));
    else original.append(node("small","本镜未绑定独立首帧，可直接修改动作。"));
    if (!filmCut(current.data,index)) original.append(node("small","缺少剪辑区间，请手动定位画面。"));
    panel.append(original);
    function field(title,value,hint) {
      const label = node("label",title,"director-label");
      const input = node("textarea");
      input.value = value;
      input.rows = 3; input.maxLength = 800;
      input.placeholder = hint;
      input.setAttribute("aria-label",title);
      label.append(input);
      return {label,input};
    }
    const note = field("修改意见",draft.note,"例如，让她拿杯子时再犹豫一点");
    const edit = field("重拍动作（可编辑）",draft.action || "","写出修改后的完整动作");
    const status = node("p","","director-status");
    status.setAttribute("role","status");
    if (saved && draft !== saved) status.textContent = "项目或首帧已变化，请核对原动作后重新修改。";
    const commands = node("div",undefined,"director-row");
    const review = node("div",undefined,"director-review");
    const reuse = shots.filter(s => s !== shot).map(s => s.index).join("、");
    const scope = node("p","基于第 " + v.number + " 版，只重拍第 " + index + " 镜。" +
      (v.music_mix ? "重拍会重建声音，不继承额外配乐。" :
        reuse ? "第 " + reuse + " 镜沿用原片、剪法和声音。时长变化会影响后续镜头的位置。" : "") +
      "新片会保留为候选。","director-scope");
    const submit = action("确认重拍第 " + index + " 镜", confirmShot, "viewer-main");
    const cancel = action("取消", () => {
      if (!alive()) return;
      draft.action = "";
      edit.input.value = "";
      refreshFields();
      shotTools?.update();
      shotTools?.check();
      status.textContent = "修改意见已保留，未提交。";
      note.input.focus();
    }, "viewer-action");
    const ask = action("AI 建议", suggest, "viewer-main");
    const manual = action("手动填写", () => {
      if (!alive() || locked() || draft.action) return;
      suggestionRequest?.abort();
      suggestionRequest = null;
      showAction(shot.action);
    }, "viewer-action");
    const stop = action("停止等待", () => {
      if (!alive()) return;
      suggestionRequest?.abort();
      suggestionRequest = null;
      refreshFields();
      shotTools?.update();
      status.textContent = "已停止等待。可以手动填写。";
    },"viewer-action");
    function refreshFields() {
      const pending = !!suggestionRequest;
      note.input.readOnly = pending || !!draft.action;
      commands.hidden = !!draft.action;
      review.hidden = !draft.action;
      stop.hidden = !pending;
      ask.disabled = !!locked() || pending || !note.input.value.trim();
      manual.disabled = !!locked();
      submit.disabled = !!locked() || !edit.input.value.trim();
    }
    function showAction(text) {
      edit.input.value = draft.action = text;
      status.textContent = "";
      shotTools?.update();
      refreshFields();
      edit.input.focus();
    }
    note.input.oninput = () => {
      draft.note = note.input.value;
      shotTools?.update();
      status.textContent = "";
      refreshFields();
    };
    edit.input.oninput = () => {
      draft.action = edit.input.value || " ";
      refreshFields();
    };
    async function suggest() {
      if (!alive() || locked() || suggestionRequest || !note.input.value.trim() || draft.action) return;
      const req = suggestionRequest = new AbortController();
      const timeout = setTimeout(()=>req.abort(),38000);
      shotTools?.update();
      status.textContent = "正在本机整理动作建议…";
      refreshFields();
      try {
        const result = await api("projects/"+pid+"/director","POST",
          {...selection,text:note.input.value.trim()},req.signal);
        if (!alive() || suggestionRequest !== req || locked()) return;
        if (!result?.suggestion?.trim()) throw Error("建议不完整，请手动填写。");
        showAction(result.suggestion);
      } catch (e) {
        if (!alive() || suggestionRequest !== req) return;
        status.textContent = req.signal.aborted ? "建议超时，原话已保留。请手动填写。" :
          e.name === "TypeError" ? "本机连接中断，原话已保留。请手动填写。" : e.message;
        if (e.status === 409) await poll(true);
      } finally {
        clearTimeout(timeout);
        if (suggestionRequest === req) {
          suggestionRequest = null;
          if (alive()) {refreshFields();shotTools?.update()}
        }
      }
    }
    async function confirmShot() {
      const text = edit.input.value.trim();
      if (!alive() || locked() || review.hidden || !text || submit.disabled) return;
      // A lost acknowledgement must not turn a retry into a second render.
      if (draft.sentText !== text) {
        draft.requestId = crypto.randomUUID();
        draft.sentText = text;
      }
      submit.disabled = true;
      cancel.disabled = true;
      edit.input.readOnly = true;
      status.textContent = "正在提交…";
      sending = true;
      try {
        await api("projects/"+pid+"/messages","POST",{text,request_id:draft.requestId,director:selection});
        shotDrafts.delete(draftKey);
        if (valid()) closeViewer();
      } catch (e) {
        if (alive()) {
          status.textContent = e.name === "TypeError" ? "未收到回执，请先核对制作进度。" : e.message;
          cancel.disabled = false;
          edit.input.readOnly = false;
        }
      } finally {
        sending = false;
        if (ticket === switching && project?.id === pid && !suspended) await poll(true);
        if (alive()) refreshFields();
        if (canUseDesk()) draw();
      }
    }
    const actions = node("div",undefined,"director-row");
    actions.append(cancel,submit);
    commands.append(ask,manual,stop);
    review.append(edit.label,scope);
    window.Creator?.dependencies(review,index,v.job);
    window.VeCadence?.resources(review,{project,shots,job:v.job,retake:index,film:current.data,live:alive});
    review.append(actions);
    async function confirmRecut(){
      if(!alive()||locked()||suggestionRequest||draft.action)return;
      draft.cutRequest ||= crypto.randomUUID();
      const text="只重剪第"+v.number+"版第"+index+"镜";
      sending=true;
      status.textContent="正在提交本镜重剪…";
      try{
        await api("projects/"+pid+"/messages","POST",{text,request_id:draft.cutRequest,shot_recut:selection});
        if(valid()&&alive())closeViewer();
      }catch(e){
        if(alive())status.textContent=e.name==="TypeError"?"未收到回执，请先核对进度。":e.message;
      }finally{
        sending=false;
        if(ticket===switching&&project?.id===pid&&!suspended)await poll(true);
        if(canUseDesk())draw();
      }
    }
    shotTools=mountShotTools({panel,film:current.data,version:v,selection,draft,alive,confirmRecut,stage,
      manual:()=>showAction(draft.note?.trim() || shot.action),
      locked:()=>locked()||!!suggestionRequest});
    panel.append(note.label,commands,review,status);
    if (locked()) status.textContent="请等当前任务结束后再修改。";
    refreshFields();
  }


  function icon(name, label, click, pressed) {
    const b = action("", click, "viewer-icon");
    b.append(glyph(name));
    b.setAttribute("aria-label", label);
    if (pressed !== undefined) b.setAttribute("aria-pressed", String(pressed));
    return b;
  }
  function command(label, text, primary = false) {
    const id = current.id;
    const b = action(label, () => {
      if (locked() || id !== current.id) return;
      closeViewer();
      return send(text);
    }, primary ? "viewer-action viewer-main" : "viewer-action");
    b.disabled = !!locked();
    buttons.append(b);
  }
  function choose(type, i) {
    if (!valid() || !groups[type]?.[i]) return;
    if (type === "film" && current !== groups[type][i]) {
      shotIndex = 0;
      bookmark = null;
      returnButton.hidden = true;
      seedNote = "";
    }
    kind = type;
    position = i;
    pair = false;
    render();
  }
  function scale(value) {
    zoom = Math.max(1, Math.min(4, value));
    zoomLabel.textContent = zoom === 1 ? "适应" : Math.round(zoom * 100) + "%";
    for (const image of stage.querySelectorAll("img")) {
      const holder = image.parentElement;
      image.style.width = image.style.height = zoom * 100 + "%";
      holder.scrollLeft = (holder.scrollWidth - holder.clientWidth) / 2;
      holder.scrollTop = (holder.scrollHeight - holder.clientHeight) / 2;
    }
  }
  function loadStage(other) {
    releaseMedia(stage);
    stage.replaceChildren();
    notice.textContent = "";
    zoom = 1;
    const players = [];
    for (const item of other ? [other, current] : [current]) {
      const cell = box("cell"), area = box("picture");
      const asset = item.video || item.image;
      const media = node(item.video ? "video" : "img");
      if (item.video) {
        media.preload = "metadata";
        media.playsInline = true;
        media.controls = item === current;
        media.muted = item !== current;
        media.loop = repeat;
        media.setAttribute("aria-label", item.label);
        if (item.image?.url) media.poster = item.image.url;
        players.push(media);
      } else {
        media.alt = item.label;
        media.ondblclick = () => scale(zoom === 1 ? 2 : 1);
      }
      media.onerror = () => {
        if (valid() && media.isConnected) notice.textContent = "无法打开素材，请核对本地文件。";
      };
      media.src = asset.url;
      area.append(media);
      cell.append(area);
      if (other) cell.append(node("span", item.label + (item === current ? " · 正在查看" : "")));
      stage.append(cell);
    }
    // In comparison, the selected take alone supplies sound and controls.
    if (players.length === 2) {
      const [peer, main] = players;
      const cuts = current.data.cuts;
      if (!cuts?.length || cuts.some(c => !filmCut(current.data,c.shot) || !filmCut(other.data,c.shot))) {
        peer.controls = true;
        notice.textContent = "缺少对照区间，请分别手动定位。";
        return;
      }
      const sync = () => {
        // Comparing a rolling cut on the same clock makes the shifted frames visible.
        const target = current.version?.rolling_cut && current.version.source_job===other.data.job ?
          main.currentTime : peerTime(current.data, other.data, main.currentTime);
        if (target !== null && peer.readyState && Math.abs(target - peer.currentTime) > (current.version?.rolling_cut ? .035 : .15))
          peer.currentTime = Math.min(target, peer.duration);
      };
      main.onplay = () => {
        sync();
        peer.play().catch(() => {
          if (valid() && main.isConnected && !main.paused) notice.textContent = "对照片段无法同时播放。";
        });
      };
      main.onpause = () => peer.pause();
      main.onratechange = () => { peer.playbackRate = main.playbackRate; };
      main.onseeked = peer.onloadedmetadata = main.ontimeupdate = sync;
    }
  }
  function render() {
    const items = groups[kind];
    current = items[position];
    const others = items.filter(it => it !== current && (kind === "film" ||
      (kind === "frame" && it.data.shot === current.data.shot)));
    const scoped = kind === "film" && (current.version?.targeted_retake || current.version?.rolling_cut || current.version?.changed_indices?.length);
    const source = kind === "film" && others.find(it => it.data.job && it.data.job === current.version?.source_job);
    const peer = source || (!scoped && (others.find(it => it.active) ||
      others.filter(it => it.id < current.id).at(-1) || others[0]));
    const stageKey = [kind, current.id, pair && peer?.id].join("/");
    if (lastStage !== stageKey) {
      loadStage(pair && peer);
      lastStage = stageKey;
      if (scoped && !peer) notice.textContent = "来源版本未知或素材不可用，请检查原项目。";
      if (kind === "film" && editing && shotIndex) goToShot(shotIndex);
    }
    const focus = buttons.contains(document.activeElement) ? document.activeElement.getAttribute("aria-label") : null;
    info.replaceChildren(node("strong", current.label));
    if (current.active) info.append(node("span", "当前采用", "viewer-adopted"));
    if (current.detail) info.append(node("span", current.detail));
    if (kind !== "reference") info.append(node("span", "AI 生成"));
    buttons.replaceChildren();
    if (peer) buttons.append(icon("compare", "对比 " + peer.label, () => { pair = !pair; render(); }, pair));
    if (current.video) {
      buttons.append(icon("repeat", "循环播放", () => {
        repeat = !repeat;
        for (const v of stage.querySelectorAll("video")) v.loop = repeat;
        render();
      }, repeat));
    } else {
      zoomLabel = action(zoom === 1 ? "适应" : Math.round(zoom * 100) + "%", () => scale(1), "viewer-fit");
      buttons.append(icon("zoomOut", "缩小", () => scale(zoom - 0.5)), zoomLabel,
        icon("zoomIn", "放大", () => scale(zoom + 0.5)));
    }
    const link = fileLink(current.video || current.image, "", true);
    link.title = "下载当前素材";
    link.className = "viewer-icon";
    link.setAttribute("aria-label", link.title);
    link.append(glyph("download"));
    buttons.append(link);
    const d = current.data, n = current.version?.number;
    window.FilmReview?.mount({dialog,shell,stage,buttons,notice,kind,current,valid,locked});
    if(kind==="film" && current.version?.mode==="rough_cut" && d.cuts?.length && project.status==="completed") {
      const jobAtRender=d.job;
      buttons.append(action("此刻批注",()=>{
        if(valid() && current?.data.job===jobAtRender && kind==="film")
          return veMarkMoment(jobAtRender,stage,notice);
      },"viewer-action"));
    }
    if (kind === "film" && n) {
      if (current.version.director_shots?.length) {
        const edit = action("分镜修改",() => { editing = !editing; render(); }, "viewer-action");
        edit.setAttribute("aria-pressed",String(editing));
        edit.setAttribute("aria-label","分镜修改");
        buttons.append(edit);
      } else if (current.version.mode === "rough_cut") {
        info.append(node("span","原分镜不完整，请选择其他粗剪。"));
      }
      if (d.shots && !current.active) command("采用整版", "采用第" + n + "版成片");
      command("导出第 " + n + " 版", "导出第 " + n + " 版", true);
    } else if (kind === "frame") {
      const name = "第" + d.shot + "镜首帧第" + d.version + "版";
      if (current.active) command("拍动首帧", "用" + name + "拍动", true);
      else command("采用首帧", "确认" + name, true);
    }
    if (focus) Array.from(buttons.children).find(b => b.getAttribute("aria-label") === focus)?.focus();
    if (items !== stripItems) {
      stripItems = items;
      for (const tab of tabs.children) tab.setAttribute("aria-pressed", String(tab.dataset.kind === kind));
      releaseMedia(strip);
      strip.replaceChildren();
      items.forEach((item, i) => {
        const b = action("", () => choose(kind, i), "viewer-thumb");
        b.title = [item.label, item.detail].filter(Boolean).join(" · ");
        if (item.image?.url) {
          const thumb = node("img");
          thumb.alt = "";
          thumb.loading = "lazy";
          thumb.src = item.image.url;
          b.append(thumb);
        }
        b.append(node("span", item.label), node("small", item.active ? "当前采用" : (item.detail || "")));
        strip.append(b);
      });
    }
    Array.from(strip.children).forEach((b,i) => b.setAttribute("aria-current", String(i === position)));
    strip.children[position].scrollIntoView({block:"nearest", inline:"nearest"});
    back.disabled = position === 0;
    next.disabled = position === items.length - 1;
    renderDirector();
  }
  function refresh() {
    if (!valid()) return closeViewer();
    const key = [messageSignature, project.messages.length, locked(), project.active_version_job,
      JSON.stringify(project.versions?.map(v => v.director_shots?.map(s => s.token)))].join("/");
    if (lastKey === key) return;
    lastKey = key;
    groups = viewerItems(project);
    if (!groups[kind]?.length) {
      const order = kind === "film" || kind === "shot" ? ["film","shot","frame","reference"] :
        ["frame","reference","film","shot"];
      kind = order.find(k => groups[k].length);
    }
    if (!kind) return closeViewer();
    tabs.replaceChildren();
    for (const [k, label] of Object.entries(viewerKinds)) {
      const list = groups[k];
      if (!list.length) continue;
      const active = list.findIndex(v => v.active);
      const b = action(label + " " + list.length, () => choose(k, active < 0 ? list.length - 1 : active), "viewer-tab");
      b.dataset.kind = k;
      tabs.append(b);
    }
    const items = groups[kind];
    const selected = items.find(it => String(it.id) === String(current?.id ?? job))
      || (!current && job && items.find(it => it.aliases?.includes(job) || it.data.job === job)) || items.find(it => it.active) || items.at(-1);
    position = items.indexOf(selected);
    render();
  }
  const back = icon("chevronLeft", "上一项", () => choose(kind, position - 1));
  const next = icon("chevronRight", "下一项", () => choose(kind, position + 1));
  const rail = box("rail");
  rail.append(back, strip, next);
  head.append(tabs,returnButton);
  if (document.fullscreenEnabled) head.append(icon("expand", "切换全屏", async () => {
    try {
      if (document.fullscreenElement === shell) await document.exitFullscreen();
      else await shell.requestFullscreen();
    } catch { notice.textContent = "浏览器当前无法进入全屏。"; }
  }));
  head.append(icon("close", "关闭看片", closeViewer));
  tools.append(info, buttons);
  body.append(stage,panel);
  shell.append(head, body, notice, tools, rail);
  dialog.append(shell);
  dialog.onclose = () => { if (mediaViewer?.dialog === dialog) closeViewer(); };
  dialog.onkeydown = e => {
    if (e.defaultPrevented || panel.contains(e.target) || e.target.tagName === "VIDEO" || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      choose(kind, position + (e.key === "ArrowLeft" ? -1 : 1));
    }
  };
  for (const v of document.querySelectorAll("video")) v.pause();
  document.body.append(dialog);
  mediaViewer = {dialog, refresh, dispose:discardResponse};
  dialog.showModal();
  refresh();
  if (kind==="film" && current && Number.isInteger(locateShot) && locateShot>0) goToShot(locateShot);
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
  if (visible) { window.QuickSettings?.reset(); window.SceneMenu?.reset(); }
  el("shell").classList.toggle("reviewing-terms", visible);
  el("terms-panel").hidden = !visible;
  for (const id of ["preferences-open","palette-open","search-toggle"]) el(id).disabled = visible;
  el("send").disabled = visible || sending;
  if (visible) closeSurfaces();
  el("quick-new").disabled = el("new-project").disabled = visible;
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
  const ticket = switching, choice = releaseChoice;
  const release = await api("release" + (requestedRelease ? "?target="+encodeURIComponent(requestedRelease) : ""));
  if (suspended || ticket !== switching || choice !== releaseChoice) return;
  pageRelease = release;
  updateReleaseChoices(pageRelease);
  el("running-release").textContent = "本地工作台 · " + releaseName(pageRelease.running);
  if (arrival && (arrival.get("ve-target") !== pageRelease.running.manifest ||
                  arrival.get("workspace") !== pageRelease.workspace_id ||
                  (arrival.has("location") && arrival.get("location") !== pageRelease.workspace_location))) {
    // This error-only screen has no active profile or project. Retain the unsent text for recovery.
    el("prompt").value = arrival.get("draft") || "";
    throw Error("打开的工作区或程序版本与交接记录不一致。");
  }
  if (pageRelease.managed && !pageRelease.current) {
    showHandoff(pageRelease);
    return;
  }
  const state = await api("profiles");
  if (suspended || ticket !== switching) return;
  user = state.active;
  window.VEAppearance?.bind(pageRelease?.workspace_id,user);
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
  const direct = !!location.hash.slice(1);
  let saved = location.hash.slice(1);
  if (!saved) try { saved = localStorage.getItem(lastProject()); } catch { /* no browser storage */ }
  const match = items.find((i) => i.id === saved) || items[0];
  if (match) await openProject(match.id, items);
  else if (!restoring) await newProject();
  // Only after the real project, profile, terms and any handoff have been resolved.
  if (!restoring && !direct && !suspended && project && (!match || project.id===match.id))
    window.FirstFrame?.launch();
}
async function newProject() {
  if (!termsAccepted || opening || !el("terms-panel").hidden || el("new-project").disabled) return;
  const ticket = switching;
  el("quick-new").disabled = el("new-project").disabled = true;
  try {
    const created = await api("projects", "POST", {});
    if (suspended || ticket !== switching) return;
    await openProject(created.id);
    if (project?.id === created.id) el("prompt").focus();
  } finally {
    el("quick-new").disabled = el("new-project").disabled = !termsAccepted || !el("terms-panel").hidden;
  }
}
function keepDraft() {
  if (!project) return;
  const value = el("prompt").value;
  if (value) drafts.set(project.id, value);
  else drafts.delete(project.id);
}
async function openProject(id, items) {
  if (!termsAccepted || suspended || opening === id || el("terms-panel").hidden === false) return;
  nav(false);
  closeSurfaces();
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
    el("search").hidden = true;
    el("search").value = "";
    keepDraft();
    if (project || drafts.has(id)) el("prompt").value = drafts.get(id) || "";
    clearThread();
  }
  project = next;
  handoff = null;
  el("release-handoff").hidden = true;
  history.replaceState(null, "", "#" + id);
  try { localStorage.setItem(lastProject(), id); } catch { /* keep this session usable */ }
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
    const current = () => authorized() && ticket === switching && section.isConnected !== false;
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
      (m.bytes / 1048576).toFixed(2) + " MiB",
      m.ai_disclosure===true?"已写入 AI 声明":m.ai_disclosure===false?"文件中未检出 AI 声明":"AI 声明未核实"].join("  /  ") : "";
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
    row(node("strong", "作品简介"), action("复制简介", () => request("paths", status, () => write(disclose(description.value), "简介")))),
    description,
    row(node("strong", "相关话题建议"), action("复制话题", () => request("paths", status, () => write(topics.value, "话题")))),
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
  if (!parent?.payload.video?.url || !version.changed_indices?.length) return null;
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
      if (!films.every(f => filmCut(f,index))) {
        details.append(node("p","第 " + index + " 镜缺少对照区间，请手动定位。"));
        continue;
      }
      details.append(action("同时播放第 " + index + " 镜", async () => {
        await Promise.all(players.map(async (player, i) => {
          const cut = filmCut(films[i],index);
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
async function editStoryboard(initial=null) {
  if(!canWrite() || !project?.draft_token || !window.DraftEditor)return;
  const id=project.id, epoch=switching, token=project.draft_token, profile=user;
  const valid=()=>epoch===switching && canWrite() && user===profile && project?.id===id && project.draft_token===token;
  const request=body=>api("projects/"+id+"/draft","POST",body);
  const index=boardState?.position>=0?boardState.position+1:null;
  const state=await request({action:"open",token});
  if(!valid())return;
  if (typeof initial === "function") initial=initial(state);
  window.DraftEditor.open({state,request,valid,initial,index,done:async()=>{
    if(epoch===switching && project?.id===id) await poll(true);
  }});
}

function renderMsg(m, isLastProposal) {
  const box = node(
    "article",
    undefined,
    "msg " + m.role + (m.kind === "error" ? " error-message" : ""),
  );
  box.dataset.kind = m.kind;
  box.dataset.message = m.id;
  const labels = {proposal:"拍摄安排",plan:"分镜",saved_plan:"已保存的分镜",video:"看片",saved_video:"成片版本",
    frame_candidate:"候选首帧",shot_ready:"镜头就绪",export:"导出完成",reference:"参考图",error:"需要处理"};
  const label = m.role === "user" ? "你" : (labels[m.kind] || "videoenging");
  const byline = node("div", label, "label");
  if (["proposal", "video", "saved_video", "shot_ready", "frame_candidate", "export"].includes(m.kind))
    byline.append(node("span", " · AI 生成", "ai-mark"));
  box.append(byline);
  window.SceneMenu?.message(box,m);
  const data = m.payload;
  if (m.kind === "draft_request") {
    byline.append(node("span"," · AI 建议","ai-mark"));
    box.append(node("p",m.text));
    if(data.shots?.length)box.append(shotList(data.shots.map(s=>s.text)));
    if(data.orientation)box.append(node("p","建议本片改为"+data.orientation+"，保留个人默认。","estimate"));
    if (m.id===project.messages.at(-1)?.id && project.draft_token && window.DraftEditor)
      box.append(action("核对分镜改动",()=>editStoryboard(data)));
  } else if (m.kind === "proposal") {
    if (data.from_instruction) box.append(node("p", m.text, "draft-summary"));
    box.append(node("p", data.outline));
    if(data.studio?.entry)box.append(node("p",m.text+" · 已保存草稿","draft-summary"));
    if (data.shots.length > 1 || shotLine(data.shots[0]) !== data.outline) box.append(shotList(data.shots));
    box.append(node("p", data.estimate, "estimate"));
    if (isLastProposal && project.status === "awaiting") {
      window.VeCadence?.resources(box,{project,shots:data.shots});
      box.append(action("按这个拍", () => send("按这个拍"), "primary"));
      box.append(action("制作第一镜首帧", () => send("生成第1镜首帧")));
      if(project.draft_token && window.DraftEditor)box.append(action("编辑分镜",()=>editStoryboard()));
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
    const summary = changeSummary(version,project.versions);
    if (summary) box.append(node("p",summary,"change-note"));
    const f = node("figure");
    if (!data.video?.url) {
      box.append(node("p","成片文件缺失，请检查原项目或改选其他版本。"));
      return box;
    }
    const v = node("video");
    v.dataset.job = data.job;
    v.controls = true;
    v.playsInline = true;
    v.preload = "none";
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
    if (data.cover || data.first_frame) v.poster = (data.cover || data.first_frame).url;
    v.setAttribute("aria-label", data.title + (data.shots ? " 粗剪" : " 单镜预览"));
    f.append(v, resolution);
    const review = node("button","大屏看片","reply-option");
    review.type = "button";
    viewAsset(review,"film",m.id);
    f.append(review);
    if (window.ShotReview && version?.mode==="rough_cut" && data.cuts?.length) {
      const start=version.changed_indices?.[0] || data.cuts[0].shot;
      const reviewLabel=window.ShotReview.label(version.job);
      if (reviewLabel) f.append(action(reviewLabel,()=>window.ShotReview.open(version.job,start)));
    }
    if (version?.director_shots?.length)
      f.append(action("分镜修改", () => openViewer("film",m.id,0)));
    if (window.VEBranches && version?.director_shots?.length && version.mode==="rough_cut")
      f.append(action("影像分支",()=>window.VEBranches.open(version.job,1)));
    box.append(f);
    if (data.shots) {
      const overview=node("details",undefined,"edit-readback");
      const adjustments=[];
      for(const cut of data.cuts||[]){
        const prefix="第 "+cut.shot+" 镜 · ";
        if(Array.isArray(cut.frame_map)){
          const note=prefix+"为保留首尾动作，从 "+(cut.out_frame_exclusive-cut.in_frame)+
            " 帧中选用 "+cut.frame_map.length+" 帧，镜长不变。";
          adjustments.push(note);
        }
        if(cut.edit_warning)adjustments.push(prefix+cut.edit_warning);
        if(cut.alignment?.status==="aligned")adjustments.push(prefix+cut.alignment.reason);
        for(const cue of cut.sound?.cues||[]){
          if(cue.muted)adjustments.push(prefix+cue.reason);
          else if(cue.timing==="tracked_contact_on_display_frame")
            adjustments.push(prefix+"落杯声已对齐成片 "+(cut.timeline_start+cue.at_seconds).toFixed(3)+" 秒。");
          else if(cue.needs_review)adjustments.push(prefix+"试剪保留原声，请核对动作落点。");
        }
      }
      if(adjustments.length||data.transitions?.length){
        const issues=(data.transitions||[]).filter(t=>t.status==="review"||t.status==="insufficient"||
          (t.status==="independent"&&t.prop_shift_px>=12));
        overview.append(node("summary","自动剪辑记录"+(issues.length?" · "+issues.length+" 处接点提示":"")));
        for(const line of adjustments)overview.append(node("p",line,"change-note"));
        for(const t of data.transitions||[]){
          const cut=filmCut(data,t.right);
          if(!cut)continue;
          const line=node("p",t.left+" → "+t.right+" 镜 · "+t.reason,"change-note");
          line.append(action("回看接点",async()=>{
            v.currentTime=Math.max(0,cut.timeline_start-1);await v.play();
          }));
          overview.append(line);
        }
        box.append(overview);
      }
      if(version?.mode==="rough_cut" && !version.rolling_cut && !data.music_mix &&
          data.cuts?.length && !data.cuts.some(c=>c.prop_match)){
        const scoped=version.changed_indices?.length>0 && version.changed_indices.length<data.cuts.length;
        const offerRecut=(name,whole)=>{
          const label="自动重剪第"+version.number+"版"+(whole?"全片":"");
          const recut=action(name,()=>{
            if(!canWrite() || !project.versions?.some(t=>t.job===version.job&&t.number===version.number))return;
            return send(label);
          });
          recut.title=(scoped&&!whole?"只重剪第 "+version.changed_indices.join("、")+" 镜":"按分镜重排全片切点和声音")+
            "，不生成新镜头，另存候选";
          box.append(recut);
        };
        if(!data.auto_edit)offerRecut("用原素材自动重剪",false);
        if(scoped)offerRecut("用原素材重剪全片",true);
      }
      const details = node("details");
      details.append(node("summary", "按镜头看片"));
      for (const shot of data.shots) {
        const cut = filmCut(data,shot.index);
        if (!cut) {
          details.append(node("p","第 " + shot.index + " 镜缺少区间，请手动定位。"));
          continue;
        }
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
          (active ? " · 当前采用" : data.auto_edit ? " · 自动重剪候选" : version.rolling_cut ? " · 试剪版本" : version.targeted_retake ? " · 重拍版本" : "");
        adopt.hidden = active || busyStates.has(project.status);
      };
      box.updateVersion();
      const command = "导出第 " + version.number + " 版";
      box.append(action(command, () => send(command)));
    }
  } else if (m.kind === "shot_ready") {
    const details = node("details");
    const source = node("button","看片","reply-option");
    source.type = "button";
    viewAsset(source,"shot",m.id);
    details.append(node("summary", m.text), source, fileLink(data.video, "打开本镜源片"), frameDetails(data));
    window.Creator?.locate(details,m.id);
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
    fig.append(assetPreview(img,"frame",m.id), node("figcaption", caption));
    const links = node("div", undefined, "file-links");
    links.append(fileLink(image, "查看原图"), fileLink(image, "下载首帧", true));
    if(selected) window.Creator?.locate(links,m.id);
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
    box.append(assetPreview(img,"reference",m.id));
  } else box.append(node("p", m.text));
  return box;
}
// Messages are append-only. Keep existing players connected while new shots arrive.
function drawMessages(p) {
  const thread = el("messages");
  const last = p.messages.filter(m => m.kind === "proposal").at(-1)?.id;
  p.messages.forEach((m, i) => {
    let key = m.id + ":" + m.kind;
    if (m.kind === "draft_request") key += ":" + (m.id===p.messages.at(-1)?.id);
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
  document.title = p.title + " · videoenging";
  const signature =
    p.id + "|" + p.status + "|" + (p.active_version_job || "") + "|" + p.messages.map((m) => m.id).join(",");
  if (signature !== messageSignature) {
    drawMessages(p);
    messageSignature = signature;
  }
  updateWorkbench(p);
  window.Handoff?.refresh();
  window.ShotReview?.refresh();
  window.Creator?.refresh();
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
      live.replaceChildren(node("p",p.phase || "本次制作中断，已保存的版本仍可查看。"),action("重试制作", () => send("再试一次")));
    }
  } else if (p.status === "discussion_failed") {
    live.replaceChildren(node("p",p.phase || "对话未完成，请检查上一条输入。"),action("重试对话", () => send("重试对话")));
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
  el("send").disabled = sending || !termsAccepted || !el("terms-panel").hidden;
  el("send").setAttribute("aria-busy",String(sending));
  el("send").setAttribute("aria-label",sending?"正在发送":"发送消息");
  el("attach").disabled = sending || uploads.has(p.id) || busyStates.has(p.status);
  el("attach").title = uploads.has(p.id) ? "正在保存参考图" : "采用一张参考图";
  el("attach").classList.toggle("uploading",uploads.has(p.id));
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
  if (!updateSidebar && project.status !== next.status)
    drawList(sidebarItems.map(i=>i.id===id ? {...i,status:next.status} : i));
  project = next;
  draw();
  schedulePoll();
  if (updateSidebar) refreshSidebar();
}
async function send(text) {
  text = text.trim();
  if (!text || suspended || opening || sending || !canUseDesk()) return;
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
      if (el("prompt").value.trim() === text) {
        el("prompt").value = "";
        window.Creator?.sent?.(id,text);
        if (boardState) hideBoard();
      }
      window.ParticleHome?.sent?.();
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
function submitComposer() {
  const prompt=el("prompt").value;
  if(window.Creator?.beforeSend(prompt)===false || window.Handoff?.command(prompt.trim())) return;
  return send(prompt);
}
el("composer").onsubmit = (e) => {
  e.preventDefault();
  return submitComposer();
};
el("prompt").onkeydown = (e) => {
  if (e.key === "Enter" && e.repeat && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    return;
  }
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    if (!el("send").disabled) return submitComposer();
  }
};
el("attach").onclick = () => el("file").click();
el("file").onchange = async () => {
  const file = el("file").files[0];
  el("file").value = "";
  if (!file || !canWrite()) return;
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
el("menu-button").onclick = () => {
  nav(true);
  el("collapse").focus();
};
el("scrim").onclick = () => {nav(false);el("menu-button").focus();};
el("close-profiles").onclick = () => el("profiles").close();
function leaveWorkspace() {
  ++switching;
  window.VEBranches?.clear();
  window.Creator?.clear();
  shotDrafts.clear();
  handoff = null;
  el("release-handoff").hidden = true;
  closeSurfaces();
  sidebarItems = [];
  el("search").value = "";
  el("search").hidden = true;
  el("takes").replaceChildren();
  el("shell").classList.toggle("is-home",false);
  for (const id of ["gallery","watch","direct","export-open","takes","starters","empty","switch-board"]) el(id).hidden = true;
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
  document.title = "videoenging · 本地创作工作台";
  termsAccepted = false;
  el("projects").replaceChildren();
  el("prompt").value = "";
  el("aspect-label").textContent = "画幅";
  el("sound-label").textContent = "声音";
  el("file").value = "";
  el("error").hidden = el("sync-note").hidden = true;
  project = null;
  listSignature = "";
}
async function switchTo(data) {
  if (savingTerms) return;
  await api("profiles", "POST", data);
  if (suspended) return;
  arrival = null;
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
if (document.querySelectorAll) wireWorkbench();
// The editor, menu, settings and launch screen are separate deferred scripts.
// Do not let a warm local response win the race with the rest of the editor.
const startWorkbench=()=>init().catch(e=>error(e.message));
if (document.readyState==="interactive" || document.readyState==="loading")
  document.addEventListener("DOMContentLoaded",startWorkbench,{once:true});
else startWorkbench();
window.addEventListener("pagehide", () => {
  window.DraftEditor?.close();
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

// Reuse the project drawer and its existing snapshots. The rail owns no
// polling, uploads, project cache or media players.
(() => {
  const shell=el("shell"), side=el("sidebar");
  if (!side?.querySelector || !side.insertBefore || !window.matchMedia ||
      typeof MutationObserver==="undefined" || !el("projects")?.parentElement) return;
  const narrow=matchMedia("(max-width:960px), (max-height:485px)");
  const drawer=matchMedia("(max-width:800px)");
  const brand=side.querySelector(".brand"), base=side.querySelector(".side-base");
  if (!brand || !base) return;
  const bar=node("div",undefined,"ve-rail"), section=node("section",undefined,"ve-shelf");
  bar.setAttribute("role","group");
  bar.setAttribute("aria-label","创作工具");
  section.id="ve-shelf";
  const heading=node("h2"), list=node("div",undefined,"ve-shelf-list");
  heading.id="ve-shelf-heading";
  section.setAttribute("aria-labelledby",heading.id);
  section.append(heading,list);
  side.insertBefore(section,base);
  const marker=node("i",undefined,"ve-rail-selection");
  bar.append(marker);
  let tab="projects", preview=false, signature="", lastId="", previous=null;
  const buttons=new Map();
  const titles={projects:"最近项目",media:"本片素材",tasks:"制作任务"};
  const taskState=s=>busyStates.has(s)||s==="failed"||s==="discussion_failed";
  const compact=()=>!narrow.matches&&shell.classList.contains("compact");
  const visible=()=>preview||(!shell.classList.contains("compact")&&!drawer.matches)||shell.classList.contains("nav-open");
  function control(icon,label,fn){
    const b=node("button");
    b.type="button";b.setAttribute("aria-label",label);b.dataset.label=label;
    b.append(glyph(icon));b.onclick=fn;
    return b;
  }
  // Remember only an explicit pin, never the temporary peek or a search.
  const pinKey=()=>"videoenging:pin-rail:"+user;
  let pinOwner=null;
  function rememberPin(pinned) {
    if (!user || narrow.matches) return;
    try { localStorage.setItem(pinKey(),pinned?"1":"0"); } catch { /* private window */ }
  }
  const pin=control("panel","固定侧栏",()=>{
    if(!canUseDesk()||narrow.matches)return;
    preview=!compact();
    shell.classList.toggle("compact",preview);
    rememberPin(!preview);
    sync();
    pin.focus({preventScroll:true});
  });
  pin.className="ve-pin";
  pin.querySelector("path")?.setAttribute("d","M10 3h10l-3 3v5l3 4H7l3-4V6L7 3h3m3 12v6");
  brand.insertBefore(pin,el("collapse"));
  function dismiss(focus=false){
    if(!preview)return;
    preview=false;sync();
    if(focus)buttons.get(tab)?.focus({preventScroll:true});
  }
  function hideForAction(){
    if(preview) dismiss(true);
    else if(shell.classList.contains("nav-open")){nav(false);el("menu-button").focus({preventScroll:true})}
  }
  for(const [key,icon,label] of [["projects","panel","项目"],["media","image","素材"],["board","board","分镜画布"],["tasks","restore","制作任务"]]){
    const b=control(icon,label,()=>{
      if (!canUseDesk())return;
      if(key==="board"){
        if(el("switch-board").hidden)return;
        hideForAction();el("switch-board").click();sync();return;
      }
      if(preview&&tab===key){dismiss(true);return}
      tab=key;preview=compact();sync();
      b.focus({preventScroll:true});
    });
    b.id="ve-rail-"+key;
    b.setAttribute("aria-controls",key==="board"?"storyboard":key==="projects"?"projects":section.id);
    buttons.set(key,b);bar.append(b);
  }
  const assistant=control("spark","打开创作助手",()=>{
    if(!canUseDesk()) return;
    hideForAction(); veOpen().catch(e=>error(e.message));
  });
  assistant.id="ve-rail-assistant";
  assistant.setAttribute("aria-haspopup","dialog");
  buttons.set("assistant",assistant);bar.append(assistant);
  const badge=node("span",undefined,"ve-count");
  badge.setAttribute("aria-hidden","true");buttons.get("tasks").append(badge);
  const states={film:"成片版本",frame:"首帧",shot:"镜头源片",reference:"参考图"};
  function row(title,detail,key,run){
    const b=action("",run,"ve-shelf-item");
    b.dataset.row=key;
    b.append(node("strong",title));
    if(detail)b.append(node("small",detail));
    return b;
  }
  function mediaRows(){
    const id=project.id,groups=viewerItems(project),result=[];
    for(const [kind,label] of Object.entries(states)){
      const count=groups[kind].length;
      if(!count)continue;
      const b=row(label,String(count)+(kind==="film"?" 版":kind==="shot"?" 段":" 张"),kind,()=>{
        if(!canUseDesk()||project.id!==id||!viewerItems(project)[kind].length)return;
        hideForAction();openViewer(kind);
      });
      b.prepend(glyph(kind==="film"?"film":kind==="shot"?"clap":"image"));result.push(b);
    }
    if(!result.length)result.push(node("p","添加参考图或生成首帧后，素材会出现在这里。","muted"));
    return result;
  }
  async function locate(id,owner){
    if(!canUseDesk()||user!==owner||sending||uploads.has(project.id))return;
    hideForAction();
    if(project.id!==id)await openProject(id);
    if(!canUseDesk()||user!==owner||project.id!==id||document.querySelector("dialog[open]"))return;
    const current=noticeOfProgress(project)?.current;
    if(Number.isInteger(current)&&current>0&&taskState(project.status)){
      const active=project.resume||project.production;
      if (active?.job && current<=active.total) {
        locateTake(id,active.job,current);
        if (boardState?.model.shots[boardState.position]?.index===current) return;
      }
    }
    // A failed discussion or a final assembly failure may have no shot.
    // Return to the original notice without triggering its retry action.
    const live=el("live");
    if(live.childElementCount){
      if(boardState)hideBoard();
      live.tabIndex=-1;live.focus({preventScroll:true});live.scrollIntoView({block:"nearest"});
    }else if(!el("watch").hidden)el("watch").focus({preventScroll:true});
    else el("prompt").focus({preventScroll:true});
  }
  function tasks(progress){
    const owner=user, rows=[];
    const candidates=[project,...sidebarItems.filter(p=>p.id!==project.id&&taskState(p.status))];
    for(const p of candidates){
      const current=p.id===project.id,active=current?progress:null;
      if(!taskState(p.status)&&!active&&!p.versions?.length)continue;
      const title=current?"本片 · "+p.title:p.title;
      const info=current&&p.phase?p.phase:statusNames[p.status]||"查看项目";
      const b=row(title,info,p.id,()=>locate(p.id,owner));
      b.dataset.state=p.status;
      if(active){
        const meta=node("span",undefined,"ve-meter");
        meta.append(node("b",String(active.done.size)),node("span","/ "+active.total+" 镜已保存"));
        const range=node("progress");
        range.max=active.total;range.value=active.done.size;
        range.setAttribute("aria-label","已保存镜头");
        b.append(meta,range);
        if(Number.isInteger(active.current)&&active.current>0&&active.current<=active.total)
          b.append(node("small","定位第 "+active.current+" 镜 →"));
      }
      rows.push(b);
    }
    if(!rows.length)rows.push(node("p","暂无制作任务。","muted"));
    return rows;
  }
  function sync(){
    const allowed=!!project&&termsAccepted&&!suspended&&el("terms-panel").hidden&&el("release-handoff").hidden;
    if (!allowed || narrow.matches) pinOwner=null;
    else if (pinOwner!==user) {
      pinOwner=user;
      try { shell.classList.toggle("compact",localStorage.getItem(pinKey())!=="1"); } catch { /* use the current layout */ }
    }
    const floating=compact();
    if(!allowed||!floating)preview=false;
    if(!allowed){tab="projects";signature=lastId="";list.replaceChildren();previous=null}
    if(floating){
      if(bar.parentElement!==shell)shell.insertBefore(bar,side);
    }else if(bar.parentElement!==side)side.insertBefore(bar,el("new-project"));
    side.classList.toggle("ve-floating",allowed&&preview);
    const shown=allowed&&visible();
    bar.hidden=!allowed||(!floating&&!shown);
    bar.classList.toggle("ve-vertical",floating);
    pin.hidden=!shown||narrow.matches;
    pin.setAttribute("aria-pressed",String(!floating));
    pin.title=pin.dataset.label=floating?"固定侧栏":"取消固定";
    pin.setAttribute("aria-label",pin.title);
    section.hidden=!shown||tab==="projects";
    side.classList.toggle("ve-secondary",!section.hidden);
    if(!allowed)return;
    const board=buttons.get("board"), boardOpen=!!boardState;
    board.disabled=el("switch-board").hidden;
    board.setAttribute("aria-pressed",String(boardOpen));
    board.dataset.label=boardOpen?"返回对话":board.disabled?"分镜画布 · 暂无镜头":"分镜画布";
    board.setAttribute("aria-label",board.dataset.label);
    for(const [k,b] of buttons)if(k!=="board" && k!=="assistant")b.setAttribute("aria-expanded",String(shown&&k===tab));
    const active=shown?tab:boardOpen?"board":null;
    marker.hidden=!active;
    if(active)marker.style.setProperty("--slot",String([...buttons.keys()].indexOf(active)));
    const progress=noticeOfProgress(project);
    const errors=[project,...sidebarItems.filter(p=>p.id!==project.id)].filter(p=>["failed","discussion_failed"].includes(p.status)).length;
    const next=progress?progress.done.size+"/"+progress.total:errors?String(errors):busyStates.has(project.status)?"·":"";
    const tasksButton=buttons.get("tasks");
    tasksButton.dataset.label="制作任务"+(progress?" · 已保存 "+next:"")+(errors?" · "+errors+" 项待处理":"");
    tasksButton.setAttribute("aria-label",tasksButton.dataset.label);
    badge.hidden=!next;badge.classList.toggle("ve-alert",errors>0);
    if(next!==badge.textContent){
      badge.textContent=next;
      if(progress&&lastId===project.id&&previous!==null&&previous!==progress.done.size&&!window.VEAppearance?.reduced()&&!matchMedia("(prefers-reduced-motion:reduce)").matches)
        badge.animate?.([{transform:"translateY(-4px)",opacity:.35},{transform:"translateY(0)",opacity:1}],{duration:window.VEMotion.ms("icon"),easing:window.VEMotion.ease("ease")});
    }
    previous=progress?.done.size??null;lastId=project.id;
    if(section.hidden){signature="";return}
    const key=JSON.stringify([tab,user,project.id,messageSignature,project.title,project.phase,project.updated,
      project.status,progress?.done.size,progress?.total,progress?.current,tab==="tasks"?sidebarItems:null]);
    if(signature===key)return;
    signature=key;
    const focus=list.contains(document.activeElement)?document.activeElement.dataset.row:null;
    heading.textContent=titles[tab];
    list.replaceChildren(...(tab==="media"?mediaRows():tasks(progress)));
    if(focus)([...list.children].find(b=>b.dataset.row===focus)||buttons.get(tab)).focus({preventScroll:true});
  }
  bar.addEventListener("keydown",e=>{
    const steps={ArrowDown:1,ArrowUp:-1,ArrowLeft:-1,ArrowRight:1};
    if(!steps[e.key]||e.isComposing)return;
    const order=[...buttons.values()].filter(b=>!b.disabled),index=order.indexOf(e.target);
    if(index<0)return;
    e.preventDefault();e.stopPropagation();order[(index+steps[e.key]+order.length)%order.length].focus();
  });
  function outside(e){
    if(preview&&!side.contains(e.target)&&!bar.contains(e.target)&&!document.querySelector("dialog[open]"))dismiss()
  }
  document.addEventListener("pointerdown",outside,true);
  document.addEventListener("focusin",outside,true);
  window.addEventListener("keydown",e=>{
    if(preview&&e.key==="Escape"&&!e.isComposing&&!document.querySelector("dialog[open]")){
      if(e.target===el("search"))return;
      e.preventDefault();e.stopImmediatePropagation();dismiss(true);
    }
  },true);
  el("collapse").addEventListener("click",()=>{if(!preview)rememberPin(false);preview=false;sync()});
  el("menu-button").addEventListener("click",()=>{tab="projects";sync()});
  el("search").addEventListener("focus",()=>{if(tab!=="projects"){tab="projects";sync()}});
  side.addEventListener("click",e=>{
    if(preview&&e.target.closest(".project-link,#new-project"))dismiss(true);
  });
  const changes=new MutationObserver(records=>{
    // The command palette can reveal Search while the asset or task list
    // still hides it. Restore the project list before focusing the field.
    const search=el("search");
    const showSearch=!search.hidden&&tab!=="projects"&&records.some(r=>r.target===search);
    if(showSearch)tab="projects";
    sync();
    if(showSearch&&visible()&&canUseDesk()&&!document.querySelector("dialog[open]"))
      search.focus({preventScroll:true});
  });
  changes.observe(shell,{attributes:true,attributeFilter:["class"]});
  for(const id of ["title","projects","takes"])changes.observe(el(id),{childList:true});
  for(const id of ["terms-panel","release-handoff","switch-board","search"])changes.observe(el(id),{attributes:true,attributeFilter:["hidden"]});
  narrow.addEventListener("change",sync);
  drawer.addEventListener("change",sync);
  sync();
})();
