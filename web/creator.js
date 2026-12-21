/* Per-user, session-only working copies. These tools never submit a production job. */
"use strict";
(() => {
  const opposites=[
    ["右手","左手"],["向右","向左"],["推进|推近|拉近|前推","拉远|后退|后拉|拉开镜头"],
    ["站起|起身","坐下"],["闭眼|闭上眼","睁眼|睁开眼"],["拿起|举起","放下|放回"],
  ];
  const terms=[
    ["停半拍",/停(?:顿)?(?:了)?半拍|稍停半拍/],["停顿",/停顿|停一下|顿一下/],
    ["放回",/放回|放下|放到/],["轻触",/轻触|轻碰|轻轻(?:碰|触)/],["杯沿",/杯沿|杯口/],
    ["慢慢",/慢慢|缓缓|缓慢|慢一点|多停留.{0,2}拍/],["微笑",/微笑|笑了|笑起来/],["回头",/回头|转过头|转头/],
    ["抬眼",/抬眼|抬起眼/],["眯眼",/眯.{0,3}眼|眼睛.{0,6}眯/],["望向远方",/望向远方|看向远方/],
    ["起身",/站起|起身/],["离开",/离开|走开/],["走近",/走近|走向/],["伸手",/伸手|伸出[左右]手/],
    ["拿起",/拿起|端起|举起/],["右手",/右手/],["左手",/左手/]
  ];
  const negation=/(不要|禁止|不可|别再|不能|避免|不再|别|不许|不得|不)(\s*(?:再|继续)?\s*(?:使用|改用|用|让镜头|镜头)?\s*(?:缓慢|慢慢|向后|向前)?\s*)$/u;
  const denied=m=>m && m.input.slice(0,m.index).match(negation);
  function positive(text,pattern) {
    return [...text.matchAll(new RegExp(pattern,"gu"))].find(m=>!denied(m));
  }
  const camera=/镜头|推进|推近|拉近|拉远|运镜|后退|摇移|固定机位/;
  const signature=shot=>JSON.stringify([shot.index,shot.title,shot.action,shot.image]);
  function focusCommand(text, index) {
    const refs=[...text.normalize("NFKC").matchAll(/第\s*([0-9]+|[一二三四五六七八九十]{1,2})\s*(?:个)?镜/gu)];
    if(!index||!refs.length)return text;
    const numbers=["零","一","二","三","四","五","六","七","八","九","十","十一","十二"];
    const part=refs.map((match,i)=>({
      n:Number(match[1])||numbers.indexOf(match[1]),
      text:match.input.slice(match.index,refs[i+1]?.index)
    }));
    const relevant=part.filter(p=>p.n===index);
    if(relevant.length)return relevant.map(p=>p.text).join("，");
    // Insertions can refer to an anchor rather than the selected shot.
    return /加|插|补一镜|续写/.test(text) ? "" : null;
  }
  function checkText(command, original, draft, adjacent=[], index) {
    command=focusCommand(command,index);
    const out=[], seen=new Set();
    const flag=(type,label,from,to,why)=>{
      if(seen.has(label))return;
      seen.add(label);
      out.push({type,label,from,to,why});
    };
    if(!draft.trim()||command===null)return [];
    if(!original && /加|插|补|继续|接着/.test(command))
      command=command.split(/[，,；;]/).filter(part=>!/第.{1,4}镜/.test(part)||/加|插|补|继续|接着/.test(part)).join("，");
    for (const pair of opposites){
      for(const [i,source] of pair.entries()){
        const expect=positive(command,source), both=positive(command,pair[1-i]);
        const got=positive(draft,source), wrong=positive(draft,pair[1-i]);
        const forbidden=command.match(source);
        if(!expect && denied(forbidden)){
          if(got && !both)flag("违反否定",got[0],got[0],"不要"+got[0],"原话明确排除了这个动作或方向");
          continue;
        }
        const keep=!camera.test(command) && (source.includes("推进") || source.includes("拉远"));
        const old=positive(original,source);
        const v=expect?.[0] || (!both && keep && old?.[0]);
        if(!v||both||got)continue;
        const negated=draft.match(source);
        if(denied(negated)){
          const [,no,between]=denied(negated);
          flag("相反",v,no+between+negated[0],between+negated[0],"检查原词前的否定，不改变人物或邻镜");
        }else if(wrong)flag("相反",v,wrong[0],v,"核对原要求中的方向或手别");
        else flag("遗漏",v,"",v,"原要求或保留的运镜未出现");
      }
    }
    const sequence=[];
    for(const [name,pattern] of terms) {
      const ask=command.match(pattern),got=positive(draft,pattern)||draft.match(pattern),had=original.match(pattern);
      const negative=denied;
      if(ask && negative(ask)) {
        if(got&&!negative(got))flag("违反否定",name,got[0],"不要"+ask[0],"原话明确排除了该动作");
      } else if(ask) {
        if(!got)flag("遗漏",name,"",ask[0],"请核对是否用了近义表达");
        else if(negative(got)){
          const [,no,between]=denied(got);
          flag("相反",name,no+between+got[0],between+got[0],"检查动作前的否定词");
        }
        else if(!/右手|左手|杯沿|慢慢/.test(name))sequence.push([ask.index,got.index]);
      } else if(got&&!negative(got)&&(/换成|替换为/.test(command)&&!/特写|近景|中景|全景|远景|机位|运镜|画幅/.test(command)&&had&&/眯眼|回头|微笑|起身/.test(name)
          || original&&!had&&/望向远方|离开|回头/.test(name))) {
        flag("多出",name,got[0],"","建议中包含未要求的动作，请决定是否保留");
      }
    }
    sequence.sort((a,b)=>a[0]-b[0]);
    if(sequence.some((x,i)=>i&&x[1]<sequence[i-1][1]))
      flag("顺序","动作先后","","","所写顺序与原话不同，请在下方手动调整");
    if(!original && adjacent.some(text=>terms.some(([name,re])=>/眯眼|回头|拿起|微笑|放回/.test(name)&&re.test(text)&&re.test(draft))
        && camera.test(text)&&camera.test(draft)))
      flag("相似","与邻镜动作相似","","","未必有新的可见动作，请对照邻镜");
    return out;
  }
  function correct(text,row) {
    if(!row.from)return row.to ? text.replace(/[。；\s]+$/u,"")+"，"+row.to+"。" : text;
    if(text.split(row.from).length!==2)throw Error("同词多处出现或已改动，请手动指定。");
    return text.replace(row.from,()=>row.to).replace(/，([，。])/g,"$1");
  }
  function timing(rows,seconds) {
    if(!Number.isFinite(seconds)||seconds<=0||!rows.length)throw Error("缺少本镜时长。");
    let at=0;
    const result=rows.map(({text,ms})=>{
      if(!text.trim() || !Number.isInteger(ms) || ms<=0)throw Error("动作不能为空，每段时长必须大于零。");
      const row={text,from:at,to:at+ms};at+=ms;return row;
    });
    if(at!==Math.round(seconds*1000))throw Error("总长 "+at/1000+" 秒，与本镜 "+seconds+" 秒相差 "+Math.abs(at-Math.round(seconds*1000))/1000+" 秒。");
    return result;
  }
  function insert(text,end,addition,limit) {
    if(!Number.isInteger(end)||end<0||end>text.length||text.length+addition.length>limit)
      throw Error("请检查插入位置和草稿长度，原文已保留。");
    return text.slice(0,end)+addition+text.slice(end);
  }
  function clockRows(seconds,text=""){
    const total=Math.round(seconds*1000);
    const parts=text.split(/[、，,。；;！!？?\n]+/u).map(x=>x.trim()).filter(Boolean);
    if(!parts.length)parts.push("本镜动作");
    const count=Math.max(1,Math.min(12,parts.length,total));
    return Array.from({length:count},(_,i)=>({
      text:i+1===count ? parts.slice(i).join("，") : parts[i],
      ms:Math.round((i+1)*total/count)-Math.round(i*total/count)
    }));
  }
  function affected(links,index){
    const affected=[];
    for(let i=index;["continuous","inherit"].includes(links?.[i]?.mode);i++)
      affected.push({left:i,shot:i+1,reason:i===index?"直接受影响":"可能相关"});
    return affected;
  }
  function planDraft({text,plan},suggestion){
    // Replace only a uniquely identifiable, unchanged suggestion line.
    const lines=text.split("\n"), at=plan ? lines.indexOf(plan) : -1;
    if(at>=0 && at===lines.lastIndexOf(plan))lines[at]=suggestion;
    else lines.push(suggestion);
    return lines.join("\n");
  }
  function rememberText(line){
    const last=line.history.at(-1);
    if(last?.text===line.text && last.plan===line.plan)return;
    line.history.push({text:line.text,plan:line.plan});
    if(line.history.length>24)line.history.shift();
  }
  if(typeof module==="object" && module.exports){
    module.exports={checkText,correct,timing,clockRows,insert,signature,affected,planDraft,rememberText};return;
  }
  const drafts=new Map(), refs=new Map(), followups=new Map();
  let session=null, composing=false, dragging=null;
  const input=el("prompt"), toolbar=el("creator-tool"), tray=el("shot-reference");
  toolbar.setAttribute("aria-label","创作草稿");
  const scoped=()=>JSON.stringify([user,project.id]);
  const buildKey=model=>JSON.stringify([scoped(),model.key,model.shots.map(signature)]);
  const current=()=>canUseDesk()?storyboardModel(project):null;
  function addText(text) {
    if(composing)throw Error("请先完成输入法选字。");
    const end=input.selectionEnd??input.value.length;
    insert(input.value,end,text,input.maxLength);
    input.setRangeText(text,end,end,"end");
    input.dispatchEvent(new Event("input",{bubbles:true}));input.focus();
  }
  function quote(shot,include=false) {
    const model=current();
    if(!model||!model.shots.some(s=>signature(s)===signature(shot)))return error("来源已改变，请重新选择镜头。");
    try{
      const tag="第"+shot.index+"镜，";
      addText(tag+(include?(shot.action||shot.title):""));
      refs.set(scoped(),{key:buildKey(model),label:model.label,tag,index:shot.index});
      refresh();
    }catch(e){error(e.message)}
  }
  function beforeSend(text){
    const ref=canUseDesk()&&refs.get(scoped());
    if(!ref)return true;
    if(!current()||buildKey(current())!==ref.key||!text.includes(ref.tag.slice(0,-1))){
      error("引用来源或镜号已变化。请重新引用，或移除来源后再发送。");return false;
    }
    return true;
  }
  function dragHandle(card,shot){
    const drag=node("span","引用","creator-handle");drag.draggable=true;
    drag.title="拖到输入框，或单击插入镜号";
    drag.ondragstart=e=>{
      if(!current()||composing)return e.preventDefault();
      e.stopPropagation();
      dragging={shot,key:buildKey(current())};
      e.dataTransfer.effectAllowed="copy";e.dataTransfer.setData("application/x-videoenging-shot",String(shot.index));
    };
    drag.ondragend=()=>{dragging=null;input.classList.remove("cr-drop")};
    card.querySelector(".shot-thumb").append(drag);
  }
  input.addEventListener("compositionstart",()=>{composing=true});
  input.addEventListener("compositionend",()=>{composing=false});
  input.addEventListener("dragover",e=>{if(dragging){e.preventDefault();input.classList.add("cr-drop")}});
  input.addEventListener("dragleave",()=>input.classList.remove("cr-drop"));
  input.addEventListener("drop",e=>{
    if(!dragging)return;
    e.preventDefault();input.classList.remove("cr-drop");
    if(current()&&buildKey(current())===dragging.key)quote(dragging.shot);
    dragging=null;
  });
  function refresh(){
    const model=current(), key=model&&buildKey(model);
    toolbar.hidden=!model && !(canUseDesk()&&busyStates.has(project.status));
    const ref=canUseDesk()&&refs.get(scoped());
    tray.hidden=!ref;tray.replaceChildren();
    if(ref){
      const valid=key===ref.key;
      tray.append(node("span",(valid?"":"来源已变 · ")+ref.label+" · 第 "+ref.index+" 镜"),
        action("移除引用",()=>{refs.delete(scoped());refresh()}));
      if(valid)tray.append(action("附动作",()=>{
        if(!current()||buildKey(current())!==ref.key)return;
        const shot=current().shots.find(s=>s.index===ref.index);addText(shot.action||shot.title)
      }));
    }
    if(session) {
      if(!canUseDesk()||session.owner!==scoped()||session.ticket!==switching)return close();
      if(key!==session.key || session.basis!==veBasis(project)){
        session.warn.hidden=false;
        session.warn.textContent="项目已有新结果。草稿仍保留，重新打开后对照新旧内容。";
        session.submit.disabled=true;
      }
    }
  }
  function close(){
    if(session){
      const s=session;session=null;
      clearTimeout(s.timer);
      if(s.dialog.open)s.dialog.close();s.dialog.remove();
      s.focus?.focus?.({preventScroll:true});
    }
  }
  function release(d){ if(d.url)URL.revokeObjectURL(d.url);d.lines?.forEach(release); }
  function clear(){
    close();refs.clear();followups.clear();for(const d of drafts.values())release(d);
    drafts.clear();dragging=null;composing=false;tray.replaceChildren();tray.hidden=true;toolbar.hidden=true;
  }
  const button=(text,fn,cls="")=>{
    const b=node("button",text,cls);b.type="button";b.onclick=fn;return b;
  };
  function field(title,value,change,lines=2){
    const label=node("label",title), area=node("textarea");area.value=value||"";area.rows=lines;area.maxLength=800;
    area.oninput=()=>change(area.value);label.append(area);return label;
  }
  function corrections(host,area,command,original,adjacent=[],locked=false,index) {
    const box=node("section",null,"cr-issues"),undos=[];
    function paint(){
      const rows=checkText(command(),original,area.value,adjacent,index);
      box.replaceChildren();
      const undo=button("撤销纠正",()=>{area.value=undos.pop();area.dispatchEvent(new Event("input"))});
      undo.disabled=!undos.length||locked;
      box.append(node("small",rows.length?"文字疑点 · 逐项核对":"未检出明确冲突，仍需核对原意"),undo);
      for(const row of rows){
        const line=node("div",null,"cr-issue");
        line.append(node("span",row.type+" · "+row.label),node("small",row.why));
        if((row.from||row.to)&&!locked)line.append(button(row.from?"按原意纠正":"补入要求",()=>{
          try{
            const changed=correct(area.value,row);
            if(changed.length>area.maxLength)throw Error("超出文字长度，请先精简。");
            undos.push(area.value);area.value=changed;area.dispatchEvent(new Event("input"));
          }catch(e){line.append(node("small",e.message))}
        }));
        line.append(button("保留现稿",()=>{line.replaceChildren(node("small","已保留 · "+row.label))}));
        box.append(line);
      }
    }
    area.addEventListener("input",e=>{if(e.isTrusted)undos.length=0;paint()});host.append(box);paint();return paint;
  }
  const plans=[
    ["克制","动作收小，目光停留","中景固定","只留近处环境声","不改变镜长"],
    ["紧张","快速起势，临近接触时骤停","近景缓推","压低环境声，突出接触声","需核对动作与音效落点"],
    ["舒缓","慢起慢收，留出余韵","中景缓慢拉远","保留连续环境声","可能需要更多源片余量"]
  ];
  function open(start) {
    if(!canUseDesk())return;
    close();
    const model=current(), owner=scoped(), key=model&&buildKey(model);
    const shots=model?.shots||[{index:1,title:"后续构思",action:""}];
    const slot=JSON.stringify([owner,key]), ticket=switching;
    const previous=[...drafts.values()].reverse().find(d=>d.owner===owner&&d.key!==key);
    if(!drafts.has(slot)){
      const lines=shots.map(({index,title,action,seconds})=>({
        text:action||title,history:[],level:50,duration:seconds||5,
        rows:clockRows(seconds||5,action||title),taps:[],
        wish:project.messages.findLast(m=>m.role==="user"&&m.kind==="text")?.text||""
      }));
      drafts.set(slot,{owner,key,label:model?.label||"等待时的构思",lines,object:"杯",index:0});
      if(drafts.size>24){const k=drafts.keys().next().value;release(drafts.get(k));drafts.delete(k)}
    }
    const d=drafts.get(slot);
    if(start)d.index=Math.max(0,shots.findIndex(x=>x.index===start));
    const dialog=node("dialog",null,"cr-lab"),bar=node("header"),body=node("section",null,"cr-body");
    const warn=node("p",null,"cr-warn"),status=node("p",null,"cr-status"),nav=node("nav"),foot=node("footer");
    const focus=document.activeElement;
    const select=node("select");select.setAttribute("aria-label","操作镜头");
    for (const shot of shots) {
      const option=node("option","第 "+shot.index+" 镜  "+shot.title.slice(0,18));
      select.append(option);
    }
    select.selectedIndex=d.index;
    const locked=i=>!!window.SceneMenu?.locked(i);
    const submit=button("放入对话草稿",()=>{
      if(session!==s || switching!==ticket || owner!==scoped() || (current()&&buildKey(current()))!==key || s.basis!==veBasis(project))return refresh();
      try{
        const message=(model?"第"+shots[d.index].index+"镜，":"")+d.lines[d.index].text.trim();
        if(!d.lines[d.index].text.trim())throw Error("请先写入内容。");
        insert(input.value,input.selectionEnd??input.value.length,message,input.maxLength);
        if(composing)throw Error("请先完成选字。");
        close();addText(message);
      }catch(e){status.textContent=e.message}
    },"cr-main");
    const s=session={dialog,focus,owner,ticket,key,basis:veBasis(project),warn,submit};
    const busy=busyStates.has(project.status);
    warn.hidden=true;
    bar.append(node("h2","创作草稿"),select,button("关闭",close));
    const message=busy?"制作中 · 此处只改独立草稿，不影响已提交的镜头。":"只在本次会话保留。放入对话后仍需手动发送。";
    status.textContent=message;status.setAttribute("role","status");
    foot.append(status,submit);dialog.append(bar,nav,warn,body,foot);
    dialog.oncancel=e=>{e.preventDefault();close()};
    dialog.setAttribute("aria-label","创作草稿");document.body.append(dialog);
    let section=0,stopPlay;
    const tabs=["逐项校对","节奏预演","道具记录","拍法对照","组合参考"];
    for (const [i,label] of tabs.entries())nav.append(button(label,()=>{section=i;draw()}));
    select.onchange=()=>{d.index=select.selectedIndex;draw()};
    const changed=(line,text,plan)=>{
      if(text.length>800){status.textContent="超过 800 字，请先精简。";return false}
      rememberText(line);
      line.text=text;line.plan=plan;return true;
    };
    function draw(){
      clearTimeout(s.timer);stopPlay?.();stopPlay=null;
      body.replaceChildren();status.textContent=message;
      [...nav.children].forEach((b,i)=>b.setAttribute("aria-pressed",String(section===i)));
      const i=d.index,line=d.lines[i],shot=shots[i],original=shot.action||shot.title;
      const fromVersion=current()&&buildKey(current())===key;
      const readonly=locked(i);
      const group=node("div",null,"cr-row");
      if(readonly)group.append(node("small","本次画布锁 · 禁止移动及批量修改。单镜校对只改草稿。"));
      if(shot.image){
        const photo=node("img");photo.src=shot.image;photo.alt="本镜首帧";group.append(photo);
      }
      group.append(node("p",d.label+"　"+original));
      body.append(group);
      const apply=(text,plan)=>{
        if(!changed(line,text,plan))return;
        section=0;draw();
      };
      if(section===0){
        const wish=field("创作要求",line.wish,value=>{line.wish=value;inspect()});
        const undo=button("撤销上次采用",()=>{Object.assign(line,line.history.pop());draw()});
        let editing=false;
        const draft=field("本镜候选文字",line.text,value=>{
          if(!editing && value!==line.text){rememberText(line);editing=true;undo.disabled=false}
          line.text=value;
        },3);
        const area=draft.querySelector("textarea");
        const tools=node("div",null,"cr-row");
        const restore=button("恢复本镜原文",()=>apply(original));
        undo.disabled=!line.history.length;
        tools.append(restore,undo);
        body.append(wish,draft,tools);
        const inspect=corrections(body,area,()=>line.wish,original,shots.filter((_,j)=>Math.abs(i-j)===1).map(x=>x.action||x.title),false,shot.index);
        if(previous){
          const old=node("details");old.append(node("summary","对照另一份草稿 · "+previous.label));
          previous.lines.forEach((oldLine,j)=>{
            const row=node("div",null,"cr-row");row.append(node("p","第 "+(j+1)+" 镜 · "+oldLine.text),
              button("复制到本镜草稿",()=>apply(oldLine.text)));old.append(row);
          });body.append(old);
        }
      }
      if(section===1){
        const graph=node("div",null,"cr-graph");
        const stage=node("output","点播放，按镜长预演动作与情绪。");
        const track=node("div",null,"cr-track");
        const levels=[], rewind=button("撤销情绪调整",()=>{
          const {index,value}=levels.pop();
          const control=graph.children[index].querySelector("input");
          if(!locked(index)){
            d.lines[index].level=value;
            control.value=value;
            control.nextElementSibling.textContent="情绪 "+value;
          }
          rewind.disabled=!levels.length;
        });
        rewind.disabled=true;
        d.lines.forEach((row,j)=>{
          const cell=node("label","第 "+shots[j].index+" 镜");
          const slide=node("input");slide.type="range";slide.value=row.level;slide.disabled=locked(j);
          const tag=node("small","情绪 "+row.level);
          let changed=false;
          slide.oninput=()=>{
            if(locked(j)){slide.value=row.level;return}
            if(!changed){levels.push({index:j,value:row.level});changed=true;rewind.disabled=false}
            row.level=Number(slide.value);tag.textContent="情绪 "+row.level;
          };
          slide.onchange=()=>{changed=false};
          cell.append(slide,tag);graph.append(cell);
        });
        const info=node("small"), undo=[], bars=node("div",null,"cr-bars");
        const play=button("播放预演",()=>{
          if(stopPlay){stopPlay();return}
          let entries;
          try{
            entries=d.lines.flatMap((row,j)=>timing(row.rows,row.duration).map(mark=>({...mark,j})));
          }catch(e){info.textContent=e.message;return}
          play.textContent="停止";
          stopPlay=()=>{clearTimeout(s.timer);play.textContent="播放预演";stage.textContent="已停止";stopPlay=null};
          const next=()=>{
            const item=entries.shift();
            if(!item||s!==session){stopPlay?.();return}
            const row=d.lines[item.j];
            stage.textContent="第 "+shots[item.j].index+" 镜　"+item.text+"　·　情绪 "+row.level;
            stage.style.setProperty("--energy",row.level+"%");
            s.timer=setTimeout(next,item.to-item.from);
          };
          next();
        });
        const check=()=>{
          bars.replaceChildren();stopPlay?.();
          try{
            const rows=timing(line.rows,line.duration);
            info.textContent="本镜 "+line.duration+" 秒 · 按顺序衔接";
            for(const row of rows){
              const mark=node("span",row.text+" "+(row.to-row.from)/1000+"s");
              mark.style.flexGrow=String(row.to-row.from);bars.append(mark);
            }
            play.disabled=false;
          }catch(e){info.textContent=e.message;play.disabled=true}
        };
        const render=()=>{
          track.replaceChildren();
          line.rows.forEach((part,j)=>{
            const row=node("div",null,"cr-row");
            const label=node("input"),seconds=node("input");
            label.value=part.text;label.maxLength=800;label.setAttribute("aria-label","动作 "+(j+1));
            seconds.type="number";seconds.step=".001";seconds.min=".001";seconds.value=part.ms/1000;
            seconds.setAttribute("aria-label","动作 "+(j+1)+" 秒数");
            label.oninput=()=>{part.text=label.value;check()};
            seconds.oninput=()=>{part.ms=Math.round(seconds.valueAsNumber*1000);check()};
            const up=button("上移",()=>{remember();line.rows.splice(j-1,0,...line.rows.splice(j,1));render()});
            up.disabled=j===0;
            row.append(label,seconds,node("small","秒"),up,button("移除",()=>{remember();line.rows.splice(j,1);render()}));
            if(readonly)for(const el of row.querySelectorAll("input,button"))el.disabled=true;
            for(const el of [label,seconds]) el.onfocus=remember;
            track.append(row);
          });check();back.disabled=!undo.length;
        };
        const back=button("撤销",()=>{line.rows=undo.pop();render()});
        const useText=button("从本镜草稿分段",()=>{
          remember();line.rows=clockRows(line.duration,line.text);render();
        });
        useText.disabled=readonly;
        function remember(){undo.push(structuredClone(line.rows));back.disabled=false}
        const more=button("加动作",()=>{remember();line.rows.push({text:"",ms:500});render()});
        more.disabled=readonly;
        body.append(node("h3","逐镜情绪 · 仅作预演"),graph,rewind,node("h3","表演顺序 · 秒"),node("small","按当前镜头的文字分段，初始时长均分，可自行调整。"),track,bars,info,useText,more,back,play,stage);
        render();
      }
      if(section===2){
        const name=node("input");name.value=d.object;name.maxLength=24;name.setAttribute("aria-label","道具名称");
        const table=node("div",null,"cr-records");
        function update(){
          d.object=name.value.trim();table.replaceChildren();
          d.lines.forEach((row,j)=>{
            const sh=shots[j], item=node("section");
            const k=d.object||"未命名";
            const text=[sh.start,sh.action,sh.title,sh.end].filter(Boolean).join("。");
            const found=text.includes(k);
            const records=row.records??={};
            const entry=Object.hasOwn(records,k)?records[k]:{note:"",intentional:false};
            const save=()=>Object.defineProperty(records,k,{value:entry,configurable:true,enumerable:true});
            item.append(node("h3","第 "+sh.index+" 镜 · "+(found?"文字提及":"文字未提及")));
            const film=project.messages.find(m=>m.kind==="video"&&m.payload?.job===project.active_version_job)?.payload;
            const clip=model?.key===project.id+"/film/"+film?.job&&film.shots?.find(t=>t.index===sh.index);
            const cuts=film?.cuts?.filter(c=>c.shot===sh.index);
            if(clip?.video?.url && cuts?.length===1 && Number(cuts[0].fps)>0 && Number.isInteger(cuts[0].out_frame_exclusive)){
              const cut=cuts[0], pair=node("div",null,"cr-pair");
              for (const [label,num] of [["开场",cut.in_frame],["剪出",cut.out_frame_exclusive-1]]){
                const box=node("div"),video=node("video"); video.muted=true;video.playsInline=true;video.preload="metadata";
                video.onloadedmetadata=()=>{video.currentTime=(num+.5)/Number(cut.fps)};
                video.onerror=()=>video.replaceWith(node("small","画面未知"));
                video.src=clip.video.url;
                if(cut.horizontal_flip)video.style.transform="scaleX(-1)";
                box.append(video,node("small",label+" · 源帧 "+num));pair.append(box);
              }
              item.append(pair);
            }else item.append(node("small","起止画面未知"));
            item.append(node("p","文字线索 · "+(found?text.split(/[，。；]/).filter(t=>t.includes(k)).join("，"):"未知")));
            const checkbox=node("input");checkbox.type="checkbox";checkbox.checked=entry.intentional;
            checkbox.onchange=()=>{entry.intentional=checkbox.checked;save()};
            const tag=node("label","有意变化 ");tag.append(checkbox);
            item.append(field("人工记录 · 手别与起止位置",entry.note,v=>{entry.note=v;save()}),tag);table.append(item);
          });
        }
        body.append(node("label","查找道具"),name,button("逐镜查看",update),table);update();
      }
      if(section===3){
        const cards=node("div",null,"cr-plans");
        for(const [style,motion,frame,sound,cost] of plans){
          const article=node("section");article.append(node("h3",style),node("p",motion),node("p",frame+" · "+sound),node("small",cost));
          const suggestion="拍法建议 · "+[motion,frame,sound].join("，");
          const take=button("采用到文字草稿",()=>apply(planDraft(line,suggestion),suggestion));
          take.disabled=readonly;article.append(take);cards.append(article);
        }
        body.append(cards,node("small","保留原剧情，所选拍法写入本镜页内草稿。内容保留项请在分镜编辑器预览后再应用。"));
      }
      if(section===4){
        const picker=node("input");picker.type="file";picker.accept="image/png,image/jpeg,image/webp";
        const mix=node("div",null,"cr-sketch"),img=node("img"),canvas=node("canvas");
        canvas.width=720;canvas.height=360;img.alt="本地构图参考";
        if(line.url)img.src=line.url;else if(shot.image)img.src=shot.image;else img.hidden=true;
        const strokes=line.strokes??=[];
        const ctx=canvas.getContext("2d");
        const paint=()=>{ctx.clearRect(0,0,720,360);ctx.strokeStyle="#8ee9ff";ctx.lineWidth=3;
          for(const path of strokes){ctx.beginPath();path.forEach(([x,y])=>ctx.lineTo(x*720,y*360));ctx.stroke()}};
        let active=null;
        canvas.onpointerdown=e=>{
          if(active!=null||strokes.length>=60)return;
          canvas.setPointerCapture(e.pointerId);active=e.pointerId;strokes.push([]);canvas.onpointermove(e);
        };
        canvas.onpointerup=canvas.onpointercancel=canvas.onlostpointercapture=()=>{active=null};
        canvas.onpointermove=e=>{
          if(active!==e.pointerId||strokes.at(-1).length>=1800)return;
          const b=canvas.getBoundingClientRect();strokes.at(-1).push([e.clientX-b.x,e.clientY-b.y].map((n,i)=>Math.min(1,Math.max(0,n/[b.width,b.height][i]))));paint();
        };
        picker.onchange=()=>{
          const f=picker.files[0];if(!f)return;
          if(!/image\/(png|jpeg|webp)/.test(f.type)||f.size>14*1024**2){status.textContent="请选择 14 MiB 以内的本地图片供预览。";return}
          release(line);line.url=URL.createObjectURL(f);draw();
        };
        mix.append(img,canvas);paint();
        const taps=node("p"),sync=()=>{taps.textContent="节奏间隔 · "+(line.taps.length>1?line.taps.slice(1).map((n,k)=>((n-line.taps[k])/1000).toFixed(2)+"s").join("、"):"至少敲两次")};
        sync();
        body.append(node("p","仅在第 "+shot.index+" 镜叠看本地参考和手绘。手绘、节奏与图片不会随文字送模。"),
          picker,mix,button("撤销一笔",()=>{strokes.pop();paint()}),
          button("移除参考",()=>{release(line);line.url="";draw()}),
          button("敲击节奏",()=>{if(line.taps.length<24)line.taps.push(performance.now());sync()}),
          button("撤销敲击",()=>{line.taps.pop();sync()}),taps,
          field("文字优先 · 描述希望保留的动作",line.text,v=>line.text=v),
          node("small",line.url&&shot.image?"另选参考与已选首帧同时存在。制作仍沿用已选首帧。":"需要交给模型的图片请单独选择「参考图」。"));
      }
      if(!fromVersion || s.basis!==veBasis(project))refresh();
    }
    draw();dialog.showModal();select.focus();
  }
  window.ShotReviewDraft=(job,index,text)=>{
    if(!canUseDesk()||!project.versions.some(v=>v.job===job))return false;
    const source=project.versions.find(v=>v.job===job);
    if(project.active_version_job!==job&& !confirm("来源为第 "+source.number+" 版，和采用版不同。只插入带版号的草稿？"))return false;
    try{addText("第"+source.number+"版第"+index+"镜，"+text);return true}catch(e){error(e.message);return false}
  };
  function locate(host,id){
    const index=m=>m?.shots.findIndex(shot=>shot.mediaId===id || shot.frameId===id)??-1;
    if(index(storyboardModel(project))<0)return;
    host.append(action("定位到画布",()=>{
      if(!canUseDesk() || index(current())<0)return error("此镜不在当前分镜中，请先核对版本。");
      if(!boardState)toggleBoard();
      const i=index(boardState?.model);
      if(i>=0)selectShot(i,true);
    }));
  }
  function dependencies(host,index,job,showLink=false){
    if(project.continuity?.job!==job)return;
    const list=affected(project.handoffs,index);
    if(!list.length)return;
    const scope=JSON.stringify([scoped(),job,project.continuity.token,index,project.handoffs]);
    const box=node("details",null,"cr-follow");
    const summary=node("summary"), line=node("small");
    box.append(summary,line);
    const decisions=followups.get(scope)||new Map();
    const update=()=>{
      const todo=list.filter(r=>decisions.get(r.shot)==="待单独重做").map(r=>r.shot);
      summary.textContent="后续接点 · "+list.map(r=>r.shot).join("、")+" 镜";
      line.textContent=(todo.length?"待单独重做第 "+todo.join("、")+" 镜。":"")+"本次只改当前镜，下游选择仅作本页记录，不会连拍。";
    };
    for(const row of list){
      const label=node("label","第 "+row.shot+" 镜 · "+row.reason);
      const choice=node("select");
      for(const name of ["保留原片","只复查","待单独重做"])choice.append(node("option",name));
      choice.value=decisions.get(row.shot)||"保留原片";
      choice.onchange=()=>{
        decisions.set(row.shot,choice.value);
        followups.set(scope,decisions);
        if(followups.size>80)followups.delete(followups.keys().next().value);
        update();
      };
      label.append(choice);box.append(label);
      if(showLink)box.append(button("查看 "+row.left+" → "+row.shot+" 接点",()=>{
        if(canUseDesk() && project.continuity?.job===job && window.Handoff?.available(row.left))window.Handoff.open(row.left);
      }));
    }
    update();host.append(box);
  }
  window.Creator={open,close,clear,refresh,quote,locate,dependencies,dragHandle,beforeSend,corrections,sent(id){refs.delete(JSON.stringify([user,id]));refresh()}};
  toolbar.onclick=()=>open(boardState?.model?.shots[boardState.position]?.index);
  refresh();
})();
