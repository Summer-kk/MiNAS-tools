"""test_s05_s06 — 触发结果判定、备份命名、换入顺序与还原选择的离线单测（不联网）。"""
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

import minas_root.cli as app
from minas_root.transport import guard as c02_05_guard
from minas_root.swap import swap as s05_01_swap, trigger as s05_02_trigger

GOOD = """Content-Type: text/plain\r
stage1_uid=1000
stage1_user=minas
su_exit=0
su_output=''
done=ok uid=0 home=/root
"""


class BackupNameTests(unittest.TestCase):
    def test_name_is_sortable_and_prefixed(self):
        first = s05_01_swap.backup_name()
        self.assertRegex(first, r"^pluginsrc_bak_\d{14}_[0-9a-f]{4}$")
        self.assertTrue(first.startswith(s05_01_swap.BACKUP_PREFIX))
        # 同一秒内两次调用也要不同（随机尾巴）
        self.assertNotEqual(first, s05_01_swap.backup_name())

    def test_src_url_stays_under_plugin(self):
        self.assertEqual(s05_01_swap.src_url("pool0"), "/pool0/plugin/pluginsrc")


class AnalyzeTests(unittest.TestCase):
    def test_success(self):
        verdict = s05_02_trigger.analyze(GOOD)
        self.assertTrue(verdict["ok"], verdict["problems"])
        self.assertEqual(verdict["fields"]["stage1_uid"], "1000")
        self.assertEqual(verdict["fields"]["su_exit"], "0")

    def test_missing_identity_means_cgi_not_executed(self):
        verdict = s05_02_trigger.analyze("HTTP ERROR 500\n")
        self.assertFalse(verdict["ok"])
        self.assertTrue(any("stage1_uid" in p for p in verdict["problems"]))

    def test_nonzero_su_exit(self):
        verdict = s05_02_trigger.analyze(GOOD.replace("su_exit=0", "su_exit=1"))
        self.assertFalse(verdict["ok"])
        self.assertTrue(any("su 退出码" in p for p in verdict["problems"]))

    def test_marker_must_show_uid_zero(self):
        verdict = s05_02_trigger.analyze(GOOD.replace("done=ok uid=0", "done=permission denied"))
        self.assertFalse(verdict["ok"])
        self.assertTrue(any("完成标记" in p for p in verdict["problems"]))


class RestoreSelectionTests(unittest.TestCase):
    def test_earliest_backup_is_the_real_source(self):
        names = ["pluginsrc_bak_20261208230000_aa11", "pluginsrc_bak_20261208225900_bb22"]
        ordered = sorted(names)
        self.assertEqual(ordered[0], "pluginsrc_bak_20261208225900_bb22")
        self.assertTrue(re.match(r"pluginsrc_bak_\d{14}_", ordered[0]))


class SwapTests(unittest.TestCase):
    """换入 = 改名 → 建空壳 → 由 root 解压到插件目录；不再跨挂载点 MOVE。"""

    def setUp(self):
        c02_05_guard.reset()

    def tearDown(self):
        c02_05_guard.reset()

    def _run(self, decompress_code=0, get_code=200, calls=None):
        calls = [] if calls is None else calls

        def request(context, host, auth, method, path, headers=None, body=None,
                    timeout=20, server_name=None):
            calls.append((method, path))
            return {"MOVE": 201, "MKCOL": 201, "GET": get_code,
                    "DELETE": 204}.get(method, 200), b"#!/bin/bash\n" if method == "GET" else b""

        staged = {"work_real": "/home/u/pool0/data/minas-root", "archive": "baidupan.zip"}
        with mock.patch.object(s05_01_swap.dav, "request", side_effect=request), \
                mock.patch.object(s05_01_swap.c02_03_api, "post_json",
                                  return_value={"code": decompress_code}):
            backup = s05_01_swap.swap(None, "h", "auth", "pool0", "baidupan", staged,
                                      "/home/u/pool0/plugin/pluginsrc")
        return backup, [method for method, _path in calls]

    def test_order_is_move_mkcol_decompress(self):
        backup, methods = self._run()
        self.assertTrue(backup.startswith(s05_01_swap.BACKUP_PREFIX))
        self.assertEqual(methods, ["MOVE", "MKCOL", "GET"])

    def test_decompress_failure_rolls_back(self):
        calls = []
        with self.assertRaises(OSError) as first:
            self._run(decompress_code=1106, calls=calls)
        self.assertIn("已尝试还原", str(first.exception))
        # 回滚前先 PROPFIND 逐层确认原位是本工具建的空壳，再 DELETE + MOVE
        self.assertEqual([method for method, _p in calls],
                         ["MOVE", "MKCOL", "PROPFIND", "DELETE", "MOVE"])

    def test_missing_cgi_rolls_back(self):
        calls = []
        with self.assertRaises(OSError):
            self._run(get_code=404, calls=calls)
        self.assertEqual([method for method, _p in calls],
                         ["MOVE", "MKCOL", "GET", "PROPFIND", "DELETE", "MOVE"])


