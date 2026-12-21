"""Portable, non-private fixtures. These expectations are not model results."""
import unittest
from unittest.mock import patch

from videoengine import planner, shot_intent


def samples():
    """Labeled Chinese edits for the offline rule suite and opt-in model runs."""
    sea = ["傍晚，女孩坐在沙滩上。", "镜头推进，女孩眯起眼睛。", "暖光下，女孩望向海面。"]
    cases = []

    def add(texts, source=None, edited=(), *, count=2, clarify=False, orientation="", confirm=False):
        shots = sea[:count] + [f"海浪冲上海滩，第{i}次退去。" for i in range(4, count+1)]
        origins = source if source is not None else list(range(1, count+1))
        for text in texts:
            cases.append(dict(text=text, shots=shots[:], source=list(origins), count=len(origins),
                              edited=list(edited), clarify=clarify, confirm=confirm, orientation=orientation))

    add(["增加第3镜", "前面两镜保留，新增第三镜。", "加上第 ３ 个镜头", "再加一镜", "再来一个镜头",
         "继续拍", "接着拍", "补一镜，女孩伸手。", "追加一镜，切到海浪。", "在第2镜后加一镜",
         "再拍一个特写", "最后一镜后再加一个近景", "全片改成三镜，前两镜不变", "整片扩到3镜",
         "两镜都保留，后面加一个镜头"], [1, 2, 0], [3])
    add(["再加两镜", "再增加2个镜头。", "追加两个镜头", "全片改为四镜", "总共4个镜头。"],
        [1, 2, 0, 0], [3, 4])
    add(["开头加一镜", "第一镜之前插入一个远景。", "第1镜前加个特写"], [0, 1, 2], [1])
    add(["在第一镜后插入一镜", "在第2镜前插一个镜头", "第一镜后面再补一镜"], [1, 0, 2], [2])
    add(["第二镜慢一点，后面加一镜，改成横屏", "只改第2镜的动作，再加一镜，横版"],
        [1, 2, 0], [2, 3], orientation="横屏")
    add(["第一镜拉近，在第1镜后面加一个镜头，竖屏"], [1, 0, 2], [1, 2], orientation="竖屏")
    add(["别加镜，只把第二镜推进放慢，人物不变", "最后一镜改为她起身，别改光线", "第2镜镜头后退一些",
         "保持第1镜，只把第2镜换成特写。", "不要删除第一镜，第二镜改成中景。", "第二镜改为她站起来",
         "刚才说的“再加一镜”不用了，只改末镜的节奏。", "镜头2动作放慢", "尾镜再自然点", "调整最后一个镜头",
         "请修改第 ２ 个镜头，换成她微笑。", "增加第2镜的亮度", "别改第一镜，只让最后一镜缓慢推进。"],
        edited=[2])
    add(["只改首镜", "第一镜换成中景", "修改倒数第二镜", "第一镜从近景改成全景。"], edited=[1])
    add(["第一镜拉远，第二镜慢一点", "前两镜都放慢一点。", "第一、二镜都要看见女孩。"],
        edited=[1, 2], count=3)
    add(["最后一镜改为她起身，别改光线", "第三镜动作再快点"], edited=[3], count=3)
    add(["把第二镜移到第一镜前", "第一镜和第二镜互换", "交换第1镜和第2镜"], [2, 1], confirm=True)
    add(["删除第一镜", "删掉第1个镜头"], [2], confirm=True)
    add(["删除第二镜", "全片改为一镜"], [1], confirm=True)
    add(["第1镜后加一镜，同时第二镜慢一点"], [1, 0, 2], [2, 3])
    add(["第一镜删掉，第二镜拉远"], [2], [1], confirm=True)
    add(["加第二镜", "请加一镜"], [1, 0], [2], count=1)
    add(["增加第十二镜"], [*range(1, 12), 0], [12], count=11)
    add(["再加一镜", "增加第13镜"], count=12, clarify=True)
    add(["修改第3镜", "增加第5镜", "增加第1镜", "修改第零镜", "全片改成13镜", "第一镜不改，第一镜拉近",
         "不要加一镜", "“再加一镜”是什么意思？", "全片改为两镜", "改成横屏，同时改成竖屏",
         "第三镜后加一个镜头", "刚才那个慢点", "这镜拉远", "不要加镜，再加一个镜头", "删除第一镜和第二镜",
         "保留第2镜，全片只留一镜", "再加一镜，全片改成四镜", "再加0镜", "插入一镜"], clarify=True)
    add(["删掉第一镜"], count=1, clarify=True)
    return cases


