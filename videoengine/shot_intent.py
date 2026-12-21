"""Resolve Chinese draft edits against one effective proposal, before generation.

Positive source indices always refer to the *original* draft. A zero means a
new shot. Only the final, sorted edited positions are writable by the model.
"""
import re
import unicodedata
from dataclasses import dataclass

LIMIT = 12
_NUM = r"[\d〇零一二两三四五六七八九十百]+"
_UNIT = r"(?:个)?(?:分镜头?|镜头?|远景|全景|近景|中景|特写)"
_POS = rf"(?:第{_NUM}(?:个)?镜头?|镜(?:头|号)?#?{_NUM}|最后一(?:个)?镜头?|首镜|末镜|尾镜|开头一镜|倒数第?{_NUM}镜头?)"
_QUOTED = re.compile(r'“[^”]*”|「[^」]*」|‘[^’]*’|"[^"]*"|『[^』]*』')
_NEG = r"(?:不要|不用|不必|不再|别|避免|无需|禁止|不)(?:再|去|给我|帮我)?"
_ADD = r"(?:增添|增加|新增|添加|插入|追加|补上|补充|再多|接着拍|继续拍|多拍|再拍|再来|加上|插|加|补)"
_ADD_REQUEST = re.compile(rf"(?P<verb>{_ADD})(?P<ordinal>第)?(?P<n>{_NUM})?(?:个)?(?:新的?|空|固定|长)?{_UNIT}")
_TOTAL = re.compile(rf"(?:全片|整片|本片|一共|总共|总计|共|扩到|缩到|改成|改为|扩为|缩为|只要|只拍|只留|只保留|拍)(?:调整为|改为|改成|扩到|缩到|只用|只拍|只留|需要|要|有|拍|为)?({_NUM})(?:个)?(?:分)?镜头?")
_GROUP = re.compile(rf"(前|后|最后)({_NUM})(?:个)?镜头?")
_LIST = re.compile(rf"第({_NUM})(?:个?镜头?)?([、和与及到至~\-])第?({_NUM})(?:个)?镜头?")
_ORIENT = re.compile(r"横屏|竖屏|横版|竖版|横画幅|竖画幅")
_KEEP = re.compile(r"保留|不变|不动|不改|保持|别动|不要动|别改|沿用|照旧")
_CHANGE = re.compile(r"改|换|加快|放慢|减慢|慢一点|快一点|拉近|拉远|调|重写|删除|删掉|去掉|推进|后退|起身|提速|更自然")
_INTENT = re.compile(rf"{_POS}|{_GROUP.pattern}|{_LIST.pattern}|选中|刚才那|这(?:个)?镜|(?:增加|插入|删掉|重排|调换|追加|再加|补一|接着拍|继续拍|续写)|全片|整片")


def _number(word):
    if not word:
        return 1
    if word.isdecimal():
        return int(word) if len(word) <= 3 else LIMIT + 1
    word = word.replace("两", "二")
    if word == "十":
        return 10
    if word in ("十一", "十二"):
        return 11 if word == "十一" else 12
    return "零一二三四五六七八九".find(word) if len(word) == 1 else -1


def _index(word, count):
    if word.startswith(("最后", "尾", "末")):
        return count
    if word.startswith(("首", "开头")):
        return 1
    n = _number(re.search(_NUM, word)[0])
    return count + 1 - n if word.startswith("倒数") else n


def _targets(text, count):
    # Expand pairs first so that "第一、二镜" keeps its first ordinal.
    out = set()
    for m in _LIST.finditer(text):
        first, last = _number(m[1]), _number(m[3])
        if (not 1 <= first <= count or not 1 <= last <= count
                or (first > last and m[2] in "到至~-")):
            return {0}
        out.update(range(first, last + 1) if m[2] in "到至~-" else (first, last))
    text = _LIST.sub("", text)
    for m in _GROUP.finditer(text):
        n = _number(m[2])
        if not 1 <= n <= count:
            return {0}
        start = 1 if m[1] == "前" else count - n + 1
        out.update(range(start, start + n))
    out.update(_index(m[0], count) for m in re.finditer(_POS, _GROUP.sub("", text)))
    return out


