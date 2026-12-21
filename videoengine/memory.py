"""Local creative preferences and the lifecycle of suggestions inside project chat.

The caller owns the SQLite transaction. Reading a project never creates a suggestion.
"""

import re


LABELS = {"sound": "声音", "aspect_ratio": "画幅"}
VALUES = {
    "sound": {"环境声": r"环境声(?:音)?|环境音|现场声", "旁白": r"旁白|解说配音",
              "无声": r"静音|无声|不要声音|不加声音|不要音轨"},
    "aspect_ratio": {"横屏": r"横屏|横版|横画幅", "竖屏": r"竖屏|竖版|竖画幅"},
}
TOPIC_WORD = {"sound": r"声音|音轨|声效|配音|环境声|旁白", "aspect_ratio": r"画幅|比例|横屏|竖屏|横版|竖版"}
PERMANENT = r"以后|今后|默认|永久|一直用|记住|长期"
THIS_TIME = r"这次|本次|这条|这部|这回|这一个|当前项目|本片|这个项目"
ACCEPT = r"(?:好[的啊呀]?|可以|采用|采纳|同意|用吧|就用这个|照这个|用这个|用这次|只用这次|只用这一次|只用本次|仅本次|这次用|就这次|仅这一次|这次就用这个)"
SET_DEFAULT = r"(?:设为默认|设置为默认|记为默认|作为默认|以后默认这样|以后都这样|以后就这样|以后默认用这个|以后都用这个)"
DISMISS = r"(?:略过|跳过|忽略|关闭|关掉|不需要|不用了|不要了|稍后再说|先不看|不采用)"
CONTROL_WORDS = re.compile(
    r"(?:我希望|我想要|我想|我的|我|请帮我|麻烦|请|把|这一次|这一条|这条片子|这部片子|"
    r"这条片|这部片|这一次|这次|这条|这部|这回|本次|本片|当前项目|这个项目|以后|今后|之前|"
    r"一直|长期|永久|默认|偏好|习惯|设置|设为|设成|作为|设|选择|选用|改成|改为|换成|换为|"
    r"采用|使用|用|加上|配上|只要|只|要|声音|音轨|画幅|比例|是|为|记住|喜欢|比较|更|都|也|"
    r"就|还是|和|并且|并|的|吧|了|一下|一下子|风格|处理|给我|维持|保持|按|：|:|\s)+"
)


def init(db):
    statements = (
        """CREATE TABLE IF NOT EXISTS memory_settings (
            user_id TEXT NOT NULL, topic TEXT NOT NULL, default_value TEXT,
            muted INTEGER NOT NULL DEFAULT 0, cooldown_reset INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, topic)
        )""",
        """CREATE TABLE IF NOT EXISTS memory_choices (
            user_id TEXT NOT NULL, project_id TEXT NOT NULL, topic TEXT NOT NULL,
            value TEXT NOT NULL, stage TEXT NOT NULL, learn INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (user_id, project_id, topic)
        )""",
        """CREATE TABLE IF NOT EXISTS memory_offers (
            id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, project_id TEXT NOT NULL,
            topic TEXT NOT NULL, value TEXT NOT NULL, stage TEXT NOT NULL, state TEXT NOT NULL,
            UNIQUE (user_id, project_id, topic)
        )""",
        """CREATE UNIQUE INDEX IF NOT EXISTS memory_one_open
            ON memory_offers(user_id, project_id) WHERE state='open'""",
    )
    # executescript would commit the caller's migration transaction.
    for sql in statements:
        db.execute(sql)


def preferences(db, user_id, project_id):
    defaults, muted = {}, []
    for topic, value, disabled in db.execute(
        "SELECT topic,default_value,muted FROM memory_settings WHERE user_id=? ORDER BY topic", (user_id,)
    ):
        if value:
            defaults[topic] = value
        if disabled:
            muted.append(topic)
    project = dict(db.execute(
        "SELECT topic,value FROM memory_choices WHERE user_id=? AND project_id=?", (user_id, project_id)
    ).fetchall())
    return {"defaults": defaults, "project": project, "effective": {**defaults, **project}, "muted": muted}


