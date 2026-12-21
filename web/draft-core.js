"use strict";

// Drafts contain text and source references only. No renderer, job, or user data writes here.
(function () {
  const keys = ["人物", "服装", "时间", "场景", "动作", "运镜"];
  const validId = id => typeof id === "string" && /^[A-Za-z0-9_:.-]{1,96}$/.test(id);
  const fail = message => { throw new Error(message); };
  const location = (shots, id) => {
    const i = shots.findIndex(s => s.id === id);
    if (i < 0) fail("当前草稿里找不到该镜头，请重新选择。");
    return i;
  };
  const same = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
  const equal = (a, b) => a.text === b.text && a.duration === b.duration &&
    a.origin === b.origin && same(a.locks, b.locks) && same(a.parents || [], b.parents || []);

  function validate(shots) {
    if (!Array.isArray(shots) || !shots.length || shots.length > 12) fail("一份草稿需要 1 至 12 镜。");
    const ids = new Set();
    for (const s of shots) {
      if (!validId(s?.id) || ids.has(s.id)) fail("镜头标识缺失或重复。");
      ids.add(s.id);
      if (typeof s.text !== "string" || !s.text.trim() || s.text.includes("\0") || [...s.text].length > 800)
        fail("每镜需要 1 至 800 字的分镜描述。");
      if (!Number.isFinite(s.duration) || s.duration < 0.1 || s.duration > 600)
        fail("每镜预演时长须为 0.1 至 600 秒。");
      if (s.origin !== null && (!Number.isInteger(s.origin) || s.origin < 1 || s.origin > 12))
        fail("来源镜号无效。");
      if (!Array.isArray(s.locks) || !s.locks.every(k => keys.includes(k)) ||
          new Set(s.locks).size !== s.locks.length) fail("镜头锁定记录无效。");
      if (s.parents != null && (!Array.isArray(s.parents) || s.parents.length > 12 ||
          s.parents.some(p => !validId(p) || p === s.id))) fail("来源关系无效。");
    }
    return shots;
  }
  let serial = 0;
  const uid = () => globalThis.crypto?.randomUUID?.() || ("draft-" + Date.now().toString(36) + "-" + ++serial);
  function make(text, duration = 5, parents = []) {
    return {id: uid(), origin: null, text, duration, locks: [], ...(parents.length ? {parents} : {})};
  }
  function seed(texts) {
    return validate(texts.map((text, i) => ({...make(text), origin: i + 1})));
  }

  // Locate literal spans, never replace all occurrences of a word across the sentence.
  // Explicit labels let a creator supply a name, location or action outside the vocabulary.
  const phrases = {
    运镜: /(?:镜头|摄影机|摄像机|机位|相机|画面)(?:保持|从远到近|由远及近|向[左右前后上下]|缓缓|平稳|缓慢|慢慢|轻微|快速|逐渐|轻轻|匀速|小幅|略微|慢速|平滑|静止|固定不动)*(?:推进|推近|推入|推远|移动|摇移|横移|平移|拉远|后退|跟拍|跟随|环绕|升起|切换|切至|停留|转向|固定|不动|静止|俯拍|仰拍)|固定镜头|固定机位|静止镜头|长镜头|特写镜头|手持跟拍|跟拍|缓慢推进|缓慢推近|缓慢拉远|环绕拍摄|横移|摇摄|俯拍|仰拍/g,
    服装: /(?:浅|深|亮|米|淡|纯|暗|藏|天|墨|奶|水|橘|粉|银|酒|雪|草|土|灰)?(?:红|白|蓝|绿|灰|黑|黄|青|紫|橙|粉|棕|褐|金|银|米|咖啡|卡其|彩)(?:色)?的?(?:宽松|修身|短袖|长袖|薄|碎花|棉麻|亚麻|针织|格纹|丝绸|短款|长款)?(?:连衣裙|裙子|长裙|短裙|裙|衬衫|衬衣|上衣|毛衣|外套|大衣|风衣|泳衣|衣服|卫衣|夹克|长裤|短裤|裤子|T恤|西装|礼服|校服|围巾|帽子|衣)|连衣裙|衬衫|外套|长裙|西装|校服|风衣|围巾|礼服/g,
    时间: /(?:初|早|深|盛|暮)?[春夏秋冬](?:天|日|季)|拂晓|破晓|黎明|凌晨|日出时分|日出|清晨|早晨|早上|晨曦|上午|正午|中午|午后|下午|傍晚|黄昏|日落时分|日落|夕阳西下|入夜|晚上|夜晚|午夜|深夜|夜里|白天|夜间|夜幕降临|[零一二三四五六七八九十两\d]{1,3}点(?:半|[零一二三四五六七八九十\d]{1,3}分)?/g,
    人物: /(?:年轻|年迈|年幼|中年)?(?:小女孩|小男孩|女孩|男孩|女生|男生|少女|少年|女子|男子|女人|男人|老人|孩子|小孩|小朋友|主人公|主角|女主|男主|人物|店员|顾客|客人|行人|母亲|父亲|妈妈|爸爸|妹妹|姐姐|弟弟|哥哥|奶奶|爷爷|学生|画家|舞者|司机|她们|他们|她|他)|(?:小|阿)[明华丽美雨雪林夏安宁红白云乐陈王李张赵刘周米萱晴阳梨言然川海]/g,
    场景: /海边|海滩|沙滩|海岸|港口|阳台|窗边|窗前|桌边|桌前|门口|咖啡馆|咖啡店|餐厅|图书馆|教室|学校|校园|公园|草地|草坪|山谷|广场|花园|街道|街头|路口|街角|小巷|街边|雨巷|车站|站台|地铁|厨房|卧室|房间|客厅|室内|室外|屋内|屋外|树林|森林|湖边|湖畔|河边|江边|山顶|田野|雪地|小径|桥上|天台|工作室|舞台|办公室|车厢/g,
    动作: /(?:缓缓|缓慢|慢慢地?|轻轻|快速|迟疑地?|犹豫地?|静静地?|小心地?|向[左右前后]|往[左右前后]|一边|低头|抬头|慢步|微微)*(?:走路|行走|走动|走向|走到|走过|走远|走近|走开|走出|走进|步行|迈步|散步|漫步|踱步|跑步|奔跑|跑向|起身|站起(?:身)?(?:来)?|站立|站在|站着|坐下|坐在|坐着|落座|躺下|躺在|躺着|晒太阳|眯起|眯着|闭眼|闭上|睁开|看向|望向|注视|凝视|抬头|低头|转身|回头|微笑|点头|挥手|伸手|拿起|端起|举起|放下|握住|拾起|捧起|抬起|端着|递给|拿着|放回|停下|停顿|喝水|喝茶|喝咖啡|跳舞|起跳|蹲下|抬手|走|跑|笑|哭)(?:了|着)?(?:[左右]手|这只|那个|桌上(?:的)?|[白红黑蓝绿]色?的?)*(?:咖啡杯|玻璃杯|陶瓷杯|杯子|杯柄|水杯|茶杯|杯|书本|手机|雨伞|书|眼睛|太阳)?/g,
  };
  function spans(text) {
    const result = {};
    const free = (s, e) => !Object.values(result).some(x => s < x.to && e > x.from);
    for (const m of text.matchAll(/(人物|服装|时间|场景|动作|运镜)[：:](?:「([^」]+)」|([^，,。；;！？\n]+))/g)) {
      const field = m[1];
      if (!result[field]) result[field] = {from:m.index+3, to:m.index+m[0].length, label:m[2] || m[3]};
    }
    for (const [field, re] of Object.entries(phrases)) {
      if (result[field]) continue;
      for (const m of text.matchAll(re)) {
        if (!free(m.index, m.index + m[0].length)) continue;
        const prefix = text.slice(Math.max(0, m.index - 8), m.index);
        if (field === "时间" && m[0] === "一点" && !/(凌晨|午后|下午|夜里|早上|晚上|中午)$/.test(prefix)) continue;
        if (/(?:不(?:要|是|许|准|能|用|再)?|没(?:有)?|避免|别|禁止|并非|勿)(?:穿着?|换成|在|出现)?$/.test(prefix)) continue;
        result[field] = {from:m.index, to:m.index+m[0].length};
        break;
      }
    }
    return result;
  }
  function fields(text) {
    const parts = spans(text);
    return Object.fromEntries(keys.map(k => [k, parts[k]?.label || (parts[k] ? text.slice(parts[k].from, parts[k].to) : "")]));
  }

  function rewrite(text, key, value) {
    const current = spans(text), part = current[key];
    const quote = () => {
      if (!/[，,。；;！？\n「」]/.test(value)) return value;
      if (value.includes("」")) fail("此处的引号会影响元素定位，请直接编辑分镜原文。");
      return "「" + value + "」";
    };
    if (!part) return !value ? text : text + (/[，,。；;！？\n]$/.test(text) ? "" : "，") + key + "：" + quote();
    let {from, to} = part;
    if (value) {
      if (part.label) return text.slice(0,from) + quote() + text.slice(to);
      const changed = text.slice(0,from) + value + text.slice(to);
      if (fields(changed)[key] === value) return changed;
      // Keep an unfamiliar user-provided phrase editable after saving and re-opening.
      return text.slice(0,from) + key + "：" + quote() +
        (to < text.length && !/[，,。；;！？\n]/.test(text[to]) ? "，" : "") + text.slice(to);
    }
    if (part.label) from -= 3;
    else if (key === "服装") from -= text.slice(0,from).match(/(?:身穿|穿着|穿|戴着|戴)$/)?.[0].length || 0;
    else if (key === "时间" && text[to] === "的") to++;
    else if (key === "场景" && text[from-1] === "的" && current.时间?.to === from-1) from--;
    else if (key === "场景" && text[from-1] === "在") from--;
    if (/[，,；;]/.test(text[from-1] || "") && (to === text.length || /[，,。；;！？\n]/.test(text[to]))) from--;
    if (from === 0 && /[，,；;]/.test(text[to] || "")) to++;
    return (text.slice(0,from) + text.slice(to)).trim();
  }
  function guard(before, after) {
    if (!before.locks.length || before.text === after.text) return;
    const a = fields(before.text), b = fields(after.text);
    for (const k of before.locks) {
      if (!after.locks.includes(k) || a[k] !== b[k] || !a[k] ||
          !same(before.text.match(phrases[k]) || [], after.text.match(phrases[k]) || []))
        fail("「" + k + "」已锁定，请先解除锁定。");
    }
  }
  // Verify an entire proposal, including suggestions which didn't go through edit().
  function checkLocks(before, after) {
    validate(after);
    for (const source of before) {
      if (!source.locks.length) continue;
      const row = after.find(s => s.id === source.id);
      if (!row) fail("镜头含有锁定项，请先解除锁定。");
      guard(source,row);
    }
    return after;
  }
  function edit(shots, id, key, value) {
    const s = shots[location(shots,id)];
    const updated = {...s};
    if (key === "duration") updated.duration = Number(value);
    else if (key === "text" || keys.includes(key)) {
      if (typeof value !== "string" || [...value].length > 800) fail("请输入不超过 800 字的分镜描述。");
      if (s.locks.includes(key)) fail("「" + key + "」已锁定，请先解除锁定。");
      updated.text = key === "text" ? value.trim() : rewrite(s.text, key, value.trim());
      guard(s, updated);
    } else fail("请选择有效的分镜元素。");
    return validate(shots.map(x => x.id === id ? updated : x));
  }
  function lock(shots, id, key, on) {
    const s = shots[location(shots,id)];
    if (!keys.includes(key)) fail("请选择要锁定的分镜元素。");
    if (on && !fields(s.text)[key]) fail("请先填写要锁定的「" + key + "」。");
    const locks = new Set(s.locks);
    if (on) locks.add(key);
    else locks.delete(key);
    return validate(shots.map(x => x.id === id ? {...s,locks:[...locks]} : x));
  }

  function structure(shots, op, id, arg) {
    validate(shots);
    const next = shots.slice();
    const i = id === null && op === "insert" ? -1 : location(shots,id);
    const s = shots[i], following = shots[i+1];
    if (["delete","merge","split"].includes(op) && (s.locks.length || (op === "merge" && following?.locks.length)))
      fail("镜头含有锁定项，请先解除锁定。");
    switch (op) {
      case "insert": {
        const items = Array.isArray(arg) ? arg : [arg];
        if (!items.length || items.length + shots.length > 12) fail("请选择续写内容，合并后不能超过 12 镜。");
        next.splice(i+1, 0, ...items.map(t => make(t)));
        break;
      }
      case "copy":
        next.splice(i+1, 0, {...make(s.text,s.duration,[s.id]),locks:s.locks.slice()});
        break;
      case "delete":
        next.splice(i,1);
        break;
      case "move":
        if (!Number.isInteger(arg) || arg < 1 || arg > next.length) fail("目标镜号超出当前范围。");
        next.splice(i,1);
        next.splice(arg-1,0,s);
        break;
      case "split": {
        if (!Number.isInteger(arg) || arg < 1 || arg >= s.text.length ||
            /[\uDC00-\uDFFF]/.test(s.text[arg])) fail("请在分镜文字中间选择拆分位置。");
        const a = s.text.slice(0,arg).trim(), b = s.text.slice(arg).trim();
        if (![a,b].every(x => /[\p{L}\p{N}\p{So}]/u.test(x))) fail("拆分后两镜都要有内容。");
        const left = Math.round(s.duration * 500) / 1000;
        next.splice(i,1,make(a,left,[id]),make(b,Math.round((s.duration-left)*1000)/1000,[id]));
        break;
      }
      case "merge": {
        if (!following) fail("最后一镜没有后续镜头可以合并。");
        const text = s.text + (/[，。；！？,;.!?\n]$/.test(s.text) ? "" : "，") + following.text;
        next.splice(i,2,make(text,Math.round((s.duration+following.duration)*1000)/1000,[id,following.id]));
        break;
      }
      default: fail("请重新选择分镜操作。");
    }
    return validate(next);
  }

  function diff(before, after) {
    const rows = after.map((s,i) => {
      const j = before.findIndex(a => a.id === s.id);
      const type = j < 0 ? "新增" : !equal(before[j],s) ? "修改" : i !== j ? "移动" : "保留";
      return {id:s.id, from:j < 0 ? null : j+1, to:i+1, type, before:before[j]?.text || "", after:s.text};
    });
    before.forEach((s,i) => {
      if (!after.some(a => a.id === s.id))
        rows.push({id:s.id,from:i+1,to:null,type:"删除",before:s.text,after:""});
    });
    return rows;
  }

  // Undo is a three-way inverse. Refuse a conflict instead of dropping newer edits.
  function dependency(detail) {
    fail(detail + "，请先核对后续修改，或从旧稿另起草稿。");
  }
  function inverseText(before, after, now) {
    if (before === after) return now;
    if (now === after) return before;
    const a = fields(before), b = fields(after), c = fields(now);
    const affected = keys.filter(k => a[k] !== b[k]);
    if (affected.some(k => c[k] !== b[k])) dependency("后续修改涉及相同元素");
    if (affected.length) {
      let check = after, result = now;
      for (const key of affected) {
        check = rewrite(check, key, a[key]);
        result = rewrite(result, key, a[key]);
      }
      // Only use field-level inversion if these fields account for the whole revision.
      const restored = fields(result);
      if (check === before && keys.every(k => restored[k] === (affected.includes(k) ? a[k] : c[k])))
        return result;
    }
    // Two edits in disjoint spans of an unstructured description can also be reversed.
    function range(a,b) {
      let start = 0, end = 0;
      while (start < Math.min(a.length,b.length) && a[start] === b[start]) start++;
      while (end < Math.min(a.length,b.length)-start && a[a.length-end-1] === b[b.length-end-1]) end++;
      return [start, a.length-end, b.slice(start,b.length-end)];
    }
    let [left,right,prior] = range(after,before);
    const [from,to,replacement] = range(after,now);
    if (left === right && from === left || left < to && right > from)
      dependency("后续修改涉及相同文字");
    if (to <= left) {
      left += replacement.length - (to-from);
      right += replacement.length - (to-from);
    }
    return now.slice(0,left) + prior + now.slice(right);
  }

  function restore(history, index, id, key) {
    const older = history[index]?.shots;
    if (!older || !Number.isInteger(index)) fail("没有这份历史草稿。");
    const shot = older[location(older,id)];
    const value = key === "text" || key === "duration" ? shot[key] : fields(shot.text)[key];
    return edit(history.at(-1).shots,id,key,value);
  }
  function undo(history, index) {
    if (!Number.isInteger(index) || index < 1 || !history[index]) fail("请选择要撤销的修改。");
    const before = validate(history[index-1].shots), after = validate(history[index].shots);
    const current = validate(history.at(-1).shots);
    const old = new Map(before.map(s => [s.id,s])), changed = new Map(after.map(s => [s.id,s]));
    const added = after.filter(s => !old.has(s.id)), removed = before.filter(s => !changed.has(s.id));
    const survivors = before.filter(s => changed.has(s.id)).map(s=>s.id);
    const reordered = after.filter(s => old.has(s.id)).map(s=>s.id);
    let next = current.slice();

    for (const s of added) {
      const row = next.find(x => x.id === s.id);
      if (!row || !equal(row,s)) dependency("要撤销的新增镜头已被修改或移除");
      if (next.some(x => x.parents?.includes(s.id))) dependency("后续镜头引用了要撤销的镜头");
      if (next.some(x => changed.has(x.id) &&
          (after.indexOf(changed.get(x.id)) < after.indexOf(s)) !== (next.indexOf(x) < next.indexOf(row))))
        dependency("后续重排了要撤销的镜头");
      next.splice(next.indexOf(row),1);
    }
    for (const row of after) {
      const prior = old.get(row.id);
      if (!prior || equal(prior,row)) continue;
      const pos = next.findIndex(x => x.id === row.id);
      if (pos < 0) dependency("已修改的镜头后来被移除");
      const now = next[pos], result = {...now};
      if (row.origin !== prior.origin || now.origin !== row.origin)
        dependency("来源已经变化");
      result.text = inverseText(prior.text,row.text,now.text);
      if (prior.duration !== row.duration) {
        if (now.duration !== row.duration) dependency("后续也调整了时长");
        result.duration = prior.duration;
      }
      if (!same(prior.locks,row.locks)) {
        const locks = new Set(now.locks);
        for (const key of keys.filter(k => prior.locks.includes(k) !== row.locks.includes(k))) {
          if (now.locks.includes(key) !== row.locks.includes(key) || fields(row.text)[key] !== fields(now.text)[key])
            dependency("后续调整了「" + key + "」的锁定内容");
          if (prior.locks.includes(key)) locks.add(key);
          else locks.delete(key);
        }
        result.locks = [...locks];
      }
      guard(now,result);
      next[pos] = result;
    }
    if (!same(survivors,reordered)) {
      const order = next.filter(s => old.has(s.id)).map(s=>s.id);
      if (!same(order,reordered)) dependency("后续又改变了镜序");
      const byId = new Map(next.map(s => [s.id,s]));
      let i = 0;
      next = next.map(s => old.has(s.id) ? byId.get(survivors[i++]) : s);
    }
    // Anchor removed rows to surviving neighbours. Never restore a whole snapshot over the current one.
    for (const s of removed) {
      if (next.some(x=>x.id === s.id)) dependency("该镜头已恢复");
      const i = before.indexOf(s);
      const left = before.slice(0,i).reverse().find(x => next.some(n=>n.id===x.id));
      const right = before.slice(i+1).find(x=>next.some(n=>n.id===x.id));
      const a = left ? location(next,left.id) : -1, b = right ? location(next,right.id) : next.length;
      if (a >= b || (!left && !right && next.length)) dependency("原镜头的插入位置已不明确");
      // The preview allows editing a restored row. It must not point into the archived draft.
      next.splice(a+1,0,{...s,locks:[...s.locks],...(s.parents ? {parents:[...s.parents]} : {})});
    }
    return validate(next);
  }

  function impacts(shots, id, key, value, story = {}) {
    if (!keys.includes(key)) fail("请选择要核对的元素。");
    const i = location(shots,id);
    const stateKey = ({人物:"person",服装:"outfit",动作:"action"})[key];
    function evidence(s,side) {
      const saved = s.origin && story?.[s.origin]?.[side];
      const record = stateKey && saved?.[stateKey];
      const f = fields(s.text);
      return {
        person:saved?.person || f.人物,
        detail:record || f[key],
        basis:record ? "故事记录" : "分镜文字",
        divergent:!!((record && f[key] && f[key] !== record) ||
          (saved?.person && f.人物 && saved.person !== f.人物)),
      };
    }
    const a = evidence(shots[i],"end"), result=[];
    const oldValue = fields(shots[i].text)[key] || a.detail;
    if (oldValue === value) return [];
    shots.slice(i+1).forEach((row,j) => {
      const b=evidence(row,"start");
      const locked=row.locks.includes(key);
      const who = b.person && b.person === a.person ? b.person : "";
      const unknown = a.divergent || b.divergent || !oldValue || !b.detail ||
        (["服装","动作"].includes(key) && !who) ||
        !!(b.detail && b.detail !== oldValue && b.detail !== value);
      if (b.detail && b.detail === value && !b.divergent) return;
      const warning = a.divergent || b.divergent ? "故事记录与分镜不同，请核对。" : unknown ? "关联未知，" : "";
      const reason = warning + (b.person || "人物未记录") + " · " + b.basis +
        (b.detail ? "写有「" + b.detail + "」" : "缺少" + key) + (locked ? "，已锁定" : "");
      result.push({id:row.id,number:i+j+2,reason,unknown,locked});
    });
    return result;
  }

  const intensity = {
    情绪:["视线在目标处略停，再继续原动作","先移开视线，停一下，重新看向目标再行动","视线移开，身体稍向后收，短暂停顿后再次靠近，完成原动作"],
    幅度:["仅让指尖和手腕随动作轻动","手臂带动肩膀，身体略向前倾","身体随手臂明显前移，动作结束时回到原定姿势"],
    速度:["起步放慢，平稳完成动作","按自然速度起步，接近目标时稍减速","起步利落，迅速接近目标，结束前减速"],
    节奏:["动作连贯，只在接触前略停","把动作分为准备和完成两拍，中间稍停","先准备，中途停顿，再继续动作并留出结尾时间"],
    运镜:["固定机位","镜头缓慢推进","镜头快速推进"],
  };
  function strength(key, level, text = "") {
    if (!Object.hasOwn(intensity,key) || !Number.isInteger(level) || level < 1 || level > 3)
      fail("请选择强度项目和 1 至 3 档。");
    let idea = intensity[key][level-1];
    if (key === "运镜") return idea;
    if (key === "情绪" && /杯/.test(text) && /拿|举|端|握|伸手|拾|捧/.test(text) &&
        !/(?:不|别|勿|避免|未|没有)(?:要|再|去|能)?(?:拿|举|端|握|伸手|拾|捧)/.test(text)) {
      const hand = text.match(/[左右]手/)?.[0] || "手";
      const cup = text.match(/(?:[红白黑蓝绿]色?的?)?(?:咖啡杯|玻璃杯|陶瓷杯|茶杯|水杯|杯子|杯)/)?.[0] || "杯子";
      idea = [
        hand + "在碰到" + cup + "前略停，再拿起",
        hand + "伸向" + cup + "，中途停一下，再继续拿起",
        hand + "伸向" + cup + "又收回，犹豫后再伸手拿起",
      ][level-1];
    }
    const ending = text.match(/(?:最后|最终|收尾时|结尾时?|随后|然后|再把|放回|放下)[^。！？\n]+[。！？]?$/)?.[0];
    return idea + (ending ? "，" + ending : "");
  }
  const api = Object.freeze({fields, edit, lock, structure, undo, restore, diff, impacts, strength, seed, validate, checkLocks});
  if (typeof module === "object" && module.exports) module.exports = api;
  if (typeof window !== "undefined") window.DraftCore = api;
})();
