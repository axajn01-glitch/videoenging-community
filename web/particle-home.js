// The original #wave stays intact behind this optional layer. A 2D mesh
// shares the app's renderer without reserving a second GPU context for H3.
(() => {
  "use strict";
  if (window.ParticleHome || !window.requestAnimationFrame || !window.matchMedia) return;
  const wave = document.getElementById("wave"), shell = document.getElementById("shell");
  const prompt = document.getElementById("prompt"), composer = document.getElementById("composer");
  if (!wave || !shell || !prompt || !composer) return;
  const signal = wave.parentElement;
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  const stillMode = () => reduced.matches || document.documentElement?.dataset.veMotion === "reduced";
  const busy = () => typeof sidebarItems !== 'undefined' && sidebarItems.some(item =>
    ['planning','discussing','queued','rendering'].includes(item.status));
  // The preview and the live chat share a single implementation. Only the
  // two drifting pools and the border use CSS clocks. Never sample draft text.
  function lights(host, editor, demo=false) {
    const layer = (parent, name) => {
      const el = document.createElement('div');
      el.className = name;
      el.setAttribute('aria-hidden','true');
      parent.append(el);
      return el;
    };
    const floor = document.createElement('div');
    floor.className = 've-chat-glow';
    floor.setAttribute('aria-hidden','true');
    if (demo) host.append(floor);
    else host.after(floor);
    layer(floor,'ve-pool-back');
    layer(floor,'ve-pool-front');
    // The rim is local to the editor. The chat floor and beam stay off on home.
    const rim = layer(editor,'ve-editor-rim');
    const rail = layer(editor,'ve-beam-rail');
    layer(rail,'ve-beam');

    // The sides stay visible even with a long draft in the middle. Each
    // impulse expands separately. Rapid typing recycles the oldest of six.
    const slots = [11,87,29,66,5,94].map(x => {
      const node = layer(floor,'ve-flare');
      node.style.setProperty('--ve-origin',x+'%');
      return {node,animation:null};
    });
    let index = 0, lastInput = -Infinity;
    function clear() {
      for (const slot of slots) {
        slot.animation?.cancel();
        slot.animation = null;
      }
      lastInput = -Infinity;
    }
    function update() {
      const prefs = document.documentElement.dataset;
      rim.hidden = !prefs.veTheme || prefs.veGlo==='off' || (!demo &&
        ['on-board','reviewing-terms'].some(c=>shell.classList.contains(c)));
      const hidden = rim.hidden || (!demo && shell.classList.contains('is-home'));
      const still = suspended || document.hidden || stillMode() || busy();
      floor.hidden = rail.hidden = hidden;
      for (const el of [rim,floor,rail]) {
        if (el.hidden || still) el.dataset.still = '1';
        else delete el.dataset.still;
      }
      if (hidden || still) clear();
    }
    function bloom(sent=false) {
      if (floor.hidden || floor.dataset.still || suspended || document.hidden || stillMode() ||
          (!demo && (shell.classList.contains('is-home') || document.querySelector?.('dialog[open]')))) return;
      const now = performance.now();
      // Some IMEs emit several edits for the same keystroke.
      if (!sent && now-lastInput < 32) return;
      if (sent) clear();
      lastInput = now;
      const slot = slots[index++ % slots.length];
      try {
        slot.animation?.cancel();
        const duration = window.VEMotion?.ms(sent ? 'review' : 'return') ?? (sent ? 420 : 360);
        const easing = window.VEMotion?.ease?.('shift') ?? 'ease-in-out';
        const swell = sent ? 2.9 : 1;
        slot.node.dataset.send = sent ? '1' : '0';
        const anim = slot.node.animate([
          {opacity:0, transform:'translate3d(-50%,12%,0) scale(.15,.08)'},
          {opacity:sent ? 1 : .84, transform:'translate3d(-50%,1%,0) scale('+(.49*swell)+',.39)',offset:.21},
          {opacity:.54, transform:'translate3d(-50%,-8%,0) scale('+(.89*swell)+',.72)',offset:.55},
          {opacity:0, transform:'translate3d(-50%,-32%,0) scale('+(1.44*swell)+',1)'}
        ],{duration,easing});
        slot.animation = anim;
        anim.onfinish = anim.oncancel = () => {if (slot.animation===anim) slot.animation=null;};
      } catch {slot.animation=null;} // Animations must never interrupt a send.
    }
    return {update,bloom,clear};
  }
  const chat = signal.after ? lights(signal,composer) : null;
  let sample = null;
  function preview(host,editor) {
    sample?.clear();
    sample = host ? lights(host,editor,true) : null;
    sample?.update();
    return sample;
  }
  let colors;
  function palette() {
    const root = document.documentElement;
    const style = root?.dataset.veTheme ? window.getComputedStyle?.(root) : null;
    const accent = style?.getPropertyValue('--ve-accent')?.trim();
    const glow = style?.getPropertyValue('--ve-glow')?.trim();
    colors = accent && glow ? [glow,accent,root.dataset.veMode==='light' ? accent : '#f2f7ff'] :
      ['#90beed','#bde1ff','#d7eeff'];
  }
  palette();
  const {sin, cos, exp, min, max} = Math;
  const clamp = n => max(0, min(1, n));
  const bell = n => exp(-n*n);
  const {pow,abs}=Math;
  function surface(u,z) {
    const ridge = bell((u-.055-z*.12)/.22)*bell((z-.34)/.24)
      + 1.05*bell((u-1.01+z*.20)/.23)*bell((z-.53)/.23);
    const fold = .23*sin(15*u+7*z) + .13*sin(31*u-4*z+cos(13*z)) + .065*sin(53*u+21*z)
      + .017*cos(109*u-50*z)+.006*sin(270*u+30*z);
    const height = (.66+fold)*ridge + .14*sin(9*u+z*5)*z + .085*cos(14*u-z*7)
      + .042*sin(22*u+z*13) + .014*sin(55*u-z*28) + .007*cos(105*u+51*z);
    return .54+.74*pow(z,1.7)-height*.62;
  }
  const levels=[{fps:30,rows:73,cols:392,limit:1728},{fps:12,rows:37,cols:253,limit:1024}];
  let active=null,frame=null,level=0,elapsed=0,ripple=-1000,last=null,pendingSend=null,transitionTimer=null;
  let suspended=false,over=false,lastMove=-5000,streak=0;
  let tx=.5,ty=.55,px=.5,py=.55,trail=.5,weight=0,velocity=0;
  function fit(){
    const w=wave.clientWidth,h=wave.clientHeight;
    const q=levels[level],scale=min(window.devicePixelRatio||1,1.5,q.limit/w,q.limit*.56/h);
    const {canvas,ctx}=active;
    canvas.width=Math.max(1,Math.round(w*scale));canvas.height=Math.max(1,Math.round(h*scale));
    ctx.setTransform(scale,0,0,scale,0,0);
    const n=min(q.cols,Math.max(100,Math.ceil(w/3.2))),rows=q.rows,step=w/n,count=n+25;
    const slices=[];let seed=39117;
    const noise=()=>((seed=Math.imul(seed,1664525)+1013904223>>>0)/4294967296);
    for(let j=0;j<rows;j++){
      const z=j/rows,ys=new Float32Array(count),shine=new Float32Array(count);
      for(let c=0;c<count;c++){
        const u=(c-12)/n,y=surface(u,z);
        ys[c]=y*h;
        const slope=surface(u,z+.006)-y;
        shine[c]=(.34+.61*bell((slope-.001)/.009)+.07*sin(10*u+12*z))*(.57+noise()*.49);
      }
      slices.push({ys,shine,z,sz:(.9+z*.7)*(level?1.14:1)});
    }
    active.width=w;active.height=h;active.slices=slices;active.step=step;
    active.length=count;active.lift=new Float32Array(count);
    active.magnitude=new Float32Array(count);active.relX=new Float32Array(count);
    active.halo=ctx.createRadialGradient(0,0,0,0,0,1);
    active.halo.addColorStop(0,'rgba(90,183,255,.36)');active.halo.addColorStop(.52,'rgba(79,158,248,.14)');active.halo.addColorStop(1,'rgba(66,132,245,0)');
  }
  function paint(now,dt){
    const {ctx,width:w,height:h,slices,step,length,lift,magnitude,relX,halo}=active;
    const t=elapsed/1000,age=now-lastMove;
    const want=over?(.43+.57*exp(-max(0,age-125)/390)):0;
    weight+=(want-weight)*(1-exp(-dt/(want>weight?52:260)));
    const prev=px;
    px+=(tx-px)*(1-exp(-dt/60));py+=(ty-py)*(1-exp(-dt/85));
    trail+=(px-trail)*(1-exp(-dt/225));velocity+=(clamp(abs(px-prev)*w/dt*.68)-velocity)*(1-exp(-dt/110));
    if(!over&&weight<.001)weight=0;
    const influence=min(222,max(94,w*.16)),amp=min(74,h*.185)*(1+.37*velocity);
    const pointer=px*w,baseY=h*py,off=(px-.5)*weight*min(43,w*.058);
    const ageKey=clamp((now-ripple)/810),after=clamp((age-40)/1080);
    const breath=sin(.68*t)*min(h*.023,15);
    ctx.clearRect(0,0,w,h);
    for(let k=0;k<length;k++){
      const x=(k-12)*step,u=x/w;
      const r=(x-pointer)/influence,tail=(x-w*trail)/influence;
      const lead=weight*exp(-2.15*r*r),wake=weight*exp(-2.6*tail*tail);
      magnitude[k]=lead+.37*wake;
      relX[k]=r*lead*min(78,influence*.48);
      lift[k]=amp*(lead*(1-.25*cos(6*r-2*t))+.24*wake*cos(5*tail-3*t)
        +.33*weight*bell((abs(r)-after*1.65)*4)*(1-after)*cos(7*r));
      if(ageKey<1)lift[k]+=19*(1-ageKey)*bell((abs(u-.5)-ageKey*.63)*18);
    }
    // The dense base point cloud undulates along with the responsive foreground.
    const strips=min(165,Math.ceil(w/6)),sw=w/strips;
    ctx.globalAlpha=.79;
    for(let j=0;j<strips;j++){
      const x=j*sw,u=(j+.5)/strips;
      const y=breath*cos(u*8+t*.32)+h*.008*sin(23*u+t)-.54*lift[12+Math.round(u*w/step)];
      ctx.drawImage(wave,x/w*wave.width,0,wave.width/strips,wave.height,x,y,sw+.5,h+Math.max(0,-y)*.48);
    }
    if(weight>.008){
      ctx.save();ctx.globalAlpha=min(1,weight*1.1);ctx.translate(pointer,baseY-amp*.3);ctx.scale(influence*1.16,influence*.76);ctx.fillStyle=halo;ctx.fillRect(-1,-1,2,2);ctx.restore()
    }
    ctx.globalAlpha=1;
    for(const {ys,shine,z,sz} of slices){
      // Bring each plane up gradually, including when a slow device
      // produces its first foreground frame well into the handoff.
      const delay=z<.35?0:z<.74?active.stagger:2*active.stagger;
      const reveal=clamp((elapsed-delay)/active.fade);
      if(!reveal)continue;
      const move=off*(.35+.72*z)+sin(t*.62+z*8)*min(8,step*2.3);
      const wavePhase=t*(.62+.7*z)+z*9,stretch=h*(.014+.012*z),baseAlpha=.43+.32*z;
      ctx.fillStyle=colors[z<.35?0:z<.74?1:2];
      for(let k=0;k<length;k++){
        let x=(k-12)*step+move;
        if(x< -28 || x>w+28) continue;
        const u=x/w;
        let y=ys[k]+breath*cos(u*8+t*.32)+stretch*(sin(15*u+wavePhase)+.39*cos(31*u-4*z-t));
        if(y>h+125)continue;
        let force=0;
        if(magnitude[k]>.002){
          const dy=(y-baseY)/max(influence,h*.31);
          const near=.42+.58*exp(-dy*dy*1.7);
          force=magnitude[k]*near;
          y-=lift[k]*near*(.74+.49*z);
          y+=force*(10*sin(wavePhase*3+u*31)+3*cos(z*74-t*3));
          x+=relX[k]*near*(.85+.4*z)+force*4*sin(z*28+t*1.85);
        }else if(ageKey<1)y-=lift[k];
        if(y<0||y>h||x<0||x>w)continue;
        ctx.globalAlpha=reveal*min(.98,shine[k]*(baseAlpha+force*.86));
        const r=sz+min(1.16,force*.97);
        ctx.fillRect(x,y,r,r);
      }
    }
    // A small spray keeps the wake visible over the open valley.
    if(weight>.025){
      ctx.fillStyle='#daefff';
      for(let i=0;i<118;i++){
        const a=(i*.618034+t*(.31+.1*(i%4)))%1,side=sin(i*31.7);
        const u=px+(trail-px)*a,spread=side*(.075+a*.63)*influence;
        const y=(baseY*.53+h*.47*(.49+.08*sin(11*u)))-amp*(.23+1.19*a)+sin(8*a+i)*8;
        ctx.globalAlpha=weight*(1-a)*.93;
        const r=(.8+(i%4)*.41)*(1-.34*a);
        ctx.fillRect(u*w+spread,y,r,r)
      }
    }
    ctx.globalAlpha=1;
  }
  // After sustained slow frames, retain the original still and only redraw a
  // small patch under the pointer. A stationary pointer leaves no clock running.
  const pointerLevel=levels.length;
  function fitPatch(){
    const {canvas,ctx}=active;
    const w=wave.clientWidth,h=wave.clientHeight;
    const width=min(376,w),height=min(512,h);
    canvas.width=width;canvas.height=height;
    Object.assign(canvas.style,{width:width+'px',height:height+'px',right:'auto',bottom:'auto'});
    active.width=w;active.height=h;
    const glow=ctx.createRadialGradient(0,0,0,0,0,1);
    glow.addColorStop(0,'rgba(111,192,255,.38)');
    glow.addColorStop(.5,'rgba(70,154,255,.16)');
    glow.addColorStop(1,'rgba(54,121,236,0)');
    active.glow=glow;
  }
  function paintPatch(now,dt){
    const {canvas,ctx,width:w,height:h,glow}=active;
    const age=max(0,now-lastMove);
    const gain=over ? .55+.45*exp(-age/335) : weight*exp(-dt/110);
    weight=gain;
    const k=1-exp(-dt/45);
    px+=(tx-px)*k;py+=(ty-py)*k;
    if(age>=1350&&over){px=tx;py=ty}
    const cx=px*w,cy=py*h,W=canvas.width,H=canvas.height;
    const x0=max(0,min(w-W,Math.round(cx-W/2))),y0=max(0,min(h-H,Math.round(cy-H/2)));
    canvas.style.left=x0+'px';canvas.style.top=y0+'px';
    ctx.clearRect(0,0,W,H);
    const radius=min(150,W*.41),lift=min(h*.13,66)*gain;
    ctx.save();ctx.globalAlpha=gain;ctx.translate(cx-x0,cy-y0-lift*.41);
    ctx.scale(radius,radius*.85);ctx.fillStyle=glow;ctx.fillRect(-1,-1,2,2);ctx.restore();
    const u0=cx/w,phase=min(1,age/1050);
    const sx=wave.width/w,sy=wave.height/h;
    const sw=W/64;
    // Read from the existing terrain. Both displacements and highlights taper
    // to zero at the patch edges, including near the left and right margins.
    for(let j=0;j<64;j++){
      const x=j*sw,r=(x+x0-cx)/radius;
      if(abs(r)>1)continue;
      const envelope=(1-r*r)**2;
      const dy=lift*envelope*(.72+.18*cos(7*r-phase*4));
      ctx.globalAlpha=gain*.76*envelope;
      ctx.drawImage(wave,(x+x0)*sx,y0*sy,sw*sx,H*sy,x,-dy,sw+.5,H+dy);
    }
    ctx.fillStyle='#cceaff';
    for(let j=0;j<23;j++){
      const z=(j+.4)/23;
      for(let i=-34;i<=34;i++){
        const r=i/35,fall=(1-r*r)**2;
        const u=u0+r*radius/w;
        if(u<0||u>1)continue;
        const y=surface(u,z)*h,near=bell((y-cy)/(H*.48));
        const pull=fall*(.44+.56*near);
        const a=clamp((y-y0)/42)*clamp((H-y+y0)/48);
        const yy=y-y0-lift*pull*(.95+.25*cos(7*r-phase*4+z*3));
        if(yy<0||yy>H)continue;
        ctx.globalAlpha=gain*pull*a*(.72+.22*sin(i*3.3+j*4.8));
        const size=1+gain*pull*1.55;
        ctx.fillRect(u*w-x0+26*r*pull*gain,yy,size,size);
      }
    }
    ctx.globalAlpha=1;
  }
  function stop(){
    if(frame!==null)window.cancelAnimationFrame(frame);
    frame=last=null;over=false;weight=velocity=streak=0;ripple=-1000;
    if(!active)return;
    const {canvas}=active;active=null;
    canvas.removeEventListener("contextlost",fallback);
    canvas.remove();canvas.width=canvas.height=0;delete signal.dataset.motion;
  }
  function fallback(){ level=pointerLevel+1;stop() }
  function canMove(){
    return (!document.getElementById('ve-entrance')?.open || document.getElementById('ve-entrance')?.dataset.joining === "1")&&!suspended&&!document.hidden&&!stillMode()&&level<=pointerLevel;
  }
  function queue(){if(frame===null&&active)frame=window.requestAnimationFrame(tick)}
  function tick(now){
    frame=null;if(!active)return;
    const patch=level===pointerLevel;
    // The text stays in the editor. Throttle only the idle backdrop when writing.
    const writing=!patch&&(!over||now-lastMove>active.pointerHold)&&composer.classList?.contains("writing");
    const target=patch?50:1000/(writing?min(18,levels[level].fps):levels[level].fps);
    const dt=last==null?target:now-last;
    if(dt<target-1)return queue();
    last=now;elapsed+=min(dt,95)*(writing ? .48 : 1);const before=performance.now();
    try{
      if(patch){
        if(active.resize){fitPatch();active.resize=false}
        paintPatch(now,min(250,dt));
        if(!over&&weight<.025)return stop();
        if(over&&now-lastMove>=1350){last=null;return}
        return queue()
      }
      if(active.resize){fit();active.resize=false}
      paint(now,min(100,dt))
    }catch(error){fallback();console.error('粒子绘制失败',error);return}
    const slow=dt>target*1.85 || performance.now()-before>target*.52;
    streak=slow?streak+1:max(0,streak-1);
    if(streak>=6){
      if (++level===pointerLevel){
        const resume=over;
        stop();
        if(resume){over=true;px=tx;py=ty;sync()}
        return;
      }
      signal.dataset.motion='light';active.resize=true;streak=0;
    }
    queue()
  }
  function steer(e){
    if(e.pointerType==='touch'||(!active&&level!==pointerLevel))return;
    if(level===pointerLevel&&!available())return;
    const box=wave.getBoundingClientRect();
    if(!box.width||!box.height)return;
    const u=clamp((e.clientX-box.left)/box.width),v=(e.clientY-box.top)/box.height;
    const now=performance.now();
    if(!over||now-lastMove>1050){px=trail=u}
    tx=u;ty=min(.94,v);
    if(v<.35)ty=.35+.12*clamp((box.top+.35*box.height-e.clientY)/max(1,box.top+.35*box.height));
    if(!over)py=ty;
    over=true;lastMove=now;
    if(!active)sync();
    queue()
  }
  shell.addEventListener('pointermove',steer,{capture:true,passive:true});
  function leave(){
    over=false;
    if(level===pointerLevel)queue();
  }
  shell.addEventListener("pointerleave",leave);
  window.addEventListener('pointerout',e=>{if(e.relatedTarget==null)leave()},{passive:true});
  window.addEventListener('blur',leave);

  function clearTransition() {
    if (transitionTimer !== null) window.clearTimeout(transitionTimer);
    transitionTimer = pendingSend = null;
    if (shell.classList.contains("particle-delivered")) {
      shell.classList.remove("particle-delivered");
      shell.style.removeProperty("--editor-rise");
    }
  }

  // Called only after a successful POST. FLIP the existing editor on the
  // matching render. Never move the caret or block the network response.
  function sent() {
    chat?.bloom(true);
    if (active && canMove()) {
      pendingSend = {top:composer.getBoundingClientRect().top, time:performance.now()};
    }
  }

  function available(){
    return shell.classList.contains('is-home') && canMove() &&
      !shell.classList.contains('reviewing-terms') && !shell.classList.contains('on-board') &&
      !busy() &&
      wave.clientWidth>0 && wave.clientHeight>0;
  }

  function sync() {
    const home = shell.classList.contains("is-home");
    chat?.update();
    sample?.update();
    const blocked = !canMove() || shell.classList.contains("reviewing-terms") ||
      shell.classList.contains("on-board");
    if (blocked) clearTransition();
    if (!home) {
      const ack = pendingSend;
      stop();
      elapsed = 0;
      pendingSend = null;
      if (ack && performance.now()-ack.time < 1600) {
        const delta = ack.top - composer.getBoundingClientRect().top;
        shell.style.setProperty("--editor-rise", delta+"px");
        shell.classList.add("particle-delivered");
        const tail = Math.max(window.VEMotion?.ms("review")??420, window.VEMotion?.ms("card")??300);
        transitionTimer = window.setTimeout(clearTransition, tail+50);
      }
      return;
    }
    if (transitionTimer !== null) clearTransition();
    if (!available() || (level===pointerLevel&&!over)) {
      pendingSend = null;
      return stop();
    }
    if (active) return;
    try {
      const canvas = document.createElement("canvas");
      const ctx = canvas.getContext("2d");
      if (!ctx) return fallback();
      canvas.className = "tidal-field";
      canvas.addEventListener("contextlost", fallback);
      active = {canvas,ctx,resize:true,
        stagger:window.VEMotion?.ms("hover")??120,fade:window.VEMotion?.ms("pop")??180,
        pointerHold:420 /* pointer inactivity threshold, unrelated to scene duration */};
      signal.append(canvas);
      signal.dataset.motion = level===pointerLevel ? "pointer" : level ? "light" : "full";
      queue();
    } catch {
      fallback();
    }
  }

  const observer = new MutationObserver(sync);
  observer.observe(shell, {attributes:true,attributeFilter:["class"]});
  const projects = document.getElementById("projects");
  if (projects) observer.observe(projects,{childList:true});
  new ResizeObserver(() => {
    if (level===pointerLevel) return stop();
    if (active) active.resize = true;
    sync();
  }).observe(wave);
  reduced.addEventListener("change", sync);
  document.addEventListener("ve-appearance-change", () => {palette();sync();});
  document.addEventListener("visibilitychange", sync);
  window.addEventListener("pagehide", () => {suspended = true;sync();});
  window.addEventListener("pageshow", () => {suspended = false;sync();});
  prompt.addEventListener("input", () => {
    chat?.bloom();
    const now = performance.now();
    if (active && now-ripple > 160) ripple = now;
  });
  window.ParticleHome = Object.freeze({sent,sync,preview});
  sync();
})();


