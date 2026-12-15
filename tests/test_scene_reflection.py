"""Carry an explicitly requested own reflection into the generated master and its derived opening."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from videoengine import reflection, storyboard_frames as story


class StoryboardReflectionTests(unittest.TestCase):
    def test_wider_sibling_establishes_the_approved_earlier_reflection(self):
        shots=[dict(setting="车厢",framing="中景",confirmed_shot="她低头看着车窗中的倒影，右边是黑暗的隧道。"),
               dict(setting="车厢",framing="全景",confirmed_shot="列车驶出隧道，天光照亮她的脸。"),
               dict(setting="车厢",framing="近景",confirmed_shot="她望向明亮的窗外。")]
        notes=[dict(content="一位旅客看着车窗中自己的倒影。")]
        expected=story.reflection_requirement(shots,2,notes,master=True)
        self.assertEqual((expected["shot"],expected["surface"]),(1,"window"))
        master=story.master_instruction(shots,2,{},notes)
        self.assertIn("半透明倒影",master)
        self.assertNotIn("天光照亮",master)
        self.assertIn("面孔都完整留在画框内",story.opening_instruction(shots,1,2,{},notes))
        self.assertIsNone(story.reflection_requirement(shots,3,notes))
        self.assertNotIn("半透明倒影",story.opening_instruction(shots,3,2,{},notes))

    def test_an_object_reflection_or_an_explicit_absence_does_not_activate_the_gate(self):
        for approved in ("车窗反射着路灯的光。","她看着车窗中树木的倒影。",
                         "她看不到车窗里自己的倒影。","她低头思考自己。"):
            with self.subTest(approved=approved):
                shots=[dict(confirmed_shot=approved,setting="船舱")]
                self.assertIsNone(story.reflection_requirement(shots,1,["她昨天看过自己的倒影。"]))
        shots=[dict(confirmed_shot="她看着镜子里自己的倒影。",setting="走廊"),
               dict(confirmed_shot="镜面没有倒影，只有白光。",setting="走廊")]
        self.assertEqual(story.reflection_requirement(shots,1)["surface"],"mirror")
        self.assertIsNone(story.reflection_requirement(shots,2,master=True))

    def test_two_people_with_opaque_equal_exposure_do_not_verify_a_window_reflection(self):
        a=dict(box=[40,70,75,122],yaw=[.4,.4],chroma=np.array([98,81,75]),contrast=72.,light=105.)
        b=dict(box=[140,69,175,123],yaw=[-.6,-.5],chroma=a["chroma"],contrast=73.,light=104.)
        with TemporaryDirectory() as d, patch.object(reflection,"_faces",return_value=([a,b],[2,2])):
            f=Path(d)/"scene.png";Image.new("RGB",(240,300),"#595959").save(f)
            with patch.object(reflection,"_glass_line",return_value=1.),patch.object(reflection,"_divider",return_value=1.):
                self.assertEqual(reflection.observe(f)["state"],"unresolved")
                dim=dict(b,contrast=39.,light=66.)
                with patch.object(reflection,"_faces",return_value=([a,dim],[2,2])):
                    self.assertEqual(reflection.observe(f)["state"],"optically_consistent")
                # With no visible pane/streak or divider, a darkened second face alone fails.
                with patch.object(reflection,"_faces",return_value=([a,dim],[2,2])), \
                        patch.object(reflection,"_glass_line",return_value=0.),patch.object(reflection,"_divider",return_value=0.):
                    self.assertEqual(reflection.observe(f)["state"],"unresolved")

    def test_uncertain_edited_frame_retries_and_preserves_both_images_on_resume(self):
        with TemporaryDirectory() as temp:
            folder=Path(temp);source=folder/"source.png";Image.new("RGB",(180,240),"#ddd").save(source)
            def render(ref,prompt,dest,progress):
                dest.mkdir(exist_ok=True)
                image=dest/"edited.png";Image.new("RGB",(180,240),"#575757").save(image)
                return image
            with patch("videoengine.first_frame_editor.edit",side_effect=render) as make, \
                    patch.object(reflection,"review",side_effect=[{"state":"unresolved"},{"state":"optically_consistent"}]) as check:
                req={"surface":"window"}
                result=reflection.edit(source,"保留本人和窗上的倒影。",folder,lambda _:None,req)
                self.assertEqual(result.parent.name,"glass-attempt-02")
                self.assertEqual(reflection.edit(source,"保留本人和窗上的倒影。",folder,lambda _:None,req),result)
                self.assertEqual(make.call_count,2);self.assertEqual(check.call_count,2)
                rows=json.loads((folder/"reflection-checks.json").read_bytes())
                self.assertEqual([r["accepted"] for r in rows],[False,True])


if __name__=="__main__":
    unittest.main()