def history(text, shots, **prior):
    return [dict(role="assistant", content="待确认", proposal_shots=shots,
                 proposal_outline="海边小憩", proposal_shot_count=len(shots), **prior),
            dict(role="user", content=text)]


class IntentCases(unittest.TestCase):
    def test_first_brief_echo_preserves_order_without_another_call(self):
        for brief, reply, shots in [
            ("拍海边女孩看日落，最后起身离开。", "好的，海边女孩看日落最后起身离开，这个画面感很棒。",
             ["海边女孩看日落。", "女孩起身离开。"]),
            ("请拍摄窗边男孩读书，然后抬头。", "窗边男孩读书，然后抬头。", ["窗边男孩读书。", "男孩抬头。"]),
        ]:
            response = dict(reply=reply, ready=False, shots=[], outline="")
            with self.subTest(brief), patch.object(planner, "_complete", return_value=response) as model:
                result = planner.discuss([planner._user(brief)], {})
                self.assertTrue(result["from_instruction"])
                self.assertTrue(result["ready"])
                self.assertEqual(result["shots"], shots)
                self.assertEqual(result["outline"], brief)
                self.assertIn("核对", result["reply"])
                model.assert_called_once()

    def test_no_automatic_split_of_ambiguous_or_protected_input(self):
        text = "拍海边女孩看日落，最后起身离开。"
        for brief in ("拍女孩看海，最后不要起身。", "拍女孩看海，最后男孩微笑。",
                      "拍女孩看海，最后起身吗？", "拍女孩看海，最后起身再回头。",
                      "拍一镜女孩看海，最后起身。", "怎么拍女孩看海，最后起身？",
                      "拍女孩看海，最后起身或坐下。", "拍女孩看海，然后挥手，最后转身。",
                      "拍女孩看海，最后起身。不要离开。"):
            with self.subTest(brief):
                reply = dict(reply=brief, ready=False, outline="", shots=[])
                self.assertIsNone(shot_intent.ordered_echo(brief, reply))
        for reply in ("海边女孩看日落最后起身离开，想在哪个海边拍？", "请确认海边女孩看日落最后起身离开。",
                      "好的。", "无法处理海边女孩看日落最后起身离开。"):
            with self.subTest(reply):
                response = dict(reply=reply, ready=False, outline="", shots=[])
                self.assertIsNone(shot_intent.ordered_echo(text, response))
        with patch.object(planner, "_complete", return_value=dict(reply=text, ready=False, outline="", shots=[])):
            self.assertFalse(planner.discuss([planner._user("想拍什么"), planner._user(text)], {})["ready"])
            self.assertFalse(planner.discuss(history(text, ["原稿。", "原稿第二镜。"]), {})["ready"])

    def test_motion_hint_for_either_neighbor_only_without_explicit_repeat(self):
        shots = ["女孩坐在窗前。", "镜头推进，女孩眯起眼睛。"]
        for command, new, warned in [
            ("接着拍", "镜头继续推进，女孩眯起眼睛享受海风。", True),
            ("在第一镜后插入一镜", "女孩坐在沙滩上，镜头缓缓推进，她的眼睛眯成一条缝。", True),
            ("加一镜", "镜头推进，女孩睁眼。", False),
            ("继续拍", "镜头推进，男孩眯起眼睛。", False),
            ("接着拍", "镜头推进，女孩眯起眼睛，转身走开。", False),
            ("接着拍", "镜头推进，女孩眯起眼睛，目光移向灯塔。", False),
            ("接着拍", "镜头拉远，女孩眯起眼睛。", False),
            ("补一镜，重复刚才的动作", "镜头继续推进，女孩眯起眼睛。", False),
        ]:
            with self.subTest(command, new=new), patch.object(planner, "_complete", return_value={"shots": [new]}) as model:
                result = planner.discuss(history(command, shots[:]), {})
                self.assertEqual("动作和运镜相近" in result["reply"], warned)
                self.assertIn(new, result["shots"])
                self.assertEqual([item for item in result["shots"] if item != new], shots)
                model.assert_called_once()

    def test_labeled_edits(self):
        self.assertGreaterEqual(len({case["text"] for case in samples()}), 60)
        for case in samples():
            with self.subTest(case=case["text"]):
                edit = shot_intent.parse(case["text"], len(case["shots"]))
                self.assertIsNotNone(edit)
                self.assertEqual(edit.metadata(), {k: case[k] for k in edit.metadata()})

    def test_mock_proposals_follow_labeled_scope_and_do_not_mutate_prior(self):
        for row in samples():
            with self.subTest(row["text"]), patch.object(planner, "_complete") as model:
                turns = history(row["text"], row["shots"][:])
                generated = {i: f"暖光下，女孩走向海边，第{i}次回头。" for i in row["edited"]}
                # This test checks the merge contract with a conforming writer.
                # Echoed or incorrect shot sizes are exercised separately below.
                for size in ("远景", "近景", "特写"):
                    if row["text"].rstrip("。").endswith(size) and 0 in row["source"]:
                        pos = row["source"].index(0) + 1
                        generated[pos] = size + "，" + generated[pos]
                if row["text"] == "最后一镜改为她起身，别改光线":
                    generated[row["count"]] = "女孩起身离开沙滩。"
                model.return_value = {"shots": list(generated.values())}
                result = planner.discuss(turns, {})
                self.assertEqual(result["intent"], {k: row[k] for k in result["intent"]})
                if row["text"] == "第一、二镜都要看见女孩。":
                    self.assertTrue(result["already_satisfied"])
                    self.assertFalse(result["ready"])
                    self.assertEqual(result["shots"], [])
                    self.assertEqual(turns[0]["proposal_shots"], row["shots"])
                    self.assertIn("原稿未改", result["reply"])
                    model.assert_not_called()
                    self.assertEqual(planner._requested_count(turns), row["count"])
                    continue
                self.assertEqual(result["ready"], not row["clarify"])
                self.assertEqual(turns[0]["proposal_shots"], row["shots"])
                self.assertTrue(result["reply"])
                if row["edited"]:
                    model.assert_called_once()
                    schema = model.call_args.args[2]["properties"]["shots"]
                    self.assertEqual(schema["maxItems"], len(row["edited"]))
                    self.assertEqual(schema["minItems"], schema["maxItems"])
                else:
                    model.assert_not_called()
                if row["clarify"]:
                    self.assertFalse(result["shots"])
                else:
                    expected = [generated[i] if i in generated else row["shots"][origin-1]
                                for i, origin in enumerate(row["source"], 1)]
                    # The writer proposes unrelated material. Check the exact retained fields.
                    constrained = {
                        "最后一镜改为她起身，别改光线": {
                            row["count"]: ("暖光下，" if row["count"] == 3 else "镜头推进，") + "女孩起身。"},
                        "第二镜慢一点，后面加一镜，改成横屏": {2: "镜头缓慢推进，女孩眯起眼睛。"},
                        "只改第2镜的动作，再加一镜，横版": {2: "镜头推进，" + generated.get(2, "")},
                        "第一镜拉近，在第1镜后面加一个镜头，竖屏": {1: "镜头拉近，傍晚，女孩坐在沙滩上。"},
                        "第1镜后加一镜，同时第二镜慢一点": {3: "镜头缓慢推进，女孩眯起眼睛。"},
                        "保持第1镜，只把第2镜换成特写。": {2: "特写，镜头推进，女孩眯起眼睛。"},
                        "不要删除第一镜，第二镜改成中景。": {2: "中景，镜头推进，女孩眯起眼睛。"},
                        "镜头2动作放慢": {2: "镜头推进，女孩缓缓眯起眼睛。"},
                        "第一镜换成中景": {1: "中景，傍晚，女孩坐在沙滩上。"},
                        "第一镜从近景改成全景。": {1: "全景，傍晚，女孩坐在沙滩上。"},
                        "第一镜拉远，第二镜慢一点": {1: "镜头拉远，傍晚，女孩坐在沙滩上。",
                                               2: "镜头缓慢推进，女孩眯起眼睛。"},
                        "前两镜都放慢一点。": {1: "傍晚，女孩坐在沙滩上，画面多停留一拍。",
                                          2: "镜头缓慢推进，女孩眯起眼睛。"},
                        "第一镜删掉，第二镜拉远": {1: "镜头拉远，女孩眯起眼睛。"},
                    }
                    for number, line in constrained.get(row["text"], {}).items():
                        expected[number - 1] = line
                    self.assertEqual(result["shots"], expected)
                self.assertEqual(planner._requested_count(turns), row["count"])

    def test_visibility_requires_positive_evidence_in_every_target(self):
        shots = ["暖光下，男孩望向远方。", "镜头推进，男孩微笑。"]
        request = "前两镜都要看见男孩"
        with patch.object(planner, "_complete") as model:
            result = planner.discuss(history(request, shots), {})
            model.assert_not_called()
        self.assertTrue(result["already_satisfied"])
        self.assertIn("男孩", result["reply"])
        edit = shot_intent.parse(request, 2)
        for shot in ("男孩笑声从远处传来。", "男孩不出镜。", "照片里，男孩微笑。", "只听到男孩的声音。", "女孩坐在窗边。",
                     "男孩站在画面外。", "男孩走出画面。", "男孩站在窗边，身影被窗帘遮挡。"):
            with self.subTest(shot):
                self.assertIsNone(shot_intent.satisfied_subject(request, edit, [shots[0], shot]))
        for extra in ("，第二镜改成特写", "，换成横版", "，再增加一镜"):
            self.assertIsNone(shot_intent.satisfied_subject(request + extra, edit, shots))

    def test_action_only_preserves_camera_and_refuses_uncertain_props(self):
        shots = ["风吹过树梢。", "镜头推进，女孩眯起眼睛。"]
        prompt = "只改第2镜的动作，再加一镜，横版"
        with patch.object(planner, "_complete", return_value={"shots": ["镜头拉远，女孩挥手。", "树叶落下。"]}):
            self.assertEqual(planner.discuss(history(prompt, shots), {})["shots"][1], "镜头推进，女孩挥手。")
        with patch.object(planner, "_complete", return_value={"shots": ["改为跟拍，女孩挥手。", "树叶落下。"]}):
            with self.assertRaisesRegex(RuntimeError, "运镜"):
                planner.discuss(history(prompt, shots), {})
        shots[1] = "暖光下，女孩坐在画面右侧手握红伞。"
        with patch.object(planner, "_complete", return_value={"shots": ["暖光下，女孩起身。"]}):
            with self.assertRaisesRegex(RuntimeError, "保留项"):
                planner.discuss(history("最后一镜改为她起身，别改光线", shots), {})
        self.assertIn("红伞", shots[1])

    def test_lighting_lock_and_tempo_keep_source_subject_and_camera(self):
        for prompt, old, raw, expected in [
            ("最后一镜改为她起身，别改光线", "暖光下，女孩望向海面。", "女孩起身离开沙滩。", "暖光下，女孩起身。"),
            ("最后一镜改为她起身，别改光线", "镜头推进，女孩眯起眼睛。", "女孩起身向右走。", "镜头推进，女孩起身。"),
            ("刚才说的“再加一镜”不用了，只改末镜的节奏。", "镜头推进，男孩微笑。",
             "女孩慢慢转身。", "镜头缓慢推进，男孩微笑。"),
        ]:
            with self.subTest(prompt, old=old), patch.object(planner, "_complete", return_value={"shots": [raw]}) as model:
                shots = ["风吹过树梢。", old]
                result = planner.discuss(history(prompt, shots[:]), {})
                self.assertEqual(result["shots"], [shots[0], expected])
                model.assert_called_once()

    def test_requested_framing_corrects_echo_or_wrong_size_without_extra_call(self):
        shots = ["傍晚，女孩坐在沙滩上。", "镜头推进，女孩眯起眼睛。"]
        for prompt, reply, expected in [
            ("第一镜之前插入一个远景。", shots[0], ["远景，傍晚，女孩坐在沙滩上。", *shots]),
            ("最后一镜后再加一个近景", "女孩的面部特写。", [*shots, "近景，女孩眯起眼睛。"]),
            ("在第１镜后加一个全景", shots[0], [shots[0], "全景，" + shots[0], shots[1]]),
            ("第1镜前加个特写", "水珠滑落。", ["特写，水珠滑落。", *shots]),
        ]:
            with self.subTest(prompt=prompt), patch.object(
                    planner, "_complete", return_value={"shots": [reply]}) as model:
                result = planner.discuss(history(prompt, shots.copy()), {})
                self.assertEqual(result["shots"], expected)
                self.assertIn("按指定景别校正", result["reply"])
                model.assert_called_once()

    def test_framing_guard_preserves_valid_text_and_rejects_unsafe_echoes(self):
        shots = ["远景，女孩看海。", "男孩挥手。"]
        with patch.object(planner, "_complete", return_value={"shots": ["近景，男孩转身。"]}):
            result = planner.discuss(history("再拍一个近景", shots), {})
            self.assertEqual(result["shots"], [*shots, "近景，男孩转身。"])
            self.assertNotIn("校正", result["reply"])
        for text, echo in [
            ("第1镜前加个远景", shots[0]), ("第1镜前加个近景", shots[1]),
            ("第1镜前加个近景，换成男孩。", shots[0]), ("再加一镜", shots[1]),
            ("再补一个近景", "已经生成"),
        ]:
            with self.subTest(text=text), patch.object(planner, "_complete", return_value={"shots": [echo]}):
                with self.assertRaises(RuntimeError):
                    planner.discuss(history(text, shots), {})
        self.assertEqual(shots, ["远景，女孩看海。", "男孩挥手。"])

    def test_long_dialogue_retains_latest_authoritative_draft_and_ignores_old_counts(self):
        old = history("改为一镜", ["旧场景，男孩拿伞。"])
        old.extend([{"role": "user", "content": "还是拍一镜，取消原来的想法" * 500}])
        latest = ["女孩坐在沙滩上。", "镜头推进。", "暖光下，女孩站起。"]
        turns = [*old, *history("刚才那个慢一点，别改光线。", latest, edited_shots=[3])]
        with patch.object(planner, "_complete", return_value={"shots": ["暖光下，女孩缓慢起身。"]}) as model:
            result = planner.discuss(turns, {"sound": "环境声"})
            context = model.call_args.args[1][0]["content"]
        self.assertLess(len(context), 1000)
        self.assertNotIn("旧场景", context)
        for required in [*latest, "环境声", "别改光线", "海边小憩"]:
            self.assertIn(required, context)
        self.assertEqual(result["shots"][:2], latest[:2])
        self.assertEqual(result["intent"]["edited"], [3])

    def test_ambiguous_selected_and_draft_limits_are_recoverable(self):
        with patch.object(planner, "_complete") as model:
            for text, selected, shots in [
                ("修改第2镜", [1], ["甲", "乙"]), ("刚才那个慢点", [], ["甲", "乙"]),
                ("删除第一镜", [2], ["甲", "乙"]), ("再加一镜", [], ["甲" * 1000] * 6),
                ("不要改第二镜", [], ["甲", "乙"]), ("把第一镜和第二镜互换", [2], ["甲", "乙"]),
            ]:
                turns = history(text, shots, edited_shots=[1, 2])
                turns[-1]["selected_shots"] = selected
                reply = planner.discuss(turns, {})
                self.assertFalse(reply["ready"])
                self.assertTrue(reply["intent"]["clarify"])
            model.assert_not_called()

    def test_no_partial_writes_on_malformed_unchanged_or_extra_output(self):
        old = ["甲", "乙"]
        for answer in [None, 2, "新镜", {}, {"shots": []}, {"shots": [None]}, {"shots": [""]},
                       {"shots": ["甲"]}, {"shots": ["甲", "乙", "丙"]}, {"shots": ["已经生成"]}]:
            with self.subTest(answer=answer), patch.object(planner, "_complete", return_value=answer):
                with self.assertRaises(RuntimeError):
                    planner.discuss(history("增加第3镜", old), {})
                self.assertEqual(old, ["甲", "乙"])
        with patch.object(planner, "_complete", return_value={"shots": ["乙", "新镜"]}):
            with self.assertRaises(RuntimeError):
                planner.discuss(history("第二镜慢一点，后面加一镜，改成横屏", old), {})
        self.assertEqual(old, ["甲", "乙"])

    def test_preserve_cues_and_selected_text_without_special_verbs(self):
        old = ["女孩坐在沙滩。", "暖光下，女孩看海。"]
        with patch.object(planner, "_complete", return_value={"shots": ["冷光下，女孩起身。"]}):
            with self.assertRaisesRegex(RuntimeError, "保留项"):
                planner.discuss(history("最后一镜改为她起身，别改光线", old), {})
        turns = history("她微微一笑。", old)
        turns[-1]["selected_shots"] = [2]
        with patch.object(planner, "_complete", return_value={"shots": ["暖光下，女孩微微一笑。"]}):
            result = planner.discuss(turns, {})
        self.assertEqual(result["intent"]["edited"], [2])
        self.assertEqual(result["shots"][0], old[0])
