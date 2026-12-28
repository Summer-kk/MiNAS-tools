"""test_s06_restore — 还原顺序、拒绝覆盖、清理命令的离线单测（不联网）。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

import minas_root.cli as app
from minas_root.transport import dav
from minas_root.restore import restore as s06_01_restore, clean as s06_02_clean

PLUGIN = "baidupan"
BACKUP = "pluginsrc_bak_20261208230000_ab12"
PUBKEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKq test@host"


def propfind(*hrefs):
    """构造一个 PROPFIND 207 正文，交给真实解析器解析，避免只测假数据。"""
    body = "".join('<D:response><D:href>%s</D:href></D:response>' % href for href in hrefs)
    return 207, ('<?xml version="1.0"?><D:multistatus xmlns:D="DAV:">%s</D:multistatus>'
                 % body).encode()


class FakeDav:
    """记录调用顺序与参数的假 WebDAV。"""

    def __init__(self, propfind_body, move_code=201):
        self.calls = []
        self.propfind_body = propfind_body
        self.move_code = move_code

    def request(self, context, host, auth, method, path, headers=None, body=None,
                timeout=20, server_name=None):
        self.calls.append((method, path, (headers or {}).get("Destination")))
        if method == "PROPFIND":
            return self.propfind_body
        if method == "MOVE":
            return self.move_code, b""
        return 204, b""

    def methods(self):
        return [call[0] for call in self.calls]


class TreeDav:
    """按「路径 → 子条目」的假树响应 PROPFIND（真实解析器仍然在用）。"""

    def __init__(self, tree):
        self.tree = {path.rstrip("/"): names for path, names in tree.items()}
        self.calls = []

    def request(self, context, host, auth, method, path, headers=None, body=None,
                timeout=20, server_name=None):
        self.calls.append((method, path))
        if method != "PROPFIND":
            return 204, b""
        url = path.rstrip("/")
        children = self.tree.get(url)
        if children is None:
            return 404, b""
        hrefs = [url + "/"] + ["%s/%s/" % (url, name) for name in children]
        return propfind(*hrefs)


class StateTests(unittest.TestCase):
    def _state(self, tree):
        fake = TreeDav(tree)
        with mock.patch.object(s06_01_restore.dav, "request", side_effect=fake.request):
            return s06_01_restore._state(object(), "h", "auth", "pool0", None)

    def test_ours(self):
        state = self._state({
            "/pool0/plugin/pluginsrc": [PLUGIN],
            "/pool0/plugin/pluginsrc/%s" % PLUGIN: ["ui"],
            "/pool0/plugin/pluginsrc/%s/ui" % PLUGIN: ["%s.cgi" % PLUGIN],
        })
        self.assertEqual(state, s06_01_restore.OURS)

    def test_foreign_when_extra_plugin(self):
        state = self._state({"/pool0/plugin/pluginsrc": [PLUGIN, "thirddockstore"]})
        self.assertTrue(state.startswith("foreign:"))

    def test_foreign_when_ui_has_extra_file(self):
        state = self._state({
            "/pool0/plugin/pluginsrc": [PLUGIN],
            "/pool0/plugin/pluginsrc/%s" % PLUGIN: ["ui"],
            "/pool0/plugin/pluginsrc/%s/ui" % PLUGIN: ["%s.cgi" % PLUGIN, "index.html"],
        })
        self.assertTrue(state.startswith("foreign:"))

    def test_missing_on_404(self):
        fake = TreeDav({})
        with mock.patch.object(s06_01_restore.dav, "request", side_effect=fake.request):
            self.assertEqual(s06_01_restore._state(object(), "h", "a", "pool0", None),
                             s06_01_restore.MISSING)


class RestoreOrderTests(unittest.TestCase):
    def test_refuses_to_delete_foreign_tree(self):
        fake = FakeDav(propfind())
        with mock.patch.object(s06_01_restore.s05_01_swap, "backups", return_value=[BACKUP]), \
                mock.patch.object(s06_01_restore, "_state", return_value="foreign:evil"), \
                mock.patch.object(s06_01_restore.dav, "request", side_effect=fake.request):
            with self.assertRaises(OSError) as ctx:
                s06_01_restore.restore(object(), "h", "auth", "pool0")
            self.assertIn("拒绝删除", str(ctx.exception))
            self.assertEqual(fake.methods(), [])            # 一次写请求都没发

    def test_delete_then_move(self):
        fake = FakeDav(propfind())
        with mock.patch.object(s06_01_restore.s05_01_swap, "backups", return_value=[BACKUP]), \
                mock.patch.object(s06_01_restore, "_state", return_value=s06_01_restore.OURS), \
                mock.patch.object(s06_01_restore.dav, "request", side_effect=fake.request), \
                mock.patch.object(s06_01_restore.s04_01_stage, "remove_staging", return_value=True):
            outcome = s06_01_restore.restore(object(), "h", "auth", "pool0")
        self.assertTrue(outcome["restored"])
        self.assertEqual(fake.methods()[:2], ["DELETE", "MOVE"])   # 顺序不能反
        self.assertEqual(outcome["backup"], BACKUP)
        self.assertEqual(dav.DAV_OK[0], 200)              # 只用到常量，确认导入没错

    def test_missing_tree_skips_delete(self):
        fake = FakeDav(propfind())
        with mock.patch.object(s06_01_restore.s05_01_swap, "backups", return_value=[BACKUP]), \
                mock.patch.object(s06_01_restore, "_state", return_value=s06_01_restore.MISSING), \
                mock.patch.object(s06_01_restore.dav, "request", side_effect=fake.request), \
                mock.patch.object(s06_01_restore.s04_01_stage, "remove_staging", return_value=True):
            s06_01_restore.restore(object(), "h", "auth", "pool0")
        self.assertEqual(fake.methods(), ["MOVE"])

    def test_move_retries_then_gives_up(self):
        fake = FakeDav(propfind(), move_code=403)
        with mock.patch.object(s06_01_restore.s05_01_swap, "backups", return_value=[BACKUP]), \
                mock.patch.object(s06_01_restore, "_state", return_value=s06_01_restore.MISSING), \
                mock.patch.object(s06_01_restore.dav, "request", side_effect=fake.request), \
                mock.patch.object(s06_01_restore.time, "sleep", return_value=None):
            with self.assertRaises(OSError) as ctx:
                s06_01_restore.restore(object(), "h", "auth", "pool0", attempts=2)
        self.assertIn("重跑 --restore", str(ctx.exception))


class CleanTests(unittest.TestCase):
    def test_commands_drop_the_key_line_and_fix_home(self):
        lines = s06_02_clean.commands(PUBKEY)
        self.assertEqual(len(lines), 3)
        self.assertIn("/etc/dropbear/authorized_keys", lines[0])
        self.assertIn("/home/rootx/.ssh/authorized_keys", lines[1])
        self.assertIn("s#^(root:", lines[2])
        self.assertIn(s06_02_clean.key_line(PUBKEY), " ".join(lines))

    def test_parse_and_ok(self):
        fields = s06_02_clean.parse("x\n__AK1__=0\n__AK2__=0\n__ROOTHOME__=/root\nprompt#")
        self.assertTrue(s06_02_clean.clean_ok(fields))
        self.assertFalse(s06_02_clean.clean_ok({"AK1": "1", "AK2": "0", "ROOTHOME": "/root"}))
        self.assertFalse(s06_02_clean.clean_ok({"AK1": "0", "AK2": "0", "ROOTHOME": "/home/rootx"}))

    def test_key_line_strips_comment(self):
        self.assertEqual(s06_02_clean.key_line(PUBKEY + "  user@host"),
                         "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKq")


class CleanHostTests(unittest.TestCase):
    """--clean 的地址来源：显式 --host 直接用；不给时按证书校验定位，不盲取候选。"""

    def _run_clean(self, argv, discovered_host="192.168.1.100"):
        ui = mock.MagicMock()
        ui.ask.return_value = False            # 停在确认处，不真的连 2323
        args = app.parse_args(argv)
        with mock.patch.object(app.c03_03_sshkey, "ensure", return_value=("key", PUBKEY)), \
                mock.patch.object(app, "run_discovery",
                                  return_value={"host": discovered_host}) as discovery, \
                mock.patch.object(app.s01_03_host, "detect") as detect, \
                mock.patch.object(app.c04_01_raw, "run") as shell:
            result = app.run_clean(args, ui)
        return result, discovery, detect, shell, ui

    def test_without_host_uses_certified_discovery(self):
        result, discovery, detect, shell, ui = self._run_clean([])
        self.assertEqual(result, app.EXIT_OK)
        discovery.assert_called_once()
        detect.assert_not_called()
        shell.assert_not_called()
        ui.step.assert_any_call("清理 192.168.1.100 上的持久化痕迹")

    def test_with_host_skips_discovery(self):
        result, discovery, detect, shell, ui = self._run_clean(["--host", "  192.168.1.100  "])
        self.assertEqual(result, app.EXIT_OK)
        discovery.assert_not_called()
        detect.assert_not_called()
        shell.assert_not_called()
        ui.step.assert_any_call("清理 192.168.1.100 上的持久化痕迹")


if __name__ == "__main__":
    unittest.main()