@dataclass
class Edit:
    source: list
    edited: list
    orientation: str = ""
    reason: str = ""
    confirm: bool = False

    def metadata(self):
        return dict(source=self.source, edited=self.edited, orientation=self.orientation,
                    clarify=bool(self.reason), confirm=self.confirm)


def parse(text, count, selected=(), recent=()):
    """Return an Edit, an Edit with a clarification, or None for ordinary conversation."""
    original = list(range(1, count + 1))
    valid = set(original)
    chosen = set(selected or ())

    def ask(reason):
        return Edit(original, [], reason=reason)

    if not 1 <= count <= LIMIT or not chosen <= valid or any(type(i) is not int for i in chosen):
        return ask("当前选择与草稿不一致，请重新选镜。")
    raw = unicodedata.normalize("NFKC", text)
    command = re.sub(r"\s+", "", _QUOTED.sub("〈引文〉", raw))
    if "〈引文〉" in command and not _INTENT.search(command) and not chosen:
        if _INTENT.search(raw):
            return ask("引号中的镜头指令仅作引用。要实际调整哪一镜？")
        return None
    if re.search(r"什么意思|是什么|为什么|是否已经|有几镜|是不是|举例说明|如果.+会怎样|应该怎么|能不能解释|为什么要", command):
        return ask(f"当前草稿有 {count} 镜，暂未修改。需要调整哪一镜？") if _INTENT.search(command) else None

    # Allow natural phrasing without punctuation between operations.
    command = re.sub(r"(?<=一点)(?=(?:然后)?(?:后面|再|接着))", ",", command)
    command = re.sub(r"(?<=镜)(?=(?:然后|接着)(?:再|把|将|第))", ",", command)
    command = re.sub(r"(第" + _NUM + r"),(?=(?:第)?" + _NUM + "个?镜)", r"\1、", command)
    source = original.copy()
    write, keep, orient = set(), set(), set()
    total = None
    added = banned = blocked = False
    anchor = None
    for clause in re.split(r"[,。;!?]", command):
        if not clause:
            continue
        orientations = list(_ORIENT.finditer(clause))
        for m in orientations:
            if not re.search(rf"{_NEG}(?:改成|改为|换成|用)?$", clause[:m.start()]):
                orient.add(m[0][0] + "屏")
            else:
                blocked = True
        if orientations and not _INTENT.search(clause) and not _ADD_REQUEST.search(clause):
            continue

        # Remove negated operations before interpreting numerals. Do not let
        # "别加镜" become an append, or "不要动第二镜" become a revision.
        if re.search(rf"{_NEG}{_ADD}(?:第?{_NUM})?(?:个)?(?:新的?)?{_UNIT}", clause):
            banned = True
            clause = re.sub(rf"{_NEG}{_ADD}(?:第?{_NUM})?(?:个)?(?:新的?)?{_UNIT}?", "", clause)
            if not clause:
                continue
        if re.search(rf"{_NEG}(?:改成|改为|换成|只留|拍){_NUM}(?:个)?镜", clause):
            blocked = True
            continue
        pair = re.search(rf"({_POS})(?:和|与|跟|、)({_POS})", clause)
        move = re.search(rf"({_POS})(?:移|挪|调|放)(?:动)?到({_POS})(前|后)", clause)
        if move or (pair and re.search(r"对调|交换|互换|调换", clause)):
            first, second = (_index(w, count) for w in (move or pair).groups()[:2])
            if (first == second or {first, second} - set(source) or re.search(_NEG, clause)
                    or (chosen and {first, second} - chosen)):
                return ask("请指定两个不同且存在的镜头，确认如何调整顺序。")
            if move:
                source.remove(first)
                source.insert(source.index(second) + int(move[3] == "后"), first)
            else:
                i, j = source.index(first), source.index(second)
                source[i], source[j] = source[j], source[i]
            continue
        request = _ADD_REQUEST.search(clause)
        # "增加第 2 镜的亮度" modifies a property, not the number of shots.
        if request and clause[request.end():].startswith(("之间", "的", "中", "里", "内", "运动", "动作")):
            if not _targets(clause, count) and not chosen:
                return ask("需要调整哪一镜的内容？")
            request = None
        continue_story = re.fullmatch(r"(?:请|帮我|往下|继续|再)?(?:接着拍|继续拍|续写|往下拍|往下接|接着写)(?:下去|一镜|下一镜)?", clause)
        if request or continue_story:
            if request and _ADD_REQUEST.search(clause, request.end()):
                return ask("请分开说明每次新增的数量和位置。")
            ordinal = bool(request and request["ordinal"])
            n = _number(request["n"]) if request else 1
            if n < 1 or n > LIMIT:
                return ask("请指定有效数量，全片最多 12 镜。")
            before = clause[:request.start()] if request else ""
            location = re.search(rf"({_POS})(?:之|以)?(前|后)(?:面|边)?(?:再|多)?$", before)
            if ordinal:
                if len(source) >= LIMIT:
                    return ask("全片最多 12 镜，请先调整现有镜头。")
                if n != len(source) + 1 or location:
                    return ask(f"当前有 {len(source)} 镜。要追加第 {len(source)+1} 镜，还是指定插入位置？")
                n = 1
            at = len(source)
            between = _targets(before, count) if before.endswith(("之间", "中间")) else set()
            if between:
                if (len(between) != 2 or not between <= set(source)
                        or abs(source.index(min(between)) - source.index(max(between))) != 1):
                    return ask("请指定相邻的两个镜头。")
                at = max(source.index(i) for i in between)
            elif location:
                pos = _index(location[1], count)
                if pos not in valid or pos not in source or (chosen and pos not in chosen):
                    return ask(f"当前只有 {count} 镜，请确认插入位置。")
                at = source.index(pos) + int(location[2] == "后")
            elif re.search(r"开头|最前面|片头", before):
                at = 0
            elif re.search("后面|后边", before) and anchor in source:
                at = source.index(anchor) + 1
            elif request and ("插" in request["verb"] or _targets(before, count)):
                return ask("请说明插在第几镜之前或之后。")
            source[at:at] = [0] * n
            added = True
            continue
        goal = _TOTAL.search(clause)
        if goal and not _targets(clause[:goal.start()], count):
            if re.search(_NEG + "$", clause[:goal.start()]):
                continue
            n = _number(goal[1])
            if total is not None and total != n:
                return ask("同时指定了两个不同的总镜数，全片要几镜？")
            total = n
            continue

        targets = _targets(clause, count)
        if re.search(r"拆成|拆分|合为|合并|复制|重排|对调|调换|互换|替换顺序|移动到", clause) and targets:
            return ask("请在分镜画布中确认这次结构修改的镜头与位置。")
        recent_mention = re.search("刚才那|刚改的|上次改的|上一处", clause)
        reference = re.search(r"这(?:个|一)?镜|选中|所选|该镜|这一段", clause)
        if not targets and recent_mention:
            targets = set(recent or ())
            if len(targets) != 1:
                return ask("上一条修改没有唯一的目标，请指明镜号。")
        if not targets and (reference or (chosen and _CHANGE.search(clause))):
            targets = chosen or ({1} if count == 1 else set())
            if not targets:
                return ask("请先选择需要修改的镜头。")
        if not targets and re.search("全片|整片|所有镜头|每一镜|每个镜头", clause):
            targets = valid
        if not targets:
            if banned and _CHANGE.search(clause) and not write:
                return ask("不会新增镜头。请指出要修改的镜号。")
            continue
        if targets == {count + 1} and (added or (total and total > count)):
            # A follow-up clause may give the newly requested shot its action.
            if re.search("改为|内容|拍|画面|她|他|人物|是", clause) and not re.search("删|移除|不变", clause):
                continue
        if targets - valid:
            if count < LIMIT and targets == {count + 1} and not added and total != count + 1:
                return ask(f"当前只有 {count} 镜。是否要新增第 {count+1} 镜？")
            return ask(f"当前有 {count} 镜，请确认要操作的镜号。")
        if re.search(rf"{_NEG}(?:动|改|更改|修改)?{_POS}(?:的)?(?:光线|光照|衣服|服装|时间|人物|道具|方向)", clause):
            blocked = True
            continue
        if _KEEP.search(clause) and not re.search(r"不变.+改|(?:改为|换成|改成).+不变", clause):
            keep.update(targets)
            continue
        if re.search(rf"{_NEG}(?:删除|删|去掉|改|修改|重写|换|动|更改)", clause):
            keep.update(targets)
            continue
        if chosen and not targets <= chosen:
            return ask("文字指向的镜头与当前选镜不同，请确认编辑范围。")
        if re.search(r"删除|删掉|删去|去掉|移除|删(?!改)", clause) and not re.search(
                rf"{_POS}(?:的|里|中|内|人物|道具|动作|背景|光线)", clause):
            source = [i for i in source if i not in targets]
        else:
            write.update(targets)
            if len(targets) == 1:
                anchor = next(iter(targets))

    if total is not None:
        if not 1 <= total <= LIMIT:
            return ask("全片支持 1 至 12 镜，请调整镜数。")
        if source != original and len(source) != total:
            return ask("增删后的镜数与指定总数不一致，全片要几镜？")
        if source == original:
            source = source[:total] + [0] * max(0, total-count)
    if len(orient) > 1:
        return ask("本片使用横屏还是竖屏？")
    if not 1 <= len(source) <= LIMIT:
        return ask("全片需保留 1 至 12 镜，请调整数量。")
    if banned and (added or 0 in source):
        return ask("同时要求新增和不新增镜头，要保留原镜数吗？")
    if write & keep or (keep | write) - set(source):
        return ask("同一个镜头有冲突的修改、删除或保留要求，请确认范围。")
    if not (write or added or keep or banned or blocked or orient or source != original or total is not None):
        if chosen:
            write.update(chosen)
        elif re.search(r"^(?:请|帮我|再)?(?:只|仅|修改|删|改第|把第|上一镜|下一镜)", command):
            return ask("请指明需要调整的镜号或选择要修改的镜头。")
        else:
            return None
    edited = [i for i, old in enumerate(source, 1) if old == 0 or old in write]
    retained = [i for i in source if i]
    if chosen and (valid - set(retained)) - chosen:
        return ask("本次修改会删除未选中的镜头，请先核对范围。")
    if source == original and not edited and not orient:
        return ask(f"当前已是 {count} 镜，原草稿保持不变。")
    return Edit(source, edited, next(iter(orient), ""), confirm=retained != original)


