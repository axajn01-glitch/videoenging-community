"""CPU expression measurements use visible lip geometry and local image evidence."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from videoengine import face_pose


def fixture(gap):
    x = np.full((478,2), 100., dtype=float)
    for i, pt in {61:(65,114),291:(115,114),13:(90,114-gap/2),14:(90,114+gap/2),
                  33:(51,70),263:(124,70),4:(90,93),168:(90,65),152:(90,152)}.items():
        x[i] = pt
    for j,i in enumerate(face_pose.LIPS):
        a=np.pi+2*np.pi*j/len(face_pose.LIPS)
        x[i]=[90+25*np.cos(a),114+9*np.sin(a)]
    face={"landmarks_xy":x,"score":.91,"blendshapes":{
        k: .01 for k in ("mouthSmileLeft","mouthSmileRight","mouthPressLeft","mouthPressRight")}}
    rgb=np.full((180,180,3), [171,132,115], dtype=np.uint8)
    rgb[105:124,65:116]=[185,94,86]
    if gap:
        rgb[110:119,70:112]=[86,46,45]
        rgb[112:117,71:110]=[214,193,158]
    else:
        rgb[112:115,67:114]=[83,45,43]
    return rgb,face


class LocalFacialPoseTests(unittest.TestCase):
    def test_local_evidence_uses_the_mouth(self):
        closed, fac = fixture(0)
        # Bright horizontal stripes elsewhere should not look like exposed teeth.
        closed[94:98,:55]=240
        c=face_pose._record(closed,[fac])
        self.assertEqual(c["state"],"closed",c)
        self.assertGreater(c["lip_line_ratio"],.25)
        self.assertTrue(c["trusted"])
        exposed, fac = fixture(14)
        o=face_pose._record(exposed,[fac])
        self.assertEqual(o["state"],"open",o)
        self.assertGreater(o["tooth_band_ratio"],.3)

    def test_occlusion_multi_face_and_unresolved_profile_are_unknown(self):
        rgb,fac=fixture(14)
        for faces in ([],[fac,fac]):
            self.assertEqual(face_pose._record(rgb,faces)["state"],"unknown")
        occluded=np.full_like(rgb,127)
        self.assertEqual(face_pose._record(occluded,[fac])["state"],"unknown")
        fac["landmarks_xy"][4]=[400,90]
        self.assertEqual(face_pose._record(rgb,[fac])["reason"],"extreme_profile")

    def test_candidate_is_validated_and_only_saved_on_a_visible_change(self):
        rgb,fac=fixture(0)
        good=face_pose._record(rgb,[fac])
        clear={**good,"corner_elevation_ratio":good["corner_elevation_ratio"]+.1}
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"guide.png"
            with patch.object(face_pose, "_faces", return_value=[[fac]]), patch.object(face_pose,"measure",return_value=good):
                self.assertIsNone(face_pose.closed_smile_guide(rgb,path))
                self.assertFalse(path.exists())
            with patch.object(face_pose, "_faces", return_value=[[fac]]), patch.object(face_pose,"measure",return_value=clear):
                ev=face_pose.closed_smile_guide(rgb,path)
            self.assertEqual(ev["guide"]["state"],"closed")
            self.assertEqual(ev["sha256"],hashlib.sha256(path.read_bytes()).hexdigest())
            result=np.asarray(Image.open(path))
            l,t,r,b=ev["corner_roi_xyxy"]
            mask=np.ones(rgb.shape[:2],dtype=bool)
            mask[t:b,l:r]=False
            self.assertTrue(np.array_equal(result[mask],rgb[mask]))
            self.assertFalse(np.array_equal(result,rgb))

    def test_bundled_landmarker_runs_on_cpu(self):
        # Includes the release's inference code, pinned small model, and no-face path.
        result=face_pose.measure(Image.new("RGB",(192,256),(85,91,94)))
        self.assertEqual(result["state"],"unknown")
        self.assertEqual(result["face_count"],0)
        self.assertEqual(next(face_pose._model().parameters()).device.type,"cpu")


if __name__=="__main__":
    unittest.main()
