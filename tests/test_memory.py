import sqlite3
import tempfile
import unittest
from pathlib import Path

from videoengine import memory


class MemoryAcceptance(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "local.sqlite"
        self.db = sqlite3.connect(self.path)
        memory.init(self.db)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def reopen(self):
        self.db.commit()
        self.db.close()
        self.db = sqlite3.connect(self.path)

    def enter(self, project, text, stage="concept", user="甲"):
        return memory.handle(self.db, user, project, stage, text)

    def offer(self, project, stage="concept", user="甲"):
        return memory.suggest(self.db, user, project, stage)

    def seed_sound(self, stage="concept", user="甲"):
        for p in ("之前一", "之前二"):
            self.enter(p, "这条用环境声", stage, user)

    def test_same_idea_different_people_content_and_learned_timing(self):
        self.seed_sound()
        # The creator dismisses the concept-stage suggestion, then chooses sound at storyboard.
        for p in ("练习一", "练习二"):
            self.assertIsNotNone(self.offer(p))
            self.assertTrue(self.enter(p, "这次略过")["handled"])
            self.assertIsNone(self.offer(p, "storyboard"))
            self.enter(p, "这条用环境声", "storyboard")
        self.reopen()
        for user in ("甲", "乙"):
            self.assertFalse(self.enter("同一创意", "拍一只猫跳上窗台", user=user)["handled"])
            self.assertIsNone(self.offer("同一创意", user=user))
        self.assertIsNone(self.offer("同一创意", "storyboard", "乙"))
        note = self.offer("同一创意", "storyboard")
        self.assertEqual((note["topic"], note["value"], note["stage"]), ("sound", "环境声", "storyboard"))
        self.assertIn("环境声", note["text"])
        self.assertEqual(memory.current(self.db, "甲", "同一创意")["id"], note["id"])
        self.assertIsNone(self.offer("同一创意", "storyboard"))
        self.enter("同一创意", "关闭建议", "storyboard")
        self.reopen()
        self.assertIsNone(memory.current(self.db, "甲", "同一创意"))
        self.assertIsNone(self.offer("同一创意", "storyboard"))
        self.assertFalse(memory.preferences(self.db, "甲", "同一创意")["effective"])

    def test_frequency_falls_and_can_be_restored(self):
        self.seed_sound()
        shown = []
        for i in range(8):
            p = f"频率{i}"
            new = self.offer(p)
            shown.append(bool(new))
            if new:
                self.enter(p, "略过")
            self.assertIsNone(self.offer(p))  # Refresh or another chat reading cannot add a second exposure.
        self.assertGreater(sum(shown[:4]), sum(shown[4:]))
        self.assertTrue(self.enter("控制", "以后别再提醒声音")["handled"])
        self.reopen()
        self.assertIn("sound", memory.preferences(self.db, "甲", "另一项目")["muted"])
        self.assertIsNone(self.offer("另一项目"))
        self.assertTrue(self.enter("另一项目", "恢复声音提醒")["handled"])
        self.assertIsNotNone(self.offer("恢复之后"))

    def test_accept_once_default_override_manage_and_forget(self):
        self.seed_sound()
        self.assertEqual(self.offer("片一")["value"], "环境声")
        self.enter("片一", "只用这次")
        self.assertEqual(memory.preferences(self.db, "甲", "片一")["project"]["sound"], "环境声")
        self.assertNotIn("sound", memory.preferences(self.db, "甲", "片二")["effective"])
        self.offer("片二")
        self.enter("片二", "设为默认")
        self.assertEqual(memory.preferences(self.db, "甲", "片三")["defaults"]["sound"], "环境声")
        self.assertIsNone(self.offer("片三"))
        self.enter("片三", "这次换成旁白")
        self.assertEqual(memory.preferences(self.db, "甲", "片三")["effective"]["sound"], "旁白")
        self.assertEqual(memory.preferences(self.db, "甲", "片四")["effective"]["sound"], "环境声")
        self.enter("片三", "把默认声音改成静音")
        note = self.enter("片三", "查看我的偏好")["reply"]
        self.assertIn("无声", note)
        self.assertIn("旁白", note)
        self.reopen()
        self.assertEqual(memory.preferences(self.db, "甲", "片四")["effective"]["sound"], "无声")
        ask = self.enter("片四", "忘掉我的声音偏好")
        self.assertIn("确认忘掉声音偏好", ask["reply"])
        self.assertEqual(memory.preferences(self.db, "甲", "片五")["defaults"]["sound"], "无声")
        self.enter("片四", "确认忘掉声音偏好")
        self.assertNotIn("sound", memory.preferences(self.db, "甲", "片五")["effective"])
        self.assertIsNone(self.offer("片五"))
        self.assertEqual(memory.preferences(self.db, "甲", "片三")["project"]["sound"], "旁白")

    def test_forget_only_on_a_separate_explicit_unquoted_confirmation(self):
        self.seed_sound()
        self.enter("片一", "以后都用环境声")
        self.enter("片一", "以后都用竖屏")
        self.enter("片乙", "以后都用横屏", user="乙")
        initial = self.db.total_changes
        for text in ("忘掉我的声音偏好？", "忘掉画幅偏好", "先不要改变，忘掉所有偏好？", "确认忘掉声音偏好？",
                     "不确认忘掉画幅偏好", "她说‘确认忘掉所有偏好’", "“确认忘掉所有偏好”",
                     "拍杯子，确认忘掉声音偏好", "确认忘掉画幅偏好，重拍第3镜", "忘掉声音偏好，改为旁白"):
            with self.subTest(text=text):
                answer = self.enter("片一", text)
                if text.endswith("？") or text.startswith("忘掉"):
                    self.assertTrue(answer["handled"])
                self.assertEqual(self.db.total_changes, initial)
        self.assertTrue(self.enter("片一", "确认忘掉所有偏好。")["handled"])
        self.assertEqual(memory.preferences(self.db,"甲","片一")["defaults"], {})
        self.assertEqual(memory.preferences(self.db,"乙","片乙")["defaults"], {"aspect_ratio":"横屏"})
        self.assertEqual(memory.preferences(self.db,"甲","之前一")["project"], {"sound":"环境声"})

    def test_question_does_not_apply_settings_or_consume_offer(self):
        self.seed_sound()
        offer = self.offer("试问")
        initial = self.db.total_changes
        for text in ("这条用横屏？","以后默认用竖屏?","这次换成旁白？","好？","设为默认？",
                     "确认忘掉声音偏好吗？","不要忘掉我的声音偏好","这次用竖屏吗",
                     "先略过？","关闭声音提醒？","以后用横屏，行吗？"):
            with self.subTest(text=text):
                self.assertTrue(self.enter("试问",text)["handled"])
                self.assertEqual(memory.current(self.db,"甲","试问"),offer)
                self.assertEqual(self.db.total_changes,initial)

    def test_explicit_ratio_must_not_degrade_to_a_different_aspect(self):
        self.enter("旧片", "以后都用竖屏")
        initial = self.db.total_changes
        for text in ("这条用16:9","以后默认9：16","请做 1:1 短片","拍一条 16 : 9 的短片，保持人物不变。",
                     "这次用旁白，画幅改成 21:9","第2镜改成横屏16:9","想拍一支9:16竖屏短片"):
            with self.subTest(text=text):
                answer=memory.handle(self.db,"甲","创作","storyboard",text,controls_only=text.startswith("第"))
                self.assertTrue(answer["handled"])
                self.assertIn("未开放",answer["reply"])
                self.assertEqual(self.db.total_changes, initial)
        for text in ("她说‘画幅用16:9’","比赛比分是16:9","时钟显示9:16","镜头里用16:9的电视",
                     "第2镜慢一点，改成横屏"):
            with self.subTest(text=text):
                answer=memory.handle(self.db,"甲","创作","storyboard",text,controls_only=text.startswith("第"))
                self.assertFalse(answer["handled"])
                self.assertEqual(self.db.total_changes, initial)
        for ratio,orientation in (("4:3","横屏"),("3：4","竖屏")):
            self.assertTrue(self.enter("创作","这条用"+ratio)["handled"])
            self.assertEqual(memory.preferences(self.db,"甲","创作")["effective"]["aspect_ratio"],orientation)

    def test_conflicts_are_atomic_but_default_and_project_are_distinct(self):
        answer = self.enter("片", "以后用环境声，这条用横屏，这条用竖屏")
        self.assertTrue(answer["handled"])
        self.assertIn("未改", answer["reply"])
        self.assertEqual(memory.preferences(self.db,"甲","片")["effective"],{})
        self.assertTrue(self.enter("片", "以后用横屏，这次用竖屏")["handled"])
        self.assertEqual(memory.preferences(self.db,"甲","片")["effective"]["aspect_ratio"],"竖屏")
        self.assertEqual(memory.preferences(self.db,"甲","其他")["effective"]["aspect_ratio"],"横屏")

    def test_mixed_story_goes_to_planner_and_defaults_are_user_local(self):
        self.assertTrue(self.enter("片一", "以后都用竖屏")["handled"])
        mixed = self.enter("片一", "拍一只白猫追球，这条用横屏，配上旁白")
        self.assertFalse(mixed["handled"])
        self.assertEqual(memory.preferences(self.db, "甲", "片一")["effective"],
                         {"aspect_ratio": "横屏", "sound": "旁白"})
        self.assertEqual(memory.preferences(self.db, "甲", "片二")["effective"], {"aspect_ratio": "竖屏"})
        self.assertFalse(memory.preferences(self.db, "乙", "片一")["effective"])
        self.assertFalse(self.enter("片二", "按这个拍")["handled"])
        self.assertFalse(self.enter("片二", "拍一部有点幽默的竖屏短片")["handled"])
        self.assertTrue(self.enter("片三", "关闭")["handled"])
        self.assertFalse(memory.preferences(self.db, "甲", "片三")["project"])

    def test_feedback_changed_value_is_observed_at_response_stage(self):
        self.seed_sound()
        self.offer("改一")
        self.enter("改一", "这次换成旁白", "storyboard")
        self.assertIsNone(memory.current(self.db, "甲", "改一"))
        for project in ("改二", "改三"):
            self.enter(project, "用旁白", "storyboard")
        self.assertIsNone(self.offer("下一条"))
        self.assertEqual(self.offer("下一条", "storyboard")["value"], "旁白")

    def test_opinions_dialogue_and_objects_do_not_become_personal_defaults(self):
        for text in ("女孩说“以后都用竖屏”", "镜头里一台横屏电视在播放比赛",
                     "你觉得用横屏合适吗？", "横屏还是竖屏？", "横屏不要设为默认"):
            self.assertFalse(self.enter("创作", text)["handled"])
            self.assertEqual(memory.preferences(self.db, "甲", "创作")["effective"], {})
        self.assertTrue(self.enter("创作", "还是用横屏")["handled"])
        self.assertEqual(memory.preferences(self.db, "甲", "创作")["project"]["aspect_ratio"], "横屏")

    def test_all_reminders_override_open_offer_without_affecting_other_users(self):
        self.seed_sound()
        self.assertEqual(self.offer("甲片")["topic"], "sound")
        self.assertTrue(self.enter("甲片", "关闭所有提醒")["handled"])
        self.reopen()
        self.assertIsNone(memory.current(self.db, "甲", "甲片"))
        self.assertCountEqual(memory.preferences(self.db, "甲", "新片")["muted"], memory.LABELS)
        self.assertFalse(memory.preferences(self.db, "乙", "新片")["muted"])
        self.enter("新片", "恢复声音提醒")
        self.assertEqual(self.offer("新片")["topic"], "sound")
        self.enter("新片", "恢复全部提醒")
        self.assertFalse(memory.preferences(self.db, "甲", "新片")["muted"])
        self.enter("新片", "以后别再提醒")
        self.assertEqual(memory.preferences(self.db, "甲", "新片")["muted"], ["sound"])

    def test_quoted_dialogue_cannot_change_memory_or_respond_to_an_offer(self):
        self.seed_sound()
        self.enter("创作", "以后都用竖屏")
        offer = self.offer("创作")
        for line in ("女孩说‘你好，以后都用横屏’", "女孩说“你好，忘掉所有偏好，再见”",
                     '字幕写着"别走，关闭所有提醒。"', "男孩说「她说『这次，略过。』」",
                     "女孩说'你好，设为默认，再见'", "“他问，设为默认。”和“她说，关闭所有提醒。”",
                     "“你好，忘掉所有偏好，再见”", "女孩说‘don't，关闭所有提醒，再见’"):
            with self.subTest(line=line):
                self.assertEqual(self.enter("创作", line), {"handled": False, "reply": ""})
                self.assertEqual(memory.current(self.db, "甲", "创作"), offer)
                self.assertEqual(memory.preferences(self.db, "甲", "创作")["effective"], {"aspect_ratio": "竖屏"})
        mixed = self.enter("创作", "女孩说“以后，别走”配上旁白，拍成横屏")
        self.assertFalse(mixed["handled"])
        self.assertEqual(memory.preferences(self.db, "甲", "创作")["project"], {"sound": "旁白", "aspect_ratio": "横屏"})
        self.assertEqual(memory.preferences(self.db, "甲", "新片")["effective"], {"aspect_ratio": "竖屏"})
        self.assertTrue(self.enter("新片", "“这次用横屏”")["handled"])

    def test_two_learned_topics_and_two_users_remain_independent(self):
        self.seed_sound(user="甲")
        for project in ("之前一", "之前二"):
            self.enter(project, "这次用横屏", user="乙")
        for user in ("甲", "乙"):
            self.enter("同一创意", "拍一只白猫走过窗台", user=user)
        self.assertEqual(self.offer("同一创意", user="甲")["value"], "环境声")
        self.assertEqual(self.offer("同一创意", user="乙")["value"], "横屏")
        self.enter("同一创意", "以后别再提醒声音", user="甲")
        self.assertIsNone(memory.current(self.db, "甲", "同一创意"))
        self.assertEqual(memory.current(self.db, "乙", "同一创意")["topic"], "aspect_ratio")


if __name__ == "__main__":
    unittest.main()