_SCALE = r"大特写|大远景|中近景|中远景|全景|远景|中景|近景|特写"
_SCALE_ONLY = re.compile(
    rf"(?:请|帮我)?(?:(?:在)?(?P<anchor>{_POS})(?:之|以)?(?P<side>前|后)(?:面|边)?|开头|片头)?"
    rf"(?:再)?{_ADD}(?:一|1)?个?(?:新的?)?(?P<size>{_SCALE})(?:镜头)?[。.!！]?")


def frame_insertion(command, edit, old, candidate):
    """Keep an explicit shot size, without silently changing a multi-part brief."""
    if len(edit.edited) != 1 or edit.confirm or edit.source.count(0) != 1:
        return candidate
    normalized = re.sub(r"\s+", "", unicodedata.normalize("NFKC", command))
    request = _SCALE_ONLY.fullmatch(normalized)
    if not request:
        return candidate
    pos = edit.source.index(0)
    target = request["size"]
    scales = re.findall(_SCALE, candidate)
    if scales and set(scales) == {target}:
        return candidate
    if not scales and candidate not in old:
        # Keep a new action supplied by the writer, e.g. a detail of the waves.
        return target + "，" + candidate
    # An echo or conflicting scale is unusable. Frame the explicitly adjacent
    # shot again. Never borrow material from an unrelated shot or invent an act.
    index = pos if request["side"] == "前" or pos == 0 else pos - 1
    if request["anchor"] and _index(request["anchor"], len(old)) != index + 1:
        raise ValueError("无法确定插入镜头的参照。")
    reference = old[index].strip()
    if candidate in old and candidate != reference:
        raise ValueError("模型重复了无关镜头。")
    body = re.sub(rf"^(?:(?:{_SCALE})(?:镜头)?|镜头(?:缓慢|缓缓)?(?:推进|拉近|拉远|后退))[，、,：:]\s*",
                  "", reference, count=1)
    if not body or re.search(_SCALE, body) or target in re.findall(_SCALE, reference):
        raise ValueError("请补充这个景别要拍的内容。")
    return target + "，" + body


