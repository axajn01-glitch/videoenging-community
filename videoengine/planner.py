"""Local Chinese conversation, script writing and storyboard planning."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
from benchmark.step2.run import NoRedirect
from .paths import CACHE_ROOT


ROOT = Path(__file__).resolve().parents[1]
CACHE = CACHE_ROOT / "step3" / "text"
PORT = int(os.environ.get("VIDEOENGINE_TEXT_PORT", 8194))
ENDPOINT = f"http://127.0.0.1:{PORT}"
SERVICE = Path(os.environ.get("VIDEOENGINE_TEXT_SERVICE", CACHE))
MODEL = "videoengine-qwen3-4b"
UPSTREAM = "fd4b72e7731be6e5f88486206d25ea59849b0285"
PROMPTS = json.loads((ROOT / "third_party/vimax/prompts.json").read_text(encoding="utf-8"))
_start_lock = threading.Lock()
_process = None
_http = build_opener(ProxyHandler({}), NoRedirect())
_text = {"type": "string", "minLength": 1, "maxLength": 180}


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def _array(items, minimum, maximum):
    return {"type": "array", "items": items, "minItems": minimum, "maxItems": maximum}


def _request(path, payload=None, timeout=4):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(ENDPOINT + path, data=data, headers={"Content-Type": "application/json"})
    try:
        response = _http.open(request, timeout=timeout)
    except HTTPError as exc:
        if 300 <= exc.code < 400:
            # A different service may have claimed this port. Don't follow it
            # or start a second model server on the occupied port.
            exc.close()
            raise RuntimeError(f"{PORT} 端口返回了重定向，请检查本地文本服务。") from None
        raise
    with response:
        return json.load(response)


def _available():
    try:
        models = _request("/v1/models", timeout=2)
    except (URLError, TimeoutError):
        return False
    if MODEL not in [row.get("id") for row in models.get("data", [])]:
        raise RuntimeError(f"{PORT} 端口上的服务与 VIDEOENGINE 的固定文本模型不符。")
    return True


def ensure_service():
    """Start the fixed loopback CPU service when it is not already running."""
    global _process
    with _start_lock:
        if _available():
            return
        server = CACHE / "runtime" / "llama-server.exe"
        model = CACHE / "Qwen3-4B-Q4_K_M.gguf"
        if not server.is_file() or not model.is_file():
            raise RuntimeError("本地文本组件尚未备齐。请重新打开安装程序，校验并补齐文本模型和运行组件。")
        child = None
        if _process is None or _process.poll() is not None:
            args = [str(server), "--model", str(model), "--alias", MODEL, "--host", "127.0.0.1",
                    "--port", str(PORT), "--n-gpu-layers", "0", "--threads", "6", "--threads-batch", "8",
                    "--ctx-size", "8192", "--parallel", "1", "--offline", "--no-webui",
                    "--reasoning", "off", "--sleep-idle-seconds", "25"]
            SERVICE.mkdir(parents=True, exist_ok=True)
            with (SERVICE / "llama-server.log").open("ab") as log:
                child = subprocess.Popen(args, cwd=server.parent, stdin=subprocess.DEVNULL, stdout=log,
                                         stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                _process = child
        try:
            deadline = time.monotonic() + 75
            while time.monotonic() < deadline:
                if _available():
                    return
                if _process.poll() is not None:
                    raise RuntimeError(f"本地文本模型启动失败，详见 {SERVICE / 'llama-server.log'}")
                time.sleep(.4)
            raise RuntimeError("本地文本模型仍未就绪，请查看 llama-server.log。")
        except BaseException:
            if child is not None:
                # As in Comfy startup, never stop a pre-existing shared service.
                from .h3 import _stop_starting_child
                _stop_starting_child(child)
                _process = None
            raise


def _stdio_completion(payload, timeout):
    """Run the pinned CPU model directly when loopback networking is unavailable."""
    binary = CACHE / "runtime" / "llama-completion.exe"
    model = CACHE / "Qwen3-4B-Q4_K_M.gguf"
    if not binary.is_file() or not model.is_file():
        raise RuntimeError("本地文本推理程序或 Qwen3 权重缺失。")
    # The pinned GGUF's tool-free Qwen3 chat template with enable_thinking=false.
    turns = []
    for message in payload["messages"]:
        content = message["content"]
        if message["role"] == "assistant" and "</think>" in content:
            content = content.split("</think>", 1)[1].lstrip("\n")
        turns.append(f"<|im_start|>{message['role']}\n{content}<|im_end|>\n")
    prompt = "".join(turns) + "<|im_start|>assistant\n<think>\n\n</think>\n\n"
    with _start_lock, tempfile.TemporaryDirectory(prefix="videoengine-text-") as folder:
        prompt_file, schema_file = Path(folder) / "prompt.txt", Path(folder) / "schema.json"
        prompt_file.write_bytes(prompt.encode("utf-8"))
        schema_file.write_bytes(json.dumps(payload["response_format"]["json_schema"]["schema"]).encode())
        command = [str(binary), "--model", str(model), "--file", str(prompt_file),
                   "--json-schema-file", str(schema_file), "--offline", "--no-conversation",
                   "--no-display-prompt", "--no-escape", "--simple-io", "--color", "off",
                   "--no-context-shift", "--no-warmup", "--n-gpu-layers", "0", "--threads", "6",
                   "--threads-batch", "8", "--ctx-size", "8192", "--seed", str(payload["seed"]),
                   "--temp", str(payload["temperature"]), "--n-predict", str(payload["max_tokens"]),
                   "--frequency-penalty", str(payload.get("frequency_penalty", 0))]
        result = subprocess.run(command, cwd=binary.parent, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip()[-800:]
        raise RuntimeError(f"本地文本推理进程退出（{result.returncode}）：{detail}")
    # The completion binary appends this marker to stdout only on the end token.
    text = result.stdout.decode("utf-8").strip()
    return {"message": {"content": text.removesuffix("[end of text]").rstrip()},
            "finish_reason": "stop" if text.endswith("[end of text]") else "length"}


def _complete(system, messages, schema, max_tokens):
    transport = os.environ.get("VIDEOENGINE_TEXT_TRANSPORT", "http")
    if transport == "http":
        ensure_service()
    elif transport != "stdio":
        raise ValueError(f"未知的本地文本调用方式：{transport}")
    payload = {"model": MODEL, "messages": [{"role": "system", "content": system}, *messages],
               "temperature": 0.15, "seed": 20261124, "max_tokens": max_tokens,
               "chat_template_kwargs": {"enable_thinking": False},
               "response_format": {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}}}
    def generate():
        # A long structured answer can legitimately outlast five minutes on
        # the target CPU. Allow prompt evaluation as well as output tokens.
        timeout = max(300, 90 + payload["max_tokens"] // 4)
        if transport == "stdio":
            return _stdio_completion(payload, timeout)
        return _request("/v1/chat/completions", payload, timeout=timeout)["choices"][0]

    try:
        choice = generate()
    except HTTPError as exc:
        error = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"本地文本推理返回 {exc.code}：{error[:450]}") from exc
    content = choice["message"]["content"]
    try:
        return json.loads(content)
    except json.JSONDecodeError as err:
        if choice["finish_reason"] != "length":
            raise
        payload.update(temperature=0.4, frequency_penalty=0.25, max_tokens=min(max_tokens + 500, 4800))
        second = generate()
        try:
            return json.loads(second["message"]["content"])
        except json.JSONDecodeError:
            raise RuntimeError("本地文本模型未能完整返回本次结构化结果。") from err


def _user(content):
    return {"role": "user", "content": content}


def _data(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _requested_count(messages):
    """Find the last whole-film count; a revision about some shots preserves the others."""
    numbers = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
               "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12}
    framing = r"(?:镜头|镜|近景|中景|远景|全景|特写)"
    pattern = (r"单(?:一|个)?(?:连续|固定|长)?" + framing + r"|一镜到底|"
               r"(?<![\d一二两三四五六七八九十])([\d一二两三四五六七八九十]+)\s*(?:个)?(?:连续|固定|长)?" + framing)
    subset_prefix = re.compile(r"(?:第|前|后|头|首|末|尾|上|下|同|开头|结尾|中间|这|那|其中(?:的)?|其余(?:的)?|剩下(?:的)?|另外(?:的)?|倒数|"
                               r"第\s*[\d一二两三四五六七八九十]+(?:\s*[、,，和到至与及]\s*[\d一二两三四五六七八九十]+)*[、,，和到至与及])\s*$")
    subset_suffix = re.compile(r"\s*(?:都|各自|分别|之间|之中|当中|保持原|沿用原)")
    whole_prefix = re.compile(r"(?:拍(?:摄)?|一共|总共|共|全片|整片|改成|改为|改用|分成|缩为|缩到|扩为|扩到)\s*$")
    scoped = False
    proposed = None
    for message in reversed(messages):
        if scoped and proposed is None and message["role"] == "assistant":
            proposed = message.get("proposal_shot_count") or None
        if message["role"] != "user":
            continue
        content = re.sub(r"(?:全片|整片|本片)\s*(?:只有|只拍|只用)\s*(?:这|那)?", "全片", message["content"])
        for match in reversed(list(re.finditer(pattern, content))):
            before = content[:match.start()]
            if (subset_prefix.search(before)
                    or subset_suffix.match(content[match.end():]) and not whole_prefix.search(before)):
                scoped = True
                continue
            raw = match.group(1)
            count = 1 if raw is None else (int(raw) if raw.isascii() else numbers.get(raw))
            if count and 1 <= count <= 12:
                return count
    return proposed


_SHOT_CLAUSE = re.compile(r"(?:^|(?<=[。！？；;：:\n，,]))\s*第\s*(\d{1,2}|[一二两三四五六七八九十]{1,2})\s*(?:个)?镜(?:头)?\s*[，,:：、]?\s*")
_GLOBAL_TAIL = re.compile(r"(?<=[。！？；;\n])\s*(?=(?:本片|全片|整片|全程|(?:上述|这)?[\d一二两三四五六七八九十]+镜(?:分别|均|各|共)|所有镜头|全部镜头))")


def _explicit_storyboard(text, count):
    markers = list(_SHOT_CLAUSE.finditer(text))
    if not markers or (count and count != len(markers)):
        return None
    if [_seconds(m[1]) for m in markers] != list(range(1, len(markers) + 1)):
        return None
    clauses = [text[m.end():markers[i+1].start() if i+1 < len(markers) else len(text)].strip()
               for i, m in enumerate(markers)]
    last = _GLOBAL_TAIL.split(clauses[-1], maxsplit=1)
    clauses[-1] = last[0].strip()
    if not all(clauses) or len(clauses) > 12:
        return None
    context = [text[:markers[0].start()].strip(), *last[1:]]
    return {"reply": "已按你逐镜写下的内容整理拍摄安排。", "ready": True,
            "outline": "\n".join(x for x in context if x) or " ".join(clauses), "shots": clauses}


def discuss(history, preferences):
    """Return a Chinese answer and the proposal that is waiting for confirmation."""
    system = """你是本地视频创作工作台的中文导演助理，使用简洁自然的简体中文跟创作者交流。
