import unittest
from unittest.mock import patch

from videoengine import planner


class PromptRoleRouting(unittest.TestCase):
    def test_global_duration_and_sound_are_not_the_last_picture(self):
        from videoengine import media
        end = "她站起走出右侧画框，空椅和白色搪瓷杯留在原处。"
        tail = "每镜3秒，有放映机环境声、一次散场铃声、放杯声与脚步声，无对白。"
        text = "第一镜，她等着。第二镜，门铃响，她回头。第三镜，拿起杯子又放回。第四镜，" + end + tail
        board = planner._explicit_storyboard(text, 4)
        self.assertEqual(board["shots"][-1], end)
        self.assertIn(tail,board["outline"])
        self.assertEqual(planner._end_from_action(end+tail),"空椅和白色搪瓷杯留在原处")
        original = {"confirmed_shot":end+tail, "handoff_motion":"Fixed camera."}
        self.assertEqual(media._motion_text(original),end+" Fixed camera.")
        self.assertEqual(media._motion_text(dict(original,_legacy_motion=True)),end+tail+" Fixed camera.")
        self.assertEqual(planner.picture_action("门铃响，她回头。"), "门铃响，她回头。")
        self.assertEqual(planner.picture_action("她看向窗外。每镜3秒，她再回头。"),"她看向窗外。每镜3秒，她再回头。")
        self.assertEqual(original["confirmed_shot"],end+tail)
        mixed = "第一镜，她停步。第二镜，她看向窗外。每镜3秒，她再回头。"
        self.assertIn("她再回头",planner._explicit_storyboard(mixed,2)["shots"][-1])

    def test_per_shot_time_overrides_the_default_and_respects_exceptions(self):
        def durations(message):
            return planner._shot_durations([dict(content=message)],"窗边",4)
        for text in ("每镜三秒", "每个镜头时长为3秒", "四镜各3秒", "每镜3秒的短片"):
            self.assertEqual(durations(text),[3]*4)
        self.assertEqual(durations("每镜3秒，第二镜4秒"),[3,4,3,3])
        self.assertEqual(durations("她停顿3秒后离开"),[5]*4)
        self.assertEqual(durations("她说“每镜3秒”"),[5]*4)
        self.assertEqual(durations("不要每镜3秒"),[5]*4)
        with self.assertRaises(ValueError):
            durations("全片20秒，每镜3秒")
        with self.assertRaises(ValueError):
            durations("每镜9秒")

    def test_both_hands_in_frame_does_not_change_the_acting_hand(self):
        text = "完整看见左右手和红杯，她用自己的左手（画面右侧的手）直接握住杯柄，提离桌面，再放回并松手。"
        first, second = planner._motion_beats(text, prop="红杯")
        self.assertIn("同一只左手", second)
        translated = "Her left hand grips the handle, lifts the cup, places it back and releases it."
        self.assertEqual(planner._check_translation(text, translated), "")
        shot = dict(confirmed_shot=text, action=text, motion_beats=[first, second.replace("同一只左手", "同一只右手")])
        planner.revise_shot_action({"shots": [shot], "references": {"prop": "红杯"}}, 1,
                                  "她在碰到杯柄前停一下，再提起杯子并放回。")
        self.assertIn("同一只左手", shot["motion_beats"][1])

    def test_repeated_complete_brief_only_classifies_shared_constraints(self):
        note = "拍两镜短片。午后左窗光。第一镜，小狗等候。第二镜，听见声音后抬眼。全片无对白。"
        shots = ["小狗等候。", "听见声音后抬眼。"]
        with patch.object(planner, "_vimax_call", side_effect=InterruptedError) as writer:
            with self.assertRaises(InterruptedError):
                planner.plan("小狗在午后等候。", shots, {}, [note, note], rough_cut=True)
        _, fields, schema, _, _ = writer.call_args.args
        self.assertIn("午后左窗光", str(fields))
        self.assertIn("听见声音后抬眼", str(fields))
        keys = schema["properties"]["conditions"]["properties"]
        self.assertTrue(keys)
        self.assertTrue(all(k.startswith("1.") for k in keys))
        self.assertEqual(len(keys), 3)

    def test_full_numbered_storyboard_preserves_quoted_actions_and_sound(self):
        text = ("拍四镜短片。第一镜，女孩等人。第二镜，门铃响后才转向画面左边的门，双手不碰杯。"
                "第三镜，用自己的左手（画面右侧的手）提起红杯，再放回，不喝水。"
                "第四镜，女孩离开。四镜各五秒，用环境声和杯底碰桌声。")
        with patch.object(planner, "_complete") as model:
            result = planner.discuss([{"role": "user", "content": text}], {})
        model.assert_not_called()
        self.assertEqual(result["shots"], ["女孩等人。", "门铃响后才转向画面左边的门，双手不碰杯。",
                         "用自己的左手（画面右侧的手）提起红杯，再放回，不喝水。", "女孩离开。"])
        self.assertIn("四镜各五秒", result["outline"])
        second_cues = planner._sound_events(result["shots"][1], [], 5, [])
        self.assertEqual([c["kind"] for c in second_cues], ["bell"])
        self.assertEqual([c["kind"] for c in planner._sound_events("先不碰杯，最后把杯放回。", [], 5, [])], ["cup"])
        history = [dict(role="user", content=text), dict(role="assistant", content="旧方案", proposal_shots=result["shots"],
                   proposal_shot_count=4, proposal_outline=result["outline"])]
        with patch.object(planner, "_complete") as model:
            updated = planner.discuss([*history, dict(role="user", content="第三镜分镜全文替换为：她用左手把红杯放回桌面。")], {})
        model.assert_not_called()
        self.assertEqual(updated["shots"], [*result["shots"][:2], "她用左手把红杯放回桌面。", result["shots"][3]])
        with patch.object(planner, "_complete", return_value=dict(ready=True, reply="已修改", outline="擅改", shots=["错误", "仅拉近", "错误", "错误"])):
            updated = planner.discuss([*history, dict(role="user", content="第二镜拉近一些。")], {})
        self.assertEqual(updated["shots"], [result["shots"][0], "仅拉近", *result["shots"][2:]])
        self.assertEqual(updated["outline"], result["outline"])

    def test_contact_pause_replaces_direct_grasp_in_display_and_inference(self):
        original = "女孩移开视线，用自己的左手直接握住杯柄拿起红杯，再放回原位并松开。"
        instruction = "她的手在碰到杯柄前停一下，再拿起来，最后仍放回桌上。其他镜头用原版。"
        shot = dict(confirmed_shot=original, action=original, motion_prompt="固定中景。" + original,
                    motion_beats=["用左手直接握住杯柄拿起红杯", "用左手将杯放回并松开"],
                    pickup_note=instruction, pickup_index=1, segment_index=1)
        plan = dict(shots=[shot], script=original, segments=[dict(index=1, text=original)])
        planner.revise_shot_action(plan, 1, instruction)
        for text in (shot["confirmed_shot"], shot["action"], shot["motion_prompt"],
                     shot["motion_beats"][0], plan["script"], plan["segments"][0]["text"]):
            self.assertNotIn("直接", text)
            self.assertIn("接触前停一下", text)
            self.assertIn("左手", text)
        wrong = dict(main="Her left hand directly picks up the cup, sets it back and releases it.",
                     beat_1="Her left hand directly picks up the cup.",
                     beat_2="Her left hand sets the cup back and releases it.", opening="A woman sits at a table.")
        with patch.object(planner, "_complete", return_value=wrong) as local:
            prompts = planner.action_prompt(shot)
        self.assertEqual(local.call_count, 2)
        self.assertIn("接触前停一下", prompts["i2v_motion_prompt"])
        self.assertIn("接触前停一下", prompts["i2v_beat_prompts"][0])
        self.assertEqual(prompts["i2v_beat_prompts"][1], wrong["beat_2"])

    def test_unusable_translation_keeps_valid_fields_and_uses_confirmed_action(self):
        shot = {"confirmed_shot": "她抬头转向门口。", "start_state": "她低头坐着。", "pickup_index": 2,
                "pickup_note": "第二镜：开场她低头。门铃响，她转向门口。"}
        for reply in ({"main": "她抬头。", "opening": "Her eyes are lowered."},
                      TimeoutError("local request expired")):
            with self.subTest(reply=reply), patch.object(planner, "_complete") as model:
                if isinstance(reply, Exception):
                    model.side_effect = reply
                else:
                    model.return_value = reply
                result = planner.action_prompt(shot)
                origin = result["i2v_prompt_source"]
                self.assertEqual(origin["translation"]["main"], "confirmed_chinese")
                self.assertIn("抬头转向门口", result["i2v_motion_prompt"])
                if isinstance(reply, Exception):
                    self.assertIn("低头", result["i2v_opening_direction"])
                    self.assertIn("translation_error", origin)
                else:
                    self.assertEqual(result["i2v_opening_direction"], reply["opening"])

    def test_retake_translates_each_locked_motion_and_retains_chinese_sources(self):
        shot = {"confirmed_shot": "固定中景：工匠用左手提离茶盘，再放回原位并松开。",
                "action": "工匠用左手提离茶盘，再放回原位并松开。",
                "motion_beats": ["工匠用左手提离茶盘", "用同一只左手将茶盘放回原位并松开"]}
        good = {"main": "The artisan lifts the tray with her left hand, sets it back and releases it.",
                "beat_1": "She lifts the tray with her left hand.",
                "beat_2": "Her left hand sets the tray back in place and releases it."}
        with patch.object(planner, "_complete", side_effect=[dict(good, beat_2="She puts the tray back."), good]) as local:
            result = planner.action_prompt(shot)
        self.assertEqual(local.call_count, 2)
        self.assertEqual(result["i2v_beat_prompts"], [good["beat_1"], good["beat_2"]])
        self.assertEqual(result["i2v_motion_prompt"], good["main"])
        self.assertEqual(result["i2v_prompt_source"]["confirmed_shot"], shot["confirmed_shot"])
        self.assertEqual(planner._check_translation("刚起身的同一位人物走出画面", "She walks out of frame."), "")
        self.assertTrue(planner._check_translation("她抬头转向门口。", "She keeps gazing down."))

    def test_pickup_opening_is_separate_from_motion_and_only_receives_its_shot(self):
        note = "第二镜：开场低头，随后转向门。第三镜：开场左手在画面右侧的杯边，右手在膝上。随后左手拿起杯子。"
        shot = {"confirmed_shot": "女孩用左手拿起杯子。", "start_state": "杯子放在桌上。",
                "framing": "固定中景", "pickup_index": 3, "pickup_note": note}
        main = "Her left hand lifts the cup."
        still = "Fixed medium shot. Her left hand rests on the table at screen-right beside the cup. Her right hand is on her lap."
        with patch.object(planner, "_complete", side_effect=[{"main": main, "opening": main},
                                                             {"main": main, "opening": still}]) as local:
            out = planner.action_prompt(shot)
        first_request = local.call_args_list[0].args[1][0]["content"]
        self.assertNotIn("转向门", first_request)
        self.assertEqual(local.call_count, 2)
        self.assertEqual(out["i2v_opening_direction"], still)
        self.assertEqual(out["i2v_prompt_source"]["original_opening"], shot["start_state"])
        self.assertEqual(out["i2v_prompt_source"]["pickup_note"], note)

    def test_revising_a_subset_preserves_the_complete_proposal_and_a_new_total_wins(self):
        history = [{"role": "user", "content": "拍一条四个镜头的短片。"},
                   {"role": "assistant", "content": "分镜已列出", "proposal_shot_count": 4}]
        for revision in ["前两镜都要看得到她和桌上的杯。", "第一、二镜保持原机位。", "最后一镜请拉远。"]:
            self.assertEqual(planner._requested_count([*history, {"role": "user", "content": revision}]), 4)
        self.assertEqual(planner._requested_count([*history, {"role": "user", "content":
                         "全片改成三镜，前两镜都看得到道具。"}]), 3)
        self.assertEqual(planner._requested_count([history[1], {"role": "user", "content": "第三镜改为近景。"}]), 4)
        _, clauses = planner._production_sources(["前两镜都看得到桌面。最后一镜转为远景。"])
        scopes = planner._source_scopes(clauses, 4)
        self.assertEqual(list(scopes.values()), [([1, 2], "看得到桌面"), ([4], "转为远景")])
        shots = ["甲", "乙", "丙", "丁"]
        with patch.object(planner, "_complete", side_effect=[
                {"reply": "好的", "ready": True, "outline": "保留四镜", "shots": shots[:2]},
                {"shots": shots}]) as complete:
            proposal = planner.discuss([*history, {"role": "user", "content": "前两镜都要看得到她和桌上的杯。"}], {})
        self.assertEqual(proposal["shots"], shots)
        self.assertEqual(complete.call_args.args[2]["properties"]["shots"]["minItems"], 4)

    def test_confirmed_opening_prevents_invented_actor_from_reaching_edit(self):
        from videoengine import storyboard_frames
        approved = ["人物躺在沙滩上，身体微微侧向镜头", "镜头缓慢推进至人物身旁，保持第一镜的氛围和节奏"]
        scene = {"script": ["A man lies on the beach, his body turned toward the camera."],
                 "shot_segments": [1, 1], "title": "海边",
                 "references": {"character": "a bearded man", "prop": "浴巾", "style": "日光"}}
        board = {"title": "海边", "purpose": "休息", "framing": "中景", "camera": "缓慢推进",
                 "reference_roles": ["character"], "start_state": "The man is lying on the beach, his head tilted.",
                 "end_state": "望向海滩", "narration": "", "sound_cues": []}
        with patch.object(planner, "_vimax_call", side_effect=[scene, dict(board), dict(board)]):
            plan = planner.plan("海边晒太阳", approved, {}, rough_cut=True, has_confirmed_frame=True)
        prompt = storyboard_frames.opening_instruction(plan["shots"], 2, 1, plan["references"])
        self.assertIn("同一人物", prompt)
        self.assertNotIn("man", prompt)
        self.assertNotIn("man", plan["references"]["character"])
        self.assertNotIn("man", plan["script"])
        self.assertEqual(plan["shots"][1]["confirmed_shot"], approved[1])
        with patch.object(planner, "_vimax_call", side_effect=[scene, dict(board), dict(board)]):
            named = planner.plan("一名男子在海边晒太阳", approved, {}, rough_cut=True, has_confirmed_frame=True)
        self.assertEqual(named["references"]["character"], "a bearded man")
        self.assertIn("A man", named["script"])

    def test_rough_cut_keeps_reference_roles_and_timed_cues_with_their_shot(self):
        refs = {"character": "蓝衣邮差", "prop": "黄铜钥匙", "style": "冷色晨光"}
        scene = {"script": ["邮局门前，邮差听铃，随后开门。"], "shot_segments": [1, 1],
                 "title": "早班", "references": refs}
        board = {"title": "开门", "purpose": "打开邮局", "framing": "中景", "camera": "固定机位",
                 "reference_roles": ["character", "prop"], "start_state": "邮差手持钥匙面对锁孔",
                 "end_state": "门半开", "narration": "门开了", "sound_cues": []}
        first = dict(board, start_state="空走廊上的铃", end_state="铃仍在门框上",
                     reference_roles=["style"], sound_cues=[{"kind": "bell", "description": "铃响一次", "percent": 10}])
        with patch.object(planner, "_vimax_call", side_effect=[scene, first, board]) as author:
            plan = planner.plan("一条十秒的短片", ["空镜拍门外的铃响。", "邮差用钥匙打开门。"],
                                {"sound": "环境声"}, rough_cut=True)
        first, second = plan["shots"]
        self.assertEqual(plan["duration_seconds"], 10)
        self.assertEqual(plan["references"], refs)
        self.assertEqual(plan["title"], "早班")
        self.assertNotIn("邮差", first["visual_prompt"])
        self.assertIn("黄铜钥匙", second["visual_prompt"])
        self.assertIn("冷色晨光", second["visual_prompt"])
        self.assertNotIn("门半开", second["visual_prompt"])
        self.assertIn("邮差用钥匙打开门", second["motion_prompt"])
        self.assertNotIn("门半开", second["motion_prompt"])
        self.assertEqual(first["sound_cues"][0]["at_seconds"], .5)
        self.assertEqual([cue["kind"] for cue in second["sound_cues"]], ["door"])
        self.assertEqual(second["narration"], "")
        self.assertIn(first["end_state"], author.call_args_list[-1].args[1]["user_requirement_str"])

    def test_grounded_motion_and_location_survive_a_conflicting_director_output(self):
        shots = ["中景：门铃响，她从低头等待转向门口，杯子仍在桌上。",
                 "她移开视线，用自己的左手直接拿起红杯，再放回原位。",
                 "固定机位：她从椅上起身走出画面，最后红杯独自留在桌上。"]
        scene = {"script": shots, "shot_segments": [1, 2, 3],
                 "shot_settings": ["咖啡馆", "咖啡馆", "咖啡馆内"], "title": "独自",
                 "references": {"character": "女孩", "prop": "红杯", "style": "竖屏，环境声"}}
        board = {"title": "杯", "purpose": "等待", "framing": "中景，构图突出她转向门口的动作",
                 "reference_roles": ["character", "prop"], "start_state": "女孩低头等待，门铃响起，她抬头看向门口。",
                 "end_state": "女孩从左手移至右手", "camera": "平稳取景",
                 "sound_cues": [{"kind": "cup", "description": "杯子碰台面", "percent": 70}], "narration": ""}
        with patch.object(planner, "_vimax_call", side_effect=[scene, *[dict(board) for _ in shots]]):
            plan = planner.plan("一个女孩在咖啡馆等人", shots, {}, rough_cut=True)
        first, second, last = plan["shots"]
        self.assertNotIn("环境声", first["visual_prompt"])
        self.assertNotIn("抬头", first["visual_prompt"])
        self.assertIn("咖啡馆", first["visual_prompt"])
        self.assertEqual(first["motion_beats"], [])
        self.assertEqual([cue["kind"] for cue in first["sound_cues"]], ["bell"])
        self.assertEqual(first["sound_cues"][0]["at_seconds"], .5)
        self.assertNotIn("右手", second["motion_prompt"])
        self.assertIn("视线朝向门口", second["start_state"])
        self.assertEqual(second["previous_end_state"], first["end_state"])
        self.assertEqual(last["previous_end_state"], second["end_state"])
        self.assertIn("左手", second["motion_beats"][0])
        self.assertIn("左手", second["motion_beats"][1])
        self.assertIn("红杯", second["motion_beats"][1])
        self.assertIn("松手", second["motion_beats"][1])
        self.assertGreater(second["sound_cues"][0]["at_seconds"], second["duration_seconds"] / 2)
        self.assertIn("起身", last["motion_beats"][0])
        self.assertIn("走出画面", last["motion_beats"][1])
        self.assertEqual([cue["kind"] for cue in last["sound_cues"]], ["footsteps"])

    def test_rough_cut_distinguishes_shot_lengths_from_action_timing(self):
        notes = [{"content": "片长二十秒。第一镜3秒，最后停留1秒。"}, {"content": "第四镜约7秒。"}]
        self.assertEqual(planner._shot_durations(notes, "", 4), [3, 5, 5, 7])
        self.assertEqual(planner._shot_durations([{"content": "第一镜3秒，第二镜4秒。"}],
                                                 "", 2), [3, 4])
        self.assertEqual(sum(planner._shot_durations([], "约十四秒的横屏短片", 3)), 14)
        with self.assertRaisesRegex(ValueError, "冲突"):
            planner._shot_durations(notes, "", 1)

    def test_window_shot_keeps_final_profile_and_negated_subtitles_out_of_first_frame(self):
        notes = ["拍一支竖屏短片，用一个固定近景。清晨，一只白猫正脸坐在木窗台上，"
                 "听见窗外的动静后，把头转向画面右侧，停在侧脸。写实自然光，不要字幕。"]
        roles = ["交付规格", "共享外观", "共享外观", "起始姿态", "动作过程", "动作过程", "结束姿态", "共享外观", "排除项"]
        _, clauses = planner._production_sources(notes)
        scene = {"conditions": {key: {"role": role, "excerpt": text, "shots": [1]}
                                for (key, text), role in zip(clauses.items(), roles, strict=True)},
                 "script": ["窗边白猫听声转头。"]}
        board = {"title": "白猫窗台", "motion_prompt": "听到声音后，白猫转向画面右侧并停在侧脸。"}
        with patch.object(planner, "_complete", return_value={"frame":"一只白猫正脸坐在木窗台上。"}), \
                patch.object(planner, "_vimax_call", side_effect=[scene, board]):
            plan = planner.plan("窗边白猫听声转头。", ["白猫听声转头。"], {"aspect_ratio": "竖屏"}, notes)
        shot = plan["shots"][0]
        self.assertIn("正脸", shot["visual_prompt"])
        for phrase in ("听见", "转向", "侧脸", "字幕", "拍一支"):
            self.assertNotIn(phrase, shot["visual_prompt"])
        for field in ("visual_prompt", "motion_prompt"):
            self.assertIn("清晨", shot[field])
            self.assertIn("写实自然光", shot[field])
            self.assertNotIn("字幕", shot[field])
        self.assertIn("画面右侧", shot["motion_prompt"])
        self.assertTrue(shot["motion_prompt"].endswith("停在侧脸。"))
        self.assertEqual(shot["negative_prompt"], "字幕")
        self.assertEqual(plan["creator_notes"][0]["content"], notes[0])
        self.assertEqual(shot["creator_conditions"][-1]["source_text"], "不要字幕")

    def test_explicit_shot_boundaries_override_bad_model_scope_and_isolate_requests(self):
        notes = ["拍两个镜头，竖屏。第一镜是固定近景，清晨，一只白猫正面对着摄影机坐在木窗台上，"
                 "双眼看着镜头。白猫慢慢转头望向画面右侧，最后停留在侧脸。第二镜切到窗外随风轻轻摇动的树叶。"
                 "全片写实自然光，不要字幕。"]
        approved = ["白猫在木窗台上面对镜头，逐渐转向右侧，侧脸呈现。", "窗外随风轻轻摇动的树叶，在自然光下缓慢晃动。"]
        _, clauses = planner._production_sources(notes)
        # Reproduce the bad broad scopes and the mislabeled delivery, end pose and exclusion.
        decisions = {k: {"role": "共享外观", "shots": [1, 2], "excerpt": ""}
                     for k, v in clauses.items()}
        scenes = {"conditions": decisions, "script": [approved[0] + approved[1]], "shot_segments": [1, 2]}
        boards = [{"title": "窗台", "motion_prompt": "白猫向画面右侧转头，保持侧脸。"},
                  {"title": "窗外", "motion_prompt": "树叶随风轻摇。"}]
        with patch.object(planner, "_complete", return_value={"frame": "窗外的树叶。"}) as frames, \
                patch.object(planner, "_vimax_call", side_effect=[scenes, *boards]) as authors:
            result = planner.plan(approved[0], approved, {"aspect_ratio": "竖屏"}, notes)
        frames.assert_called_once()  # The explicit opening pose is used directly for shot 1.
        first_frame = result["shots"][0]["visual_prompt"]
        second_frame = frames.call_args.args[1][0]["content"]
        for word in ("树叶", "侧脸", "转头", "字幕", "竖屏"):
            self.assertNotIn(word, first_frame)
        self.assertIn("面对镜头", first_frame)
        self.assertNotIn("白猫", second_frame)
        self.assertIn("树叶", second_frame)
        for call, forbidden in zip(authors.call_args_list[1:], ["树叶", "白猫"], strict=True):
            self.assertNotIn(forbidden, str(call.args[1]))
        for shot in result["shots"]:
            self.assertEqual(shot["segment_index"], 1)
            self.assertEqual(shot["negative_prompt"], "字幕")
            self.assertNotIn("字幕", shot["visual_prompt"] + shot["motion_prompt"])
            self.assertIn("写实自然光", shot["visual_prompt"])