# Selected literal cues make an explicit "don't change" testable without
# claiming that text matching proves the identity or appearance in a film.
_PROTECTED_CUES = (
    (r"光线|光照|灯光", r"暖光|冷光|日光|逆光|顺光|侧光|背光|自然光|阳光|月光|夕阳|晨光"),
    (r"用手|手别|左右手", r"左手|右手|双手"),
    (r"方向|朝向", r"画面左侧|画面右侧|向左|向右|左边|右边"),
    (r"时间|时段", r"清晨|早晨|中午|正午|下午|傍晚|黄昏|夜晚|夜间|深夜"),
    (r"服装|衣服|衣着", r"[白黑红蓝黄绿紫灰粉橙]色?(?:长|短|连衣)?(?:裙|衣|衬衫|外套|裤)"),
)


def violates_preservation(command, before, after):
    for field, cue in _PROTECTED_CUES:
        if re.search(rf"(?:{field})(?:保持|请|别|都)?(?:不变|别改|不改|原样|不动)|"
                     rf"(?:保留|别改|不改|不要改|保持)(?:原来的?|原)?(?:{field})", command):
            prior = set(re.findall(cue, before))
            if prior and prior != set(re.findall(cue, after)):
                return True
    return False


# These checks concern the written plan. They make no claims about rendered frames.
_PERSON = r"(?:小女孩|小男孩|女孩|男孩|女人|男人|少女|少年|女子|男子|老人|孩子|母亲|父亲|主角)"
_VISIBLE = r"(?:坐|站|走|跑|抬|伸|挥|拿|看|望|笑|微笑|眯|点头|转|起身|低头|入画|出镜|出现)"
_MOVEMENT = r"镜头(?:缓慢|缓缓|慢慢|快速)?(?:推进|推近|拉近|拉远|后退|后移|移动)[，,、]\s*"
_CAM_LEAD = re.compile("^" + _MOVEMENT)
_SHOT_REF = rf"(?:{_POS}|{_GROUP.pattern}|{_LIST.pattern})"
_LIGHT = _PROTECTED_CUES[0][1]


