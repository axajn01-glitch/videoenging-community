"""Offline handoff tests. No application install, generator or external service."""
import asyncio
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from aiohttp import web
from PIL import Image
from test_workspace import _FileClient
from videoengine import app, editing, handoff, media
from videoengine.recovery import digest


class HandoffChecks(unittest.TestCase):
    def test_hard_boundaries(self):
        track = dict(in_frame=4, out_frame_exclusive=84, source_frames=96, terminal_blend={"first_excluded_frame":90})
        self.assertEqual(handoff._window(track), (4,83,89))
        for pos in (0,3,90,96,False,4.0):
            with self.assertRaises(ValueError):
                handoff._decode(None,track,pos)
        for extra in (dict(prop_match=True), dict(horizontal_flip=True), dict(terminal_blend={"first_excluded_frame":83})):
            with self.assertRaises(ValueError):
                handoff._window(dict(track,**extra))

    def test_stale_propagates_no_further_than_independent(self):
        track = dict(in_frame=4, out_frame_exclusive=84, fps="16",source_sha256="original")
        source = dict(track, left=1,right=2,mode="continuous",previous_asset="before",right_in=4)
        film = dict(shots=[dict(video={"id":"before"}),dict(handoff=source),
                           dict(handoff=dict(track,left=2,right=3,mode="inherit",previous_asset="second")),
                           dict(handoff={"mode":"independent"})],cuts=[track]*4)
        film["shots"][1]["video"] = {"id":"second"}
        self.assertFalse(handoff._recheck(film,1,source))
        for replacement in (dict(source_sha256="other"),dict(in_frame=8),dict(out_frame_exclusive=88)):
            film["cuts"][0]=dict(track,**replacement)
            self.assertTrue(handoff._recheck(film,1,source))
        detail=dict(owner="u",id="p",messages=[])
        ws=SimpleNamespace(continuity_board=lambda *args:({}, "board",film,4))
        handoff.describe(ws,None,None,detail)
        self.assertEqual([bool(row["review"]) for row in detail["handoffs"].values()],[True,True,False])
        self.assertEqual([v["shot"] for v in handoff.downstream(detail["handoffs"],1)],[2,3])


    def test_ordinary_pickup_checks_its_source_but_stops_at_an_independent_opening(self):
        # Same project, first two links require their preceding visible frame.
        # A changed shot 1 must not poison an independent fourth opening.
        tracks=[dict(in_frame=4,out_frame_exclusive=84,fps="16",source_sha256=str(i)) for i in range(1,6)]
        shots=[dict(index=i,video=dict(id=f"a{i}",sha256=str(i))) for i in range(1,6)]
        bindings={}
        for left,mode in ((1,"continuous"),(2,"inherit"),(4,"continuous")):
            shots[left]["handoff"]=dict(tracks[left-1],mode=mode,left=left,right=left+1,
                project="p",previous_asset=f"a{left}",frame_index=83,right_in=4,selected_sha256=f"png{left}")
            bindings[str(left+1)]=dict(kind="handoff",shot=left+1,image={"sha256":f"png{left}"})
        film=dict(job="v",shots=shots,cuts=tracks)
        sql=Mock()
        def ready(*indices):
            sql.execute.return_value.fetchall.return_value=[(json.dumps(film),)]
            snap=dict(source_job="v",pickup_indices=list(indices),selected_frames=bindings)
            handoff.derive(snap)
            handoff.guard_pickup(sql,"p",snap)
            return snap
        kept=ready(2)
        self.assertNotIn("handoff_actions",kept)
        self.assertNotIn("handoff",bindings["2"])
        self.assertEqual(set(kept["kept_handoffs"]),{"2"})
        item=dict(first_frame=dict(sha256="next"))
        handoff.record(kept,2,item,False)
        handoff.verify_edit(kept,dict(shots=[tracks[0],dict(tracks[1],in_frame=7)]),[{},item])
        self.assertEqual(item["handoff"]["right_in"],7)
        handoff.derive(kept)
        self.assertNotIn("kept_handoffs",kept)
        with self.assertRaises(web.HTTPConflict):
            ready(1,3)  # pickup of upstream and dependent in one stale batch
        tracks[0]["out_frame_exclusive"] += 4
        for targets in ((2,), (3,), (3,5)):
            with self.subTest(targets=targets), self.assertRaises(web.HTTPConflict):
                ready(*targets)
        self.assertEqual(set(ready(5)["kept_handoffs"]),{"5"})
        self.assertNotIn("kept_handoffs",ready(1))
        bindings["2"]=dict(kind="candidate",shot=2,image=dict(sha256="manual"))
        self.assertNotIn("kept_handoffs",ready(2))

    def test_pickup_never_guesses_missing_records_or_makes_legacy_source_mandatory(self):
        db=Mock()
        old={"source_job":"legacy","pickup_indices":[2],"selected_frames":{"2":{"kind":"candidate"}}}
        handoff.guard_pickup(db,"p",old)
        db.execute.assert_not_called()
        snap={"source_job":"v","pickup_indices":[2],"selected_frames":{"2":{"kind":"handoff"}}}
        for records in ([], [('{}',),('{}',)], [('{"shots":[{},{}]}',)]):
            db.execute.return_value.fetchall.return_value=records
            with self.assertRaises(web.HTTPConflict):
                handoff.guard_pickup(db,"p",snap)
        db.execute.assert_called_with(unittest.mock.ANY, ("p","v"))

    def test_automatic_guard_and_original_opening(self):
        origin=dict(setting="车厢",confirmed_shot="坐着")
        for target in (dict(origin,setting="车站"),dict(origin,camera="反打"),dict(origin,confirmed_shot="闪回")):
            self.assertEqual(handoff._rule(origin,target,None,None,False)[0],"independent")
        self.assertEqual(handoff._rule(origin,origin,None,None,True)[0],"independent")
        self.assertIn("向右",media._motion_text(dict(action="走。",handoff_motion="向右")))

    def test_retake_never_replays_previous_authorization(self):
        snapshot=dict(handoff_actions={"1":{"mode":"continuous"}},selected_frames={
            "2":dict(kind="handoff",handoff={"old":1},cut_frame=True,image={"id":"kept"})})
        handoff.derive(snapshot)
        self.assertNotIn("handoff_actions",snapshot)
        self.assertEqual(snapshot["selected_frames"]["2"]["image"],{"id":"kept"})
        self.assertNotIn("cut_frame",snapshot["selected_frames"]["2"])

    def test_suggestion_and_trim_use_displayed_frames_not_hidden_handles(self):
        import numpy as np
        # The unshown frame is the sharpest in the range. Its texture and
        # movement must not contribute to visible-frame recommendations.
        order = [4, 5, 7, 8, 9, 10, 12]
        track = dict(in_frame=4, out_frame_exclusive=13, source_frames=16, speed=9/7, frame_map=order)
        pattern = np.random.default_rng(570).integers(45, 175, (96,160), dtype=np.uint8)
        frames = [Image.fromarray(np.roll(pattern, order.index(i)*2, 1)).convert("RGB")
                  if i in order else Image.new("RGB", (160,96)) for i in range(4,13)]
        with patch("videoengine.visual_match._frames",return_value=frames) as decode:
            note = handoff._suggest(None,track)
        decode.assert_called_once_with(None,4,13)
        self.assertEqual(note["sampled_source_frames"],order)
        self.assertEqual(note["candidate"],12)
        self.assertEqual(note["motion"]["direction"],"右")
        self.assertEqual(note["motion"]["per_frame"],2)
        self.assertIsNone(handoff._display_offset(track,11))
        self.assertEqual(handoff._display_offset(track,9),-2)
        self.assertEqual(handoff._display_offset(track,12),0)
        self.assertEqual(handoff._display_offset(track,14),2)
        with self.assertRaises(ValueError):
            handoff._window(dict(track,frame_map=order[:-1]))

    def test_transient_eye_region_change_is_advisory_and_needs_a_stable_face(self):
        import numpy as np
        array = np.random.default_rng(9).integers(40,200,(96,128),dtype=np.uint8)
        neutral = Image.fromarray(array).convert("RGB")
        def inspect(last, box=(40,30,88,54)):
            with patch("videoengine.visual_match._frames",return_value=[neutral]*6+[last]), \
                    patch("videoengine.editing._eye_region",return_value=box):
                return handoff._suggest(None,dict(in_frame=0,out_frame_exclusive=7,source_frames=8))
        eyes = array.copy()
        eyes[40:48,45:60] = 110
        eyes[40:48,68:83] = 110
        changed = Image.fromarray(eyes).convert("RGB")
        advice = inspect(changed)
        self.assertEqual(advice["eye_region_changes"],[6])
        self.assertEqual(advice["candidate"],5)
        self.assertIn("可能",advice["candidate_reason"])
        self.assertIsNone(advice["motion"])
        self.assertEqual(inspect(neutral)["eye_region_changes"],[])
        self.assertEqual(inspect(changed,None)["eye_region_changes"],[])
        self.assertEqual(inspect(Image.fromarray(np.roll(array,2,axis=1)).convert("RGB"))["eye_region_changes"],[])

    def test_no_fake_detail_in_flat_frame(self):
        with patch("videoengine.visual_match._frames",return_value=[Image.new("RGB",(32,24))]*7):
            note=handoff._suggest(None,dict(in_frame=4,out_frame_exclusive=84,source_frames=96))
            self.assertIsNone(note["candidate"])
            self.assertIsNone(note["motion"])


    def test_advice_needs_evidence_through_the_final_frame(self):
        import numpy as np
        rng = np.random.default_rng(1217)
        texture = rng.integers(30, 220, (96, 160), dtype=np.uint8)
        def frame(x):
            return Image.fromarray(np.roll(texture, x, axis=1)).convert("RGB")
        def inspect(seq):
            with patch("videoengine.visual_match._frames",return_value=seq):
                return handoff._suggest(None,dict(in_frame=4,out_frame_exclusive=84,source_frames=96))
        moved = [frame(i*2) for i in range(7)]
        for name, seq, expected in (
            ("right", moved, "右"),
            ("left", list(reversed(moved)), "左"),
            ("static", [frame(0)]*7, None),
            ("stopped", moved[:-1]+[moved[-2]], None),
            ("reversed", moved[:-1]+[moved[-3]], None),
            ("fully covered", moved[:-1]+[Image.new("RGB",(160,96))], None),
            ("new scene", moved[:-1]+[Image.fromarray(rng.integers(30, 220, (96, 160), dtype=np.uint8))], None),
            ("striped cover", moved[:-1]+[Image.fromarray((np.indices((96,160)).sum(0)%4 < 2).astype(np.uint8)*255)], None),
        ):
            with self.subTest(name=name):
                note = inspect(seq)
                self.assertEqual((note["motion"] or {}).get("direction"), expected)
                self.assertEqual(bool(note["hint"]),bool(expected))
                if expected:
                    self.assertEqual(note["motion"]["per_frame"],2)
                if name in ("fully covered","new scene","striped cover"):
                    self.assertIsNone(note["candidate"])
                elif name in ("static","right","left"):
                    self.assertEqual(note["candidate"],83)

    def test_advice_compares_only_matching_visible_frames_and_prefers_the_nearest_clear_one(self):
        from PIL import ImageFilter
        import numpy as np
        # A stable scene with edges and a short defocus at the cut.
        grid=np.indices((96,160)).sum(0)
        clear=Image.fromarray(np.where(grid%26<13,190,50).astype(np.uint8)).convert("RGB")
        soft=clear.filter(ImageFilter.GaussianBlur(1.5))
        with patch("videoengine.visual_match._frames",return_value=[clear]*6+[soft]):
            note=handoff._suggest(None,dict(in_frame=4,out_frame_exclusive=84,source_frames=96))
        self.assertEqual(note["candidate"],82)
        self.assertGreater(note["best_score"],note["default_score"])
        self.assertIsNone(note["motion"])
        self.assertTrue(note["candidate_reason"])

    def test_abrupt_foreground_change_does_not_win_by_sharp_edges(self):
        import numpy as np
        pattern = np.full((96,160),80,dtype=np.uint8)
        pattern[10:86,40:120] = 215
        scene = Image.fromarray(pattern).convert("RGB")
        pattern[24:68,50:110] = (np.indices((44,60)).sum(0)%4 < 2).astype(np.uint8)*255
        foreground = Image.fromarray(pattern).convert("RGB")
        with patch("videoengine.visual_match._frames", return_value=[scene]*6+[foreground]):
            note = handoff._suggest(None,dict(in_frame=0,out_frame_exclusive=7,source_frames=10))
        self.assertIsNone(note["candidate"])
        self.assertIsNone(note["motion"])
        self.assertEqual(note["hint"],"")

    def test_non_default_reference_is_not_continuous(self):
        with TemporaryDirectory() as tmp:
            track=dict(in_frame=4,out_frame_exclusive=84,source_frames=96)
            with self.assertRaisesRegex(ValueError,"剪出点"):
                handoff._stage(None,track,"continuous",84,Path(tmp),{})


