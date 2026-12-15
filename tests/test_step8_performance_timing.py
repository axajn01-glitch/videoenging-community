import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json

from PIL import Image

from videoengine.performance_timing import timing, apply, response_image, expression_inputs
from videoengine.recovery import digest
from videoengine.planner import _check_translation

class Performance(unittest.TestCase):
    def test_expression_editor_can_share_the_renderers_device_reservation(self):
        from concurrent.futures import ThreadPoolExecutor
        from videoengine import media

        with ThreadPoolExecutor(max_workers=1) as other:
            with media.GPU_LOCK:
                self.assertTrue(media.GPU_LOCK.acquire(timeout=.2))
                try:
                    self.assertFalse(other.submit(media.GPU_LOCK.acquire, False).result(timeout=2))
                finally:
                    media.GPU_LOCK.release()

    def test_leading_pause_parse(self):
        data=timing({'retake_instruction':'她看着窗外停一秒，再轻轻抿嘴微笑，不露齿。其他镜头用原版。','duration_seconds':5})
        self.assertEqual(data['seconds'],1)
        self.assertEqual(data['action'],'轻轻抿嘴微笑，不露齿')
        self.assertEqual(timing({'confirmed_shot':'在原位等半秒后再转头向左看。'})['seconds'],.5)
        for text in ['把杯子拿起来停一秒，再抬眼。','她的手在杯柄之前停一下，再抓住杯柄。','她微笑了一秒，再闭眼。','她坐在窗边等车。','停五秒再闭眼。']:
            self.assertIsNone(timing({'retake_instruction':text,'duration_seconds':5}),text)

    def test_explicit_timing_is_in_the_actual_workflow(self):
        cue=timing({'retake_instruction':'向窗外看，停1.5秒，再轻轻闭上眼睛。','duration_seconds':5})
        g={'8':{'inputs':{'length':141,'prompt':'She closes her eyes.','first_frame':['17',0]}},'9':{'inputs':{'conditioning':['8',0]}}}
        report=apply(g,cue,{'load_image':'actual-endpoint.png','sha256':'abc'})
        self.assertEqual(report['hold_until_native_frame'],36)
        self.assertEqual(g['86']['inputs']['frame_idx'],36)
        self.assertEqual(g['86']['inputs']['image'],['17',0])
        self.assertEqual(g['87']['inputs']['positive'],['86',0])
        self.assertEqual(g['85']['inputs']['image'],'actual-endpoint.png')
        self.assertEqual(g['8']['inputs']['last_frame'],['85',0])
        self.assertEqual(g['9']['inputs']['conditioning'],['87',0])
        self.assertGreater(g['87']['inputs']['frame_idx'],36)
        self.assertLess(g['87']['inputs']['frame_idx'],120)
        short=deepcopy(g); short['8']['inputs']['length']=22
        self.assertIsNone(apply(short,cue,{'load_image':'n.png'}))

    def test_closed_lip_is_not_biting(self):
        self.assertTrue(_check_translation('她抿嘴微笑，不露齿。','She bites her lip and smiles.'))
        self.assertFalse(_check_translation('她抿嘴微笑，不露齿。','She gives a subtle closed-mouth smile.'))
        self.assertFalse(_check_translation('她用力咬住下唇。','She bites her lower lip.'))

    def test_closed_smile_replaces_stale_opening_only_and_restores_both_bindings(self):
        cue = timing({"retake_instruction":"她先平静地停顿一下，再轻轻闭嘴微笑。"})
        self.assertEqual(cue["seconds"], 1)
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            original = folder/"selected.png"
            Image.new("RGB",(32,40),"white").save(original)
            selected_hash = digest(original)
            (folder/"response-pose-review.json").write_text(json.dumps({"mode":"opening_anchor_only"}))
            def prepare(frame,prior,dest):
                opening, response = dest/"performance-opening.png", dest/"response-pose.png"
                Image.new("RGB",(32,40),"pink").save(opening)
                Image.new("RGB",(32,40),"red").save(response)
                return opening,response,dict(method="test",opening_sha256=digest(opening),endpoint_sha256=digest(response))
            with patch("videoengine.face_pose.timed_smile_pair",side_effect=prepare) as prepare_pair:
                opening,end,record = expression_inputs(original,cue,folder,lambda _:None)
                self.assertEqual(expression_inputs(original,cue,folder,lambda _:None),(opening,end,record))
                prepare_pair.assert_called_once()
            self.assertEqual(digest(original),selected_hash)
            self.assertEqual(record["request"]["opening_sha256"],selected_hash)
            self.assertNotEqual(record["opening_sha256"], selected_hash)
            graph={"8":{"inputs":{"length":141,"first_frame":["17",0],"prompt":""}},
                   "17":{"inputs":{"image":opening.name}},"9":{"inputs":{"conditioning":["8",0]}}}
            apply(graph,cue,{"load_image":end.name})
            self.assertEqual(graph["17"]["inputs"]["image"], opening.name)
            self.assertEqual(graph["86"]["inputs"]["image"], ["17",0])
            self.assertEqual(graph["85"]["inputs"]["image"], end.name)
            self.assertEqual(graph["87"]["inputs"]["image"], ["85",0])

    def test_unreadable_opening_cannot_anchor_a_timed_closed_smile(self):
        cue = timing({"retake_instruction":"停一秒再闭嘴微笑。"})
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            image=folder/"opening.png"
            Image.new("RGB",(32,40),"gray").save(image)
            with patch("videoengine.face_pose.timed_smile_pair",return_value=None):
                with self.assertRaisesRegex(ValueError,"中性闭唇"):
                    expression_inputs(image,cue,folder,lambda _:None)
            self.assertEqual(json.loads((folder/"response-pose-review.json").read_bytes())["mode"],
                             "visible_expression_not_resolved")

    def test_continuous_smile_starts_after_hold_and_persists_through_native_tail(self):
        import av
        import hashlib
        import numpy as np
        from videoengine import face_pose
        from videoengine.performance_timing import continuous_smile
        from test_face_pose import fixture
        rgb,face=fixture(0)
        xy=face["landmarks_xy"]
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            first,end=folder/"opening.png",folder/"smile.png"
            Image.fromarray(rgb).save(first)
            changed=face_pose._lift_corners(rgb,xy)[0]
            Image.fromarray(changed).save(end)
            pose=dict(method="closed_reference_corner_lift",opening_sha256=digest(first),
                      endpoint_sha256=digest(end),source_frame=None,input_file=first.name,
                      source_rgb_sha256=hashlib.sha256(rgb.tobytes()).hexdigest(),
                      source_landmarks_xy=xy.tolist(),request={"prior_take_sha256":None})
            with patch.object(face_pose,"_faces",return_value=[[face]]):
                control=continuous_smile(first,end,pose,None,folder/"control.mp4",56,
                                         {"seconds":1,"duration_seconds":2})
            with av.open(str(folder/control["file"])) as clip:
                frames=[f.to_ndarray(format="rgb24") for f in clip.decode(video=0)]
            self.assertEqual(len(frames),56)
            self.assertEqual(control["first_change_frame"],25)
            self.assertTrue(all(np.array_equal(frame,rgb) for frame in frames[:25]))
            self.assertFalse(np.array_equal(frames[31],rgb))
            self.assertFalse(np.array_equal(frames[31],changed))
            self.assertTrue(all(np.array_equal(frame,changed) for frame in frames[38:]))

    def test_open_or_uncertain_endpoint_never_conditions_the_sampler(self):
        cue=timing({'retake_instruction':'停一秒，再抿嘴微笑，不露齿。','duration_seconds':5})
        for state in ('open','unknown'):
            with self.subTest(state=state), TemporaryDirectory() as tmp:
                folder=Path(tmp); frame=folder/'opening.png'
                Image.new('RGB',(32,32),'gray').save(frame)
                with patch('videoengine.face_pose.closed_smile_guide',return_value=None), \
                     patch('videoengine.first_frame_editor.edit',return_value=frame), \
                     patch('videoengine.face_pose.measure',return_value={'state':state}):
                    end=response_image(frame,cue,folder,lambda _:None)
                self.assertIsNone(end)
                self.assertEqual(json.loads((folder/'response-pose-review.json').read_bytes())['mode'],'opening_anchor_only')
                graph={'8':{'inputs':{'length':141,'prompt':'Face relaxes.'}},'9':{'inputs':{'conditioning':['8',0]}}}
                record=apply(graph,cue,None)
                self.assertEqual(record['hold_until_native_frame'],24)
                self.assertIsNone(record['response_pose_native_frame'])
                self.assertNotIn('last_frame',graph['8']['inputs'])
                self.assertNotIn('85',graph)
