from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from videoengine.cut_continuity import same_camera, _register_tighter, _crop_box, _state_continues, _continuing_crop


class CutContinuity(unittest.TestCase):
    def test_keeps_only_matching_camera_geometry_in_the_same_scene(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "opening.png"
            other = Path(directory) / "new.png"
            rng = np.random.default_rng(284)
            geometry = np.kron(rng.uniform(12, 160, (32, 24)), np.ones((8, 8)))
            Image.fromarray(geometry.astype("uint8")).save(source)
            Image.fromarray((geometry * .7 + 39).astype("uint8")).save(other)
            medium = {"setting": "车厢", "confirmed_shot": "固定中景"}
            self.assertTrue(same_camera(medium, dict(medium), source, other))
            self.assertFalse(same_camera(medium, dict(medium, setting="站台"), source, other))
            self.assertFalse(same_camera(medium, dict(medium, confirmed_shot="全景"), source, other))
            Image.fromarray(np.roll(geometry, 60, axis=0).astype("uint8")).save(other)
            self.assertFalse(same_camera(medium, medium, source, other))

    def test_tighter_crop_must_match_actual_geometry_and_stay_in_the_scene(self):
        with TemporaryDirectory() as folder:
            a=Path(folder)/"wide.png"; b=Path(folder)/"closer.png"
            rng=np.random.default_rng(812)
            picture=Image.fromarray(rng.integers(0,255,(64,48,3),dtype=np.uint8)).resize(
                (480,640),Image.Resampling.BILINEAR)
            picture.save(a)
            picture.crop((80,132,374,524)).resize(picture.size,Image.Resampling.LANCZOS).save(b)
            wide=dict(setting="工作室",framing="wide shot",confirmed_shot="推开窗，室内亮起来。")
            closer=dict(setting="工作室",framing="medium shot",confirmed_shot="她望向阳光下的街上。")
            fit=_register_tighter(wide,closer,a,b)
            self.assertIsNotNone(fit)
            self.assertGreater(fit["score"],.7)
            box=_crop_box(picture,fit,[])
            self.assertLess(max(abs(x-y) for x,y in zip(box,(80,132,374,524))),10)
            self.assertIsNone(_register_tighter(wide,dict(closer,setting="屋顶"),a,b))
            self.assertIsNone(_register_tighter(wide,dict(closer,confirmed_shot="闪回到刚才的工作室。"),a,b))
            self.assertIsNone(_register_tighter(wide,dict(closer,camera="reverse angle"),a,b))
            self.assertIsNone(_register_tighter(closer,wide,b,a))
            Image.fromarray(rng.integers(0,255,(64,48,3),dtype=np.uint8)).resize((480,640)).save(b)
            self.assertIsNone(_register_tighter(wide,closer,a,b))

    def test_end_frame_crop_leaves_room_for_subject_who_moved(self):
        fit=dict(grid_size=[120,160],grid_xywh=[23,31,73,98])
        image=Image.new("RGB",(480,640))
        face=[272,281,357,390]
        x,y,r,b=_crop_box(image,fit,[face])
        self.assertGreaterEqual(r,face[2]+70)
        self.assertTrue(x<face[0] and y<face[1] and b>face[3])
        self.assertEqual((r-x)*640,(b-y)*480)

    def test_unregistered_cut_in_only_for_explicit_environmental_continuation(self):
        wide=dict(setting="屋内",framing="wide shot",reference_roles=["character"],end_state="阳光照亮脸庞",
                  confirmed_shot="他拉开窗帘，阳光洒入室内。")
        close=dict(setting="屋内",framing="medium shot",reference_roles=["character"],previous_end_state="阳光照亮脸庞",
                   confirmed_shot="他继续望着阳光，轻轻微笑。")
        self.assertTrue(_state_continues(wide,close))
        for changed in [dict(setting="站外"),dict(framing="全景"),dict(camera="反打"),
                        dict(confirmed_shot="切到另一个人，他继续微笑。"),
                        dict(confirmed_shot="闪回，他继续微笑。"),dict(confirmed_shot="打开抽屉。"),
                        dict(previous_end_state="夜深了"),dict(reference_roles=["prop"])]:
            self.assertFalse(_state_continues(wide,dict(close,**changed)),changed)
        self.assertFalse(_state_continues(dict(wide,confirmed_shot="她坐在桌边等待。"),close))
        image=Image.new("RGB",(480,640))
        self.assertEqual(_continuing_crop(image,wide,close,[]),[0,0,480,640])
        box=_continuing_crop(image,wide,close,[[100,185,178,278]])
        self.assertLess(box[2]-box[0],image.width)
        self.assertEqual((box[2]-box[0])*640,(box[3]-box[1])*480)
        self.assertTrue(box[0]<=100 and box[1]<185 and box[2]>178 and box[3]>278)