def current(db, user_id, project_id):
    row = db.execute(
        "SELECT id,topic,value,stage FROM memory_offers WHERE user_id=? AND project_id=? AND state='open'",
        (user_id, project_id),
    ).fetchone()
    if row is None:
        return None
    offer_id, topic, value, stage = row
    return {"id": offer_id, "topic": topic, "value": value, "stage": stage,
            "text": f"你之前有几条片子选了{value}。这条也用{value}吗？"}


def suggest(db, user_id, project_id, stage):
    """Return only a newly opened offer; current() reads an existing one on refresh."""
    if stage not in {"concept", "storyboard"} or current(db, user_id, project_id):
        return None
    prefs = preferences(db, user_id, project_id)
    # A project has one vote per topic. A tied preference has insufficient evidence.
    rows = db.execute(
        """SELECT topic,value,count(*) FROM memory_choices
           WHERE user_id=? AND project_id!=? AND learn=1 GROUP BY topic,value
           ORDER BY count(*) DESC, topic, value""", (user_id, project_id)
    ).fetchall()
    considered = set()
    for topic, value, votes in rows:
        if topic in considered:
            continue
        considered.add(topic)
        if (votes < 2 or topic in prefs["effective"] or topic in prefs["muted"]
                or sum(1 for t, _, n in rows if t == topic and n == votes) > 1):
            continue
        if db.execute("SELECT 1 FROM memory_offers WHERE user_id=? AND project_id=? AND topic=?",
                      (user_id, project_id, topic)).fetchone():
            continue
        choices = dict(db.execute(
            """SELECT stage,count(*) FROM memory_choices WHERE user_id=? AND topic=? AND value=?
               AND project_id!=? AND learn=1 GROUP BY stage""", (user_id, topic, value, project_id)
        ).fetchall())
        skips = dict(db.execute(
            """SELECT stage,count(*) FROM memory_offers WHERE user_id=? AND topic=? AND state='skipped'
               GROUP BY stage""", (user_id, topic)
        ).fetchall())
        preferred = max(choices, key=lambda s: (choices[s] - skips.get(s, 0), s == "concept"))
        if stage != preferred:
            continue
        # After repeated skips, allow one or more eligible projects to pass quietly.
        previous = db.execute(
            """SELECT state FROM memory_offers WHERE user_id=? AND topic=? AND stage=?
               AND id>COALESCE((SELECT cooldown_reset FROM memory_settings WHERE user_id=? AND topic=?),0)
               AND state IN ('quiet','skipped','accepted','changed') ORDER BY id DESC""",
            (user_id, topic, stage, user_id, topic),
        ).fetchall()
        skips_in_row = quiet_since_skip = 0
        for (state,) in previous:
            if state in {"accepted", "changed"}:
                break
            if state == "skipped":
                skips_in_row += 1
            elif not skips_in_row:
                quiet_since_skip += 1
        gap = min(3, max(0, skips_in_row - 1))
        state = "quiet" if quiet_since_skip < gap else "open"
        inserted = db.execute(
            "INSERT OR IGNORE INTO memory_offers(user_id,project_id,topic,value,stage,state) VALUES(?,?,?,?,?,?)",
            (user_id, project_id, topic, value, stage, state),
        )
        if inserted.rowcount and state == "open":
            return current(db, user_id, project_id)
    return None


def _set_choice(db, user, project, stage, topic, value, permanent):
    if permanent:
        db.execute("""INSERT INTO memory_settings(user_id,topic,default_value) VALUES(?,?,?)
                      ON CONFLICT(user_id,topic) DO UPDATE SET default_value=excluded.default_value""",
                   (user, topic, value))
    else:
        db.execute("""INSERT INTO memory_choices(user_id,project_id,topic,value,stage) VALUES(?,?,?,?,?)
                      ON CONFLICT(user_id,project_id,topic) DO UPDATE SET
                      value=excluded.value,stage=excluded.stage,learn=1""", (user, project, topic, value, stage))
    db.execute("""UPDATE memory_offers SET state=CASE WHEN value=? THEN 'accepted' ELSE 'changed' END
                  WHERE user_id=? AND project_id=? AND topic=? AND state='open'""", (value, user, project, topic))
    if permanent:
        db.execute("UPDATE memory_offers SET state='superseded' WHERE user_id=? AND topic=? AND state='open'",
                   (user, topic))
    return f"已将{value}设为你的默认{LABELS[topic]}。" if permanent else f"这条片子用{value}。"


