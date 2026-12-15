import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image,ImageDraw

from videoengine import first_frame_ming, opening_review, storyboard_frames


def landscape():
    rng=np.random.default_rng(12)
    texture=rng.integers(40,220,(17,29,3),dtype=np.uint8)
    return Image.fromarray(texture).resize((192,128), Image.Resampling.BILINEAR)


def pair(tile, horizontal=False, mirror=False):
    w,h=tile.size
    im=Image.new("RGB",(2*w,h) if horizontal else (w,2*h))
    im.paste(tile,(0,0))
    im.paste(tile.transpose(Image.Transpose.FLIP_LEFT_RIGHT) if mirror else tile,(w,0) if horizontal else (0,h))
    return im


class OpeningReview(unittest.TestCase):
    def test_single_photo_includes_grounded_screen_coordinates_and_still_pose(self):
        shots=[dict(setting="室内",framing="全景，镜尾女孩走掉",confirmed_shot="固定全景，她从头到尾安静坐在椅子上，双手留在原位。镜尾她仍然坐着。",title="等待"),
               dict(confirmed_shot="女孩拿起杯子，放回桌上")]
        notes=[dict(content="杯柄朝她自己的左手。从桌子对面看她。")]
        p=storyboard_frames.opening_instruction(shots,1,None,{"character":"短发女孩","prop":"红杯，杯柄朝左手"},notes)
        self.assertIn("画面右侧",p)
        self.assertIn("空的桌面",p)
        self.assertNotIn("镜尾",p)
        self.assertNotIn("从头到尾",p)
        self.assertIn("环境全景照片",p)
        self.assertEqual(storyboard_frames.handle_direction(["杯柄朝她自己的左手"],"")[1],None)

    def test_repeated_panels_both_axes_and_reflected_scene(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/"frame.png"
            tile=landscape()
            for horizontal,axis in [(False,"top_bottom"),(True,"left_right")]:
                for count in (2,3,4):
                    w,h=tile.size
                    montage=Image.new("RGB",(w*count,h) if horizontal else (w,h*count))
                    for index in range(count):
                        montage.paste(tile,(w*index,0) if horizontal else (0,h*index))
                    montage.save(f)
                    self.assertEqual(opening_review.assess(f)["axis"],axis)
                    self.assertEqual(opening_review.assess(f)["panel_count"],count)
            pair(tile,True,True).save(f)
            self.assertFalse(opening_review.assess(f)["rejected"])
            Image.new("RGB",(200,200),"ivory").save(f)
            self.assertFalse(opening_review.assess(f)["rejected"])

    def test_unambiguous_closed_handle_with_two_color_masks(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/"frame.png"
            im=Image.new("RGB",(320,400),"tan")
            d=ImageDraw.Draw(im)
            d.ellipse((163,141,212,184),outline=(190,35,30),width=7)
            d.rectangle((113,123,174,211),fill=(190,35,30))
            for side,expected in [('right',False),('left',True)]:
                im.save(f)
                self.assertEqual(opening_review.assess(f,side,"红杯")["rejected"],expected)
            # With no handle aperture, absence of a measurement must not reject an image.
            d.rectangle((174,140,213,185),fill="tan")
            im.save(f)
            self.assertFalse(opening_review.assess(f,"left","红杯")["rejected"])

    def test_rejected_realization_gets_another_seed_and_job_and_resume_reuses_acceptance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            calls=[]
            def render(prompt,folder,progress,*,width,height,seed):
                folder.mkdir(exist_ok=True)
                seed=29 if seed is None else seed
                calls.append(seed)
                picture=pair(landscape()) if len(calls)==1 else Image.new("RGB",(192,256),"sienna")
                file=folder/"first-frame.png"
                picture.save(file)
                (folder/"receipt.json").write_text(json.dumps(dict(seed=seed,prompt=prompt,width=width,height=height,
                    sha256=hashlib.sha256(file.read_bytes()).hexdigest(),prompt_id=str(len(calls)))),encoding="utf8")
                return file
            with patch.object(first_frame_ming,"generate",side_effect=render):
                opts={"width":192,"height":256}
                path=first_frame_ming.scene_reference("一张照片",root,lambda _:None,**opts)
                self.assertEqual(first_frame_ming.scene_reference("一张照片",root,lambda _:None,**opts),path)
            self.assertEqual(len(set(calls)),2)
            rows=json.loads((root/"reference-checks.json").read_bytes())
            self.assertEqual([r['accepted'] for r in rows],[False,True])
            self.assertNotEqual(rows[0]['prompt_id'],rows[1]['prompt_id'])
            self.assertTrue(all((root/r['file']).is_file() for r in rows))
