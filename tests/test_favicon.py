"""The workbench and recovery-only entry both serve a fixed local icon."""
from pathlib import Path
import tempfile
from unittest import TestCase
from xml.etree import ElementTree

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from videoengine.app import Workspace, STATIC, attach_favicon, local_api
from videoengine.offline_loop import FileEventLoop


class FaviconTests(TestCase):
    def setUp(self):
        self.loop = FileEventLoop()
        self.addCleanup(self.loop.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = Workspace(Path(tmp.name) / "workspace").application()
        self.app.freeze()

    def request(self, app, path, method="GET", host="127.0.0.1:8190"):
        req = make_mocked_request(method, path, {"Host": host}, loop=self.loop)
        return self.loop.run_until_complete(app._handle(req))

    def test_brand_icon_in_workbench_and_recovery(self):
        bare = web.Application(middlewares=[local_api])
        attach_favicon(bare)
        bare.freeze()
        icon = STATIC / "favicon.svg"
        self.assertEqual(ElementTree.parse(icon).getroot().tag, "{http://www.w3.org/2000/svg}svg")
        self.assertIn('href="/ui/favicon.svg"', (STATIC / "index.html").read_text("utf-8"))
        for app in (self.app, bare):
            for method in ("GET", "HEAD"):
                for path in ("/favicon.ico", "/ui/favicon.svg"):
                    response = self.request(app, path, method)
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.content_type, "image/svg+xml")
                    self.assertEqual(response._path, icon)

    def test_no_arbitrary_static_or_remote_access(self):
        self.assertRaises(web.HTTPForbidden, self.request, self.app, "/favicon.ico", host="example.org")
        self.assertRaises(web.HTTPMethodNotAllowed, self.request, self.app, "/favicon.ico", "POST")
        self.assertRaises(web.HTTPNotFound, self.request, self.app, "/ui/unknown.svg")