class DirectorSuggestions(unittest.TestCase):
    original = "她用左手提起杯子，又放回桌上。"
    action = "她的左手在杯柄前停一停，再握住并提起杯子，最后放回桌上。"

    def test_draft_uses_only_selected_action_and_note(self):
        import json
        with patch.object(planner, "_complete", return_value={"action": self.action}) as model:
            draft = planner.suggest_shot_action(self.original, "她再犹豫一点", 3, 4)
        self.assertEqual(draft, self.action)
        model.assert_called_once()
        _, messages, schema, _ = model.call_args.args
        self.assertEqual(model.call_args.kwargs, {"budget": 30})
        self.assertEqual(len(messages), 1)
        self.assertEqual(json.loads(messages[0]["content"]),
                         {"镜号": 3, "原动作": self.original, "修改意见": "她再犹豫一点"})
        self.assertEqual(schema["required"], ["action"])
        self.assertFalse(schema["additionalProperties"])

    def test_ambiguous_targets_do_not_reach_model(self):
        with patch.object(planner, "_complete") as model:
            for shot, note in [(None, "她再犹豫一点"), (True, "稍停"), (7, "稍停"), (3, "第７镜再次抬头"),
                               (3, "请修改第二个镜头"), (3, "镜头2也改"), (3, "第2和3镜握杯"),
                               (3, "第三镜和下一镜都重拍"), (3, "全片加快动作"), (3, "第X镜抬眼"),
                               (3, "改一下首帧"), (3, "基于第2版改动作"), (3, ""), (3, "第3镜。")]:
                with self.subTest(note=note, shot=shot), self.assertRaises(ValueError):
                    planner.suggest_shot_action(self.original, note, shot, 4)
            with self.assertRaises(ValueError):
                planner.suggest_shot_action("", "慢一点", 3, 4)
            model.assert_not_called()
        for note in ("第三镜，握杯前停一下。", "第 ３ 个镜头让她停一下", "镜头3，侧身", "她抬起头，其他镜头不变。"):
            planner.validate_shot_note(note, 3, 4)

    def test_malformed_suggestions_and_model_failure_offer_manual_editing(self):
        for answer in (None, {}, [], {"action": 3}, {"action": "  "}, {"action": "她抬头", "target": 4},
                       {"action": "第2镜她抬头。"}, {"action": "她抬头\n下一镜切换。"},
                       {"action": "全片统一重拍。"}, {"action": "A slow nod."}, {"action": "抬头" * 121},
                       RuntimeError("private model location"), TimeoutError("private timeout")):
            with self.subTest(answer=answer), patch.object(planner, "_complete") as model:
                if isinstance(answer, Exception):
                    model.side_effect = answer
                else:
                    model.return_value = answer
                with self.assertRaisesRegex(RuntimeError, "手动") as error:
                    planner.suggest_shot_action(self.original, "她再犹豫一点", 3, 4)
                self.assertNotIn("private", str(error.exception))
                model.assert_called_once()

    def test_incomplete_local_output_is_not_retried_or_submitted(self):
        truncated = {"finish_reason": "length", "message": {"content": '{"action":"她停一下。"}'}}
        with patch.dict(planner.os.environ, VIDEOENGINE_TEXT_TRANSPORT="stdio"), \
                patch.object(planner, "_stdio_completion", return_value=truncated) as local:
            with self.assertRaisesRegex(RuntimeError, "手动"):
                planner.suggest_shot_action(self.original, "她再犹豫一点", 3, 4)
            local.assert_called_once()
            self.assertTrue(0 < local.call_args.args[1] <= 30)