根据实际聊天回答最后一句，再更新待确认的拍摄概述。人物、物体、动作方向、顺序、镜头数以及明确的排除项须忠于用户，实质性改动可在聊天中修订。
已有题材和可见动作就能给安排。用户已明确的事情不要反复确认、追问风格或强加参数。若缺少决定拍什么的关键信息，只问一个具体问题。
一般问题先直接回答；没有创作意图时 ready=false、outline 为空、shots 为空。若已有待拍创意，保留现有安排并吸收修改。
能开拍时 ready=true，outline 写一句独立概述，shots 依时间排序，每项一句，具体写谁如何动作。同一镜头的起始、动作、结束合为一项。用户指定几镜就给几镜。
用户说“画面右侧”必须原样写“画面右侧”，勿简化为“向右”。同理保留画面左侧、自身左右、固定镜头和停留终态。改方向只替换方向，其他已确认要求照留。
reply 为一两句自然对话，不要重复完整分镜或 JSON。你只在讨论创意，不能声称已执行生成或看片。
用户本次明确指令优先于历史偏好。返回约定的 JSON。"""
    system += "\n适用于本次创作的偏好：" + _data(preferences or {})
    messages = [{"role": item["role"], "content": item["content"]} for item in history
                if item.get("role") in ("assistant", "user") and isinstance(item.get("content"), str)]
    if not messages:
        raise ValueError("讨论需要一条创作者消息。")
    count = _requested_count(history)
    prior = next((row for row in reversed(history) if row.get("proposal_shots")), {})
    scoped = None
    if messages[-1]["role"] == "user":
        content = messages[-1]["content"]
        exact = _explicit_storyboard(content, count)
        if exact:
            return exact
        revision = re.match(r"^(?:请)?(?:只把|仅把|把|将|只改|只修改|修改)?\s*第\s*(\d{1,2}|[一二两三四五六七八九十]{1,2})\s*镜(?:头)?", content)
        previous_shots = prior.get("proposal_shots", [])
        if revision and (not count or len(previous_shots) == count) and not re.search(
                r"(?:全片|整片|所有镜头|全部镜头|第\s*[\d一二两三四五六七八九十]+\s*镜)", content[revision.end():]):
            index = int(_seconds(revision[1]))-1
            if 0 <= index < len(previous_shots):
                scoped = index
                replacement = re.fullmatch(r"\s*(?:的)?(?:分镜)?(?:原文|全文)\s*(?:改为|替换为|改成)[：:\s]*(.+)", content[revision.end():], re.S)
                if replacement:
                    shots = list(previous_shots)
                    shots[index] = replacement[1].strip()
                    return dict(reply=f"已替换第 {index+1} 镜的分镜原文。", ready=True,
                                outline=prior["proposal_outline"], shots=shots)
    if count == 1:
        system += ("\n本次是一镜到底。JSON 的 shot 直接写出整条单镜的起始姿态、完整运动、方向和最后状态，"
                   "在同一句写完。reply 只用一句对话回应。若尚未形成可拍创意，shot 为空。")
        result = _complete(system, messages, _object({"ready": {"type": "boolean"},
                           "shot": {"type": "string", "maxLength": 220}, "reply": _text}), 460)
        shot = result["shot"].strip()
        if result["ready"] and not shot:
            raise RuntimeError("本地文本模型未返回单镜安排。")
        return {"reply": result["reply"], "ready": result["ready"], "outline": shot, "shots": [shot] if shot else []}
    if count:
        system += f"\n本对话明确指定 {count} 镜，待确认方案须恰好 {count} 项。"
    schema = _object({"reply": _text, "ready": {"type": "boolean"}, "outline": {"type": "string"},
                      "shots": _array(_text, 0, count or 12)})
    data = _complete(system, messages, schema, 1050)
    if data["ready"] and (not data["outline"].strip() or not data["shots"]):
        raise RuntimeError("本地模型未给出完整的待确认镜头。")
    if data["ready"] and count and len(data["shots"]) != count:
        repaired = _complete(system + "\n根据原始意图重新给出指定数量的镜头，每项都是一个可拍摄的独立镜头。",
                             messages, _object({"shots": _array(_text, count, count)}), 1200)
        data["shots"] = repaired["shots"]
    if scoped is not None and data["ready"] and len(data["shots"]) == len(prior["proposal_shots"]):
        revised = list(prior["proposal_shots"])
        revised[scoped] = data["shots"][scoped]
        data.update(outline=prior["proposal_outline"], shots=revised)
    return data


def _vimax_call(task, fields, schema, guidance, max_tokens):
    system = PROMPTS["system_prompt_template_" + task].format(
        format_instructions="Return one JSON object using the supplied output schema.")
    human = PROMPTS["human_prompt_template_" + task].format(**fields)
    return _complete(system, [_user(human + "\n<本次执行要求>\n" + guidance + "\n</本次执行要求>")],
                     schema, max_tokens)


def _production_sources(creator_notes):
    notes, clauses = [], {}
    for row in creator_notes or []:
        if isinstance(row, str):
            row = {"content": row}
        if not isinstance(row, dict) or row.get("role", "user") != "user" or not isinstance(row.get("content"), str):
            continue
        if not row["content"].strip():
            continue
        if notes and notes[-1]["content"] == row["content"].strip():
            continue
        note = {"content": row["content"].strip(), "index": len(notes) + 1}
        if row.get("id") is not None:
            note["id"] = row["id"]
        notes.append(note)
        for part, clause in enumerate(re.split(r"[，,。；;！？!?\n]+", note["content"]), start=1):
            if clause.strip():
                clauses[f"{note['index']}.{part}"] = clause.strip()
    return notes, clauses


def _excluded_concept(text):
    """Negative conditioning names the concept to suppress, without linguistic negation."""
    return re.sub(r"^(?:(?:请|画面中|镜头中|全片|全程)\s*)*(?:不要|不想要|不得|不可|禁止|避免|不应|不允许|不能|不需要|无需|勿|没有|别|不|无)\s*(?:有任何|任何|出现|添加|加入|显示|使用|包含|带有|放入|有|加|带)?\s*",
                  "", text.strip()).strip()


_ORDINALS = "一 二 三 四 五 六 七 八 九 十 十一 十二".split()
_SCENE_SCOPE = re.compile(r"^(?:第\s*([1-9]\d*|[一二两三四五六七八九十]+)\s*(?:个)?镜(?:头)?|镜头\s*([1-9]\d*))")
_SUBSET_SCOPE = re.compile(r"^(最前|开头|前|最后|末尾|后)\s*(\d+|[一二两三四五六七八九十]+)\s*个?镜(?:头)?(?:都|均)?")
_GLOBAL_SCOPE = re.compile(r"^(?:本片|全片|整部片(?:子)?|整片|所有镜头|全部镜头|每个镜头|每一镜|全程)")
_DELIVERY = re.compile(r"^(?:拍(?:摄)?|做|用|采用|换成|改成)?(?:一支|一个|一条)?(?:横屏|竖屏|方形|[0-9]+[:：][0-9]+)(?:短片|视频|画幅)?$"
                       r"|^(?:拍(?:摄)?|共|分成|用)?[\d一二两三四五六七八九十]+(?:个)?镜(?:头)?$")
_EXCLUDE = re.compile(r"^(?:请|画面中|镜头中)*(?:不要|禁止|不允许|避免|不需要|无需|别加|不加|不出现|无字幕)")
_CHANGE = re.compile(r"随后|随即|然后|接着|继而|慢慢|逐渐|渐渐|缓缓|开始|听到|听见|看见|望向|转向|转头|转过|移向|走向|伸手|拿起|放下|摇动|晃动|停留在|停在|最终|最后")
_LOOK = re.compile(r"光|色调|色彩|饱和|色温|单色|黑白|画风|风格|胶片|写实|水彩|油画|动漫|剪纸|素描|特写|近景|远景|中景|全景|广角|长焦|景深|机位|固定镜头|清晨|凌晨|黎明|白天|午后|傍晚|黄昏|夜晚|正午|日出|日落")


def _source_scopes(clauses, shot_count):
    """An explicit shot heading governs following clauses until another heading or message."""
    scopes = {}
    previous_note = None
    targets = None
    for key, raw in clauses.items():
        note = key.split(".")[0]
        if note != previous_note:
            targets = None
            previous_note = note
        text = raw
        marker = _SCENE_SCOPE.match(text)
        subset = _SUBSET_SCOPE.match(text)
        if marker:
            ordinal = (marker.group(1) or marker.group(2)).replace("两", "二")
            index = int(ordinal) if ordinal.isascii() else (_ORDINALS.index(ordinal) + 1 if ordinal in _ORDINALS else 0)
            targets = [index] if 1 <= index <= shot_count else []
            text = re.sub(r"^[\s:：]*(?:切到|切至|拍的是|是)?", "", text[marker.end():]).strip()
        elif subset:
            word = subset.group(2).replace("两", "二")
            count = int(word) if word.isascii() else (_ORDINALS.index(word) + 1 if word in _ORDINALS else 0)
            count = min(count, shot_count)
            first = 1 if subset.group(1) in ("最前", "开头", "前") else shot_count - count + 1
            targets = list(range(first, first + count))
            text = text[subset.end():].lstrip(" :：")
        else:
            marker = _GLOBAL_SCOPE.match(text)
            all_shots = re.match(r"^([\d一二两三四五六七八九十]+)(?:个)?镜(?:头)?(?=分别|均|各|共)", text)
            if marker or all_shots and _seconds(all_shots[1]) == shot_count:
                targets = list(range(1, shot_count + 1))
                text = text[(marker or all_shots).end():].lstrip(" :：")
        scopes[key] = (targets, text)
    return scopes


def _quoted_constraints(decisions, clauses, shot_count):
    constraints = []
    scopes = _source_scopes(clauses, shot_count)
    for key, source in clauses.items():
        decision = decisions[key]
        explicit, scoped_text = scopes[key]
        if not scoped_text or explicit == []:
            continue
        if _EXCLUDE.match(scoped_text):
            role = "排除项"
        elif _DELIVERY.fullmatch(scoped_text):
            role = "交付规格"
        elif re.match(r"^(?:最后|最终|结尾时?|收尾时?)", scoped_text):
            role = "结束姿态"
        elif decision["role"] != "忽略" and _CHANGE.search(scoped_text):
            role = "动作过程"
        else:
            role = decision["role"]
        if role == "忽略":
            continue
        text = decision["excerpt"].strip() or scoped_text
        if text == source or role == "排除项" and _EXCLUDE.match(scoped_text):
            text = scoped_text
        if text not in source:
            # Retain the real scoped wording rather than a paraphrase attributed to the user.
            text = scoped_text
        targets = explicit if explicit is not None else sorted(set(decision["shots"])) or list(range(1, shot_count + 1))
        rule = {"source": key, "source_text": source, "text": text, "role": role, "shots": targets}
        if role == "排除项":
            rule["exclude"] = _excluded_concept(text)
            if not rule["exclude"]:
                raise ValueError(f"原话 {key} 缺少要排除的对象。")
        constraints.append(rule)
    return constraints


def _opening_clause(approved):
    opening = re.split(r"[，,。；;]|(?:随后|随即|然后|之后|接着|最后|最终|逐渐)", approved, maxsplit=1)[0].strip()
    return opening or approved


def _shot_board(original, rules, segment_index):
    opening = _opening_clause(original)
    # Appearance tagged by the small model can still be a full narrative sentence. Only
    # reusable photographic modifiers cross from the production notes into both prompts.
    looks = [rule["text"] for rule in rules if rule["role"] == "共享外观"
             and (_LOOK.search(rule["text"]) or _GLOBAL_SCOPE.match(rule["source_text"]))
             and not _CHANGE.search(rule["text"])]
    static = [rule["text"] for rule in rules if rule["role"] == "起始姿态" and not _CHANGE.search(rule["text"])]
    explicit_opening = len(opening) >= 4 and opening != original.strip("。 ") and not _CHANGE.search(opening)
    if explicit_opening or static:
        # An explicitly confirmed starting state is already usable for I2V; do not rewrite it
        # with a model that could invent an intermediate or terminal pose.
        anchors = ([opening] if explicit_opening else []) + static
        visual = "，".join(dict.fromkeys(anchors)) + "。"
    else:
        visual = _complete("你是首帧摄影师。只写第零秒一张静态照片中看得见的主体、起始姿态、环境和布光。"
                           "依据以下单镜素材写一句中文图片提示。不要添加外物、未来的动作或动作完成后的姿势。",
                           [_user(_data({"本镜开头": opening, "静态素材": looks}))],
                           _object({"frame": _text}), 400)["frame"]
    local_cues = [rule["text"] for rule in rules if rule["role"] in {"动作过程", "结束姿态"}]
    local_fields = {"script_str": original, "characters_str": "仅本镜确认描述中的主体。",
                    "user_requirement_str": _data({"本镜已确认的动作": original, "时间顺序": local_cues})}
    item = _vimax_call("design_storyboard", local_fields, _object({"title": _text, "motion_prompt": _text}),
                       "只拍这一个已确认镜头。中文短标题，一句从首帧开始的动作描述。按时间顺序写方向与终态。"
                       "若镜头固定就保持不动。不得新编人物、动作、道具或切镜。", 560)
    item["storyboard_motion"] = item["motion_prompt"]
    # The image model receives the complete approved action. Authoring may expand the
    # storyboard, but cannot shorten a requested end pose or add a different action to it.
    timeline = [original.strip("。 ")]
    for cue in local_cues:
        if cue not in original and cue not in timeline:
            timeline.append(cue)
    item["motion_prompt"] = "。".join(timeline) + "。"
    item["visual_prompt"] = visual
    item["action"] = item["motion_prompt"]
    item["segment_index"] = segment_index
    item["confirmed_shot"] = original
    item["creator_conditions"] = rules
    item["negative_prompt"] = "，".join(dict.fromkeys(rule["exclude"] for rule in rules if "exclude" in rule))
    for field in ("visual_prompt", "motion_prompt"):
        extra = []
        for text in looks:
            comparison = re.sub(r"^(?:采用|使用|用)(?:一个)?", "", text) or text
            if comparison not in item[field] and text not in extra:
                extra.append(text)
        if extra:
            item[field] = "，".join(extra) + "。" + item[field]
    return item


_SHORT = {"type": "string", "maxLength": 90}
_SECONDS = r"(\d+(?:\.\d+)?|[一二两三四五六七八九十百]+)\s*秒"


def _seconds(value):
    if value.isascii():
        return float(value)
    digits = dict(zip("一二三四五六七八九", range(1, 10)))
    digits["两"] = 2
    total = current = 0
    for char in value:
        if char in digits:
            current = digits[char]
        else:
            total += (current or 1) * {"十": 10, "百": 100}[char]
            current = 0
    return float(total + current)


def _film_duration(notes, outline):
    # A seconds value attached to a movement or a particular shot is not the film length.
    patterns = [r"(?:全片|总共|总长|总时长|片长|短片时长|视频时长|总片长|总共时长)\s*(?:设为|改成|为|控制在|共|长|大约|约|大概|是|在|\s)*" + _SECONDS,
                _SECONDS + r"\s*(?:钟|左右)?\s*的?\s*(?:竖屏|横屏|竖版|横版)?\s*(?:短片|影片|视频|片子)"]
    for source in [*(note["content"] for note in reversed(notes)), outline]:
        matches = [match for pattern in patterns for match in re.finditer(pattern, source)]
        if matches:
            seconds = _seconds(max(matches, key=lambda match: match.start()).group(1))
            if seconds > 0:
                return seconds
    return None


def _shot_durations(notes, outline, count):
    total = _film_duration(notes, outline)
    fixed = {}
    shot_time = re.compile(r"第\s*([1-9]\d*|[一二两三四五六七八九十]+)\s*(?:个)?镜(?:头)?\s*"
                           r"(?:[（(，,：:]\s*)?(?:片长|时长|长度|长)?\s*(?:为|改成|设为|大约|约)?\s*" + _SECONDS)
    for note in notes:
        for ordinal, seconds in shot_time.findall(note["content"]):
            index = int(_seconds(ordinal)) - 1
            if 0 <= index < count:
                fixed[index] = _seconds(seconds)
    if total is None:
        total = sum(fixed.values()) + 5 * (count - len(fixed))
    available = total - sum(fixed.values())
    remaining = count - len(fixed)
    if (remaining and available <= 0) or (not remaining and abs(available) > .001):
        raise ValueError("各镜指定时长与全片时长冲突，请调整已确认的安排。")
    equal_share = available / remaining if remaining else 0
    times = []
    current = 0
    for index in range(count):
        cut = current + fixed.get(index, equal_share)
        times.append(round(round(cut, 3) - round(current, 3), 3))
        current = cut
    if any(not 1 <= seconds <= 8 for seconds in times):
        raise ValueError("当前本地视频配置每镜支持 1 至 8 秒，请调整镜头数或片长。")
    return times


_FILM_ACTION = re.compile(_CHANGE.pattern + r"|起身|俯身|站起|举起|抬头|抬眼|转身|走出|离开|放回|提离|提起|握住|松开|移开|换手|传递|反应|动作|渐入|渐出")
_AUDIO = re.compile(r"声音|音响|音效|环境声|背景音|门铃|铃响|脚步声|旁白|配音|静音|无声|声响")
_FORMAT = re.compile(r"竖屏|横屏|画幅|[0-9]+[:：][0-9]+")
_SHOT_SIZE = re.compile(r"(?:中近景|中远景|大特写|特写|近景|中景|远景|全景|固定机位|固定镜头)")
_BREAK = re.compile(r"切(?:至|到)|转场|另一天|次日|翌日|多年后|第二天|换场|场景切换")


def _still_words(text):
    return [part for part in re.split(r"[。；;，,]+", text.strip()) if part
            and not (_FILM_ACTION.search(part) or _AUDIO.search(part) or _FORMAT.search(part))]


def _settings(candidates, notes, outline, approved):
    """Bind each shot to a location named in creative material, independent of the script's scene IDs."""
    source = "\n".join([*(note["content"] for note in notes), outline, *approved])
    # The local writer sometimes adds a spatial suffix to the quoted place, e.g. '工作室内'.
    places = []
    for candidate in candidates:
        pieces = re.split(r"[，,。;；：:]", candidate.strip())
        options = [v for piece in pieces for v in (piece.strip(), piece.strip().rstrip("内里中"))]
        places.append(next((v for v in options if len(v) >= 2 and v in source), ""))
    # If the writer omitted a place, recover an explicit '在…等待 / 在…里' from the story.
    location = re.search(r"在([^\s、，,。；;！？!?]{2,16}?)(?:里|内|中|等人|等待|等候|坐着|工作|散步|休息|拍摄)", source)
    fallback = location.group(1) if location else next((place for place in places if place), "")
    result = []
    for index in range(len(approved)):
        place = places[index] if index < len(places) else ""
        result.append(place or (result[-1] if result else fallback))
    return result


