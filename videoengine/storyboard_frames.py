"""Prepare first-frame relationships from one approved multi-shot storyboard."""
import re


def same_scene(a, b):
    location_a, location_b = (s.get("setting", "").strip() for s in (a, b))
    if location_a and location_b:
        return location_a.casefold() == location_b.casefold()
    return a.get("segment_index") is not None and a["segment_index"] == b.get("segment_index")


def framing(shot):
    from .media import _framing_size
    # The approved shot size takes priority over framing prose proposed by the planner.
    return _framing_size(shot.get("confirmed_shot", "")) or _framing_size(shot.get("framing", ""))


def reaction(shot):
    action = shot.get("confirmed_shot", "")
    return bool(re.search(r"抬眼|抬头|转头|望向|循声|looks? (?:up|toward)|turns? (?:her|his|their) head", action, re.I)
                and re.search(r"不(?:触碰|碰|拿|摸)|双手.{0,10}(?:留在|保持|不动)|仍在桌|remains? on|hands? (?:still|stay)", action, re.I))


def lift_and_return(shot):
    action = shot.get("confirmed_shot", "")
    return bool(re.search(r"提离|拿起|提杯|提起|举起|pick.{0,15}up|lift", action, re.I)
                and re.search(r"放回|落回|放下|set.{0,16}down|put.{0,16}back", action, re.I))


def reaction_direction(shot):
    """Explicit screen direction for the head; the manipulating hand can point elsewhere."""
    for clause in re.split(r"[。；;]", shot.get("confirmed_shot", "")):
        p = re.search(r"转头|转向|循声|望向|看向|turns?.{0,14}head|looks? (?:up |toward)", clause,re.I)
        if not p:
            continue
        tail = re.split(r"双手|左手|右手",clause[p.start():],maxsplit=1)[0]
        match = re.search(r"(?:画面|屏幕)([左右])(?:侧|方|边)?", tail)
        if match:
            return "left" if match[1]=="左" else "right"
        match = re.search(r"(?:screen|camera)[ -](left|right)",tail,re.I)
        if match:
            return match[1].lower()
    return None


def gaze_requirement(shots, index, parent):
    if parent is None:
        return None
    if parent == index+1 and reaction(shots[index-1]):
        side = reaction_direction(shots[index-1])
        return {"side":side, "stage":"before_cue"} if side else None
    if (index>1 and same_scene(shots[index-2],shots[index-1]) and reaction(shots[index-2])
            and lift_and_return(shots[index-1])):
        side = reaction_direction(shots[index-2])
        return {"side":side, "stage":"after_turn"} if side else None
    return None


def gaze_instruction(expect):
    if expect["stage"]=="before_cue":
        return ("提示之前的静态表情。正面安静的脸，鼻尖朝画面中央，眼睑微垂，双眼的视线落在面前的物体上。"
                "只调整反应前的头部和视线，双手、身体和道具保持参考图中的准确位置。")
    side = "左" if expect["side"]=="left" else "右"
    return (f"静态三分之二侧脸。人物的头朝画面{side}边转约四十度。鼻梁、鼻尖、下巴和双眼都朝画面{side}边，"
            f"视线水平落在画面{side}侧的远处。远侧眼比近侧眼窄，脸颊轮廓清楚。"
            "身体保持原位，双手与前景物体相隔一段可见空隙。")


def return_to_seated_wide(shots,index,parent):
    if parent is None or not (1<index and parent<index-1):
        return False
    current, prev, base = shots[index-1],shots[index-2],shots[parent-1]
    return (framing_family(current)==framing_family(base)=="wide" and same_scene(current,base)
            and same_scene(current,prev) and lift_and_return(prev)
            and bool(re.search(r"坐在|坐着|落座|seated|sitting", base.get("confirmed_shot",""),re.I))
            and bool(re.search(r"从.{0,8}(?:椅|座).{0,8}(?:站起|起身)|(?:从座位|起身)离开|stand.{0,16}from.{0,12}(?:chair|seat)",
                               current.get("confirmed_shot",""),re.I)))


