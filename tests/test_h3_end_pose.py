"""Only version-bound, matching scene/framing references may constrain a shot's end."""
import unittest
from unittest.mock import patch

from videoengine.app import Workspace


class ConfirmedPose(unittest.TestCase):
    def test_two_related_frames_can_guide_reaction_and_release(self):
        shots = [
            {"setting":"咖啡馆","framing":"中景","confirmed_shot":"她抬眼望向门口，双手不碰杯。"},
            {"setting":"咖啡馆","framing":"中景","confirmed_shot":"她提起红杯，放回原位并松手。"},
        ]
        bindings = {str(i):{"shot":i,"version":1,"image":{"id":str(i),"sha256":str(i)*64}} for i in (1,2)}
        edited = dict(bindings["1"],source=bindings["2"])
        with patch("videoengine.app.frames.versions",return_value=[edited,bindings["2"]]):
            self.assertEqual(Workspace.confirmed_end_pose(None,"p",1,shots,bindings),(bindings["2"],"reaction"))
            self.assertEqual(Workspace.confirmed_end_pose(None,"p",2,shots,bindings),(bindings["1"],"released_prop"))
            shots[0]["framing"]="全景"
            self.assertIsNone(Workspace.confirmed_end_pose(None,"p",2,shots,bindings))
            shots[0]["framing"]="中景"
            edited["source"] = dict(bindings["2"],image={"id":"previous","sha256":"0"*64})
            self.assertIsNone(Workspace.confirmed_end_pose(None,"p",1,shots,bindings))