class DraftRoute(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ws=app.Workspace(Path(folder.name)/"workspace")
        self.client=_FileClient(self.ws.application())
        self.h={"Origin":self.client.origin,"X-VE-Profile":"default"}
        r=await self.client.post("/api/terms",headers=self.h,json=dict(profile="default",version=self.ws.terms.version,
                                                                    accept=True,territory="allowed",rights=True))
        self.assertEqual(r.status,200)
        r=await self.client.post("/api/projects",headers=self.h)
        self.pid=(await r.json())["id"]
        self.url="/api/projects/"+self.pid
        self.shots=["抬手。","举杯。"]
        with self.ws.db() as db:
            db.execute("UPDATE projects SET status='awaiting',outline='片段',shots=? WHERE id=?",(app.encode(self.shots),self.pid))
            app.note(db,self.pid,"assistant","分镜","proposal",dict(shots=self.shots))
        self.data=dict((await self.detail())["continuity"],left=1,right=2,mode="continuous",action="inspect")
        self.data.pop("pairs",None)

    async def detail(self):
        return await (await self.client.get(self.url,headers=self.h)).json()

    async def post(self,status=200,**extra):
        r=await self.client.post(self.url+"/handoff",headers=self.h,json=dict(self.data,**extra))
        self.assertEqual(r.status,status,await r.read())
        if status==200:return await r.json()

    async def test_save_without_submission_and_board_revision(self):
        self.assertTrue((await self.post())["waiting"])
        await self.post(409,action="retake",confirm=True)
        await self.post(400,right=1)
        await self.post(409,frame=0)
        await self.post(400,path="untrusted")
        r=await self.post(action="save")
        self.assertFalse(r["queued"])
        await self.post(409,action="save")
        with self.ws.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM jobs").fetchone())
            row=db.execute("SELECT * FROM projects").fetchone()
            snap=dict(video_model="auto")
            handoff.attach(self.ws,db,row,snap)
            self.assertEqual(snap["handoff_actions"]["1"]["mode"],"continuous")
            with self.assertRaises(web.HTTPConflict):
                handoff.attach(self.ws,db,row,dict(video_model="wan"))
            app.note(db,self.pid,"assistant","新分镜","proposal",dict(shots=self.shots))
            snap={}
            handoff.attach(self.ws,db,row,snap)
            self.assertFalse(snap)

    async def test_profile_switch_and_stale_token(self):
        self.h["X-VE-Profile"]="other"
        await self.post(409)
        self.h["X-VE-Profile"]="default"
        self.ws._director_epoch="changed"
        await self.post(409,action="save")

    async def test_confirmation_routes_saved_intent_only_once(self):
        await self.post(action="save",hint="保持向右")
        with patch.object(self.ws,"produce") as produce,patch.object(app.ve_params,"selected_model",return_value="h3"):
            data=dict(text="确认制作",request_id=app.uid())
            for _ in range(2):
                r=await self.client.post(self.url+"/messages",headers=self.h,json=data)
                self.assertIn(r.status,(200,202))
            await asyncio.sleep(0)
            produce.assert_called_once()
            self.assertEqual(produce.call_args.args[2]["handoff_actions"]["1"]["hint"],"保持向右")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"local FFmpeg required")
