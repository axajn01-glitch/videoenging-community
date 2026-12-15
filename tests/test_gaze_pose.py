"""The same-frame head and chair continuity regressions observed in the 8 GB run."""
from pathlib import Path
import hashlib
import json
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
from PIL import Image
from videoengine import gaze_pose,storyboard_frames,first_frame_editor,pose_reference


class GazePose(unittest.TestCase):
    def face(self,nose_x,down=0.,blink=0.):
        xy=np.zeros((478,2),dtype=float)+80.
        xy[33],xy[263]=[50,70],[110,70]
        xy[234],xy[454]=[37,80],[123,80]
        xy[4]=[nose_x,93]
        xy[10],xy[152]=[80,40],[80,132]
        return dict(score=.94,landmarks_xy=xy,blendshapes={
             "eyeLookDownLeft":down,"eyeLookDownRight":down,"eyeBlinkLeft":blink,"eyeBlinkRight":blink})
    def test_direction_requires_agreement_and_respects_reflections_and_downcast_eyes(self):
        img=np.zeros((160,150,3),np.uint8)
        expect=dict(side='left',stage='after_turn')
        self.assertEqual(gaze_pose.inspect(img,[self.face(82)],expect)['state'],'opposite_or_frontal')
        self.assertEqual(gaze_pose.inspect(img,[self.face(56)],expect)['state'],'matched')
        self.assertEqual(gaze_pose.inspect(img,[self.face(56,.70,.5)],expect)['state'],'still_looking_down')
        self.assertEqual(gaze_pose.inspect(img,[self.face(56),self.face(124)],expect)['state'],'unmeasured')
        self.assertEqual(gaze_pose.inspect(img,[self.face(124)],dict(side='right',stage='after_turn'))['state'],'matched')
        self.assertEqual(gaze_pose.inspect(img,[self.face(50)],dict(side='left',stage='before_cue'))['state'],'already_turned')
    def test_paired_poses_have_distinct_single_moments_and_final_wide_is_seated(self):
        shots=[dict(confirmed_shot='全景，她坐在桌旁等待。',setting='房间'),
               dict(confirmed_shot='中景，她低头，门铃响后抬眼转头朝她自己的右侧，也就是画面左边的门，双手不碰茶杯。',setting='房间'),
               dict(confirmed_shot='中景，她拿起杯子，随后放回并松手。',setting='房间'),
               dict(confirmed_shot='全景，她从椅子上站起来，走出画面。',setting='房间')]
        self.assertTrue(storyboard_frames.return_to_seated_wide(shots,4,1))
        self.assertEqual(storyboard_frames.gaze_requirement(shots,3,1),dict(side='left',stage='after_turn'))
        p=storyboard_frames.opening_instruction(shots,3,1,{})
        self.assertIn('鼻尖',p)
        self.assertNotIn('低头',p)
        self.assertNotIn('门铃响后',p)
        a=storyboard_frames.opening_instruction(shots,2,3,{})
        self.assertIn('眼睑微垂',a)
        self.assertNotIn('转约',a)
        shots[3]['setting']='街道'
        self.assertFalse(storyboard_frames.return_to_seated_wide(shots,4,1))
    def test_native_inpaint_never_moves_input_pixels(self):
        yy,xx=np.indices((160,150))
        rgb=np.stack(((xx+yy)%255,(2*xx)%240,(3*yy)%228),axis=-1).astype(np.uint8)
        im=Image.fromarray(rgb)
        with patch.object(gaze_pose.face_pose,"_faces",return_value=[[self.face(82)]]):
            canvas,mask,meta=gaze_pose.layout(im,{'side':'left','stage':'after_turn'})
        np.testing.assert_array_equal(np.asarray(canvas),rgb)
        self.assertEqual(meta["method"],"native_head_inpaint")
        self.assertFalse(meta["transformed_face_pixels"])
        self.assertGreater(np.asarray(mask).max(),200)
    def test_fresh_diffusion_retry_preserves_wrong_candidate_and_resumes(self):
        expect=dict(side='left',stage='before_cue')
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            src=root/'subject.png'
            dest=root/'opening'
            dest.mkdir()
            Image.new("RGB",(48,64),"green").save(src)
            def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
            def edit(ref,text,folder,progress,*,head_pose):
                self.assertEqual(head_pose,expect)
                folder.mkdir(exist_ok=True)
                out=folder/'edited.png'
                Image.new("RGB",(48,64),"red" if folder==dest else "blue").save(out)
                (folder/'receipt.json').write_text(json.dumps(dict(output_sha256=sha(out),source_sha256=sha(ref),
                     seed=len(list(dest.rglob('edited.png'))),attempts=[{'job_id':folder.name}])),'utf8')
                return out
            def native(ref,text,folder,progress,expected):
                self.assertEqual(ref,src)
                folder.mkdir()
                path=folder/'pose.png'
                Image.new("RGB",(48,64),"navy").save(path)
                (folder/"receipt.json").write_text(json.dumps(dict(output_sha256=sha(path),source_sha256=sha(ref),
                     seed=3,prompt_id="native-turn")),'utf8')
                return path
            with patch.object(pose_reference,'natural_turn',side_effect=native) as turn, patch.object(
                    first_frame_editor,'edit',side_effect=edit) as render, patch.object(gaze_pose,'measure',side_effect=[
                 {'expected':expect,'state':'already_turned'},{'expected':expect,'state':'matched'}]):
                path=gaze_pose.edit(src,'target',dest,lambda _:None,expect)
                self.assertEqual(gaze_pose.edit(src,'target',dest,lambda _:None,expect),path)
                self.assertEqual(render.call_count,1)
                self.assertEqual(turn.call_args.args[0],src)
                self.assertTrue(path.parent.name.endswith('02'))
            rows=json.loads((dest/'gaze-checks.json').read_bytes())
            self.assertEqual([r['accepted'] for r in rows],[False,True])
            self.assertNotEqual(rows[0]['job_id'],rows[1]['job_id'])

    def test_after_turn_uses_clean_source_for_native_video_before_image_repaint(self):
        expect=dict(side='right',stage='after_turn')
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); src=root/'source.png'
            Image.new('RGB',(48,64),'orange').save(src)
            dest=root/'prepared'; dest.mkdir()
            def native(ref,text,folder,progress,expected):
                self.assertEqual(ref,src)
                folder.mkdir()
                file=folder/'selected-pose.png';Image.new('RGB',(48,64),'navy').save(file)
                (folder/'receipt.json').write_text(json.dumps({'source_sha256':gaze_pose.digest(src),
                     'output_sha256':gaze_pose.digest(file),'seed':9,'prompt_id':'local-H3-job'}),'utf8')
                return file
            with patch.object(pose_reference,'natural_turn',side_effect=native) as turn, patch.object(
                    first_frame_editor,'edit') as editor, patch.object(gaze_pose,'measure',
                    return_value={'expected':expect,'state':'matched'}):
                image=gaze_pose.edit(src,'one target',dest,lambda _:None,expect)
                self.assertEqual(image,gaze_pose.edit(src,'one target',dest,lambda _:None,expect))
                turn.assert_called_once()
                editor.assert_not_called()
