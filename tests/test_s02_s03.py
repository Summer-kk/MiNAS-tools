"""s02/s03 的离线单测：凭据解析、插件挑选、指纹采集与比对、目录扫描。"""
import sys
import unittest
from pathlib import Path


from minas_root.transport import api as c02_03_api, dav as c02_04_dav
from minas_root.credentials import token as s02_01_token, webdav as s02_02_webdav
from minas_root.preflight import pool_scan as s03_01_pool_scan, plugin_choice as s03_02_plugin_choice, fingerprint as s03_03_fingerprint

PROPFIND_BODY = b"""<?xml version="1.0"?><D:multistatus xmlns:D="DAV:">
<D:response><D:href>/pool0/plugin/</D:href><D:propstat><D:prop>
<D:resourcetype><D:collection/></D:resourcetype></D:prop></D:propstat></D:response>
<D:response><D:href>/pool0/plugin/pluginsrc/</D:href><D:propstat><D:prop>
<D:resourcetype><D:collection/></D:resourcetype></D:prop></D:propstat></D:response>
<D:response><D:href>/pool0/plugin/plugintmp/</D:href><D:propstat><D:prop>
<D:resourcetype><D:collection/></D:resourcetype></D:prop></D:propstat></D:response>
</D:multistatus>"""


class DavParseTest(unittest.TestCase):
    def test_items_decodes_hrefs_and_dirs(self):
        items = c02_04_dav.items(PROPFIND_BODY)
        self.assertEqual([href for href, _d in items],
                         ["/pool0/plugin/", "/pool0/plugin/pluginsrc/", "/pool0/plugin/plugintmp/"])
        self.assertTrue(all(is_dir for _href, is_dir in items))

    def test_dav_path_quotes_each_segment(self):
        self.assertEqual(c02_04_dav.dav_path("pool0", "a b", "x%y"), "/pool0/a%20b/x%25y")


class CredentialTest(unittest.TestCase):
    def setUp(self):
        self.original = c02_03_api.post_json

    def tearDown(self):
        c02_03_api.post_json = self.original

    def test_token_returns_string(self):
        c02_03_api.post_json = lambda *a, **k: {"code": 0, "data": {"token": "t" * 32}}
        self.assertEqual(s02_01_token.fetch(None, "h"), "t" * 32)
        self.assertIn("32", s02_01_token.describe("t" * 32))

    def test_token_missing_is_explained(self):
        c02_03_api.post_json = lambda *a, **k: {"code": 1, "data": {}}
        with self.assertRaises(ValueError):
            s02_01_token.fetch(None, "h")

    def test_webdav_builds_basic_header(self):
        c02_03_api.post_json = lambda *a, **k: {
            "code": 0, "data": {"webDAV": {"username": "u1", "password": "p"}}}
        cred = s02_02_webdav.fetch(None, "h")
        self.assertEqual(cred["username"], "u1")
        self.assertTrue(cred["auth"].startswith("Basic "))
        self.assertNotIn("p", s02_02_webdav.describe(cred))

    def test_webdav_missing_is_explained(self):
        c02_03_api.post_json = lambda *a, **k: {"code": 0, "data": {"webDAV": {}}}
        with self.assertRaises(ValueError):
            s02_02_webdav.fetch(None, "h")


class ScanTest(unittest.TestCase):
    def setUp(self):
        self.original = c02_04_dav.list_dir

    def tearDown(self):
        c02_04_dav.list_dir = self.original

    def test_scan_reports_has_src(self):
        c02_04_dav.list_dir = lambda *a, **k: [("pluginsrc", True), ("plugintmp", True)]
        result = s03_01_pool_scan.scan(None, "h", "Basic x", "pool0")
        self.assertTrue(result["has_src"])
        self.assertEqual(result["names"], ["pluginsrc", "plugintmp"])

    def test_src_entries_sorted(self):
        c02_04_dav.list_dir = lambda *a, **k: [("xunlei", True), ("baidupan", True)]
        self.assertEqual(s03_01_pool_scan.src_entries(None, "h", "Basic x", "pool0"),
                         ["baidupan", "xunlei"])


class ChooseTest(unittest.TestCase):
    NAMES = ["xunlei", "baidupan", "central", "bad name"]

    def test_prefers_xunlei(self):
        probes = {"xunlei": 200, "baidupan": 200, "central": 404}
        self.assertEqual(s03_02_plugin_choice.choose(self.NAMES, probes), "xunlei")

    def test_falls_back_to_usable_alphabetical(self):
        probes = {"baidupan": 200, "central": 404}
        self.assertEqual(s03_02_plugin_choice.choose(self.NAMES, probes), "baidupan")

    def test_explicit_choice_must_have_entry(self):
        probes = {"xunlei": 200, "central": 404}
        self.assertEqual(s03_02_plugin_choice.choose(self.NAMES, probes, "xunlei"), "xunlei")
        with self.assertRaises(ValueError):
            s03_02_plugin_choice.choose(self.NAMES, probes, "central")
        with self.assertRaises(ValueError):
            s03_02_plugin_choice.choose(self.NAMES, probes, "nonexistent")

    def test_no_usable_plugin_is_explained(self):
        with self.assertRaises(ValueError):
            s03_02_plugin_choice.choose(["central"], {"central": 404})


class FingerprintTest(unittest.TestCase):
    def setUp(self):
        self.original = c02_04_dav.request

    def tearDown(self):
        c02_04_dav.request = self.original

    def test_capture_hashes_entries(self):
        c02_04_dav.request = lambda *a, **k: (200, b"stock cgi")
        result = s03_03_fingerprint.capture(None, "h", "Basic x", "pool0", ["xunlei", "baidupan"])
        self.assertEqual(result["names"], ["baidupan", "xunlei"])
        self.assertEqual(len(set(result["digests"].values())), 1)

    def test_capture_records_http_status_for_missing(self):
        c02_04_dav.request = lambda *a, **k: (404, b"")
        result = s03_03_fingerprint.capture(None, "h", "Basic x", "pool0", ["central"])
        self.assertEqual(result["digests"]["central"], "HTTP-404")

    def test_compare_detects_changes(self):
        before = {"names": ["a"], "digests": {"a": "1" * 64}}
        self.assertEqual(s03_03_fingerprint.compare(before, before), [])
        after = {"names": ["a", "b"], "digests": {"a": "2" * 64}}
        problems = s03_03_fingerprint.compare(before, after)
        self.assertEqual(len(problems), 2)
        self.assertTrue(any("条目清单" in item for item in problems))


if __name__ == "__main__":
    unittest.main()
