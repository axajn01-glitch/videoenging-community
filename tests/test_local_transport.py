"""Keep model clients on loopback, including when a port is occupied."""

import io
import json
import os
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib import request

from tools import start_media
from videoengine import planner


class LocalTransport(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.code = 302
        self.payload = {}
        self.popen = self.enterContext(patch("subprocess.Popen"))
        self.enterContext(patch.object(request.AbstractHTTPHandler, "do_open", self.respond))

    def respond(self, connection, req, **kwargs):
        # Exercise urllib's real redirect handling without opening any socket.
        self.requests.append(req.full_url)
        if len(self.requests) != 1:
            self.fail("Unexpected request after the model response")
        response = io.BytesIO(json.dumps(self.payload).encode())
        response.code = response.status = self.code
        response.msg = "test"
        response.headers = Message()
        response.info = lambda: response.headers
        if self.code != 200:
            response.headers["Location"] = "https://example.invalid/"
        return response

    def test_text_redirect_stops_before_start(self):
        with self.assertRaisesRegex(RuntimeError, "重定向"):
            planner.ensure_service()
        self.assertEqual(self.requests, [planner.ENDPOINT + "/v1/models"])
        self.popen.assert_not_called()

    def test_completion_does_not_follow_redirect(self):
        self.code = 303
        with self.assertRaisesRegex(RuntimeError, "重定向"):
            planner._request("/v1/chat/completions", {"messages": []})
        self.assertEqual(self.requests, [planner.ENDPOINT + "/v1/chat/completions"])

    def test_same_text_service_is_reused(self):
        self.code = 200
        self.payload = {"data": [{"id": planner.MODEL}]}
        planner.ensure_service()
        self.assertEqual(self.requests, [planner.ENDPOINT + "/v1/models"])
        self.popen.assert_not_called()

    def wan(self):
        self.enterContext(patch.dict(os.environ, VIDEOENGINE_PROFILE=""))
        self.enterContext(patch("sys.argv", ["start_media.py", "--port", "8193",
                                           "--models", "models", "--service-dir", "service"]))
        self.enterContext(patch.object(Path, "is_file", return_value=True))
        sock = self.enterContext(patch.object(start_media.socket, "socket"))
        sock.return_value.__enter__.return_value.connect_ex.return_value = 0
        self.enterContext(patch("sys.stderr", io.StringIO()))
        self.enterContext(patch("sys.stdout", io.StringIO()))
        start_media.main()

    def test_wan_redirect_is_wrong_service(self):
        self.code = 307
        with self.assertRaises(SystemExit) as stopped:
            self.wan()
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual(self.requests, ["http://127.0.0.1:8193/system_stats"])
        self.popen.assert_not_called()

    def test_matching_wan_is_reused(self):
        self.code = 200
        self.payload = {"system": {"argv": [
            "--offline", "--base-directory", "service", "--models-directory", "models",
        ]}}
        self.wan()
        self.assertEqual(self.requests, ["http://127.0.0.1:8193/system_stats"])
        self.popen.assert_not_called()