// First frame lives in the workbench. Only an idle, blank launch may open it automatically.
(() => {
"use strict";
const dialog=document.getElementById('ve-entrance');
if (!dialog || window.FirstFrame || !dialog.showModal) return;
const $=id=>document.getElementById('ve-'+id);
const opening=$('opening'),corners=$('corners'),ident=$('identity'),canvas=$('vista');
const reduce=window.matchMedia('(prefers-reduced-motion: reduce)');
const stillMode=()=>reduce.matches||document.documentElement?.dataset.veMotion==='reduced';
let ctx,owner=null,trigger=null;
let dest=null,entered=true,startAt=null,raf=0,period,w=0,h=0,dpr=1,sky,front,px=0,py=0,mx=0,my=0,spot=0,aim=0,last=0;
let seconds=0,veil=null,centerWidth=0,balance=0;
const clock=$('clock'),two=n=>String(n).padStart(2,'0');
function setClock(t){
 const f=Math.floor(t*24);
 clock.textContent=[Math.floor(f/86400)%100,Math.floor(f/1440)%60,Math.floor(f/24)%60,f%24].map(two).join(':');
}
const clamp=t=>Math.min(1,Math.max(0,t)),ease=t=>clamp(t)**2*(3-2*clamp(t)),mix=(a,b,t)=>a+(b-a)*t;
// Keep the skyline and foreground as separate bitmaps. Their common design
// coordinates make the five windows meet without a jump. The moon, lantern
// and ripples are drawn at screen scale so a narrow window keeps a round moon.
const W=1728,H=900,shore=632;
let moonX,lampX,lampY,beacon,lag=0;
function plate(){
 const sheet=document.createElement('canvas');
 sheet.width=Math.min(W,Math.ceil((w*1.11)*dpr));
 sheet.height=Math.min(H,Math.ceil(h*dpr));
 const c=sheet.getContext('2d');
 c.setTransform(sheet.width/W,0,0,sheet.height/H,0,0);
 return c
}

function landscape(){
 let seed=790;
 const rand=()=>((seed=(Math.imul(seed,1664525)+1013904223)>>>0)/4294967296);
 const gradient=(c,y,Y,colors)=>{
   const g=c.createLinearGradient(0,y,0,Y);
   colors.forEach((color,i)=>g.addColorStop(i/(colors.length-1),color));
   return g
 };
 const disk=(c,x,y,r,f)=>{c.fillStyle=f;c.beginPath();c.arc(x,y,r,0,Math.PI*2);c.fill()};
 const glow=(c,x,y,r,s)=>{
    const a=c.createRadialGradient(x,y,0,x,y,r);
    a.addColorStop(0,s);a.addColorStop(1,'transparent');disk(c,x,y,r,a)
 };
 moonX=(.5+(mix(.852,.771,balance)-.5)/1.11)*W;
 lampX=Math.round(mix(.813,.785,balance)*W);
 const back=plate(),near=plate();
 sky=back.canvas;front=near.canvas;
 back.fillStyle=gradient(back,0,shore+20,['#060d21','#19325a','#416591','#8ea5c3','#e4c8b2']);
 back.fillRect(0,0,W,H);
 glow(back,moonX,H*.252,490,'#b5d9ff85');glow(back,moonX,H*.252,125,'#fffcef68');
 back.fillStyle='white';
 for(let i=0;i<980;i++){
   const x=rand()*W,y=rand()*430,z=rand()**4*1.3+.4;
   back.globalAlpha=(1-y/430)*rand()*.9;back.fillRect(x,y,z,z)
 }
 back.globalAlpha=1;back.fillStyle='#dae8ff10';
 for(let i=0;i<235;i++){
   let x=rand()*W,y=345+Math.sin(x/190)*22+rand()*147;
   back.beginPath();back.ellipse(x,y,rand()*370,rand()*3.6,-.04+Math.sin(x*.01)*.02,0,Math.PI*2);back.fill()
 }

 // Sum progressively shorter octaves of seeded noise for craggy ridges.
 function ridge(layer){
   const z=new Float32Array(2048);
   for(let step=256;step>=1;step>>=1){
     const gain=step**.78*1.26;
     let p=rand()-.5;
     for(let j=0;j<2048;j+=step){
       const q=rand()-.5;
       for(let u=0;u<step;u++)z[j+u]+=(p+(q-p)*u/step)*gain;
       p=q
     }
   }
   const peaks=new Float32Array(W+1),k=layer%2?1:-1;
   const c=layer===4?near:back;
   const col=['#627997','#395475','#293f5d','#162a45','#0c1a2d'][layer];
   c.fillStyle=gradient(c,280,640,[col,col,layer===4?col:'#acc3d6']);
   c.beginPath();c.moveTo(0,shore+1);
   for(let x=0;x<=W;x++){
     const u=x/W,b=u-.49;
     let y=425+layer*47+Math.sin(u*11+layer*2.2)*34-((b*k+.32)**2)*(212+layer*21)+z[x];
     if(layer===4)y=655-210*Math.pow(Math.abs(b*2),3)+z[x]*.43-52*Math.exp(-Math.pow((u-.79)/.1,2));
     peaks[x]=y;c.lineTo(x,y)
   }
   c.lineTo(W,shore+1);c.closePath();c.fill();
   return peaks
 }
 function pine(x,y,size){
   near.beginPath();near.moveTo(x,y-size);near.lineTo(x+size*.155,y+2);
   near.lineTo(x-size*.155,y+2);near.fill()
 }
 for(let l=0;l<4;l++)ridge(l);
 const hills=ridge(4);
 near.fillStyle='#0e1b2b';
 for(let i=0;i<4200;i++){
   const x=Math.floor(rand()*W),y=hills[x]+1;
   const size=(3+rand()**2*37)*(Math.abs(x/W-.5)*2)**1.8;
   if(y<=shore)pine(x,y,size)
 }
 lampY=hills[lampX]+4;
 // Compensate for the height of the side panel when drawing the lighthouse.
 const towerWidth=Math.min(2.45,Math.max(.8,Math.sqrt(h*W/(w*1.11*H))));
 const towerHeight=Math.min(1.2,Math.max(.38,1/towerWidth));
 near.save();near.translate(lampX,lampY);near.scale(towerWidth,towerHeight);
 near.fillStyle='#0b1321';near.beginPath();near.moveTo(-12,7);near.lineTo(-7,-56);
 near.lineTo(7,-56);near.lineTo(12,7);near.fill();near.fillRect(-11,-58,22,4);
 near.fillRect(-8,-69,16,11);near.fillRect(-1,-82,2,11);near.fillRect(-32,-12,26,18);
 near.beginPath();near.moveTo(-11,-69);near.lineTo(0,-77);near.lineTo(11,-69);near.fill();
 near.fillStyle='#ffe7ae';near.fillRect(-5,-67,10,7);near.fillRect(-26,-9,5,5);near.fillRect(-17,-9,5,5);
 glow(near,0,-63,31,'#ffbe67bb');glow(near,0,-63,9,'#fff9d7ee');near.restore();
 lampY-=63*towerHeight;
 near.fillStyle=gradient(near,shore,H,['#6c89a7','#344f70','#122944','#081528']);
 near.fillRect(0,shore,W,H-shore);
 for(let i=0;i<17000;i++){
   const x=rand()*W,u=rand(),y=shore+u*(H-shore),d=Math.abs(x-moonX)/(13+67*u),l=(rand()**1.8)*40+1;
   near.globalAlpha=(.03+rand()*.17)*(1-u*.6);near.fillStyle=rand()<.6?'#071329':'#d9e7fa';
   near.fillRect(x,y,l,1+rand()*1.5);
   if(d<1.45){
     near.globalAlpha=rand()*(1-u*.74)*(1-d/1.45);near.fillStyle='#fff2e5';
     near.fillRect(x,y,l*.75,1.2+u*1.4)
   }
 }
 near.globalAlpha=1;near.fillStyle='#07101d';
 for(const side of [-1,1]){
   for(let i=0;i<765;i++){
     const x=side===1?W-i:i,y=652+Math.pow(i/690,1.12)*286+Math.sin(i*.012+side)*26+11*Math.sin(i*.034)+rand()*7;
     if(y>H+30)continue;
     near.fillRect(x,y,1,300);
     if(rand()<.62)pine(x,y,Math.pow(1-i/765,4)*rand()**1.6*110+3)
   }
 }
 for(const color of ['#09152216','#e4edff13']){
   back.fillStyle=color;
   for(let i=0;i<Math.min(39000,w*h*.055);i++)back.fillRect(rand()*W,rand()*shore,1.22,1.22)
 }
 veil=ctx.createLinearGradient(0,0,0,h);
 veil.addColorStop(0,'#06090f1f');veil.addColorStop(.54,'#040b1843');veil.addColorStop(1,'#03091515');
 beacon=ctx.createRadialGradient(0,0,0,0,0,1);
 beacon.addColorStop(0,'#ffffda');beacon.addColorStop(.16,'#ffca74b8');beacon.addColorStop(1,'#ffb76200')
}

function resize(){
 if(entered||!dialog.open)return;
 w=dialog.clientWidth;h=dialog.clientHeight;
 if(!w||!h)return finish(false);
 // One continuous width for the centre panel and type. A larger window
 // never makes the centre panel smaller, even across side-panel widths.
 centerWidth=Math.max(.396*w,Math.min(.604*w,300+.065*w));
 balance=clamp((.604-centerWidth/w)/.208);
 dialog.style.setProperty('--ve-word-size',centerWidth*.121+'px');
 dpr=Math.min(1.5,window.devicePixelRatio||1,1920/w,1250/h);
 canvas.width=Math.max(1,Math.round(w*dpr));canvas.height=Math.max(1,Math.round(h*dpr));
 ctx.setTransform(dpr,0,0,dpr,0,0);landscape();
 return true
}

function paint(t){
 // Fractions of one shared clock. Let the live terrain start behind the
 // opaque panorama before revealing it and settling on the editor.
 const phase=(from,to)=>ease((t-from)/(to-from));
 const join=phase(.08,.51),shift=phase(.36,.82),vanish=phase(.4,1);
 const still=stillMode(),s=still?0:seconds,move=1-join,drift=still?0:move;
 const gap=Math.min(8,Math.max(3.5,w*.0052))*move;
 const sway=drift*Math.min(w*.006,10)*Math.sin(s*.93);
 const left=(w-centerWidth)/2+sway,right=w-left;
 const cut=mix(.075,.109,balance)*w+sway*.6;
 const split=[0,cut,left,right,w-cut,w];
 const y0=h*.084;
 const slide=Math.min(1,w/mix(2400,1024,balance)),ww=w*1.11,hh=h*1.005;
 const tx=(w-ww)/2,ty=.009*h+join*h*.12;
 if(!t)setClock(s);
 ctx.clearRect(0,0,w,h);
 // Once joined, paint the picture in one pass, without antialiased seams.
 for(let j=0;j<5;j++){
   if(!move&&j!==2)continue;
   const i=j-2,d=Math.abs(i);
   const lead=still?1:ease((s*1000/period-d/12)*1.2);
   const float=drift*(Math.sin(s*.86+1.7*i)*Math.min(h*.009,6)+py*i*1.5);
   const pad=move*(y0+h*.074*d+h*(1-lead)*(.085+.064*d))+float;
   const x=move?split[j]+gap/2:0,b=move?split[j+1]-gap/2:w;
   const y=Math.max(0,pad),bottom=h-y;
   if(bottom<=y+1||b<=x+1)continue;
   const dx=slide*drift*(Math.sin(s*.42)*11+px*13+Math.sin(s*.75+i)*d*3.6+i*4*(1-lead));
   const dy=drift*(py*5+Math.sin(s*.6+i)*2.6)*Math.min(1,h/600);
   const fx=tx+dx*1.82,fy=ty+dy*1.45;
   const bright=1-(1-lead)*move*(d ? .72 : .25);
   ctx.save();ctx.beginPath();ctx.roundRect(x,y,b-x,bottom-y,Math.min((b-x)/2,6*move));ctx.clip();
   ctx.globalAlpha=bright;
   ctx.drawImage(sky,tx+dx,-2+dy,ww,hh+ty+2);
   if(j===3||!move){
     const r=Math.min(w*.033,h*.052);
     const moon=Math.max(x+r+1,Math.min(b-r-1,tx+dx+moonX*ww/W));
     ctx.fillStyle='#f1f6ff';ctx.beginPath();ctx.arc(moon,-2+dy+(hh+ty+2)*.252,r,0,Math.PI*2);ctx.fill()
   }
   if(!still){
     ctx.fillStyle='#e0f2ff';
     for(let k=0;k<72;k++){
       const sx=((k*.618034+1-(s*(1+k%6)/w)%1)%1)*w;
       if(sx<x||sx>b)continue;
       const sy=h*(.08+.38*((k*.379177)%1))+Math.sin(s*.84+k)*6;
       const a=.5+.5*Math.sin(s*1.63+k*13);
       ctx.globalAlpha=(.12+.51*a)*bright;ctx.fillRect(sx,sy,.85+1.05*a,.85+1.05*a)
     }
   }
   ctx.globalAlpha=bright;ctx.drawImage(front,fx,fy,ww,hh);
   if((j===3||!move)&&!still){
     const lantern=fx+lampX*ww/W,lamp=fy+lampY*hh/H,pulse=.5+.5*Math.sin(2.1*s);
     ctx.save();ctx.translate(lantern,lamp);
     const radius=Math.min(w*.055,h*.061)*(.58+.28*pulse);
     ctx.scale(radius,radius);ctx.globalAlpha=bright*(.35+.64*pulse);ctx.fillStyle=beacon;ctx.fillRect(-1,-1,2,2);ctx.restore();
     ctx.fillStyle='#fff4e3';
     for(let k=0;k<77;k++){
       const u=k/77,phase=k*7.97+s*(1.18+u*2);
       const sx=fx+moonX*ww/W+Math.sin(k*5.12+.24*s)*(w*(.005+.022*u));
       const sy=fy+hh*(shore/H+u*.204)+Math.sin(phase)*1.2;
       ctx.globalAlpha=bright*(1-u)*(.12+.12*Math.sin(phase));
       ctx.fillRect(sx,sy,ww*(.0025+.009*u),.9+u)
     }
   }
   ctx.globalAlpha=1;ctx.fillStyle=veil;ctx.fillRect(x,y,b-x,bottom-y);
   if(d){ctx.fillStyle='rgba(4,8,18,'+(.09*d*move)+')';ctx.fillRect(x,y,b-x,bottom-y)}
   if(spot>.01&&move>.01&&Math.abs((px+1)*w/2-(x+b)/2)<(b-x)/2+92){
     const a=(px+1)*w/2,cy=(py+1)*h/2,r=92;
     ctx.fillStyle='#d5eeff';
     for(let u=Math.floor((a-r)/4)*4;u<a+r;u+=4)for(let v=Math.floor((cy-r)/4)*4;v<cy+r;v+=4){
       const mag=clamp(1-((u-a)**2+(v-cy)**2)/(r*r));
       if(mag>0){ctx.globalAlpha=mag*spot*.51*move;ctx.fillRect(u,v,1.55,1.55)}
     }
   }
   ctx.globalAlpha=.16*move;ctx.strokeStyle='#daeaff';ctx.lineWidth=1;
   ctx.beginPath();ctx.roundRect(x,y,b-x,bottom-y,Math.min((b-x)/2,6*move));ctx.stroke();ctx.restore()
 }
 if(t>0){
   const r=document.getElementById('composer').getBoundingClientRect();
   if(r.width&&r.height)dest=[r.left,r.top,r.width,r.height];
 }
 const initial=[left+gap/2-7,y0-7,right-left-gap+14,h-2*y0+14],end=dest||[.23*w,h*.41,.54*w,h*.18];
 const [x,y,width,height]=initial.map((a,i)=>mix(a,end[i]+(i>1?12:-6),shift));
 Object.assign(corners.style,{left:x+'px',top:y+'px',width:width+'px',height:height+'px',opacity:String(.75*phase(0,.08)*(1-phase(.77,1)))});
 const fade=phase(.06,.33);ident.style.opacity=1-fade;ident.style.transform='translate(-50%,-50%) scale('+(1+fade*.062)+')';opening.style.opacity=1-vanish;
 for(let item of opening.querySelectorAll('.label,#ve-skip,#ve-film'))item.style.opacity=1-fade;
}
function wake(){if(!raf&&!document.hidden&&!entered&&dialog.open&&(!stillMode()||startAt!==null))raf=requestAnimationFrame(tick)}
function tick(now){
 try{draw(now)}catch{finish()}
}
function draw(now){
 raf=0;if(document.hidden||entered||!dialog.open)return;
 const resized=dialog.clientWidth!==w||dialog.clientHeight!==h;
 if(resized&&!resize())return;
 if(startAt!==null){
   if(startAt===-1)startAt=now;
   if(last)seconds+=Math.min(.12,(now-last)/1000);
   last=now;
   const t=clamp((now-startAt)/period);if(t>=1)return finish();
   // Start the live mountain behind the dissolving panorama, not after its last frame.
   if(t>=.35&&!dialog.dataset.joining){
     dialog.dataset.joining='1';window.ParticleHome?.sync()
   }
   paint(t);wake();return
 }
 if(stillMode())return;
 if(!resized&&now-last<(lag>=6?75:30)){wake();return}
 if(last&&lag<6)lag=now-last>68?lag+1:Math.max(0,lag-1);
 const dt=last?Math.min(.12,(now-last)/1000):1/30;
 last=now;seconds+=dt;
 const k=1-Math.exp(-dt*9.5);
 px=mix(px,mx,k);py=mix(py,my,k);spot=mix(spot,aim,k);paint(0);wake()
}

function allowed(){
 return canUseDesk()&&!sending&&!uploads.has(project.id)&&!busyStates.has(project.status)&&
   !sidebarItems.some(item=>busyStates.has(item.status))&&document.getElementById('error').hidden&&
   document.getElementById('release-handoff').hidden;
}
function finish(focus=true){
 if(entered)return;
 entered=true;
 cancelAnimationFrame(raf);raf=0;startAt=null;sky=front=veil=beacon=null;
 canvas.width=canvas.height=1;
 const same=owner===project?.id;
 delete dialog.dataset.joining;
 if(dialog.open)dialog.close();
 window.ParticleHome?.sync();
 if(focus&&same&&allowed()&&!document.querySelector('dialog[open]')){
   const next=document.getElementById('shell').classList.contains('is-home')?
      document.getElementById('prompt'):trigger;
   next?.focus({preventScroll:true})
 }
 trigger=owner=null;
}
function begin(){
 if(entered||startAt!==null)return;
 if(stillMode())return finish();
 startAt=-1;wake()
}
// The preference belongs to this local profile. Keep manual replay available
// even when the system or the creator has disabled automatic playback.
const prefKey=()=>'videoenging:skip-first-frame:'+user;
const sessionSkip=new Map();
function skipAuto(){
 const fixed=window.VEAppearance?.auto();
 if(typeof fixed==="boolean")return !fixed;
 const key=prefKey();
 if(sessionSkip.has(key))return sessionSkip.get(key);
 try{return window.localStorage.getItem(key)==="1"}catch{return false}
}
const pref=document.createElement('input'),prefLabel=document.createElement('label');
pref.type='checkbox';pref.id='ve-auto-intro';prefLabel.className='ve-auto-intro';
prefLabel.append(pref,document.createTextNode('空白项目启动时播放开场'));
$('replay').after(prefLabel);
function setAuto(checked){
 pref.checked=!!checked;
 if(window.VEAppearance?.saveAuto)return window.VEAppearance.saveAuto(pref.checked);
 const key=prefKey();
 try{
   if(pref.checked)window.localStorage.removeItem(key);
   else window.localStorage.setItem(key,"1");
   sessionSkip.delete(key);
   return true
 }catch{
   sessionSkip.set(key,!pref.checked);
   return false
 }
}
pref.onchange=()=>setAuto(pref.checked);
function show(manual=false){
 if(!entered||!allowed()||document.hidden||document.querySelector('dialog[open]'))return;
 const key='videoenging:first-frame:'+user;
 if(!manual){
   if(!document.getElementById('shell').classList.contains('is-home')||
     document.getElementById('prompt').value||project.messages.length||project.resume||
     project.versions?.length||project.status!=='draft'||stillMode()||skipAuto())return;
   try{if(sessionStorage.getItem(key))return}catch{}
 }
 ctx=canvas.getContext('2d');
 if(!ctx)return;
 owner=project.id;trigger=document.activeElement;
 entered=false;seconds=last=lag=0;px=py=mx=my=spot=aim=0;
 dest=startAt=null;period=window.VEMotion?.ms("intro")??900;opening.style.opacity=1;
 try{
   dialog.showModal();window.ParticleHome?.sync();
   if(!resize())return;
   paint(0);wake();
   $('go').focus({preventScroll:true});
   try{sessionStorage.setItem(key,'1')}catch{}
 }catch{finish(false)}
}
dialog.addEventListener('cancel',event=>{event.preventDefault();finish()});
dialog.addEventListener('close',()=>{if(!dialog.open)finish(false)});
dialog.addEventListener('keydown',e=>{
 if(e.isComposing||e.keyCode===229)return;
 if(e.key==='Escape'){e.preventDefault();e.stopPropagation();finish()}
 if(e.key==='Enter'&&e.target!==$('skip')){e.preventDefault();if(!e.repeat)begin()}
});
$('go').onclick=begin;$('skip').onclick=()=>finish();
$('replay').onclick=()=>{
 const box=document.getElementById('software-dialog');
 if(!allowed()){return}
 box.close();show(true)
};
document.getElementById('software-dialog').addEventListener('toggle',e=>{
 if(e.newState==='open'){
   pref.checked=!skipAuto();
   $('replay').disabled=!allowed();
   $('replay').title=$('replay').disabled?'请在工作台空闲时重播':'';
 }
});
canvas.addEventListener('contextlost',()=>finish(false));
// A resize gesture can fire far more often than the clock. Rebuild the two
// static layers only once per frame, with no extra request loop when idle.
window.addEventListener('resize',()=>{
 if(entered)return;
 if(stillMode()){try{if(resize())paint(0)}catch{finish(false)}return}
 wake()
});
window.addEventListener('pagehide',()=>finish(false));
document.addEventListener('visibilitychange',()=>{
 last=0;
 if(document.hidden){cancelAnimationFrame(raf);raf=0}
 else if(!entered){if(!allowed())finish(false);else wake()}
});
reduce.addEventListener('change',()=>{if(!entered)finish()});
document.addEventListener('ve-appearance-change',()=>{if(!entered&&stillMode())finish()});
opening.addEventListener('pointermove',e=>{if(startAt!==null||stillMode()||e.pointerType==='touch')return;mx=e.clientX/w*2-1;my=e.clientY/h*2-1;aim=e.target.closest('#ve-identity')?0:1;wake()});
opening.addEventListener('pointerleave',()=>{mx=my=aim=0;wake()});

window.FirstFrame=Object.freeze({
 autoEnabled:()=>!skipAuto(),
 setAuto,
 launch:()=>show(false),
 close:()=>finish(false),
 sync:()=>{if(!entered&&(owner!==project?.id||!allowed()))finish(false)}
});
})();