def _view(db, user, project):
    prefs = preferences(db, user, project)
    def listing(items):
        return "、".join(f"{LABELS[t]}用{v}" for t, v in items.items()) or "暂无"
    quiet = "、".join(LABELS[t] for t in prefs["muted"]) or "无"
    frequent = db.execute("""SELECT value,count(*) FROM memory_choices WHERE user_id=? AND learn=1
                             GROUP BY topic,value HAVING count(*)>=2 ORDER BY count(*) DESC,value""", (user,))
    habits = "、".join(f"{value}（{count}个项目）" for value, count in frequent)
    return (f"已确认的默认偏好：{listing(prefs['defaults'])}。本片的选择：{listing(prefs['project'])}。"
            + (f"多次选过：{habits}。" if habits else "") + f"已关闭的提醒：{quiet}。")


_FORGET = re.compile(r"(?:请|帮我|确认)?(?:忘掉|忘记|清除|删除)(?:我的?|关于|全部|所有|已保存的|个人|默认|使用|用|声音|画幅|比例|环境声|旁白|横屏|竖屏|和|的)*(?:偏好|记忆|习惯|默认设置|设置)?")
_CONFIRM = {f"确认忘掉{v}偏好": (k,) for k, v in LABELS.items()}
_CONFIRM["确认忘掉所有偏好"] = tuple(LABELS)


def forget(db, user, topics):
    """Only a confirmed panel operation or a standalone explicit chat confirmation."""
    for topic in topics:
        db.execute("UPDATE memory_settings SET default_value=NULL WHERE user_id=? AND topic=?", (user, topic))
        db.execute("UPDATE memory_choices SET learn=0 WHERE user_id=? AND topic=?", (user, topic))
        db.execute("UPDATE memory_offers SET state='forgotten' WHERE user_id=? AND topic=?", (user, topic))


def _controls(db, user, project, clause, active):
    topics = [t for t, pattern in TOPIC_WORD.items() if re.search(pattern, clause)]
    if re.fullmatch(r"(?:请|我想)?(?:看看|看一下|查看|显示|列出|查询|我有哪些|我有什么)(?:我的?|当前|个人|全部|所有|创作|已保存的|默认|声音|画幅)*(?:偏好|习惯|记忆|默认设置)", clause):
        return _view(db, user, project)
    if re.fullmatch(r"(?:请|以后|今后|永久|都|再也|暂时|帮我)*(?:别再|不要再|不再|关闭|关掉|停止|取消|屏蔽|恢复|重新开启|重新打开|开启|打开)(?:给我|再|关于|这个|此类|这类|这项|所有|全部|的|声音|音轨|画幅|比例|环境声|旁白|提醒|提示|建议|弹窗|声音类|了)*", clause) and re.search(r"提醒|提示|建议|弹窗", clause):
        restore = bool(re.search(r"恢复|开启|打开", clause))
        # Closing this popup is local. Only topic-specific or explicitly ongoing commands mute future offers.
        if not restore and not topics and not re.search(r"以后|今后|永久|别再|不再|所有|全部|停止", clause):
            return None
        if not topics and active and not re.search(r"所有|全部", clause):
            topics = [active["topic"]]
        for topic in topics or LABELS:
            db.execute("""INSERT INTO memory_settings(user_id,topic,muted,cooldown_reset)
                          VALUES(?,?,?,(SELECT COALESCE(MAX(id),0) FROM memory_offers WHERE user_id=?))
                          ON CONFLICT(user_id,topic) DO UPDATE SET muted=excluded.muted,cooldown_reset=excluded.cooldown_reset""",
                       (user, topic, int(not restore), user))
            if not restore:
                db.execute("UPDATE memory_offers SET state='muted' WHERE user_id=? AND topic=? AND state='open'",
                           (user, topic))
        return ("已恢复" if restore else "已关闭") + "、".join(LABELS[t] for t in (topics or LABELS)) + "提醒。"
    return None


