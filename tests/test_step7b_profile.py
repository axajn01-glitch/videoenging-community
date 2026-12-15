"""07-B routing and fail-closed checks. These tests do not start CUDA or download models."""

import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from installer import audit_install as audit, compat_probe as probe
from videoengine import compat07, first_frame_editor, first_frame_ming, h3, media


class Profiles(unittest.TestCase):
    def test_roundtrip(self):
        for profile in (audit.STANDARD, audit.COMPAT, audit.STANDARD):
            compat = profile == audit.COMPAT
            with self.subTest(profile=profile), patch.dict(os.environ, VIDEOENGINE_PROFILE=profile):
                self.assertEqual(compat07.enabled(), compat)
                dep = Path("h3")
                extras = (Path("ming"),)
                self.assertEqual(compat07.torch_paths(dep, extras), extras if compat else
                                 (*extras, dep / "runtime/cu130-packages"))
                expected = "cpu" if compat else "default"
                mode = "pytorch attention" if compat else "comfy kitchen attention"
                shot = h3.graph("test", "opening.png", 123, 384, 512, 22)
                ming = first_frame_ming.graph("test", 384, 512, 123)
                edit = first_frame_editor.edit_graph("opening.png", "test", 123, 384, 512)
                wan = media._graph({"prompt": "test"}, "reference", 123)
                for graph in (shot, ming, edit, wan):
                    self.assertEqual([node["inputs"]["device"] for node in graph.values()
                                      if node["class_type"] == "CLIPLoader"], [expected])
                self.assertEqual(shot["5"]["inputs"]["attention"], mode)
                self.assertEqual(ming["68"]["inputs"]["attention"], mode)
                self.assertEqual("--disable-async-offload" in h3._command(), compat)
                self.assertEqual("--use-pytorch-cross-attention" in h3._command(), compat)

    def test_workbench_requests_real_h3_trial_and_keeps_passed_size(self):
        from videoengine.app import requested_film_model
        notes = ["本片全部镜头使用 H3。6GB 试拍。只拍一个竖屏镜头，固定机位，桌上的蓝色小球缓慢向右滚动。"]
        request = dict(mode="preview", shots=["蓝球"], creator_notes=notes, video_model=requested_film_model(notes))
        self.assertEqual(request["video_model"], "h3")
        with patch.dict(os.environ, VIDEOENGINE_PROFILE=audit.COMPAT, VIDEOENGINE_SELFCHECK_DIR="proof"), \
                patch.object(Path, "read_bytes") as load:
            for width, height, count in compat07.COMPAT_SPECS:
                load.return_value = json.dumps(dict(state="passed", profile=audit.COMPAT, width=width,
                                                    height=height, frames=count)).encode()
                shot = dict(compat_trial=compat07.requested_trial(request), video_model="h3")
                self.assertEqual(media._dimensions(shot), (width, height))
                self.assertEqual(media._dimensions(dict(shot, aspect_ratio="横屏")), (height, width))
                self.assertEqual(media._single_h3_frames(shot), 22)
                graph = h3.graph("blue ball", "new.png", 3, *media._dimensions(shot), media._single_h3_frames(shot))
                self.assertEqual(graph["8"]["inputs"]["length"], 22)
                with self.assertRaises(ValueError):
                    media._dimensions(dict(shot, sequence_length=2))
            load.return_value = b'{"state":"failed"}'
            with self.assertRaises(ValueError):
                compat07.requested_trial(request)

    def test_workbench_does_not_shorten_normal_shots(self):
        request = dict(mode="preview", shots=["ball"], creator_notes=["6GB 试拍。"], video_model="h3")
        with patch.dict(os.environ, VIDEOENGINE_PROFILE=audit.STANDARD):
            self.assertIsNone(compat07.requested_trial(request))
            self.assertEqual(media._single_h3_frames({}), 124)
            self.assertEqual(media._dimensions({}), (480, 640))
        with patch.dict(os.environ, VIDEOENGINE_PROFILE=audit.COMPAT):
            for delta in (dict(creator_notes=["普通试拍"]), dict(mode="rough_cut"), dict(shots=["a", "b"]),
                          dict(video_model="wan"), dict(mode="frame_motion")):
                self.assertIsNone(compat07.requested_trial({**request, **delta}))
            self.assertEqual(media._single_h3_frames({"video_model": "h3"}), 124)
            self.assertEqual(media._dimensions({"aspect_ratio": "横屏"}), (640, 480))

    def test_worker_must_use_selected_version(self):
        with patch.dict(os.environ, VIDEOENGINE_PROFILE=audit.COMPAT):
            args = h3._command()
            fake = {"system": {"argv": args[2:], "pytorch_version": "2.10.0+cu130",
                               "comfyui_version": "0.46.0"}}
            api = SimpleNamespace(open=lambda *a, **k: io.BytesIO(json.dumps(fake).encode()))
            with self.assertRaisesRegex(RuntimeError, "cu128"):
                h3._system(api, args)
            fake["system"]["pytorch_version"] = "2.10.0+cu128"
            self.assertEqual(h3._system(api, args), fake["system"])

    def test_pressure_hint_never_changes_ming(self):
        with patch.dict(os.environ, VIDEOENGINE_H3_VRAM_HEADROOM_GIB="2"):
            self.assertEqual(h3._command()[-2:], ["--vram-headroom", "2.0"])
            self.assertNotIn("--vram-headroom", h3._command(port=h3.PORT + 1))
        with patch.dict(os.environ, VIDEOENGINE_H3_VRAM_HEADROOM_GIB="nan"):
            with self.assertRaises(ValueError):
                h3._command()

    def test_receipts(self):
        with patch.object(Path, "exists", return_value=False):
            self.assertEqual(audit.runtime_profile(Path("slot")), audit.STANDARD)
        good = {"profile": audit.COMPAT, "compat_probe": {"passed": True, "profile": audit.COMPAT,
                "checks": [{"backend": "h3"}, {"backend": "ming"}]}}
        with patch.object(Path, "exists", return_value=True), patch.object(Path, "read_bytes") as read:
            read.return_value = json.dumps(good).encode()
            self.assertEqual(audit.runtime_profile(Path("slot")), audit.COMPAT)
            for invalid in ({"profile": audit.COMPAT}, {"profile": "unsupported"}):
                read.return_value = json.dumps(invalid).encode()
                with self.assertRaises(RuntimeError):
                    audit.runtime_profile(Path("slot"))

    def test_probe_checks_both_backends_and_rejects_bad_math(self):
        for value in (256, 0):
            def invoke(command, **kwargs):
                data = {"backend": command[-1], "sdpa": True, "w4a8": value}
                return SimpleNamespace(returncode=0, stdout=json.dumps(data))
            report = {"checks": []}
            with patch.object(probe, "roots"), patch.object(probe.subprocess, "run", invoke):
                if value == 256:
                    probe.check_all(report)
                    self.assertEqual([r["backend"] for r in report["checks"]], ["h3", "ming"])
                else:
                    with self.assertRaises(RuntimeError):
                        probe.check_all(report)

    def test_failed_worker_prevents_next_stage(self):
        with patch.object(probe, "roots"), patch.object(probe.subprocess, "run",
                return_value=SimpleNamespace(returncode=1, stderr="no cuda")) as invoked:
            with self.assertRaisesRegex(RuntimeError, "no cuda"):
                probe.check_all({"checks": []})
            invoked.assert_called_once()


if __name__ == "__main__":
    unittest.main()