def framing_family(shot):
    size = framing(shot)
    if size is None:
        return None
    return "wide" if size == 1 else "detail" if size >= 1.8 else "medium"


def preparation_order(shots, selected):
    """A matching reverse pose derives from its next opening before the film is shot."""
    ready = {int(k) for k in selected}
    first = 0
    while first < len(shots):
        last = first + 1
        while last < len(shots) and same_scene(shots[last-1], shots[last]):
            last += 1
        group = list(range(first+1, last+1))
        order = group.copy()
        # Establish the location before deriving closer views. Avoid zooming out
        # from a face and inventing a second room when the plan includes a wide setup.
        if not ready.intersection(group):
            wide = next((i for i in group if framing_family(shots[i-1]) == "wide"), None)
            if wide:
                order.remove(wide)
                order.insert(0, wide)
        for i in group[:-1]:
            if (reaction(shots[i-1]) and lift_and_return(shots[i])
                    and framing_family(shots[i-1]) == framing_family(shots[i]) == "medium"
                    and i not in ready and i+1 not in ready and order.index(i+1) > order.index(i)):
                order.remove(i+1)
                order.insert(order.index(i), i+1)
        for i in order:
            if i in ready:
                continue
            earlier = ready.intersection(group)
            parent = None
            if earlier:
                family = framing_family(shots[i-1])
                parent = min(earlier, key=lambda n: (framing_family(shots[n-1]) != family, abs(n-i), n))
            yield i, parent
            ready.add(i)
        first = last


def _opening_moment(text):
    clauses = []
    for line in re.split(r"[。；;，,！!]", text):
        line = line.strip()
        later = re.search(r"镜尾|镜头结束|下一镜|随后|然后|接着|最后|再(?:次)?(?:举|拿|放|转|走)|\b(?:then|finally|at the end)\b", line, re.I)
        if later:
            line = line[:later.start()].strip()
        line = re.sub(r"从头到尾|一直|仍然|始终", "", line)
        line = re.sub(r"^交代(.+?)(?:的位置)?$", r"\1同框", line)
        if line and line not in clauses and not re.fullmatch(r"(?:固定)?(?:全景|中近景|中景|近景|特写|镜头)", line):
            clauses.append(line)
        if later:
            break
    return "，".join(clauses)


def handle_direction(notes, approved):
    # Bind an anatomical direction to a screen side only when the creator
    # described the camera orientation or provided that mapping explicitly.
    content = "。".join(n.get("content", "") if isinstance(n, dict) else str(n) for n in notes)
    for line in reversed(re.split(r"[。；;！!]", content)):
        handle = re.search(r"((?:杯柄|把手|手柄)(?:朝向?|面向|位于|在)[^。；，,]{0,18}?(?:左手|右手|画面[左右]侧?))", line)
        if not handle:
            continue
        description = handle[1]
        screen = re.search(r"画面([左右])", description)
        if screen:
            return description, "left" if screen[1] == "左" else "right"
        hand = re.search(r"([左右])手", description)[1]
        mapping = re.search(hand + r"手[（(][^）)]{0,12}画面([左右])", content)
        if mapping:
            side = mapping[1]
        elif re.search(r"从[^。；]{0,16}对面看[她他]|正对摄像机|面向镜头|正面拍摄", content + "。" + approved):
            side = "右" if hand == "左" else "左"
        else:
            return description, None
        return description + f"，从本机位看到的把手在物体的画面{side}侧", "right" if side == "右" else "left"
    return "", None