def _end_from_action(action):
    # The confirmed last beat wins over a model-invented new action. Include the preceding
    # reaction when the last clause only specifies where an already stationary prop remains.
    clauses = [s.strip() for s in re.split(r"[，,。；;：:]", action)
               if s.strip() and s.strip() not in {"画面结束", "镜头结束", "切黑", "结束"}]
    if not clauses:
        return action
    end = clauses[-1]
    if len(clauses) > 1 and re.search(r"仍|依旧|依然", end):
        end = clauses[-2] + "，" + end
    return end


def _motion_beats(original, scoped=(), prop=""):
    """Keep a deliberate change of physical action as two continuous generation stages."""
    if scoped:
        detailed = _motion_beats("，".join(dict.fromkeys(scoped)), prop=prop)
        if detailed:
            return detailed
    text = re.sub(r"^[^：:]{1,12}[：:]", "", original.strip("。 "))
    boundary = re.search(r"[，,；;]?\s*(?:然后|接着|随后|继而|再)\s*(?=[^，,。；;]{0,20}(?:放回|放下|推开|关上|打开|走出|走进|离开|转身|抬起|举起|拿起|伸手|迈步))", text)
    if boundary:
        first, second = text[:boundary.start()].strip("，, "), text[boundary.end():].strip()
    else:
        standing = re.search(r"(?:站起(?:身|来)?|起身)(?=(?:并|后|随即|接着|缓缓|慢慢|向|朝|转身|迈步|走|离开))", text)
        if not standing:
            return []
        first, second = text[:standing.end()], text[standing.end():].lstrip("并后，, ")
    if not first or not second:
        return []
    named = _anatomical_text(first)
    hand = re.search(r"[左右]手(?=[^，,。；;]{0,23}(?:握|抓|拿|提|端|捧|举|拎))", named) or re.search(r"[左右]手", named)
    held = re.search(r"(?:拿起|举起|端起|捧起|抬起|提起|拎起)([^，,。；;]+)$", first)
    if (held or hand) and re.search(r"放回|放下", second) and not re.search(r"[左右]手", _anatomical_text(second)):
        subject = "同一只" + hand.group() if hand else "拿着物件的手"
        object_name = held.group(1) if held else (prop or "物件")
        if held:
            first += "，" + object_name + "已被拿离支撑面"
        second = subject + "握着" + object_name + "，将其" + second
        if not re.search(r"松开|松手|放手", second):
            second += "后松手"
    elif re.search(r"走|离开|迈步", second):
        second = "刚起身的同一位人物" + second if re.search(r"起身|站起", first) else second
    return [first, second]