class PixelBinding(unittest.TestCase):
    def test_pick_resume_and_tamper(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=root/"source.mp4"
            editing._ffmpeg("-f","lavfi","-i","testsrc2=size=128x96:rate=16:duration=6",
                            "-c:v","libx264","-pix_fmt","yuv420p","-threads","1",str(path))
            track=dict(in_frame=4,out_frame_exclusive=84,source_frames=96,size=[128,96],fps="16",source_sha256=digest(path))
            dest=root/"link"
            intent=dict(mode="continuous",left=1,right=2)
            file,proof=handoff._stage(path,track,"continuous",83,dest,intent)
            self.assertEqual(digest(file),proof["selected_sha256"])
            self.assertEqual(proof["frame_index"],83)
            self.assertEqual(handoff._stage(path,track,"continuous",83,dest,intent),(file,proof))
            frames=[{},{"handoff":proof}]
            snap=dict(handoff_actions={"1":intent})
            handoff.verify_edit(snap,dict(shots=[track,track]),frames)
            with self.assertRaises(ValueError):
                handoff.verify_edit(snap,dict(shots=[dict(track,in_frame=5),track]),frames)
            file.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                handoff._stage(path,track,"continuous",83,dest,intent)
            selected,info=handoff._stage(path,track,"inherit",87,root/"inherit",dict(intent,mode="inherit"))
            self.assertEqual(info["mode"],"inherit")
            with Image.open(selected) as im:
                self.assertLess(im.width,128)
                self.assertEqual(im.width*96,im.height*128)