def _preference_text(text):
    """Hide dialogue before punctuation can split it into executable controls."""
    quotes = {"“": "”", "‘": "’", "「": "」", "『": "』", '"': '"', "'": "'"}
    # Keep the existing shorthand for a single pasted instruction, e.g. “这次用横屏”.
    if len(text) > 1 and text[0] in "“‘「『" and quotes[text[0]] == text[-1]:
        inner = text[1:-1].strip().rstrip("。.!！")
        if not re.search(r"""[“”‘’「」『』"'，,。.!！?？；;\n]""", inner):
            return inner
    # An apostrophe in an English contraction does not open or close dialogue.
    text = re.sub(r"(?<=[A-Za-z])['’](?=[A-Za-z])", "ʼ", text)
    visible, closing = [], []
    for char in text:
        if closing and char == closing[-1]:
            closing.pop()
        elif char in quotes:
            if not closing:
                visible.append("…")  # Keep creative text routed to the planner.
            closing.append(quotes[char])
        elif not closing:
            visible.append(char)
    return "".join(visible)


def _mentioned_values(clause):
    # Questions are not evidence that a creator selected an option.
    if re.search(r"忘掉|忘记|删除偏好|清除偏好|要不要|是否|[吗么呢]$|好不好|合不合适|(?:横屏|竖屏|旁白|环境声).*(?:还是|或者|或是)"
                 r".*(?:横屏|竖屏|旁白|环境声)|(?:不要|别|不必|不用)(?:把.+?)?(?:设为|设置为|当作|记为)默认", clause):
        return {}, clause
    values = {}
    remainder = clause
    for topic, choices in VALUES.items():
        mentioned = set()
        for value, pattern in choices.items():
            for match in re.finditer(pattern, clause):
                before = clause[:match.start()]
                after = clause[match.end():]
                if re.search(r"(?:不要|别|不想|不用|不喜欢|不是|不需要)(?:再|用|加|选|使用|默认|设为|把)?$", before):
                    continue
                explicit = (not before or CONTROL_WORDS.fullmatch(before) or
                            re.search(r"(?:用|选|要|加上?|配上?|带|喜欢|默认|改|换|设[置为成]*|改[成为]|换[成为]|"
                                      r"只有|只留|想听|保留|只听|拍成|拍一?[部支条个]|是|：|:)\s*$", before))
                if not explicit and not re.match(r"(?:的)?(?:短片|电影|影片|视频|纪录片|构图|格式)", after):
                    continue
                mentioned.add(value)
                remainder = remainder.replace(match.group(), "")
        if len(mentioned) == 1:
            values[topic] = mentioned.pop()
    return values, remainder


def _ratio_words(clause):
    """An exact composition request is not permission to substitute a different ratio."""
    unavailable = False

    def replace(m):
        nonlocal unavailable
        left, right = clause[:m.start()].strip(), clause[m.end():].strip()
        if re.search(r"(?:不要|不用|避免|不改成|别用|不是|取消|不选)$", left):
            return m[0]
        if re.match(r"(?:的)?(?:电视|屏幕|显示器|相框|照片|钟|比分)", right):
            return m[0]
        if not (not left and not right or
                re.search(r"画幅|宽高比|视频比例|构图比例|横屏|竖屏|(?:用|拍|做|按|拍成|改成|换成|改为|默认|选择|生成|设置为|拍一条|拍一支)$", left) or
                re.match(r"(?:的)?(?:横屏|竖屏|短片|电影|影片|视频|纪录片|构图|画幅|比例)", right)):
            return m[0]
        ratio = {("4", "3"): "横屏", ("3", "4"): "竖屏"}.get(m.groups())
        if not ratio:
            unavailable = True
            return m[0]
        return ratio

    result = re.sub(r"(?<![\d:：])(\d{1,4})\s*[:：]\s*(\d{1,4})(?![\d:：])", replace, clause)
    return None if unavailable else result


def _setting_question(clause):
    clause = re.sub(r"(?:行吗|(?<!偏)好吗|可以吗|吗|么|呢)$", "", clause)
    values, rest = _mentioned_values(clause)
    return (values and (not rest or CONTROL_WORDS.fullmatch(rest))
            or re.fullmatch(rf"{ACCEPT}|{SET_DEFAULT}|(?:先|这次|本次)?{DISMISS}",clause)
            or re.fullmatch(r"(?:关闭|恢复|开启|取消|停用)(?:声音|画幅|全部|所有)?(?:提醒|提示|建议|弹窗)",clause))