def _anatomical_text(text):
    # “完整看见左右手” describes framing, not which hand performs the action.
    return re.sub(r"左[、和与及]?右手|右[、和与及]?左手", "双手", text)


def _check_translation(source, prompt, pickup=""):
    if not prompt.strip() or re.search(r"[\u3400-\u9fff]", prompt) or not re.search(r"[A-Za-z]", prompt):
        return "Write the physical action in English."
    source, pickup = _anatomical_text(source), _anatomical_text(pickup)
    if re.search(r"抿嘴|闭唇|不露齿|不露牙", source):
        if re.search(r"\bbit(?:e|es|ing)\b.{0,20}\blips?\b", prompt, re.I):
            return "Keep the lips gently closed. Do not turn lip pressing into lip biting."
        if not re.search(r"\blips?\b|\bclosed.mouth|\b(?:without|no)\b.{0,16}\bteeth\b", prompt, re.I):
            return "Preserve the requested closed-mouth expression without showing teeth."
    for chinese, english in (("左手", "left hand"), ("右手", "right hand")):
        named = bool(re.search(r"\b" + english + r"\b", prompt, re.I))
        if (chinese in source and not named) or (named and chinese not in source and chinese not in pickup):
            return f"Keep the source's anatomical hand exactly. Use '{english}' only if it is in the source."
    action = re.sub(r"(?:刚(?:刚)?|已经?|已)\s*(?:站起|起身)(?:身来|身|来)?的", "", source)
    ordered = [(r"抬头", r"\b(?:up|lifts?|raises?|raised|tilts?|lifted)\b", "raise the head"),
               (r"转向|转头", r"\b(?:turn\w*|pivot\w*|rotat\w*)\b", "turn"),
               (r"拿起|提离|提杯|举起", r"\b(?:lift\w*|pick\w*|rais\w*)\b", "lift"),
               (r"放回", r"\b(?:back|return\w*|set\w*|plac\w*|lower\w*|put\w*)\b", "put back"),
               (r"松开|松手", r"\b(?:releas\w*|lets? go|loos\w*|opens? (?:her|his|the) (?:hand|fingers))\b", "release"),
               (r"站起|起身", r"\b(?:stand\w*|ris\w*|get\w* up|stood)\b", "stand up"),
               (r"走出画面", r"\b(?:frame|shot|view|screen)\b", "walk out of frame")]
    for chinese, english, verb in ordered:
        if re.search(chinese, action) and not re.search(english, prompt, re.I):
            return "Keep the requested visible action: " + verb
    return ""