class ProbeWritableTests(unittest.TestCase):
    """可写性探测：只建一个空目录再删；失败时不再发 DELETE。"""

    def _probe(self, mkcol_code, delete_code=204, calls=None):
        calls = [] if calls is None else calls

        def request(context, host, auth, method, path, headers=None, body=None,
                    timeout=20, server_name=None):
            calls.append((method, path))
            return (mkcol_code if method == "MKCOL" else delete_code), b""

        with mock.patch.object(s05_01_swap.dav, "request", side_effect=request):
            result = s05_01_swap.probe_writable(None, "h", "auth", "pool0")
        return result, calls

    def test_writable_mkcol_then_delete(self):
        result, calls = self._probe(201)
        self.assertEqual(result, (True, 201))
        self.assertEqual(calls, [("MKCOL", "/pool0/plugin/plugintmp/__status_probe"),
                                 ("DELETE", "/pool0/plugin/plugintmp/__status_probe/")])

    def test_readonly_sends_only_mkcol(self):
        result, calls = self._probe(403)
        self.assertEqual(result, (False, 403))
        self.assertEqual(calls, [("MKCOL", "/pool0/plugin/plugintmp/__status_probe")])


class RunFullTests(unittest.TestCase):
    def test_readonly_plugin_dir_stops_before_any_write(self):
        ui = mock.MagicMock()
        found = {"context": object(), "host": "h", "auth": "auth", "server_name": "nas.x.y.0"}
        pre = {"pool": "pool0", "plugin": "baidupan"}
        with mock.patch.object(app.s05_01_swap, "probe_writable",
                               return_value=(False, 403)) as probe, \
                mock.patch.object(app, "run_stage") as stage, \
                mock.patch.object(app.s05_01_swap, "swap") as swap, \
                mock.patch.object(app, "restore_device") as restore:
            with self.assertRaises(app.ToolError) as ctx:
                app.run_full(mock.MagicMock(), ui, found, pre)
        self.assertEqual(ctx.exception.exit_code, app.EXIT_PRECONDITION)
        self.assertIn("403", str(ctx.exception))
        probe.assert_called_once_with(found["context"], found["host"], found["auth"],
                                      "pool0", found["server_name"])
        stage.assert_not_called()
        swap.assert_not_called()
        restore.assert_not_called()

    def test_writable_plugin_dir_is_announced_then_flow_continues(self):
        ui = mock.MagicMock()
        found = {"context": object(), "host": "h", "auth": "auth", "server_name": "nas.x.y.0"}
        pre = {"pool": "pool0", "plugin": "baidupan"}
        with mock.patch.object(app.s05_01_swap, "probe_writable",
                               return_value=(True, 201)), \
                mock.patch.object(app, "run_stage", side_effect=app.ToolError("stop")) as stage, \
                mock.patch.object(app, "restore_device",
                                  return_value=({"restored": True}, [])):
            with self.assertRaises(app.ToolError):
                app.run_full(mock.MagicMock(), ui, found, pre)
        ui.ok.assert_called_once_with("插件目录可写")
        stage.assert_called_once()


if __name__ == "__main__":
    unittest.main()
