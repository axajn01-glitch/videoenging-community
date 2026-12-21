"""Regressions for event-preserving cuts, sync and subsequent edits, no inference."""
from copy import deepcopy
from fractions import Fraction
import unittest

from videoengine import editing, edit_clock, rolling_cut, slip_cut


def event(first, contact, end):
    return dict(kind="cup",start_frame=first,contact_frame=contact,end_frame=end,confidence=.9)


def take(shot=1, pos=0, start=0, count=16, frames=16, total=28):
    row = dict(shot=shot, in_frame=start, out_frame_exclusive=start+frames, fps="16",speed=frames/count,
               source_frames=total, size=[64,80], timeline_start=pos/16, timeline_end=(pos+count)/16,
               duration_seconds=count/16, sound={"mode":"环境声","cues":[]})
    if frames != count:
        row["frame_map"]=edit_clock.map_frames(start,start+frames,count)
    return row


class ProjectorSound(unittest.TestCase):
    @staticmethod
    def selected(*lines, sound="环境声"):
        plan = {"shots": [{"confirmed_shot": s, "setting": "放映室"} for s in lines]}
        return editing._projector_shots(plan, sound)

    def test_confirmed_global_sound_and_single_shot_scope(self):
        end = "站起离开。每镜5秒，有放映机环境声、一次散场铃声、放杯声与脚步声，无对白。"
        self.assertEqual(self.selected("静坐", "望窗", "放杯", end), {1, 2, 3, 4})
        self.assertEqual(self.selected("静坐", "放映机的运转声", "放杯"), {2})
        self.assertEqual(self.selected("全片有放映机声", "此镜不要放映机声", "静坐"), {1, 3})
        self.assertEqual(self.selected("静坐", end, sound="无声"), set())
        for line in ["放映室中有一台放映机", "不要放映机声", "放映机无声", "放映员望窗",
                     "全片没有放映机环境声", "听不到放映机声", "放映机声音关闭"]:
            self.assertEqual(self.selected("静坐", line), set(), line)

    def test_only_current_explicit_film_brief_applies_to_every_shot(self):
        plan = {"shots": [{"action": "入场"}, {"confirmed_shot": "本镜静音"}],
                "creator_notes": [{"content": "全片有放映机声"}]}
        self.assertEqual(editing._projector_shots(plan, "旁白"), {1})
        plan["creator_notes"].append({"content": "全片无放映机声"})
        self.assertFalse(editing._projector_shots(plan, "环境声"))
        plan["creator_notes"].append({"content": "每镜5秒，第二镜有放映机声"})
        self.assertFalse(editing._projector_shots(plan, "环境声"))
        plan["creator_notes"].append({"role": "assistant", "content": "全片有放映机声"})
        self.assertFalse(editing._projector_shots(plan, "环境声"))

    def test_recut_does_not_add_or_remove_a_layer_on_retained_tracks(self):
        tracks = [take(1), take(2), take(3), take(4)]
        for t in tracks:
            t["sound"]["bed"] = "room_tone"
        tracks[0]["sound"]["projector"] = {"pulse_hz": 24, "fade_in": True, "fade_out": True}
        retained = {1: tracks[0], 4: tracks[3]}
        old = deepcopy(retained)
        editing._apply_projector(tracks, {2, 3, 4}, retained)
        self.assertEqual(retained, old)
        self.assertFalse(tracks[1]["sound"]["projector"]["fade_out"])
        self.assertFalse(tracks[2]["sound"]["projector"]["fade_in"])
        self.assertTrue(tracks[2]["sound"]["projector"]["fade_out"])
        self.assertTrue(all(t["sound"]["bed"] == "room_tone" for t in tracks))

    def test_continuous_mechanical_layer_below_impact_level(self):
        from array import array
        rate = editing.SAMPLE_RATE
        split = rate // 3 + 330
        def render(start, count, fade_in, fade_out):
            pcm = array("h", [0]) * count
            editing._mix_projector(pcm, start, {"pulse_hz": 24, "fade_in": fade_in, "fade_out": fade_out})
            return pcm
        whole = render(0, rate, True, True)
        self.assertEqual(whole, render(0, split, True, False) + render(split, rate - split, False, True))
        self.assertEqual((whole[0], whole[-1]), (0, 0))
        self.assertLess(max(map(abs, whole)), .05 * 32767)
        period = rate // 24
        for i in range(period, rate-period, period):
            hit = sum(x*x for x in whole[i:i+period//8])
            rest = sum(x*x for x in whole[i+period//2:i+period//2+period//8])
            self.assertGreater(hit, rest * 3)
        for kind in ("bell", "cup"):
            impact = array("h", [0]) * rate
            editing._effect(impact, {"at_seconds": .125, "kind": kind}, 23)
            self.assertGreater(max(map(abs, impact)), 4 * max(map(abs, whole)))


class ActionClock(unittest.TestCase):
    def test_recut_scope_is_explicit_even_when_reusing_a_retake(self):
        from videoengine import app
        match = app.AUTO_RECUT.fullmatch
        self.assertEqual(app.auto_edit_range(match("自动重剪第6版"), [4], 4), [4])
        self.assertEqual(app.auto_edit_range(match("自动重剪第6版全片"), [4], 4), [1, 2, 3, 4])
        self.assertEqual(app.auto_edit_range(match("请自动重剪第 1 版。"), [], 2), [1, 2])
        self.assertIsNone(match("不要自动重剪第6版全片"))
        self.assertIsNone(match("自动重剪第6版全片再拍一次"))
        for stale in ([5], [0], [True], ["4"], None):
            with self.assertRaises(app.web.HTTPConflict):
                app.auto_edit_range(match("自动重剪第6版全片"), stale, 4)

    def test_a_global_sound_list_cannot_move_the_bell_into_the_exit_shot(self):
        from videoengine.planner import _sound_events
        bell="固定中景，广播里响起散场铃，她抬眼朝窗转头。"
        exit_shot="她站起走出。每镜5秒，有环境声、一次散场铃声、放杯声与脚步声。"
        self.assertEqual([c["kind"] for c in _sound_events(bell,[],5,[])],["bell"])
        self.assertEqual([c["kind"] for c in _sound_events(exit_shot,[],5,[])],["footsteps"])
        self.assertEqual(_sound_events("本镜没有散场铃声。",[],5,[]),[])
        s=dict(confirmed_shot=exit_shot,sound_cues=[dict(kind="bell",at_seconds=1)])
        self.assertEqual(editing._timed_cues(s,16,[.1]*80,[bytes(768)]*80,source="unused"),[])

    def test_slide_before_accelerating(self):
        self.assertEqual(editing._fit_action(0,16,20,event(5,16,18),4),(3,19,None))
        self.assertEqual(editing._fit_action(2,16,20,event(5,17,19),2,lock_opening=True),(0,20,None))
        self.assertEqual(editing._fit_action(2,16,20,None,2),(2,18,None))
        self.assertEqual(editing._fit_action(0,16,20,event(2,13,15),1),(0,16,None))

    def test_never_stretch_fake_or_replace_an_explicit_timing_guide(self):
        for args in [(0,16,15,None,0),(-1,16,18,None,0)]:
            with self.assertRaises(ValueError):editing._fit_action(*args)
        for timing,limit,ev in [(True,20,event(5,17,19)),(False,32,event(5,28,31)),(False,17,event(5,17,19))]:
            a,b,reason=editing._fit_action(0,16,limit,ev,0,timed=timing)
            self.assertTrue(reason);self.assertEqual((a,b),(0,16))

    def test_every_visible_event_and_both_ends_are_real_frames(self):
        for count,span in [(4,5),(16,19),(29,31),(80,94),(96,120)]:
            for hit in range(3,span+3):
                mapping=edit_clock.map_frames(3,span+3,count,hit)
                self.assertIn(hit,mapping)
                self.assertEqual((mapping[0],mapping[-1]),(3,span+2))
                self.assertEqual(len(mapping),count)
                self.assertTrue(all(b-a in (1,2) for a,b in zip(mapping,mapping[1:])))

    def test_cue_and_revised_intent(self):
        line="右手拿起白杯再放回桌上"
        shot=dict(confirmed_shot=line,sound_cues=[dict(kind="cup",description="杯子碰台面",at_seconds=.35)])
        indices=edit_clock.map_frames(0,20,16,17)
        mark=event(2,17,19)
        def cues(text,observed):
            return editing._timed_cues(dict(shot,confirmed_shot=text,retake_from_action=line),16,[.1]*16,
                                       [bytes(768)]*16,source="unused",indices=indices,event=observed)
        sound,=cues(line,mark)
        self.assertEqual(sound["at_seconds"]*16,indices.index(17))
        self.assertNotIn("muted",sound)
        self.assertTrue(cues(line,None)[0]["muted"])
        for text in ["不要放回桌上","一直拿着杯子","双手放在膝上","不要碰杯，保持不动"]:
            self.assertEqual(cues(text,mark),[])

    def test_subsequent_edits_count_display_frames_and_reject_tampering(self):
        a,b=take(frames=19),take(2,16,3)
        edit=dict(shots=[a,b],output_frames=32,duration_seconds=2)
        self.assertEqual(rolling_cut.limits(edit,0)["cut_frame"],16)
        self.assertEqual(slip_cut.limits(edit,2)["start_frame"],16)
        self.assertEqual(slip_cut.limits(edit,1)["minimum"],0)
        for key,value in [('speed',1),('frame_map',None),('frame_map',[0,1,1,3]),
                          ('frame_map',[0,4,18]),('frame_map',[0,False,18]),('frame_map',[1,18])]:
            broken=deepcopy(edit);broken["shots"][0][key]=value
            with self.assertRaises(ValueError):rolling_cut.limits(broken,0)
        for offset in [-3,2]:
            changed=deepcopy(edit)
            rolling_cut._move(changed["shots"],0,offset,16,Fraction(16))
            self.assertEqual(rolling_cut.limits(changed,0)["cut_frame"],16+offset)
            self.assertEqual(sum(map(edit_clock.length,changed["shots"])),32)
        a["action_event"]=event(3,16,18)
        self.assertEqual(rolling_cut.limits(edit,0)["minimum"],0)

    def test_fitted_second_shot_keeps_its_real_opening(self):
        a,b=take(),take(2,16,0,16,20)
        b["opening_check"]={"latest_start_with_opening":0}
        self.assertEqual(rolling_cut.limits(dict(shots=[a,b]),0)["maximum"],0)
        self.assertEqual(edit_clock.selected(b)[0],0)

if __name__=="__main__":unittest.main()