def _pickup_for_shot(note, index):
    marker = re.compile(r"(?:^|(?<=[，,。；;！？!?\n]))\s*(?:第\s*([\d一二两三四五六七八九十]+)\s*个?镜(?:头)?|镜头\s*(\d+))\s*[:：]?\s*")
    sections = list(marker.finditer(note))
    if not sections or not index:
        return note.strip()
    relevant = [note[:sections[0].start()].strip()]
    for n, match in enumerate(sections):
        if int(_seconds(match.group(1) or match.group(2))) == index:
            stop = sections[n + 1].start() if n + 1 < len(sections) else len(note)
            relevant.append(note[match.end():stop].strip())
    return " ".join(part for part in relevant if part)


def _check_opening(prompt, pickup):
    if not re.search(r"[A-Za-z]", prompt) or re.search(r"[\u3400-\u9fff]", prompt):
        return "Use a short English description of one still photograph."
    if re.search(r"\b(?:then|subsequently|eventually|walks?|walking|walked|rises?|exits?|leaves|"
                 r"turns?|turning|stands? up|gets? up|picks? up|puts? back|lifts?|lifting|"
                 r"has left|out of frame after|in midair|in mid-air)\b", prompt, re.I):
        return "The opening is one photograph from before the action. Remove motions and their end states."
    # Only the explicitly marked opening portion constrains the photograph. A specified
    # hand or screen direction in a later movement need not already occupy its final position.
    opening = re.search(r"(?:首帧|开场|起始|起初|开始时|开头)(.*)", pickup, re.S)
    if opening:
        setup = re.split(r"随后|然后|接着|听到|听见|铃响后|再(?:抬|拿|握|走|站)|动作阶段|运动时", opening[1])[0]
        for side, english in (("左", "left"), ("右", "right")):
            if side + "手" in setup and not re.search(r"\b" + english + r" hand\b", prompt, re.I):
                return "Keep the specified anatomical " + english + " hand in its opening position."
            if re.search(r"(?:画面|屏幕)" + side, setup) and not re.search(
                    rf"(?:screen|frame|camera|viewer(?:'s|’s)?)\s*[- ]?\s*{english}|"
                    rf"\b{english}[- ](?:side|half|edge|corner)?(?: of (?:the )?(?:frame|screen|image))\b", prompt, re.I):
                return "Keep the specified screen-" + english + " placement, separate from the actor's anatomical side."
    return ""


def _opening_note(note):
    # A photo prompt can safely reuse the creator's pre-action pose even when translation fails.
    before_action = re.split(r"门铃响|随后|然后|再(?:拿|走|抬|伸)|(?:只[有用])?[^，,。；;]{0,12}(?:伸过去|伸手去|走出画面|把杯底提离)", note, maxsplit=1)[0]
    return "，".join(part for part in _still_words(before_action) if part)


def revise_shot_action(plan, index, instruction):
    """Apply a local edit to the displayed shot and the sources for translation."""
    from .retake import before_contact_pause

    shot = plan["shots"][index-1]
    previous = shot.get("action") or shot.get("confirmed_shot") or ""
    original = shot.get("confirmed_shot") or previous
    change = re.sub(r"[。；;，,\s]*(?:其他|其余|别的)镜头(?:都)?(?:用原版|保持不变|保留原版|不变)[。！!\s]*$", "", instruction)
    pause = before_contact_pause(change)

    def revised(text):
        if pause:
            text = re.sub(r"直接|一气呵成地?|不(?:作|做)?停顿地?|毫不犹豫地?", "", text)
            if before_contact_pause(text):
                return text
            match = re.search(r"握住|抓住|拿起|提起|拾起|触碰|碰到|握紧|拿住", text)
            if match:
                return text[:match.start()] + "在接触前停一下，再" + text[match.start():]
        return change

    action = revised(original)
    shot.update(retake_instruction=instruction, retake_from_action=original,
                confirmed_shot=action, action=action)
    prompt = shot.get("motion_prompt", "")
    shot["motion_prompt"] = prompt.removesuffix(previous) + action if previous and prompt.endswith(previous) else action
    beats = list(shot.get("motion_beats") or [])
    if pause and len(beats) == 2:
        # Earlier saved plans could infer “同一只右手” from the word “左右手”.
        # Rebuild that derived return beat from the approved anatomical action.
        return_hand = re.search(r"同一只([左右]手)", beats[1])
        if return_hand and return_hand[1] not in _anatomical_text(original):
            corrected = _motion_beats(original, prop=plan.get("references", {}).get("prop", ""))
            if corrected:
                beats[1] = corrected[1]
        beats[0] = revised(beats[0])
        shot["motion_beats"] = beats
    elif beats:
        # A new action can change the division of the take. Redivide the revised
        # action instead of conditioning the new video on superseded beats.
        shot["motion_beats"] = _motion_beats(action, prop=plan.get("references", {}).get("prop", ""))
    segment_index = shot.get("segment_index")
    members = [s for s in plan["shots"] if s.get("segment_index") == segment_index]
    for segment in plan.get("segments", []):
        if segment.get("index") == segment_index:
            old = segment.get("text", "")
            segment["text"] = revised(old) if len(members) == 1 else "。".join(s.get("action", "") for s in members)
            if old and plan.get("script", "").count(old) == 1:
                plan["script"] = plan["script"].replace(old, segment["text"], 1)
            break