def reflection_requirement(shots, index, notes=(), *, master=False):
    """An explicitly approved view of the subject's own reflection in a glass surface."""
    surface = re.compile(r"车窗|窗玻璃|玻璃窗|橱窗|落地窗|窗户|窗中|窗里|镜子|镜面|穿衣镜|后视镜|\b(?:glass|mirror|window)\b", re.I)
    image = re.compile(r"倒影|映像|映出.{0,10}(?:脸|身影|自己)|(?:自己|她|他).{0,6}(?:镜像|影像)|\breflection\b", re.I)
    self_image = re.compile(r"(?:自己|本人|她的|他的).{0,6}(?:倒影|映像|镜像|影像|面孔|脸)|"
                            r"(?:her|his|their)\s+(?:own\s+)?reflection", re.I)
    looking = re.compile(r"端详|看着|望着|凝望|注视|凝视|looks? at|watch(?:es|ing)?", re.I)
    no_image = re.compile(r"(?:没有|看不见|不再|不要|避免|消除|看不到).{0,12}(?:倒影|映像|镜像)|(?:no|without)\s+(?:\w+\s+){0,2}reflection", re.I)
    note_text = "。".join(n.get("content","") if isinstance(n,dict) else str(n) for n in notes)
    # A future establishing shot with an approved clear pane must not reverse
    # that instruction to satisfy the previous dark shot.
    if no_image.search(_opening_moment(shots[index-1].get("confirmed_shot",""))):
        return None
    candidates = [index]
    if master:
        for i in range(index-1,0,-1):
            if not same_scene(shots[i-1],shots[index-1]):break
            candidates.append(i)
    for i in candidates:
        approved=_opening_moment(shots[i-1].get("confirmed_shot",""))
        for clause in re.split(r"[。；;]", approved):
            dot = image.search(clause)
            pane = surface.search(clause)
            if not (dot and pane) or no_image.search(clause):
                continue
            bare_pane_image = re.search(r"(?:车窗|窗玻璃|窗户|窗|镜子|镜面)[中的面里上内可见着]{0,5}(?:倒影|映像)",clause)
            who = self_image.search(clause) or (looking.search(clause) and bare_pane_image and self_image.search(note_text))
            if not who:
                continue
            text=pane[0].lower()
            kind = "mirror" if "镜" in text or text=="mirror" else "window"
            return {"shot":i,"surface":kind,"approved":clause.strip()}
    return None


def reflection_instruction(expectation):
    if expectation["surface"]=="mirror":
        return ("从镜子旁斜拍，一位人物的真实侧脸、镜框和镜面上的本人映像同时入画。"
                "镜中脸的五官、衣领与本人此时姿态相对应，镜中所见仅在镜框以内。")
    return ("相机在人物这一侧沿玻璃窗斜拍。本人真实的侧脸和肩膀在窗边，眼睛看着玻璃里自己清楚的脸部倒影。"
            "同一画面内，窗框里的倒影朝向真人，眉眼、鼻梁和同色衣领可辨，映像比真人暗淡，"
            "窗外景物的暗纹透过这层半透明倒影仍然可见。")