def _plain(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).rstrip("。!.")


def satisfied_subject(command, edit, old):
    """Only acknowledge a whole, literal visibility request proved by every target."""
    if edit.reason or edit.orientation or not edit.edited or edit.source != list(range(1, len(old) + 1)):
        return None
    request = re.fullmatch(
        rf"(?:请)?(?P<refs>{_SHOT_REF})(?:都|均)?(?:要|能|需要|必须)?(?:看见|看到|看得到|出现|有)(?P<who>{_PERSON})",
        _plain(command))
    if not request or _targets(request["refs"], len(old)) != set(edit.edited):
        return None
    actor = request["who"]
    for index in edit.edited:
        line = old[index-1]
        if re.search(r"[“”「」『』‘’\"《》]|不|未|无|没|别|声|画外|画面外|框外|镜外|镜头外|回忆|旁白|台词|照片|相片|画像|海报|屏幕|电视|遮|挡|离场|出画|消失|想象|听见|听到|看不到|背后|背影|影子|剪影|倒影|画中|离开画面|走出画面", line):
            return None
        if not re.search(rf"(?:^|[，,。；;：:])\s*{actor}(?:正|正在|慢慢|缓缓|轻轻)?{_VISIBLE}", line):
            return None
    return actor


def _requested_field(target, source, count):
    """Resolve one field against its original number, including mixed edits."""
    fields = []
    for clause in re.split("[,。;!]", _QUOTED.sub("〈引文〉", target)):
        if (re.fullmatch(rf"(?:改成|换成)?(?:{_ORIENT.pattern})", clause)
                or re.fullmatch(r"(?:刚才|之前)(?:说的)?〈引文〉(?:不用了|取消)", clause)
                or re.fullmatch(rf"(?:在?{_POS})?(?:前面?|后面?|再)?{_ADD_REQUEST.pattern}", clause)
                or re.fullmatch(rf"(?:不要删除|别改|保持|保留){_SHOT_REF}", clause)
                or re.fullmatch(rf"{_SHOT_REF}(?:删掉|删除)", clause)):
            continue
        match = re.fullmatch(
            rf"(?:同时)?(?:请|只|仅|只改|仅改|只把|把)?(?P<ref>{_SHOT_REF})(?:的)?(?:都|均)?"
            rf"(?P<value>动作|节奏|拉远|拉近|动作放慢|放慢一点|慢一点|"
            rf"(?:从(?:{_SCALE}))?(?:换成|改成|改为)(?:{_SCALE}))", clause)
        if not match:
            return ""
        if source in _targets(match["ref"], count):
            fields.append(match["value"])
    return fields[0] if len(fields) == 1 else ""