def action_prompt(shot):
    """Translate an existing shot for another I2V take. Original authorship and timing stay intact."""
    original = shot.get("confirmed_shot") or shot.get("action")
    if not isinstance(original, str) or not original.strip():
        raise ValueError("补拍需要已有镜头的确认文本。")
    action = shot.get("action") or original
    beats = list(shot.get("motion_beats") or [])
    if len(beats) not in (0, 2) or any(not isinstance(b, str) or not b.strip() for b in beats):
        raise ValueError("补拍需沿用原镜头的动作阶段。")
    source = {"confirmed_shot": original, "action": action, "motion_beats": beats,
              "framing": shot.get("framing", ""), "model": MODEL}
    texts = [action, *beats]
    fields = ["main", *(f"beat_{i + 1}" for i in range(len(beats)))]
    keys = list(fields)
    system = (
        "中译英。每个字段只能写英文。不要重复中文原话。Translate Chinese into idiomatic ENGLISH. "
        "For example, 对岸的白狗抬头 becomes The white dog on the opposite bank raises its head. "
        "You translate a locked Chinese storyboard for image-to-video inference. A real first frame already "
        "contains the actor, set, starting pose and composition. Each field is an independent short English prompt "
        "for ONE continuous take. Start with the first changing, observable physical action. Use concrete subject, "
        "verb, destination and final visible result; avoid retelling the static opening or describing the story. "
        "Include the direction of gaze/head or movement when given. Use explicit 'left hand' or 'right hand' for "
        "anatomical instructions, preserving the same hand throughout. For an object already held in a beat, "
        "start from that hold. Keep fixed camera if requested, retain stationary props when specified. "
        "The confirmed shot and creator's wording may repeat the same event: describe it once. Translate only "
        "actions in that field's own source. Do not introduce a pose, gesture, head turn, facial "
        "expression, object, direction, camera move or speed change of your own. Omit soundtrack directives. "
        "Keep each field to one or two short present-tense English sentences, no labels or analysis. "
        "The main field covers the whole action. Each beat must cover ONLY its specified portion."
    )
    request = {"confirmed shot for context": original, "independent actions": dict(zip(fields, texts))}
    pickup = ""
    pause_before_contact = False
    if shot.get("pickup_note"):
        source["pickup_note"] = shot["pickup_note"]
        pickup = _pickup_for_shot(shot["pickup_note"], shot.get("pickup_index"))
        source.update(pickup_index=shot.get("pickup_index"), scoped_pickup=pickup,
                      original_opening=shot.get("start_state", ""), original_image_prompt=shot.get("visual_prompt", ""))
        request.update(shot_number=shot.get("pickup_index"), pickup_direction=pickup,
                       existing_opening=source["original_opening"], framing=source["framing"])
        if shot.get("retake_instruction"):
            from .retake import before_contact_pause

            pause_before_contact = before_contact_pause(pickup)
            request["prior action for unchanged details"] = shot.get("retake_from_action", original)
            system += (" The new direction replaces any conflicting action or timing in the original. "
                       "Retain the original hand, props and end state unless explicitly changed.")
        keys.append("opening")
        system += (" Apply only the director's pickup direction for this shot number and this beat. "
                   "Use the specified anatomical side, screen direction, amplitude and visible end position in "
                   "the motion fields. The separate opening field is for a STILL PHOTOGRAPH at time zero. Use "
                   "the pickup direction's starting pose and framing, with the existing opening as context. "
                   "In this field only describe framing, initial head orientation, each visible hand's placement, "
                   "object location and object support BEFORE movement. Use 'left hand'/'right hand' for the "
                   "actor and 'screen-left'/'screen-right' for the image; keep them distinct. Keep the resting "
                   "hand where directed and retain the specified gap before contact. No motion, subsequent pose, "
                   "sound, destination reached or future cue in this field. Do not import actions or people from another shot.")
    english = {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9 ,.'()/-]{2,479}$"}
    schema = _object({key: english for key in keys})
    messages = [_user(_data(request))]
    accepted = {}
    corrections = {}
    for attempt in range(2):
        try:
            result = _complete(system, messages, schema, 580 if "opening" in keys else 420)
        except (OSError, RuntimeError, ValueError) as exc:
            # The confirmed shot is already a valid Wan prompt if local translation is unavailable.
            source["translation_error"] = str(exc)
            break
        corrections = {key: error for key, src in zip(fields, texts)
                       if (error := _check_translation(src, result[key], pickup))}
        if pause_before_contact:
            for key, source_text in zip(fields, texts):
                if (re.search(r"\b(?:directly|without (?:a )?(?:pause|stopping|hesitation))\b", result[key], re.I)
                        or (key == "main" or before_contact_pause(source_text))
                        and not re.search(r"\b(?:paus\w*|hesitat\w*|stops?|hovers?|holds? still)\b", result[key], re.I)):
                    corrections[key] = "Follow this beat's revised timing; retain the visible pause only in the approach."
        if "opening" in keys and (error := _check_opening(result["opening"], pickup)):
            corrections["opening"] = error
        accepted.update({key: result[key].strip() for key in keys if key not in corrections})
        if len(accepted) == len(keys):
            break
        if not attempt:
            messages.extend([{"role": "assistant", "content": _data(result)},
                             _user("Correct the listed translation omissions. " + _data(corrections))])
    source["translation"] = {key: "local_english" for key in accepted}
    for key, chinese in zip(fields, texts):
        if key not in accepted:
            # Wan also accepts Chinese. Keep a validated field when a sibling translation fails.
            accepted[key] = chinese if shot.get("retake_instruction") else "。".join(s for s in [chinese, pickup if key == "main" else ""] if s)
            source["translation"][key] = "confirmed_chinese"
    if "opening" in keys and "opening" not in accepted:
        accepted["opening"] = _opening_note(pickup) or shot.get("start_state", "")
        source["translation"]["opening"] = "confirmed_chinese"
    if failed_checks := {key: error for key, error in corrections.items()
                         if source["translation"].get(key) == "confirmed_chinese"}:
        source["translation_checks"] = failed_checks
    directives = {"i2v_motion_prompt": accepted["main"], "i2v_beat_prompts": [accepted[k] for k in fields[1:]],
                  "i2v_prompt_source": source}
    if "opening" in keys:
        directives["i2v_opening_direction"] = accepted["opening"]
    return directives


def _carry_pose(previous):
    """Convert a confirmed reaction endpoint into a still pose at the next cut."""
    turn = re.search(r"(?:转向|转头望向|抬头看向|转头看向|转头朝向)([^，,。；;]+)", previous)
    static = _still_words(previous)
    if turn:
        static.insert(0, "视线朝向" + turn.group(1))
    return static


def _confirmed_opening(original):
    clauses = re.split(r"[，,。；;]", re.sub(r"^[^：:]{1,12}[：:]", "", original))
    opening = []
    for clause in clauses:
        if not clause:
            continue
        if _AUDIO.search(clause) or _FILM_ACTION.search(clause):
            break
        opening.append(clause)
    return opening


def _sound_events(text, cues, duration, beats):
    # Synthesis can only play these source types. Require the corresponding audible event
    # in this shot's confirmed action; the mere presence of an object cannot trigger it.
    sources = {"bell": r"铃声|铃响|门铃|钟声|敲钟", "footsteps": r"脚步|走出|走进|走开|走过|迈步|跑步|跑出",
               "door": r"开门|关门|推门|门响|拉门", "wind": r"风声|刮风|起风|吹风|微风|强风",
               "rain": r"下雨|雨声|大雨|细雨|暴雨|雨滴"}
    if re.search(r"杯|碗|碟|瓷器", text):
        sources["cup"] = r"放回|放下|碰到|碰撞|碰杯|磕|轻敲|落在|落桌"
    result = []
    for kind, pattern in sources.items():
        # A hand explicitly staying off the cup is silent. Mask the negated
        # phrase in place so cue timing and any later actual impact still match.
        event_text = re.sub(r"(?:不(?:要|得|会|许|再)?|未(?:曾)?|别|没有|避免|禁止)\s*"
                            r"(?:触碰|碰到|碰撞|碰杯|轻敲|放回|放下|磕)", lambda m: " " * len(m[0]), text) if kind == "cup" else text
        match = re.search(pattern, event_text)
        if not match:
            continue
        authored = next((cue for cue in cues if cue["kind"] == kind), None)
        if authored:
            when, description = authored["percent"] / 100, authored["description"]
        else:
            when, description = match.start() / max(1, len(text)), match.group()
        lead = re.sub(r"^[^：:]*[：:]", "", text)
        if kind == "bell" and (re.search(pattern, re.split(r"[。，,；;]", lead)[0])
                               or re.search(r"(?:铃|钟)[^，。；]{0,4}(?:响|响起)后", lead)):
            when = .10
        if kind == "cup" and len(beats) == 2 and re.search(r"放回|放下|轻放", beats[1]):
            # A return sound belongs in the second continuous action, at contact with the surface.
            when = max(.82, when)
        result.append({"kind": kind, "description": description,
                       "at_seconds": round(max(.04, min(.94, when)) * duration, 3)})
    return sorted(result, key=lambda cue: cue["at_seconds"])


_PERSON_LABEL = re.compile(
    r"男人|女人|男性|女性|男子|女子|男孩|女孩|男生|女生|男士|女士|男主|女主|她|(?<!其)他(?!人)|"
    r"\b(?:man|woman|men|women|male|female|boy|girl|lady|gentleman|he|she|him|her|his|hers)\b", re.I
)


def _film_shot(original, segment, previous, setting, refs, rules, scoped_motion, duration, sound, *,
               frame_identity=False):
    """Direct one independent source clip while preserving the cut-in/cut-out states."""
    cues = _array(_object({
        "kind": {"type": "string", "enum": ["bell", "footsteps", "cup", "door", "wind", "rain"]},
        "description": _SHORT,
        "percent": {"type": "integer", "minimum": 0, "maximum": 95},
    }), 0, 3)
    schema = _object({
        "title": _SHORT, "purpose": _SHORT, "framing": _text,
        "reference_roles": _array({"type": "string", "enum": ["character", "prop", "style"]}, 0, 3),
        "start_state": _text, "end_state": _text, "camera": _SHORT, "sound_cues": cues,
        "narration": _SHORT,
    })
    fields = {
        "script_str": original,
        "characters_str": _data(refs),
        "user_requirement_str": _data({"本镜已确认": original, "场次背景（只为定位场地和布光）": segment["text"],
            "本镜实际场地": setting, "本镜创作者动作原话": scoped_motion,
            "前一镜切出处（同场时承接）": previous, "本镜时长秒": duration, "声音形式": sound,
            "本镜其他要求": [r["text"] for r in rules if r["role"] in ("起始姿态", "共享外观", "排除项")]}),
    }
    item = _vimax_call("design_storyboard", fields, schema,
        "只设计这一个已确认镜头。title 是简短镜名，purpose 是本镜的叙事作用。framing 只写景别、机位与构图。"
        "start_state 必须是一张第零秒的照片，只描述当下人物姿态、视线和道具的位置与持有状态。"
        "如果本镜有人对某事作反应，首帧必须在反应之前；如果要拿起物件，首帧应在接触之前；若要离场，首帧人物仍在场。"
        "出现主角与关键道具的镜头要让其在参考首帧中清晰可辨。若有手部操作，把操作手和物件一起纳入构图；"
        "一个角色离开时取足够宽的景别，在画面中留出离开的路线。"
        "end_state 是所有动作完成后的一张照片。camera 是运镜，平稳取景优先。reference_roles 只选本镜画面出现的角色/道具和适用的风格。"
        "sound_cues 只填本镜确实发生的可听事件，percent 是事件在本镜从开始到结束的百分比。如果声音触发动作，让声音略早于反应。"
        "bell=铃声、footsteps=脚步、cup=杯子碰台面、door=门响、wind=风、rain=雨。不要给静置的物件配碰撞声，"
        "也不要因别镜的声音给本镜重复加声。无适用音效则填空数组。仅在要求旁白时写一小句能在本镜长度内说完的中文旁白，否则 narration 为空字符串。",
        760)
    # The text planner cannot see the selected image. A generated description
    # must not invent a different actor for the image editor.
    if frame_identity:
        for field, fallback in (("start_state", "沿用参考图中的人物和姿态"),
                                ("framing", "沿用参考图构图"), ("camera", "按确认分镜运镜")):
            if _PERSON_LABEL.search(item[field]):
                item[field] = fallback
    start = _still_words(item["start_state"])
    if not start:
        retry = _complete("为本镜写一个静态起始姿势，简体中文，只描述动作发生前人或物此刻的位置。"
                          "只写照片能呈现的状态，最多三十字。", [_user(_data(fields))],
                          _object({"frame": _text}), 150)
        start = _still_words(retry["frame"])
        if frame_identity and _PERSON_LABEL.search(retry["frame"]):
            start = ["沿用参考图中的人物和姿态"]
        if not start:
            raise ValueError("本地分镜没有写出动作发生前可拍摄的起始状态。")
    carried = _carry_pose(previous)
    if any("视线朝向" in cue for cue in carried):
        start = [part for part in start if not re.search(r"视线|看向|凝视|低头|抬头|望向", part)]
    item["start_state"] = "，".join(dict.fromkeys([*carried, *_confirmed_opening(original), *start]))
    explicit_end = next((text for text in reversed(scoped_motion) if re.match(r"最后|最终|结尾|收尾", text)), "")
    item["end_state"] = explicit_end or _end_from_action(original)
    framing = [part for part in _still_words(item["framing"])
               if not re.search(r"视线|凝视|看着|看向|盯着|低头|目光", part)]
    approved_size = _SHOT_SIZE.search(original)
    if approved_size:
        framing.insert(0, approved_size.group())
    item["framing"] = "，".join(dict.fromkeys(framing)) or "平视机位"
    roles = list(dict.fromkeys([*item["reference_roles"], "style"]))
    item["reference_roles"] = [role for role in roles if refs.get(role)]
    appearance = ([setting] if setting else []) + [refs[role] for role in item["reference_roles"]]
    looks = [r["text"] for r in rules if r["role"] == "共享外观" and _LOOK.search(r["text"])
             and not _CHANGE.search(r["text"])]
    appearance = list(dict.fromkeys([*appearance, *looks]))
    action = "。".join(dict.fromkeys(s.strip("。 ") for s in [original, *scoped_motion] if s.strip("。 ")))
    item.update(segment_index=segment["index"], setting=setting, previous_end_state=previous,
        motion_beats=_motion_beats(original, scoped_motion, refs.get("prop", "")),
        duration_seconds=duration, confirmed_shot=original,
        action=action, storyboard_motion=action, creator_conditions=rules,
        negative_prompt="，".join(dict.fromkeys(r["exclude"] for r in rules if r.get("exclude"))),
        visual_prompt="。".join([*appearance, item["framing"], item["start_state"]]),
        motion_prompt="。".join([*appearance, item["framing"], item["camera"], action]))
    item["sound_cues"] = _sound_events(action, item["sound_cues"], duration, item["motion_beats"]) if sound != "无声" else []
    if sound != "旁白":
        item["narration"] = ""
    return item


def plan(confirmed_outline, shots, preferences, creator_notes=None, *, rough_cut=False, has_confirmed_frame=False):
    """Write ViMax scene scripts, then design the approved shots against those scenes."""
    if not isinstance(confirmed_outline, str) or not confirmed_outline.strip() or not shots:
        raise ValueError("制作前需要已确认的概述与镜头。")
    approved = [str(shot).strip() for shot in shots]
    notes, clauses = _production_sources(creator_notes)
    frame_identity = rough_cut and has_confirmed_frame and not _PERSON_LABEL.search(
        "\n".join([confirmed_outline, *approved, *(n["content"] for n in notes)])
    )
    if rough_cut and len(approved) > 1:
        # The model already receives every approved shot verbatim below. Only
        # ask it to classify additional constraints, not each comma in those
        # same shot descriptions for a second time.
        verbatim = {str(note["index"]) for note in notes
                    if (board := _explicit_storyboard(note["content"], len(approved)))
                    and board["shots"] == approved}
        scopes = _source_scopes(clauses, len(approved))
        clauses = {key: text for key, text in clauses.items()
                   if key.split(".")[0] not in verbatim or len(scopes[key][0] or []) != 1}
    requirement = ("创作者确认的概述：" + confirmed_outline + "\n依时间排序的已确认镜头："
                   + _data(approved) + "\n当前偏好：" + _data(preferences or {}))
    guidance = ("输出中文，每个字段简短具体。已确认的角色、道具、动作、镜头顺序、左右方向和视角优先于一切发挥。"
                "未要求时不要新增人物、对白、其他动作或故事转折。")
    scene_fields = {}
    scene_requirement = requirement
    constraint_guidance = ""
    if clauses:
        # Every source clause gets a decision, including withdrawn requests. A small model
        # can otherwise silently drop lighting, location or exclusions when writing prose.
        scope = _array({"type": "integer", "minimum": 1, "maximum": len(approved)}, 0, len(approved))
        decision = _object({"role": {"type": "string", "enum": ["共享外观", "起始姿态", "动作过程", "结束姿态", "排除项", "交付规格", "忽略"]},
                            "excerpt": {"type": "string", "maxLength": 180}, "shots": scope})
        scene_fields["conditions"] = _object({key: decision for key in clauses})
        scene_requirement += "\n创作者原话（按时间排列，各片段保留来源编号）：" + _data(clauses)
        constraint_guidance = (
            "先为每条原话判定唯一角色。共享外观只含整段都可见的场地、时段、画风、光照、材质、固定机位或景别。"
            "第零秒的身体姿态是起始姿态。触发事件、声音引起的反应、位移、转身和视线变化都是动作过程。"
            "动作最后达到或持续保持的姿势是结束姿态。禁止出现的对象是排除项。片长和画幅是交付规格。"
            "已撤销、纯操作或提问是忽略。若条款独立，excerpt 可以是空串，系统将保留整句。"
            "若混合不同角色，excerpt 逐字摘录最相关的有效片段，不得把动作或终态归类到共享外观。"
            "排除项的 excerpt 摘录被排除的对象或效果。"
            "shots 是适用的镜头序号；全片通用时填空数组。先前方向被修改后不可恢复，更新方向不应冲掉其他条件。"
        )
    scene_fields["script"] = _array(_text, 1, len(approved))
    if rough_cut:
        scene_fields["title"] = _text
        scene_fields["references"] = _object({role: _SHORT for role in ("character", "prop", "style")})
        scene_fields["shot_settings"] = _array(_SHORT, len(approved), len(approved))
    if len(approved) > 1:
        scene_fields["shot_segments"] = _array({"type": "integer", "minimum": 1, "maximum": len(approved)},
                                                len(approved), len(approved))
    fields = {"story": confirmed_outline, "user_requirement": scene_requirement}
    script_instructions = (guidance + constraint_guidance + "按连续时间和空间分场，script 数组每项为一场。"
                           "写清对象、场景、动作与先后，每场控制在 100 字内。若有 shot_segments，"
                           "依次填写各确认镜头所在的场次编号，从 1 开始，最大是本次 script 的长度。")
    if rough_cut:
        character_rule = (
            "已确认首帧决定人物外观。剧本与 character 仅称人物，不要猜测性别、发型或服装。"
            "prop 写同一关键道具的材质、形状、颜色、尺寸等特征。"
            if frame_identity else
            "character 写可反复辨认的同一主体的外貌、发型、衣着颜色；"
            "prop 写同一关键道具的材质、形状、颜色、尺寸等特征。请给上述存在的对象定下简洁且具体的一套稳定外观。"
        )
        script_instructions += (
            f"title 写简洁片名。references 为制作全片用的固定视觉参考。{character_rule}"
            "本片没有相应对象时填空字符串。style 只写全片布光、调色和影像质感，禁止填声音、片长、横竖屏或动作。"
            "shot_settings 按镜头顺序，逐字摘录创作者或确认分镜中一个地点名称，不含人物与动作。"
            "没有换地点务必逐字重复上一个地点名，同一地点不同景别不算换地点。未给场地填空字符串。"
        )
    budget = min(4100, 350 + 240 * len(approved) + 85 * len(clauses))
    scene = _vimax_call("write_script_based_on_story", fields, _object(scene_fields), script_instructions, budget)
    try:
        conditions = _quoted_constraints(scene.get("conditions", {}), clauses, len(approved))
    except ValueError as exc:
        scene = _vimax_call("write_script_based_on_story", fields, _object(scene_fields),
                            script_instructions + f"上次校验错误：{exc} excerpt 须是源句中连续存在的原文。", budget)
        conditions = _quoted_constraints(scene["conditions"], clauses, len(approved))
    scenes = scene["script"]
    segments = [{"index": i + 1, "text": value.strip()} for i, value in enumerate(scenes)]
    script = "\n\n".join(segment["text"] for segment in segments)
    indices = [1] * len(approved) if len(scenes) == 1 else scene["shot_segments"]
    if any(not 1 <= index <= len(scenes) for index in indices):
        mapping = _array({"type": "integer", "minimum": 1, "maximum": len(scenes)}, len(approved), len(approved))
        indices = _complete("按照已写好的场次，把每镜关联到有效场次编号。",
                            [_user(_data({"场次": segments, "镜头": approved}))],
                            _object({"indices": mapping}), 64 + 8 * len(approved))["indices"]
    board = []
    if rough_cut:
        if frame_identity:
            for segment in segments:
                if _PERSON_LABEL.search(segment["text"]):
                    lines = [line for line, n in zip(approved, indices) if n == segment["index"]]
                    segment["text"] = "。".join(lines) or confirmed_outline
            script = "\n\n".join(s["text"] for s in segments)
        durations = _shot_durations(notes, confirmed_outline, len(approved))
        sound = (preferences or {}).get("sound", "环境声")
        scopes = _source_scopes(clauses, len(approved))
        refs = {role: value.strip("。 ") for role, value in scene["references"].items()}
        if frame_identity and _PERSON_LABEL.search(refs["character"]):
            refs["character"] = "沿用已确认首帧中的同一人物、发型、服装和配饰"
        refs["style"] = "，".join(_still_words(refs["style"])) or "自然光照，统一色调"
        places = _settings(scene.get("shot_settings", []), notes, confirmed_outline, approved)
    for index, (original, segment_index) in enumerate(zip(approved, indices), start=1):
        applicable = [rule for rule in conditions if index in rule["shots"]]
        if rough_cut:
            motion = [scopes[rule["source"]][1] for rule in applicable if scopes[rule["source"]][0] == [index]
                      and (rule["role"] in ("动作过程", "结束姿态") or _FILM_ACTION.search(scopes[rule["source"]][1]))]
            same_place = index > 1 and places[index - 1] and places[index - 1] == places[index - 2]
            continuous = board and (same_place or board[-1]["segment_index"] == segment_index) and not _BREAK.search(original)
            previous = board[-1]["end_state"] if continuous else ""
            board.append(_film_shot(original, segments[segment_index - 1], previous, places[index - 1], refs, applicable,
                                    motion, durations[index - 1], sound, frame_identity=frame_identity))
        else:
            board.append(_shot_board(original, applicable, segment_index))
    result = {"script": script, "segments": segments, "shots": board, "model": MODEL,
            "creator_notes": notes, "creator_conditions": conditions,
            "vimax_commit": UPSTREAM, "method": "vimax_scene_script_then_storyboard"}
    if rough_cut:
        result.update(title=scene["title"].strip() or board[0]["title"], duration_seconds=round(sum(durations), 3),
                      references=refs, sound=sound)
    return result