def handle(db, user_id, project_id, stage, text, *, controls_only=False):
    """Apply explicit controls/preferences. Mixed creative messages continue to the planner."""
    if stage not in {"concept", "storyboard"}:
        raise ValueError("Unknown creative stage")
    stripped = _preference_text(text.strip())
    clauses = [s.strip() for s in re.split(r"[，,。.!！?？；;\n]+", stripped) if s.strip()]
    # Validate the whole request before writing any clause. Quoted dialogue,
    # questions and mixed instructions must never confirm deletion.
    command = text.strip().rstrip("。.!！")
    if command in _CONFIRM:
        forget(db, user_id, _CONFIRM[command])
        return {"handled": True, "reply": "已忘掉对应的默认偏好和推荐依据，本片选择保留。"}
    for clause in clauses:
        clean = re.sub(r"(?:行吗|(?<!偏)好吗|可以吗|吗|么|呢)$", "", clause)
        negative = re.match(r"(?:请)?(?:不|不要|别|暂不|取消)(?=(?:确认)?(?:忘掉|忘记|清除|删除))", clean)
        if negative and _FORGET.fullmatch(clean[negative.end():]):
            return {"handled": True, "reply": "已保留原偏好和推荐依据。"}
        if _FORGET.fullmatch(clean):
            topics = [label for k, label in LABELS.items() if re.search(TOPIC_WORD[k], clean)]
            if topics or re.search(r"记忆|偏好|习惯|默认|全部|所有",clause):
                target = topics[0] if len(topics) == 1 else "所有"
                return {"handled": True, "reply": f"尚未更改。要清除本人的默认值和推荐依据，请单独发送「确认忘掉{target}偏好」。本片选择会保留。"}
    normalized = [_ratio_words(c) for c in clauses]
    if None in normalized:
        return {"handled": True, "reply": "所选精确比例尚未开放为日用规格，设置未改。请选择竖屏 3:4（480×640）或横屏 4:3（640×480）。"}
    if re.search(r"[?？]|(?:吗|么|呢)[。.!！]*$", stripped) and any(_setting_question(c) for c in normalized):
        return {"handled": True, "reply": "设置未改。" + _view(db, user_id, project_id)}
    if controls_only:
        return {"handled": False, "reply": ""}
    clauses = normalized
    # Conflicting settings within one scope require a choice before any write.
    # A project override and a different personal default can coexist.
    declarations = {}
    for clause in clauses:
        permanent = bool(re.search(PERMANENT, clause)) and not re.search(THIS_TIME, clause)
        for topic, value in _mentioned_values(clause)[0].items():
            key = permanent, topic
            if declarations.setdefault(key, value) != value:
                return {"handled": True, "reply": f"同一范围有不同的{LABELS[topic]}要求，请先选定一项。本次设置未改。"}
    replies, only_controls = [], True
    for clause in clauses:
        active = current(db, user_id, project_id)
        response = _controls(db, user_id, project_id, clause, active)
        if response is not None:
            replies.append(response)
            continue
        if re.fullmatch(r"(?:这次|本次|先|请|把这个|把这条)*(?:" + DISMISS + r")(?:这个|当前|这条|这次|本次|的|弹窗|提示|建议|提醒|吧|了)*", clause):
            if active:
                db.execute("UPDATE memory_offers SET state='skipped' WHERE id=? AND state='open'", (active["id"],))
            replies.append("本项目不会再弹出这条建议。" if active else "当前没有待处理的建议。")
            continue
        accept_default = re.fullmatch(SET_DEFAULT, clause)
        if accept_default or re.fullmatch(ACCEPT, clause):
            choice = {active["topic"]: active["value"]} if active else preferences(db, user_id, project_id)["project"]
            if len(choice) == 1 and (active or accept_default):
                topic, value = next(iter(choice.items()))
                replies.append(_set_choice(db, user_id, project_id, stage, topic, value, bool(accept_default)))
            elif active or accept_default or clause not in {"好", "好的", "可以", "同意"}:
                replies.append("请告诉我具体想采用的声音或画幅。")
            else:
                only_controls = False
            continue
        values, remainder = _mentioned_values(clause)
        if not values:
            only_controls = False
            continue
        permanent = bool(re.search(PERMANENT, clause)) and not re.search(THIS_TIME, clause)
        for topic, value in values.items():
            replies.append(_set_choice(db, user_id, project_id, stage, topic, value, permanent))
        if remainder and not CONTROL_WORDS.fullmatch(remainder):
            only_controls = False
    return {"handled": bool(replies) and only_controls, "reply": "".join(replies)}