def local_field(command, edit, old, number, proposal):
    """Constrain narrow edits to a field of their own source, keeping other shots out."""
    source = edit.source[number-1]
    line = old[source-1].strip()
    target = _plain(command)
    # For a literal action with an explicit lighting lock, take only the named
    # movement. Never repair a conflicting light or infer one from another shot.
    action = re.fullmatch(
        rf"(?:请|把|请把)?{_POS}(?:的动作)?(?:改为|换成|改成)(?P<actor>她|他|{_PERSON})?"
        r"(?P<verb>(?:缓缓|慢慢|轻轻)?(?:起身|站起(?:来)?|坐下|微笑|抬头|点头|转身|挥手))"
        r",?(?:别改|不改|不要改|保持|保留)(?:原有|原来的|原)?(?:光线|灯光|光照)(?:不变)?", target)
    if action and len(edit.edited) == 1:
        # Only discard a self-contained gesture or gaze. A richer source may
        # also encode a prop, costume, place or an additional character.
        original = re.fullmatch(
            rf"(?P<lead>(?:(?:{_LIGHT})下[，,]|{_MOVEMENT})?)(?P<who>{_PERSON})"
            r"(?:眯起眼睛|看海|望向海面|望向远方|望向窗外|看向远方|微笑|抬头|点头|转身|挥手|起身|坐下|站起身来)[。.]?", line)
        explicit = set(re.findall(_LIGHT, proposal))
        if (original and (not explicit or explicit == set(re.findall(_LIGHT, original["lead"])))
                and not re.search(r"光线|灯光|照明|明暗|变暗|变亮|阴影|转为|改成", proposal)):
            actor = original["who"]
            pronoun = {"女孩": "她", "小女孩": "她", "女子": "她", "少女": "她", "女人": "她",
                       "男孩": "他", "小男孩": "他", "男子": "他", "少年": "他", "男人": "他"}.get(actor)
            if (action["actor"] in (None, actor, pronoun)
                    and re.search(rf"(?:^|[，,]){actor}{re.escape(action['verb'])}", proposal)):
                return original["lead"] + actor + action["verb"] + "。"
        raise ValueError("无法同时确认动作和保留项")

    field = _requested_field(target, source, len(old))
    camera = _CAM_LEAD.match(line)
    if field == "动作" and re.search(r"(?:只|仅)(?:改|修改)", target) and camera:
        body = _CAM_LEAD.sub("", proposal, count=1)
        if not body.strip(" ，,。.") or re.search("镜头|运镜|机位|推进|拉远|拉近|摇摄|跟拍|变焦", body):
            raise ValueError("无法确认原运镜")
        return camera[0] + body
    if not field:
        return proposal
    if field == "节奏" and re.search(r"缓慢|缓缓|慢慢", proposal):
        field = "慢一点"
    if len(line) > 160 or re.search(r"[“”「」；;\n]|。.+", line):
        return proposal
    size = re.fullmatch(rf"(?:从(?:{_SCALE}))?(?:换成|改成|改为)({_SCALE})", field)
    if size:
        body = re.sub(rf"^(?:{_SCALE})(?:镜头)?[，,、：:]\s*", "", line, count=1)
        if body and not re.search(_SCALE, body):
            return size[1] + "，" + body
    if field in ("拉远", "拉近"):
        body = _CAM_LEAD.sub("", line, count=1)
        if body and not re.search("镜头|固定机位|运镜", body):
            return "镜头" + field + "，" + body
    if field in ("动作放慢", "放慢一点", "慢一点"):
        if camera and field != "动作放慢":
            return re.sub("^镜头(?:快速|缓缓|慢慢)?", "镜头缓慢", line) if not line.startswith("镜头缓慢") else line
        body = line[camera.end():] if camera else line
        if re.fullmatch(rf"{_PERSON}(?:眯|挥|伸|转|拿|抬|起身|低头|走|跑|站起|点头)[^，,。]*[。.]?", body):
            return (camera[0] if camera else "") + re.sub(rf"^({_PERSON})", r"\1缓缓", body)
        if field != "动作放慢" and not camera and re.search(r"(?:坐在|站在|躺在)", line):
            return line.rstrip("。.") + "，画面多停留一拍。"
    return proposal


