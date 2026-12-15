"""Regression fixtures for the related stills and approved edit chain used at a cut."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from videoengine import edit_guides, first_frame_editor, h3, media, storyboard_frames
from videoengine.app import Workspace


class StoryboardFrames(unittest.TestCase):
    def test_anchor_order_uses_same_setup_and_starts_new_location(self):
        shots = [
            dict(setting="大厅", framing="全景", confirmed_shot="大厅全景，看清人物的位置。"),
            dict(setting="大厅", framing="中近景", confirmed_shot="铃响后她转头看向门口，双手不碰包。"),
            dict(setting="大厅", framing="中景", confirmed_shot="她拿起包，放回原处并松手。"),
            dict(setting="大厅", framing="全景", confirmed_shot="全景，她站起。"),
            dict(setting="街上", framing="中景", confirmed_shot="车驶过街口。"),
        ]
        result = list(storyboard_frames.preparation_order(shots, {}))
        self.assertEqual(result, [(1,None), (3,1), (2,3), (4,1), (5,None)])
        self.assertEqual(list(storyboard_frames.preparation_order(shots, {"1":{}, "3":{}})),
                         [(2,3), (4,1), (5,None)])
        self.assertIn("推近", storyboard_frames.opening_instruction(shots, 3, 1, {}))
        self.assertIn("提示之前", storyboard_frames.opening_instruction(shots, 2, 3, {}))

    def test_related_medium_and_medium_close_pose_reaches_real_geometry_check(self):
        shots = [dict(setting="车站", framing="中近景", confirmed_shot="她抬眼望向门口，双手不碰包。"),
                 dict(setting="车站", framing="中景", confirmed_shot="她拿起包，放回并松手。")]
        frames = {str(i): {"shot":i, "version":1,"image":{"id":str(i),"sha256":str(i)*64}} for i in (1,2)}
        edited = dict(frames["1"], source=frames["2"])
        with patch("videoengine.app.frames.versions", return_value=[edited, frames["2"]]):
            self.assertEqual(Workspace.confirmed_end_pose(None,"project",1,shots,frames), (frames["2"],"reaction"))
            self.assertEqual(Workspace.confirmed_end_pose(None,"project",2,shots,frames), (frames["1"],"released_prop"))

    def test_derived_lighting_change_uses_next_opening_for_match_cut(self):
        shots = [dict(setting="列车", framing="wide shot", confirmed_shot="窗外亮起，她转向窗外。"),
                 dict(setting="列车", framing="中景", confirmed_shot="保持看窗外的姿势，轻轻笑。")]
        frames = {str(i): {"shot":i, "version":1,"image":{"id":str(i),"sha256":str(i)*64}} for i in (1,2)}
        with patch("videoengine.app.frames.versions", return_value=[frames["1"],dict(frames["2"],source=frames["1"])]):
            self.assertEqual(Workspace.confirmed_end_pose(None,'p',1,shots,frames),(frames["2"],'match_cut'))
            shots[1]["setting"]="街边"
            self.assertIsNone(Workspace.confirmed_end_pose(None,'p',1,shots,frames))

    def test_current_edit_reaches_h3_prompt_verbatim(self):
        with tempfile.TemporaryDirectory() as temp:
            src=Path(temp)/"edited.png"
            (src.parent/"receipt.json").write_text(json.dumps({"model": first_frame_editor.MODEL, "prompt": "old door edit",
                  "instruction":"close the old door", "output_sha256": "abc"}),encoding="utf8")
            prompt,record=first_frame_editor._expand_instruction(src,"abc","推近到近景，头部和黄色衣领入镜。")
            self.assertIn("推近到近景，头部和黄色衣领入镜。",prompt)
            self.assertNotIn("door",prompt)
            self.assertEqual(record["bound_source_sha256"],"abc")
            self.assertEqual(record["current_instruction"],"推近到近景，头部和黄色衣领入镜。")

    def test_push_in_latent_reframes_original_pixels_even_after_another_edit(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/"source.png"
            rgb=np.zeros((320,240,3),dtype=np.uint8)
            rgb[:,:,0]=np.arange(240,dtype=np.uint8)
            Image.fromarray(rgb).save(p)
            canvas,mask,note=edit_guides.layout(p,"从参考图推近到人物的中景",240,320)
            l,t,r,b=note["crop_xyxy"]
            self.assertLess(r-l,240)
            self.assertTrue(np.asarray(canvas)[150,0,0] > 0)
            self.assertGreater(mask.getpixel((0,0)),0)
            graph=first_frame_editor.edit_graph("selected.png","test",2,240,320)
            edit_guides.condition(graph,"crop.png","mask.png")
            self.assertEqual(graph["5"]["inputs"]["image"],"selected.png")
            self.assertEqual(graph["10"]["inputs"]["image"],"crop.png")
            self.assertEqual(graph["8"]["inputs"]["latent_image"],["14",0])

    def test_end_pose_tolerates_handle_exposure_but_rejects_a_moved_prop(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def picture(name, handle, shift):
                # Diagonal background and a fixed table give spatial information
                # independent from the changing saturation of the handle paint.
                y, x = np.indices((640, 480))
                gray = np.uint8((x // 12 + y // 8) % 7 * 8 + 98)
                im = Image.fromarray(gray).convert("RGB")
                draw = ImageDraw.Draw(im)
                draw.rectangle((0, 310, 480, 640), fill=(150, 141, 120))
                draw.ellipse((242+shift, 349, 332+shift, 416), outline=handle, width=10)
                draw.rectangle((166+shift, 330, 266+shift, 463), fill=(195, 35, 31))
                path = root / (name + ".png")
                im.save(path)
                return path
            initial = picture("initial", (167, 106, 106), 0)
            for label, shift, expected in (("matched", 0, True), ("displaced", 32, False)):
                target = picture(label, (195, 35, 31), shift)
                dest = root / label
                dest.mkdir()
                shot = {"reaction_end_frame":{"image":{"sha256":media._sha(target)}},
                        "end_pose_role":"reaction","references":{"prop":"red cup"},
                        "confirmed_shot":"她转头，双手不碰杯。","sound_cues":[{"kind":"bell","at_seconds":.5}]}
                record = {"seed": 1}
                graph = h3.graph("test","start.png",1,480,640,141)
                with patch.object(media, "_upload_image", return_value={"load_image":"end.png"}):
                    media._settled_pose(None,graph,shot,target,dest,initial,record,False,lambda _:None,120,None)
                alignment = record["reaction_end_reference"]
                self.assertEqual(alignment["applied"], expected)
                if expected:
                    self.assertGreater(alignment["object_alignment"]["soft_mask_iou"], .85)
                    self.assertEqual(graph["8"]["inputs"]["last_frame"], ["70",0])
