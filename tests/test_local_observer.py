"""No network changes, real launches, installation or media generation."""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from benchmark.step8r import observe_local as obs, a6_review


def stamp(second):
    return f"2026-12-13T08:00:{second:02d}+00:00"


def row(second, success=True):
    return {"at":stamp(second), "pass":success}


class RecorderTests(unittest.TestCase):
    def test_window_and_gaps(self):
        for seconds, covered in [([],False),([0],False),([0,5,10,15],True),([0,5,10],False),
                                 ([2,7,12,17],False),([0,13,15],False),([0,6,4,15],False)]:
            with self.subTest(seconds=seconds):
                self.assertIs(obs.network_review([row(x) for x in seconds], stamp(1), stamp(14))["covered"],covered)
        r = obs.network_review([row(0),row(7,False),row(15)],stamp(1),stamp(14))
        self.assertFalse(r["covered"])
        self.assertEqual(r["failed"],1)

    def test_public_route_stops_before_tcp(self):
        with patch.object(obs.step6_offline, "active_interfaces",return_value=[]), \
             patch.object(obs.step6_offline,"public_routes",return_value=[{}]), \
             patch.object(obs.step6_offline,"sample") as tcp:
            self.assertFalse(obs.sample()["pass"])
            tcp.assert_not_called()

    def test_failed_sample_never_succeeds(self):
        with patch.object(obs.step6_offline, "active_interfaces",side_effect=OSError):
            self.assertFalse(obs.sample()["pass"])

    def test_plain_command_only_verifies(self):
        with patch.object(obs.sys,"argv",["observe_local.py"]), patch.object(obs,"verify_candidate",
                 return_value={"version":"test"}) as check, patch.object(obs,"run") as run, \
                 redirect_stdout(StringIO()):
            obs.main()
            check.assert_called_once_with()
            run.assert_not_called()

    def test_matching_listener_required(self):
        state={"process":121, "started":"41", "port":5005}
        with patch.dict(os.environ,SystemRoot="X:"),patch.object(obs,"read",return_value=state), \
             patch.object(obs,"process_info",return_value=(obs.PY.resolve(),41)) as detail, \
             patch.object(obs.subprocess,"check_output") as query:
            query.return_value=b" TCP 127.0.0.1:5005 0.0.0.0:0 \xff\x80 121\r\n"
            self.assertEqual(obs.service()["port"],5005)
            for bad in (b" TCP 127.0.0.1:5005 0.0.0.0:0 LISTENING 122",
                        b" TCP 0.0.0.0:5005 0.0.0.0:0 LISTENING 121"):
                query.return_value=bad
                with self.assertRaisesRegex(ValueError,"端口"):
                    obs.service()
            detail.return_value=(obs.PY.resolve(),42)
            with self.assertRaisesRegex(ValueError,"进程"):
                obs.service()

    def test_no_launch_when_connected_or_cancelled(self):
        with patch.object(obs,"sample",return_value=row(0,False)),redirect_stdout(StringIO()), \
             patch.object(obs.subprocess,"run") as launch,patch("builtins.input",side_effect=["Q",""]):
            obs.run({})
            with self.assertRaisesRegex(ValueError,"断网"):
                obs.run({})
            launch.assert_not_called()

    def test_feedback_not_assumed(self):
        with patch("builtins.input",side_effect=["","是","y","n","",""]):
            record=obs.feedback()
            self.assertEqual(record["new_subject"], "unreported")
            self.assertEqual(record["independent"], "yes")
            self.assertEqual(record["adopt"], "no")

    def test_session_does_not_treat_bad_network_as_failed_creative_review(self):
        identity = {"version":"test"}
        with tempfile.TemporaryDirectory() as temp,redirect_stdout(StringIO()):
            folder=Path(temp)
            # A path token only. Technical media validation is stubbed, no video is produced.
            token=folder/"token.mp4"
            token.touch()
            with patch.object(obs,"ROOT",folder),patch.object(obs,"utc",side_effect=[stamp(1),stamp(7),stamp(9)]), \
                 patch.object(obs,"verify_candidate",return_value=identity), \
                 patch.object(obs,"sample",side_effect=[row(0),row(8,False)]), \
                 patch.object(obs,"service",return_value={"port":123}), \
                 patch.object(obs.subprocess,"run") as launch, \
                 patch.object(a6_review,"baseline",return_value=["old"]), \
                 patch.object(a6_review,"review",return_value={"project":"new"}) as review, \
                 patch.object(obs,"movie_info",return_value={"short_edge_px":480}), \
                 patch("builtins.input",side_effect=["",str(token),"","","","","",""]):
                launch.return_value.returncode=0
                obs.run(identity)
                launch.assert_called_once()
                review.assert_called_once_with(obs.HOME,["old"],token.resolve(),stamp(1))
            where = next(folder.rglob("checks.json")).parent
            checks=obs.read(where/"checks.json")
            self.assertFalse(checks["network"]["covered"])
            self.assertEqual(checks["project_review"]["project"],"new")
            self.assertEqual(obs.read(where/"feedback.json")["operator"]["independent"],"unreported")
            self.assertNotIn("passed",checks)

    def test_abort_preserves_partial_sampling_only(self):
        with tempfile.TemporaryDirectory() as temp,redirect_stdout(StringIO()):
            folder=Path(temp)
            with patch.object(obs,"ROOT",folder),patch.object(obs,"utc",side_effect=[stamp(1),stamp(7)]), \
                 patch.object(obs,"sample",side_effect=[row(0),row(8)]), \
                 patch.object(obs,"service",return_value={}), patch.object(obs.subprocess,"run") as launch, \
                 patch.object(a6_review,"baseline",return_value=[]),patch("builtins.input",side_effect=["","q"]):
                launch.return_value.returncode=0
                obs.run({})
            self.assertFalse(obs.read(next(folder.rglob("network.json")))["download_matched"])
            self.assertFalse(list(folder.rglob("checks.json")))
            self.assertFalse(list(folder.rglob("feedback.json")))