def ordered_echo(text, response):
    """Split a literal two-beat brief only when the first reply echoes both beats."""
    if (response.get("ready") is not False or response.get("shots") != []
            or response.get("outline") != "" or not isinstance(response.get("reply"), str)):
        return None
    reply = response["reply"]
    if re.search(r"[?？]|请|吗|呢|建议|不能|无法|不宜|不支持|抱歉|不可|风险|拒绝|换个|需要|希望|已生成", reply):
        return None
    raw = _plain(text)
    if len(raw) > 88 or re.search(r"别|不|无|没|禁|避免|镜|是否|怎么|如何|能否|可否|比如|假设|或|还是|如果|吗|呢|为什么|也许|好不好", raw):
        return None
    match = re.fullmatch(
        rf"(?:请)?(?:帮我)?拍(?:摄)?(?P<first>[一-鿿]{{0,12}}?(?P<who>{_PERSON})"
        r"(?:先)?(?:看|望|坐|站|走|抬|伸|挥|拿|笑|跑|低头|点头|转|读|写|听)[一-鿿]{0,18})"
        r"[,。](?P<order>然后|最后|接着|随后|再)(?P<last>(?:缓缓|慢慢|轻轻)?"
        r"(?:起身|站起|坐下|抬头|低头|挥手|转身|点头|微笑|走|跑|离开)[一-鿿]{0,14})", raw)
    if not match or len(re.findall(_PERSON, raw)) != 1:
        return None
    first, last = match["first"], match["last"]
    if re.search(r"然后|最后|接着|随后|再|同时|一边", first + last):
        return None
    echo = re.sub(r"[，,。！!\s]", "", reply)
    if first + match["order"] + last not in echo:
        return None
    return dict(ready=True, reply="已按你原话里的先后顺序整理两镜，请核对后再制作。",
                shots=[first + "。", match["who"] + last + "。"], outline=text.strip(), from_instruction=True)


# A text-only hint. Do not change a creator's requested repetition or framing.
_BEAT = re.compile(r"眯(?:着|起|着双|起双|双)?眼|眼睛[^，。]{0,12}眯|微笑|挥手|转身|起身|抬头|低头|点头|站起|闭眼|睁眼")
_PROGRESS = re.compile(r"望向|看向|转向|目光|伸手|抬手|停下|走向|离开|跑向|站定|回头|举起|放下|拿起|移向|摔倒|转头|跳起")


def repeated_motion(command, edit, shots):
    """Find repeated visible beats either side of an insertion, never rewrite them."""
    if (0 not in edit.source or re.search(rf"{_SCALE}|重复|保持|同样|继续做|回放|重现|重放|再做", command)
            or _BEAT.search(command) or _PROGRESS.search(command)):
        return ""

    def signature(line):
        people = re.findall(_PERSON, line)
        moves = re.findall(r"推进|拉远|拉近|后退|推近|跟拍|摇摄", line)
        beats = ["眯眼" if "眯" in beat else beat for beat in _BEAT.findall(line)]
        if (len(people) != 1 or len(moves) != 1 or len(beats) != 1
                or re.search(r"不|未|没|(?<!道)别|禁止|停止|避免|[“”]", line)):
            return None
        return (people[0], moves[0], beats[0])

    for i, source in enumerate(edit.source):
        if source or _PROGRESS.search(shots[i]):
            continue
        key = signature(shots[i])
        if key:
            for j in (i - 1, i + 1):
                if 0 <= j < len(shots) and key == signature(shots[j]):
                    a, b = sorted([i + 1, j + 1])
                    return f"第 {a}、{b} 镜动作和运镜相近，可补充下一步动作。"
    return ""