def master_instruction(shots, index, references, notes=(), aspect="竖屏"):
    shot = shots[index-1]
    approved = shot.get("confirmed_shot", "")
    moment = _opening_moment(approved) or _opening_moment(shot.get("start_state") or shot.get("visual_prompt") or shot["title"])
    # Keep one occurrence of the setting, subject, prop and pose. Concatenating
    # the full shot plan, generated framing and end pose produced diptychs.
    family = framing_family(shot)
    size = {"wide":"环境全景照片", "medium":"中景照片", "detail":"特写照片"}.get(family, "照片")
    direction, _ = handle_direction(notes, approved)
    prop = str(references.get("prop") or "")
    if direction:
        prop = re.sub(r"[，,]?(?:杯柄|把手|手柄)(?:朝向?|在|向).{0,10}?(?:左手|右手|画面[左右]侧?)", "", prop)
    style = re.sub(r"H3\s*影像质感", "", str(references.get("style") or ""), flags=re.I).strip("，,。 ")
    layout = f"{aspect}写实{size}"
    camera = ""
    if family == "wide":
        camera = "相机在远处平视取景，主体完整入画，前景和纵深位置清楚可辨"
        if re.search(r"坐|椅|全身|站立", moment) and references.get("character"):
            camera = "相机从几米外平视取景，能看见人物从头到脚的全身，近处地面和远处环境清楚可辨"
            if "桌" in moment and "椅" in moment:
                camera += "，桌脚、椅脚及通向门口的地面均在画框中"
    reflection = reflection_requirement(shots,index,notes,master=True)
    if reflection:
        # A wide setup can be planned later than the first, darker reflected
        # view. Establish the composition before the later lighting change.
        moment = _opening_moment(reflection["approved"])
        camera = reflection_instruction(reflection)
    parts = [layout,camera,shot.get("setting"),references.get("character"),prop,direction,style,moment]
    if any(re.search(r"从桌子对面看[她他]|正对摄像机|人物正对镜头", str(n)) for n in notes):
        parts.append("相机正对人物取景")
    if (re.search(r"双手.{0,12}(?:原位|不碰|不动|平放|放松)|手指.{0,8}(?:空隙|间隙)", moment)
            and any(lift_and_return(s) for s in shots[index:])):
        parts.append("双手静置在道具两侧，掌心朝下。指尖和道具之间各能看见一段空的桌面")
    return "。".join(dict.fromkeys(s.strip(" ，,。") for s in parts if s and s.strip(" ，,。"))) + "。"


def opening_instruction(shots, index, parent, references, notes=(), aspect="竖屏"):
    shot = shots[index-1]
    opening = shot.get("start_state") or shot.get("visual_prompt") or shot.get("confirmed_shot") or shot["title"]
    approved = shot.get("confirmed_shot", "")
    camera = shot.get("framing", "")
    if parent is None:
        return master_instruction(shots, index, references, notes, aspect)
    ref = shots[parent-1]
    from_size, to_size = framing(ref), framing(shot)
    if from_size and to_size and framing_family(ref) != framing_family(shot):
        camera_change = ("按本镜景别把镜头推近。" if to_size > from_size else "按本镜景别把镜头拉远。") + camera
    else:
        camera_change = "保持参考图的机位、景别和构图。"
    preserve = "沿用参考图中的同一人物和服装细节、发型、道具和室内外空间的真实布局。"
    expectation = gaze_requirement(shots,index,parent)
    if expectation:
        pose = gaze_instruction(expectation)
    elif reaction(shot) and parent == index + 1:
        lead = re.split(r"听[到见]|闻声|门?铃(?:声)?响|声响|抬眼|抬头|转头", approved, maxsplit=1)[0]
        pose = f"第一帧处在声音或动作提示之前。{lead}。只调整反应前的头部和视线，双手、身体和道具保持参考图中的准确位置。"
    elif index > 1 and same_scene(shots[index-2], shot) and reaction(shots[index-2]) and lift_and_return(shot):
        pose = "人物保持先前望向提示来源的头姿和视线。双手在原位自然放松，手指与即将拿起的物体留有可见空隙。"
    elif (index > 1 and same_scene(shots[index-2], shot) and lift_and_return(shots[index-2])
          and parent < index-1 and framing_family(shot) == framing_family(ref)):
        pose = (f"回到参考图的机位。上一镜人物已把物体放回原位，手已松开。"
                f"拍下本镜动作开始前的一瞬：{approved}。坐立姿势、物体位置与上一镜结束时衔接。")
    else:
        pose = f"本镜动作开始前的静态画面：{opening}。"
    reflection = reflection_requirement(shots,index,notes)
    if reflection:
        preserve += reflection_instruction(reflection)
        pose = "本镜开场：" + _opening_moment(approved) + "。取景时让真实脸和玻璃中的面孔都完整留在画框内。"
    return f"{camera_change}。{preserve}{pose}"
