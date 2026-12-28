"""test_c02_guard — 底层护栏（c02_05_guard）与沙盒哨兵、回滚防盲删的离线单测。

全程不联网：需要“发包”的地方都用 mock 顶替，并在断言里确认拦截发生在发包/建连之前。
"""
import io
import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

import minas_root.cli as app
from minas_root.console.ui import Console
from minas_root.transport import api as c02_03_api, dav as c02_04_dav, guard
from scripts import build_release as c05_01_bundle
from minas_root.shell import raw as c04_01_raw
from minas_root import stage as s04_01_stage
from minas_root.swap import swap as s05_01_swap
from minas_root.restore import clean as s06_02_clean
from minas_root.status import collect as s07_01_collect
from minas_root import ha_remote

PUBKEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKq test@host"
DECOMPRESS_OK = {"src_path": "/home/u1/pool0/data/minas-root/baidupan.zip",
                 "dst_path": "/home/u1/pool0/data/minas-root/out"}


def propfind_xml(*hrefs):
    blocks = "".join("<D:response><D:href>%s</D:href></D:response>" % href for href in hrefs)
    return ('<?xml version="1.0"?><D:multistatus xmlns:D="DAV:">%s</D:multistatus>'
            % blocks).encode()


class GuardBase(unittest.TestCase):
    def setUp(self):
        guard.reset()

    def tearDown(self):
        guard.reset()


class ConfigTests(GuardBase):
    def test_defaults_and_reset(self):
        self.assertEqual(guard.get_mode(), "swap")
        self.assertIsNone(guard.get_pool())
        guard.configure("readonly", pool="pool0")
        self.assertEqual(guard.get_mode(), "readonly")
        self.assertEqual(guard.get_pool(), "pool0")
        guard.reset()
        self.assertEqual(guard.get_mode(), "swap")
        self.assertIsNone(guard.get_pool())

    def test_invalid_mode_or_pool_is_rejected(self):
        with self.assertRaises(ValueError):
            guard.configure("root")
        for bad in ("../pool0", "pool-0", "", "a" * 17):
            with self.assertRaises(ValueError):
                guard.configure("swap", pool=bad)

    def test_configured_pool_is_enforced(self):
        guard.configure("readonly", pool="pool0")
        guard.check_dav("PROPFIND", "/pool0/plugin/")
        with self.assertRaises(PermissionError):
            guard.check_dav("PROPFIND", "/pool1/plugin/")
        guard.reset()
        guard.check_dav("PROPFIND", "/pool1/plugin/")          # 未限定池：合法池名都放行
        with self.assertRaises(PermissionError):
            guard.check_dav("PROPFIND", "/bad-pool/plugin/")

    def test_structural_path_checks(self):
        guard.configure("readonly", pool="pool0")
        for bad in ("", "/", "//pool0/plugin/", "/pool0/plugin/%2e%2e/plugin/",
                    "/pool0/plugin/%252e%252e/plugin/", "/pool0/plugin/./x",
                    "/pool0/plugin/x%00y", "/pool0/plugin/x?y=1"):
            with self.subTest(path=bad):
                with self.assertRaises(PermissionError):
                    guard.check_dav("PROPFIND", bad)


class ReadonlyTests(GuardBase):
    def setUp(self):
        super().setUp()
        guard.configure("readonly", pool="pool0")

    def test_webdav_writes_are_blocked(self):
        for method in ("PUT", "MKCOL", "MOVE", "DELETE"):
            with self.subTest(method=method):
                with self.assertRaises(PermissionError):
                    guard.check_dav(method, "/pool0/data/minas-root/x",
                                    {"Destination": "/pool0/data/minas-root/y"})

    def test_reads_are_allowed(self):
        guard.check_dav("PROPFIND", "/pool0/plugin/")
        guard.check_dav("GET", "/pool0/plugin/pluginsrc/baidupan/ui/baidupan.cgi")
        guard.check_dav("GET", "/pool0/data/photos/2026/photo.jpg")

    def test_decompress_and_unknown_apis_are_blocked(self):
        with self.assertRaises(PermissionError):
            guard.check_api("filemgr/decompress", DECOMPRESS_OK)
        with self.assertRaises(PermissionError):
            guard.check_api("filemgr/delete", {})
        guard.check_api("system/get_system_version", {})
        guard.check_api("system/get_power_status", {})
        guard.check_api("plugincenter/get_app_list", {"widget_only": False})
        guard.check_api("filemgr/get_pool_info", {"selector": ["webDAV"]})
        guard.check_api("plugincenter/get_access_token", {})

    def test_shell_writes_are_blocked(self):
        for line in ("rm -rf /tmp/x", "mv /tmp/a /tmp/b", "sed -i 's/a/b/' /etc/x",
                     "chmod 600 /etc/x", "chown root /etc/x", "dd if=/dev/zero of=/tmp/x",
                     "mkfs.ext4 /dev/sda1", "echo hi | tee /tmp/x", "echo hi > /tmp/x",
                     "echo hi >> /tmp/x", "cp /tmp/a /etc/b", "touch /tmp/x",
                     "bash -c 'rm -rf /nas/pool0'", "echo `rm -rf /tmp/x`",
                     "echo \"$(rm -rf /tmp/x)\"", "cat a | sh", "find /tmp -name x -delete"):
            with self.subTest(line=line):
                with self.assertRaises(PermissionError):
                    guard.check_shell([line])

    def test_readonly_shell_command_set_passes(self):
        for line in s07_01_collect.ROOT_COMMANDS + s06_02_clean.verify_commands(PUBKEY):
            with self.subTest(line=line):
                guard.check_shell([line])
        guard.check_shell(["ls -la /pool0/data 2>/dev/null",
                           "cat /etc/passwd >/dev/null 2>&1",
                           "df -h /data /nas/pool0 2>/dev/null | tail -n +2",
                           "awk '$1 > 100 {print $2}' file"])
        guard.check_shell("uname -a")                         # 单个字符串也接受


class SandboxTests(GuardBase):
    def setUp(self):
        super().setUp()
        guard.configure("sandbox", pool="pool0")

    def test_sandbox_writes_are_allowed(self):
        guard.check_dav("MKCOL", "/pool0/data/minas-root/")
        guard.check_dav("MKCOL", "/pool0/data/minas-root/out/")
        guard.check_dav("PUT", "/pool0/data/minas-root/r")
        guard.check_dav("PUT", "/pool0/data/minas-root/out/baidupan/ui/baidupan.cgi")
        guard.check_dav("DELETE", "/pool0/data/minas-root/out/")
        guard.check_dav("MOVE", "/pool0/data/minas-root/out/a",
                        {"Destination": "/pool0/data/minas-root/out/b"})
        guard.check_dav("MOVE", "/pool0/data/minas-root/out/a", {"destination": "b"})

    def test_plugin_and_other_pools_are_readable_but_not_writable(self):
        # 预检只读扫描 plugin/ 是 --stage-only 的必经之路；写仍然只允许 minas-root
        guard.check_dav("PROPFIND", "/pool0/plugin/")
        guard.check_dav("GET", "/pool0/plugin/pluginsrc/baidupan/ui/baidupan.cgi")
        for path in ("/pool0/data/photos/a.jpg", "/pool0/data/backup/b.tar",
                     "/pool0/plugin/pluginsrc/", "/pool0/plugin/plugintmp/__status_probe"):
            for method in ("PUT", "MKCOL", "DELETE"):
                with self.subTest(method=method, path=path):
                    with self.assertRaises(PermissionError):
                        guard.check_dav(method, path)

    def test_move_destination_must_stay_in_sandbox(self):
        source = "/pool0/data/minas-root/out/a"
        for destination in ("/pool0/data/photos/a", "https://nas:5000/pool0/data/photos/a",
                            "../photos/a", "../../plugin/pluginsrc/a", "/pool1/data/minas-root/a"):
            with self.subTest(destination=destination):
                with self.assertRaises(PermissionError):
                    guard.check_dav("MOVE", source, {"Destination": destination})
        with self.assertRaises(PermissionError):              # 缺 Destination
            guard.check_dav("MOVE", source)

    def test_traversal_is_blocked_everywhere(self):
        for bad in ("/pool0/data/minas-root/../photos/a",
                    "/pool0/data/minas-root/%2e%2e/photos/a",
                    "/pool0/data/minas-root/%252e%252e/photos/a"):
            with self.subTest(path=bad):
                with self.assertRaises(PermissionError):
                    guard.check_dav("PUT", bad)
        with self.assertRaises(PermissionError):
            guard.check_dav("PUT", "/pool0/data/minas-rootevil/x")

    def test_decompress_inside_sandbox_is_allowed(self):
        guard.check_api("filemgr/decompress", DECOMPRESS_OK)

    def test_decompress_out_of_sandbox_is_blocked(self):
        good_src = "/home/u1/pool0/data/minas-root/baidupan.zip"
        bad_payloads = (
            {"src_path": good_src, "dst_path": "/home/u1/pool0/data/photos/out"},
            {"src_path": good_src, "dst_path": "/home/u1/pool0/data/backup/out"},
            {"src_path": good_src, "dst_path": "/home/u1/pool0/plugin/pluginsrc"},
            {"src_path": good_src, "dst_path": "/home/u1/pool0/data/minas-root/../photos"},
            {"src_path": "/home/u1/pool0/plugin/pluginsrc/a.zip",
             "dst_path": "/home/u1/pool0/data/minas-root/out"},
            {"src_path": good_src, "dst_path": "/home/u2/pool0/data/minas-root/out"},
            {"src_path": "/home/u1/pool1/data/minas-root/a.zip",
             "dst_path": "/home/u1/pool1/data/minas-root/out"},
            {"src_path": good_src},
            {"src_path": good_src, "dst_path": "/home/u1/pool0/data/minas-root/../minas-root/out"},
            "not-a-dict",
        )
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(PermissionError):
                    guard.check_api("filemgr/decompress", payload)


class SwapTests(GuardBase):
    def setUp(self):
        super().setUp()
        guard.configure("swap", pool="pool0")

    def test_controlled_plugin_paths_are_allowed(self):
        for path in ("/pool0/plugin/pluginsrc", "/pool0/plugin/pluginsrc/",
                     "/pool0/plugin/pluginsrc/baidupan/ui/baidupan.cgi",
                     "/pool0/plugin/plugintmp/pluginsrc_bak_20261221_ab12/",
                     "/pool0/plugin/plugintmp/pluginsrc_bak_20261221_ab12/x",
                     "/pool0/plugin/plugintmp/__status_probe",
                     "/pool0/plugin/plugintmp/__status_probe/",
                     "/pool0/data/minas-root/out/x"):
            for method in ("PUT", "MKCOL", "DELETE"):
                with self.subTest(method=method, path=path):
                    guard.check_dav(method, path)
        guard.check_dav("MOVE", "/pool0/plugin/pluginsrc/",
                        {"Destination": "/pool0/plugin/plugintmp/pluginsrc_bak_1_x/"})
        guard.check_dav("MOVE", "/pool0/plugin/plugintmp/pluginsrc_bak_1_x/",
                        {"Destination": "https://nas:5000/pool0/plugin/pluginsrc/"})

    def test_whitelist_still_blocks_other_paths(self):
        for path in ("/pool0/data/other/x", "/pool0/plugin/plugintmp/other_dir",
                     "/pool0/plugin/plugintmp/pluginsrc_bak_",
                     "/pool0/plugin/plugintmp/__status_probe/x",
                     "/pool0/plugin/other", "/pool0/plugin/pluginsrc_evil/x",
                     "/pool0/plugin/plugintmp/pluginsrc_bak_x/../../data/other"):
            with self.subTest(path=path):
                with self.assertRaises(PermissionError):
                    guard.check_dav("DELETE", path)
        with self.assertRaises(PermissionError):
            guard.check_dav("MOVE", "/pool0/plugin/pluginsrc/",
                            {"Destination": "/pool0/plugin/plugintmp/other/"})
        with self.assertRaises(PermissionError):
            guard.check_dav("MOVE", "/pool0/plugin/pluginsrc/",
                            {"Destination": "../data/photos/x"})

    def test_swap_default_without_explicit_pool_is_still_whitelisted(self):
        guard.reset()
        guard.check_dav("DELETE", "/pool0/plugin/pluginsrc/")
        with self.assertRaises(PermissionError):
            guard.check_dav("DELETE", "/pool0/data/other/x")

    def test_decompress_allows_only_sandbox_or_exact_pluginsrc(self):
        guard.check_api("filemgr/decompress", DECOMPRESS_OK)
        guard.check_api("filemgr/decompress",
                        {"src_path": "/home/u1/pool0/data/minas-root/baidupan.zip",
                         "dst_path": "/home/u1/pool0/plugin/pluginsrc"})
        for payload in (
            {"src_path": "/home/u1/pool0/data/minas-root/a.zip",
             "dst_path": "/home/u1/pool0/plugin/pluginsrc/x"},
            {"src_path": "/home/u1/pool0/data/minas-root/a.zip",
             "dst_path": "/home/u1/pool0/plugin/plugintmp/pluginsrc_bak_x"},
            {"src_path": "/home/u1/pool0/plugin/pluginsrc/a.zip",
             "dst_path": "/home/u1/pool0/plugin/pluginsrc"},
            {"src_path": "/home/u1/pool0/data/minas-root/a.zip",
             "dst_path": "/home/u2/pool0/plugin/pluginsrc"},
            {"src_path": "/home/u1/pool0/data/minas-root/a.zip",
             "dst_path": "/home/u1/pool1/data/minas-root/out"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(PermissionError):
                    guard.check_api("filemgr/decompress", payload)


class CleanTests(GuardBase):
    def setUp(self):
        super().setUp()
        guard.configure("clean")

    def test_webdav_writes_and_apis_are_blocked(self):
        for method in ("PUT", "MKCOL", "MOVE", "DELETE"):
            with self.subTest(method=method):
                with self.assertRaises(PermissionError):
                    guard.check_dav(method, "/pool0/data/minas-root/x",
                                    {"Destination": "/pool0/data/minas-root/y"})
        with self.assertRaises(PermissionError):
            guard.check_api("filemgr/decompress", DECOMPRESS_OK)
        guard.check_dav("PROPFIND", "/pool0/plugin/")          # 读仍然可以

    def test_clean_commands_are_allowed(self):
        for line in s06_02_clean.commands(PUBKEY) + s06_02_clean.verify_commands(PUBKEY):
            with self.subTest(line=line):
                guard.check_shell([line])
        guard.check_shell(["rm -f /tmp/ak.$$", "mv /tmp/a /tmp/b",
                           "echo x >> /etc/dropbear/authorized_keys",
                           "chmod 600 /etc/dropbear/authorized_keys",
                           "sed -i '/pattern/d' /etc/passwd",
                           "echo x >/dev/null"])

    def test_dangerous_rm_mv_and_writes_are_blocked(self):
        for line in ("rm -rf /nas/pool0/data", "rm -rf /nas", "rm -rf /data",
                     "rm -rf /data/*", "rm -rf /*", "rm -rf /", "mv /nas/pool0 /tmp/x",
                     "mv /tmp/a /nas/pool0/a", "rm -rf /tmp/../data",
                     "echo x > /nas/pool0/data/photos/a", "sed -i 's/a/b/' /data/minas-root/x",
                     "echo x | tee /data/x", "chmod 600 /nas/pool0/plugin/pluginsrc",
                     "echo x > /etc/hostname", "cp /tmp/a /etc/b",
                     "sh -c 'rm -rf /nas/pool0'", "python3 -c 'print(1)'",
                     "find /data -delete", "chown root /etc/x"):
            with self.subTest(line=line):
                with self.assertRaises(PermissionError):
                    guard.check_shell([line])


class HookTests(GuardBase):
    """三个底层出口必须在发包/建连之前调用护栏。"""

    def test_dav_request_calls_guard_before_http(self):
        guard.configure("readonly", pool="pool0")
        with mock.patch.object(c02_04_dav.c02_02_http, "request") as http:
            with self.assertRaises(PermissionError):
                c02_04_dav.request(None, "h", "Basic x", "PUT", "/pool0/data/minas-root/x",
                                   body=b"x")
            http.assert_not_called()
            http.return_value = (207, b"")
            code, _body = c02_04_dav.request(None, "h", "Basic x", "PROPFIND",
                                             "/pool0/plugin/", {"Depth": "1"})
            self.assertEqual(code, 207)
            http.assert_called_once()

    def test_post_json_calls_guard_before_http(self):
        guard.configure("readonly", pool="pool0")
        with mock.patch.object(c02_03_api.c02_02_http, "request") as http:
            with self.assertRaises(PermissionError):
                c02_03_api.post_json(None, "h", "filemgr/decompress", DECOMPRESS_OK)
            http.assert_not_called()
            http.return_value = (200, b'{"code": 0, "data": {"ok": true}}')
            self.assertEqual(c02_03_api.post_json(None, "h", "system/get_system_version", {})["code"], 0)
            http.assert_called_once()

    def test_shell_run_calls_guard_before_connect(self):
        guard.configure("readonly", pool="pool0")
        with mock.patch.object(c04_01_raw.socket, "create_connection") as connect:
            with self.assertRaises(PermissionError):
                c04_01_raw.run("h", 2323, ["rm -rf /tmp/x"])
            connect.assert_not_called()

            class FakeSocket:
                def __init__(self):
                    self.sent = []

                def settimeout(self, _timeout):
                    pass

                def recv(self, _size):
                    return b""

                def sendall(self, data):
                    self.sent.append(data)

                def close(self):
                    pass

            fake = FakeSocket()
            connect.return_value = fake
            with mock.patch.object(c04_01_raw.time, "sleep", return_value=None):
                c04_01_raw.run("h", 2323, ["cat /etc/passwd 2>/dev/null"], wait=0.0, timeout=1)
            self.assertEqual(fake.sent, [b"cat /etc/passwd 2>/dev/null\n"])


class FakeTerminalSocket:
    """2323 连接的替身：记录发送内容，按序吐出预设输出，close() 后 recv 返回空。"""

    def __init__(self, chunks):
        self.sent = []
        self.chunks = list(chunks)
        self.closed = threading.Event()
        self.timeouts = []

    def settimeout(self, timeout):
        self.timeouts.append(timeout)

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, size):
        if self.chunks:
            return self.chunks.pop(0)
        if self.closed.wait(0.01):
            return b""
        raise socket.timeout("idle")

    def shutdown(self, how):
        pass

    def close(self):
        self.closed.set()


class GatedStdin(io.StringIO):
    """第一行先等对端提示符写出来，避免读线程还没启动主线程就 EOF 关连接。"""

    def __init__(self, text, ready):
        super().__init__(text)
        self._ready = ready
        self._first = True

    def readline(self, *args, **kwargs):
        if self._first:
            self._first = False
            deadline = time.time() + 2
            while time.time() < deadline and not self._ready():
                time.sleep(0.005)
        return super().readline(*args, **kwargs)


class FakeStdout:
    def __init__(self):
        self.buffer = io.BytesIO()


class FakeKeyboard:
    """msvcrt 替身：按给定按键序列返回。"""

    def __init__(self, keys):
        self.keys = list(keys)

    def kbhit(self):
        return bool(self.keys)

    def getwch(self):
        if not self.keys:
            raise AssertionError("不应在没有按键时阻塞等待")
        return self.keys.pop(0)


class InteractiveTests(unittest.TestCase):
    """c04_01_raw.interactive：连上先发换行，逐行转发，后台线程原样回写 stdout。"""

    def _run(self, chunks, stdin_text):
        fake = FakeTerminalSocket(chunks)
        stdout = FakeStdout()
        stdin = GatedStdin(stdin_text, lambda: bool(stdout.buffer.getvalue()))
        connect = mock.Mock(return_value=fake)
        with mock.patch.object(c04_01_raw.socket, "create_connection", connect), \
                mock.patch.object(c04_01_raw.sys, "stdin", stdin), \
                mock.patch.object(c04_01_raw.sys, "stdout", stdout):
            c04_01_raw.interactive("10.0.0.2", 2323, timeout=3)
        return fake, stdout, connect

    def test_sends_newline_and_forwards_each_line(self):
        fake, stdout, connect = self._run([b"root@nas:~# "], "id\nexit\n")
        connect.assert_called_once_with(("10.0.0.2", 2323), timeout=3)
        self.assertEqual(fake.sent, [b"\n", b"id\n", b"exit\n"])
        self.assertEqual(stdout.buffer.getvalue(), b"root@nas:~# ")
        self.assertEqual(fake.timeouts, [0.5])

    def test_connect_failure_propagates_oserror(self):
        with mock.patch.object(c04_01_raw.socket, "create_connection",
                               side_effect=OSError("refused")):
            with self.assertRaises(OSError):
                c04_01_raw.interactive("h", 2323)

    def test_windows_tty_exits_when_remote_closes_without_keypress(self):
        fake = FakeTerminalSocket([b""])
        keyboard = mock.Mock()
        keyboard.kbhit.return_value = False
        keyboard.getwch.side_effect = AssertionError("远端断开后不应再等按键")

        class TtyInput:
            def isatty(self):
                return True

        with mock.patch.object(c04_01_raw.socket, "create_connection", return_value=fake), \
                mock.patch.object(c04_01_raw.sys, "stdin", TtyInput()), \
                mock.patch.object(c04_01_raw.sys, "stdout", FakeStdout()), \
                mock.patch.object(c04_01_raw.os, "name", "nt"), \
                mock.patch.dict(sys.modules, {"msvcrt": keyboard}):
            c04_01_raw.interactive("10.0.0.2", 2323, timeout=3)
        self.assertEqual(fake.sent, [b"\n"])
        keyboard.getwch.assert_not_called()

    def test_windows_tty_translates_keys_and_stops_on_ctrl_c(self):
        fake = FakeTerminalSocket([b"root@nas:~# "])
        keyboard = FakeKeyboard(["\x00", "H", "\r", "\x08", "a", "\x03"])

        class TtyInput:
            def isatty(self):
                return True

        with mock.patch.object(c04_01_raw.socket, "create_connection", return_value=fake), \
                mock.patch.object(c04_01_raw.sys, "stdin", TtyInput()), \
                mock.patch.object(c04_01_raw.sys, "stdout", FakeStdout()), \
                mock.patch.object(c04_01_raw.os, "name", "nt"), \
                mock.patch.dict(sys.modules, {"msvcrt": keyboard}):
            c04_01_raw.interactive("10.0.0.2", 2323, timeout=3)
        self.assertEqual(fake.sent, [b"\n", b"\n", b"\x7f", b"a"])


class MainModeTests(GuardBase):
    def mode(self, *argv):
        return app.guard_mode(app.parse_args(list(argv)))

    def test_modes_follow_the_runtime_branch(self):
        self.assertEqual(self.mode("--clean"), "clean")
        self.assertEqual(self.mode("--shell"), "readonly")
        self.assertEqual(self.mode("--dry-run"), "readonly")
        self.assertEqual(self.mode("--status"), "readonly")
        self.assertEqual(self.mode("--status", "--probe-write", "--yes"), "swap")
        self.assertEqual(self.mode("--stage-only"), "sandbox")
        self.assertEqual(self.mode("--restore"), "swap")
        self.assertEqual(self.mode(), "swap")

    def test_main_configures_guard_before_any_dispatch(self):
        cases = (
            (["--clean"], "clean", None),
            (["--shell"], "readonly", "pool0"),
            (["--dry-run"], "readonly", "pool0"),
            (["--status"], "readonly", "pool0"),
            (["--status", "--probe-write", "--yes"], "swap", "pool0"),
            (["--stage-only"], "sandbox", "pool0"),
            (["--restore", "--yes"], "swap", "pool0"),
            (["--yes"], "swap", "pool0"),
        )
        for argv, expected_mode, expected_pool in cases:
            with self.subTest(argv=argv):
                with mock.patch.object(app.c02_05_guard, "configure") as configure, \
                        mock.patch.object(app, "Console"), \
                        mock.patch.object(app, "run_clean", return_value=0), \
                        mock.patch.object(app, "run_discovery", side_effect=RuntimeError("stop")):
                    app.main(argv)
                configure.assert_called_once_with(expected_mode, pool=expected_pool)


class NotATty:
    def isatty(self):
        return False


class ATty:
    def isatty(self):
        return True


class MenuTests(GuardBase):
    """--menu：先选菜单，再按所选参数配置护栏并分发到对应入口。"""

    FOUND = {"cert_dir": "minasCert", "cert_count": 1, "host": "10.0.0.2",
             "server_name": "nas.u.d.0", "item": {"uid": "u1", "did": "d1"},
             "attempts": []}

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(sys, "stdin", ATty())
        patcher.start()
        self.addCleanup(patcher.stop)

    def _ui(self, *choices):
        ui = mock.Mock()
        ui.choose.side_effect = list(choices)
        return ui

    def test_choices_map_to_guard_modes(self):
        expected = {"1": ("status", "readonly"), "2": ("dry_run", "readonly"),
                    "3": (None, "swap"), "4": ("restore", "swap"), "5": ("clean", "clean"),
                    "6": ("shell", "readonly")}
        for choice, (flag, mode) in expected.items():
            with self.subTest(choice=choice):
                args = app.parse_args(["--menu"])
                ui = self._ui(choice)
                self.assertEqual(app.apply_menu(args, ui), choice)
                ui.choose.assert_called_once()
                if flag:
                    self.assertTrue(getattr(args, flag))
                else:
                    self.assertFalse(args.status or args.dry_run or args.stage_only
                                     or args.restore or args.clean or args.shell)
                self.assertEqual(app.guard_mode(args), mode)

    def test_explicit_mode_skips_menu(self):
        for flag in ("--status", "--dry-run", "--stage-only", "--restore", "--clean", "--shell"):
            with self.subTest(flag=flag):
                args = app.parse_args(["--menu", flag])
                ui = mock.Mock()
                self.assertIsNone(app.apply_menu(args, ui))
                ui.choose.assert_not_called()

    def test_choice_1_status_in_readonly(self):
        seen = {}

        def status(args, ui, found):
            seen["mode"] = guard.get_mode()
            return 0

        with mock.patch.object(app, "Console", return_value=self._ui("1", "0")), \
                mock.patch.object(app, "run_discovery", return_value={}), \
                mock.patch.object(app, "run_status", side_effect=status) as status_fn, \
                mock.patch.object(app, "run_clean") as clean, \
                mock.patch.object(app, "run_preflight") as preflight:
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen["mode"], "readonly")
        status_fn.assert_called_once()
        clean.assert_not_called()
        preflight.assert_not_called()

    def test_choice_2_dry_run_in_readonly(self):
        seen = {}

        def preflight(args, ui, found):
            seen["mode"] = guard.get_mode()
            return {}

        with mock.patch.object(app, "Console", return_value=self._ui("2", "0")), \
                mock.patch.object(app, "run_discovery", return_value=dict(self.FOUND)), \
                mock.patch.object(app, "run_preflight", side_effect=preflight), \
                mock.patch.object(app, "save_summary", return_value=app.ROOT / "summary.json"), \
                mock.patch.object(app, "run_stage") as stage, \
                mock.patch.object(app, "run_full") as full, \
                mock.patch.object(app, "run_status") as status:
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen["mode"], "readonly")
        stage.assert_not_called()
        full.assert_not_called()
        status.assert_not_called()

    def test_choice_3_formal_flow_in_swap(self):
        seen = {}

        def full(args, ui, found, pre):
            seen["mode"] = guard.get_mode()
            return {"backup": "bak", "verdict": {"ok": True}, "stage": {"key": "k"}}

        with mock.patch.object(app, "Console", return_value=self._ui("3", "0")), \
                mock.patch.object(app, "run_discovery", return_value=dict(self.FOUND)), \
                mock.patch.object(app, "run_preflight", return_value={}), \
                mock.patch.object(app, "confirm_writes", return_value=True), \
                mock.patch.object(app, "run_full", side_effect=full) as full_fn, \
                mock.patch.object(app, "save_summary", return_value=app.ROOT / "summary.json"), \
                mock.patch.object(app, "run_status") as status, \
                mock.patch.object(app, "run_restore") as restore, \
                mock.patch.object(app, "run_clean") as clean:
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen["mode"], "swap")
        full_fn.assert_called_once()
        status.assert_not_called()
        restore.assert_not_called()
        clean.assert_not_called()

    def test_choice_4_restore_in_swap(self):
        seen = {}

        def restore(args, ui, found):
            seen["mode"] = guard.get_mode()
            return {"restored": True, "backup": "bak", "leftover": [], "staging_removed": True}

        with mock.patch.object(app, "Console", return_value=self._ui("4", "0")), \
                mock.patch.object(app, "run_discovery", return_value={}), \
                mock.patch.object(app, "confirm_writes", return_value=True), \
                mock.patch.object(app, "run_restore", side_effect=restore) as restore_fn, \
                mock.patch.object(app, "run_preflight") as preflight, \
                mock.patch.object(app, "run_full") as full, \
                mock.patch.object(app, "run_status") as status, \
                mock.patch.object(app, "run_clean") as clean:
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen["mode"], "swap")
        restore_fn.assert_called_once()
        preflight.assert_not_called()
        full.assert_not_called()
        status.assert_not_called()
        clean.assert_not_called()

    def test_choice_5_clean_in_clean_mode(self):
        seen = {}

        def clean(args, ui):
            seen["mode"] = guard.get_mode()
            seen["pool"] = guard.get_pool()
            return 0

        with mock.patch.object(app, "Console", return_value=self._ui("5", "0")), \
                mock.patch.object(app, "run_clean", side_effect=clean) as clean_fn, \
                mock.patch.object(app, "run_discovery", side_effect=AssertionError("不应探测设备")):
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen, {"mode": "clean", "pool": None})
        clean_fn.assert_called_once()

    def test_choice_0_exits_without_network_or_guard(self):
        ui = self._ui("0")
        with mock.patch.object(app, "Console", return_value=ui), \
                mock.patch.object(app.c02_05_guard, "configure") as configure, \
                mock.patch.object(app, "run_discovery") as discovery, \
                mock.patch.object(app, "run_clean") as clean, \
                mock.patch.object(app, "run_status") as status:
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        ui.ok.assert_called_once_with("已退出，设备没有被改动。")
        configure.assert_not_called()
        discovery.assert_not_called()
        clean.assert_not_called()
        status.assert_not_called()

    def test_menu_falls_back_to_1_for_non_tty(self):
        with mock.patch.object(sys, "stdin", NotATty()), \
                mock.patch.object(app, "Console", lambda: Console(stream=io.StringIO())), \
                mock.patch.object(app, "run_discovery", return_value={}), \
                mock.patch.object(app, "run_status", return_value=0) as status:
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        status.assert_called_once()
        self.assertEqual(guard.get_mode(), "readonly")
        self.assertEqual(guard.get_pool(), "pool0")

    def test_menu_selection_happens_before_guard_configure(self):
        events = []
        responses = iter(["1", "0"])
        ui = self._ui()

        def choose(*_a, **_k):
            events.append(("choose", guard.get_mode()))
            return next(responses)

        ui.choose.side_effect = choose
        real_configure = guard.configure

        def configure(mode, pool=None):
            events.append(("configure", mode))
            real_configure(mode, pool=pool)

        with mock.patch.object(app, "Console", return_value=ui), \
                mock.patch.object(app.c02_05_guard, "configure", side_effect=configure), \
                mock.patch.object(app, "run_discovery", return_value={}), \
                mock.patch.object(app, "run_status", return_value=0):
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        # 第二轮菜单前护栏已复位回默认 swap，再选 0 退出
        self.assertEqual(events, [("choose", "swap"), ("configure", "readonly"),
                                  ("choose", "swap")])

    def test_non_tty_runs_default_once_without_loop(self):
        ui = self._ui("2", "0")            # 若误走菜单会选到 2 并循环
        with mock.patch.object(sys, "stdin", NotATty()), \
                mock.patch.object(app, "Console", return_value=ui), \
                mock.patch.object(app, "run_discovery", return_value={}), \
                mock.patch.object(app, "run_status", return_value=0) as status, \
                mock.patch.object(app, "run_preflight") as preflight:
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        status.assert_called_once()
        preflight.assert_not_called()
        ui.choose.assert_not_called()
        self.assertEqual(guard.get_mode(), "readonly")
        self.assertEqual(guard.get_pool(), "pool0")

    def test_choice_6_shell_in_readonly(self):
        seen = {}

        def shell(args, ui):
            seen["mode"] = guard.get_mode()
            seen["host"] = args.host
            seen["port"] = args.shell_port
            return 0

        with mock.patch.object(app, "Console", return_value=self._ui("6", "0")), \
                mock.patch.object(app, "run_shell", side_effect=shell) as shell_fn, \
                mock.patch.object(app, "run_discovery") as discovery:
            rc = app.main(["--menu", "--host", "10.0.0.2"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen, {"mode": "readonly", "host": "10.0.0.2", "port": 2323})
        shell_fn.assert_called_once()
        discovery.assert_not_called()

    def test_tty_menu_loops_until_0_and_resets_round_state(self):
        seen = []
        ui = self._ui("1", "0")

        def status(args, ui_, found):
            seen.append(ui_.count)
            ui_.count = 99
            return 0

        with mock.patch.object(app, "Console", return_value=ui), \
                mock.patch.object(app, "run_discovery", return_value={}), \
                mock.patch.object(app, "run_status", side_effect=status) as status_fn:
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        status_fn.assert_called_once()
        self.assertEqual(ui.choose.call_count, 2)
        self.assertEqual(seen, [0])
        self.assertEqual(ui.count, 0)                 # 第二轮开始前计数已重置
        self.assertEqual(guard.get_mode(), "swap")    # 第二轮开始前护栏已复位
        self.assertIsNone(guard.get_pool())

    def test_tool_error_in_round_returns_to_menu(self):
        ui = self._ui("1", "0")
        with mock.patch.object(app, "Console", return_value=ui), \
                mock.patch.object(app, "run_discovery", return_value={}), \
                mock.patch.object(app, "run_status",
                                  side_effect=app.ToolError("坏了", exit_code=3)) as status:
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        status.assert_called_once()
        ui.fail.assert_called_once()
        self.assertIn("坏了", ui.fail.call_args[0][0])
        self.assertEqual(ui.choose.call_count, 2)

    def test_ordinary_exception_in_round_returns_to_menu(self):
        ui = self._ui("1", "0")
        with mock.patch.object(app, "Console", return_value=ui), \
                mock.patch.object(app, "run_discovery", return_value={}), \
                mock.patch.object(app, "run_status", side_effect=ValueError("意外")) as status:
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        status.assert_called_once()
        ui.fail.assert_called_once()
        self.assertEqual(ui.choose.call_count, 2)

    def test_ctrl_c_while_waiting_at_menu_exits_cleanly(self):
        ui = mock.Mock()
        ui.choose.side_effect = KeyboardInterrupt()
        with mock.patch.object(app, "Console", return_value=ui), \
                mock.patch.object(app.c02_05_guard, "configure") as configure, \
                mock.patch.object(app, "run_discovery") as discovery:
            rc = app.main(["--menu"])
        self.assertEqual(rc, app.EXIT_OK)
        ui.ok.assert_called_once_with("已退出，设备没有被改动。")
        configure.assert_not_called()
        discovery.assert_not_called()

    def test_round_calls_wait_return_then_top_view_before_next_menu(self):
        events = []
        ui = mock.Mock()
        responses = iter(["1", "0"])

        def choose(*_args, **_kwargs):
            events.append("choose")
            return next(responses)

        ui.choose.side_effect = choose
        ui.wait_return.side_effect = lambda *a, **k: events.append("wait_return")
        ui.top_view.side_effect = lambda *a, **k: events.append("top_view")
        with mock.patch.object(app, "Console", return_value=ui), \
                mock.patch.object(app, "run_discovery", return_value={}), \
                mock.patch.object(app, "run_status", return_value=0):
            rc = app.main(["--menu"])
        self.assertEqual(rc, 0)
        self.assertEqual(events, ["choose", "wait_return", "top_view", "choose"])

    def test_ctrl_c_while_waiting_for_return_exits_cleanly(self):
        ui = self._ui("1")
        ui.wait_return.side_effect = KeyboardInterrupt()
        with mock.patch.object(app, "Console", return_value=ui), \
                mock.patch.object(app, "run_discovery", return_value={}), \
                mock.patch.object(app, "run_status", return_value=0):
            rc = app.main(["--menu"])
        self.assertEqual(rc, app.EXIT_OK)
        self.assertIn("已退出，设备没有被改动。",
                      [call.args[0] for call in ui.ok.call_args_list])
        ui.top_view.assert_not_called()
        self.assertEqual(ui.choose.call_count, 1)


class ConfirmTextTests(GuardBase):
    """写前确认文案：还原 / 仅暂存 / 正式各用各的。"""

    FOUND = {"cert_dir": "minasCert", "cert_count": 1, "host": "10.0.0.2",
             "server_name": "nas.u.d.0", "item": {"uid": "u1", "did": "d1"},
             "attempts": [], "context": None, "auth": "Basic x"}

    def test_restore_uses_its_own_question(self):
        ui = mock.MagicMock()
        ui.ask.return_value = True
        args = app.parse_args(["--restore", "--host", "10.0.0.2"])
        with mock.patch.object(sys, "stdin", ATty()), \
                mock.patch.object(app, "run_discovery", return_value=dict(self.FOUND)), \
                mock.patch.object(app, "run_restore",
                                  return_value={"restored": False, "backup": None,
                                                "leftover": [], "staging_removed": True}):
            rc = app._dispatch(args, ui)
        self.assertEqual(rc, app.EXIT_OK)
        ui.ask.assert_called_once_with("确认在这台设备上还原官方插件目录吗？", default=False)

    def test_stage_only_uses_its_own_question(self):
        ui = mock.MagicMock()
        ui.ask.return_value = True
        args = app.parse_args(["--stage-only", "--host", "10.0.0.2"])
        with mock.patch.object(sys, "stdin", ATty()), \
                mock.patch.object(app, "run_discovery", return_value=dict(self.FOUND)), \
                mock.patch.object(app, "run_preflight", return_value={"pool": "pool0"}), \
                mock.patch.object(app, "run_stage", return_value={"key": "k"}) as stage, \
                mock.patch.object(app, "save_summary", return_value=app.ROOT / "summary.json"), \
                mock.patch.object(app.s04_01_stage, "remove_staging", return_value=True):
            rc = app._dispatch(args, ui)
        self.assertEqual(rc, app.EXIT_OK)
        ui.ask.assert_called_once_with("确认在这台设备上写入暂存文件并校验吗？", default=False)
        stage.assert_called_once()

    def test_formal_mode_keeps_default_question(self):
        ui = mock.MagicMock()
        ui.ask.return_value = True
        args = app.parse_args([])
        with mock.patch.object(sys, "stdin", ATty()):
            self.assertTrue(app.confirm_writes(args, ui, dict(self.FOUND)))
        ui.ask.assert_called_once_with("在这台设备上写入并尝试提权吗？", default=False)


class RunShellTests(GuardBase):
    """--shell：地址来源、无鉴权提醒与连接失败提示。"""

    def test_explicit_host_is_stripped_and_interactive_called(self):
        ui = mock.MagicMock()
        args = app.parse_args(["--shell", "--host", "  10.0.0.2  "])
        with mock.patch.object(app, "run_discovery") as discovery, \
                mock.patch.object(app.c04_01_raw, "interactive") as interactive:
            rc = app.run_shell(args, ui)
        self.assertEqual(rc, app.EXIT_OK)
        discovery.assert_not_called()
        interactive.assert_called_once_with("10.0.0.2", 2323)
        warnings = " ".join(str(call.args[0]) for call in ui.warn.call_args_list)
        self.assertIn("无鉴权", warnings)
        self.assertIn("exit", warnings)
        self.assertIn("/nas", warnings)
        self.assertIn("/data", warnings)

    def test_without_host_uses_certified_discovery(self):
        ui = mock.MagicMock()
        args = app.parse_args(["--shell"])
        with mock.patch.object(app, "run_discovery",
                               return_value={"host": "10.0.0.9"}) as discovery, \
                mock.patch.object(app.c04_01_raw, "interactive") as interactive:
            rc = app.run_shell(args, ui)
        self.assertEqual(rc, app.EXIT_OK)
        discovery.assert_called_once()
        interactive.assert_called_once_with("10.0.0.9", 2323)

    def test_empty_host_is_rejected(self):
        ui = mock.MagicMock()
        args = app.parse_args(["--shell", "--host", "   "])
        with mock.patch.object(app, "run_discovery") as discovery, \
                mock.patch.object(app.c04_01_raw, "interactive") as interactive:
            with self.assertRaises(app.ToolError) as ctx:
                app.run_shell(args, ui)
        self.assertEqual(ctx.exception.exit_code, app.EXIT_PRECONDITION)
        discovery.assert_not_called()
        interactive.assert_not_called()

    def test_connection_failure_tells_to_escalate_first(self):
        ui = mock.MagicMock()
        args = app.parse_args(["--shell", "--host", "10.0.0.2"])
        with mock.patch.object(app.c04_01_raw, "interactive",
                               side_effect=OSError("refused")):
            with self.assertRaises(app.ToolError) as ctx:
                app.run_shell(args, ui)
        self.assertEqual(ctx.exception.exit_code, app.EXIT_PRECONDITION)
        self.assertIn("[3]", ctx.exception.next_step)


class LauncherTextTests(unittest.TestCase):
    def test_launcher_is_ascii_and_opens_gui_by_default(self):
        text = c05_01_bundle.LAUNCHER_TEXT
        self.assertIn('"%PY%" -X utf8 "{entry}" --gui', text)
        self.assertIn('"%PY%" -X utf8 "{entry}" %*', text)
        self.assertNotIn("--status", text)
        text.encode("ascii")
        raw = c05_01_bundle._summary_crlf(text.replace("{entry}", "minas-root.pyz"))
        raw.encode("ascii")
        self.assertNotIn(b"\n", raw.encode("ascii").replace(b"\r\n", b""))


class HaRemoteGuardTests(GuardBase):
    """ha_remote 模式：只放行 HA 远程访问白名单路径与命令，其余写操作全拦截。"""

    def setUp(self):
        super().setUp()
        guard.configure("ha_remote", pool="pool0")

    def test_webdav_and_api_writes_are_blocked(self):
        for method in ("PUT", "MKCOL", "MOVE", "DELETE"):
            with self.subTest(method=method):
                with self.assertRaises(PermissionError):
                    guard.check_dav(method, "/pool0/data/minas-root/x",
                                    {"Destination": "/pool0/data/minas-root/y"})
        with self.assertRaises(PermissionError):
            guard.check_api("filemgr/decompress", DECOMPRESS_OK)
        guard.check_dav("PROPFIND", "/pool0/plugin/")
        guard.check_api("system/get_system_version", {})

    def test_generated_commands_pass(self):
        groups = (
            ha_remote.install_commands("100001", "pool0", 8123),
            ha_remote.uninstall_commands("100001"),
            ha_remote.verify_commands("100001", "pool0", 8123),
            ha_remote.verify_commands(),
        )
        for lines in groups:
            for line in lines:
                with self.subTest(line=line):
                    guard.check_shell([line])

    def test_out_of_bounds_and_unauthorized_commands_are_blocked(self):
        for line in (
            "rm -rf /nas/pool0/data",
            "rm -rf /etc",
            "rm -rf /etc/nginx/conf.d/luci",
            "rm -rf /data/ha-remote/../etc/passwd",
            "python3 -c 'print(1)'",
            "/usr/bin/python3 /data/ha-remote/apply.py --evil",
            "/usr/sbin/nginx -s stop",
            "/data/docker/docker restart other",
            "base64 -d /etc/passwd",
            "echo x > /etc/passwd",
            "chmod 777 /data/ha-remote/apply.py",
            "cp /tmp/haremote.b64 /etc/nginx/conf.d/luci/ha_proxy.conf",
            "systemctl stop docker.service",
        ):
            with self.subTest(line=line):
                with self.assertRaises(PermissionError):
                    guard.check_shell([line])


class SentinelTests(GuardBase):
    def test_stage_writes_sandbox_sentinel_after_mkcol(self):
        base = "/pool0/data/minas-root"
        calls = []
        cgi_text = "#!/bin/bash\necho hi\n"

        def request(context, host, auth, method, path, headers=None, body=None,
                    timeout=20, server_name=None):
            calls.append((method, path, body))
            if method == "PROPFIND":
                return 404, b""
            if method == "GET":
                return 200, cgi_text.encode()
            if method == "DELETE":
                return 204, b""
            if method in ("MKCOL", "PUT"):
                return 201, b""
            return 204, b""

        with mock.patch.object(s04_01_stage.dav, "request", side_effect=request), \
                mock.patch.object(s04_01_stage.c02_03_api, "post_json",
                                  return_value={"code": 0}):
            staged = s04_01_stage.stage(None, "h", "auth", "pool0", "u1", "baidupan",
                                        "payload", cgi_text, poll_seconds=0)

        self.assertEqual(s04_01_stage.SENTINEL, ".minas_sandbox")
        puts = [path for method, path, _body in calls if method == "PUT"]
        self.assertEqual(puts[0], base + "/.minas_sandbox")
        sentinel_body = [body for method, path, body in calls
                         if method == "PUT" and path == base + "/.minas_sandbox"][0]
        self.assertTrue(sentinel_body)
        self.assertIn(base + "/r", puts)
        self.assertIn(base + "/baidupan.zip", puts)
        mkcol_index = max(i for i, (method, _p, _b) in enumerate(calls) if method == "MKCOL")
        sentinel_index = next(i for i, (method, p, _b) in enumerate(calls)
                              if method == "PUT" and p == base + "/.minas_sandbox")
        self.assertGreater(sentinel_index, mkcol_index)
        self.assertEqual(staged["base"], base)

    def _tree(self, *extra):
        base = "/pool0/data/minas-root"
        hrefs = [base + "/", base + "/.minas_sandbox", base + "/r", base + "/out/",
                 base + "/done", base + "/baidupan.zip"] + list(extra)
        return 207, propfind_xml(*hrefs)

    def test_foreign_and_remove_staging_recognize_the_sentinel(self):
        with mock.patch.object(s04_01_stage.dav, "request",
                               return_value=self._tree()) as request:
            self.assertEqual(s04_01_stage._foreign(None, "h", "auth", "pool0", "baidupan", None),
                             set())
        status = self._tree()

        def by_method(context, host, auth, method, path, headers=None, body=None,
                      timeout=20, server_name=None):
            return status if method == "PROPFIND" else (204, b"")

        with mock.patch.object(s04_01_stage.dav, "request", side_effect=by_method) as request:
            self.assertTrue(s04_01_stage.remove_staging(None, "h", "auth", "pool0"))
            request.assert_any_call(None, "h", "auth", "DELETE", "/pool0/data/minas-root/",
                                    server_name=None)

    def test_foreign_entry_still_blocks_cleanup(self):
        status = self._tree("/pool0/data/minas-root/evil.txt")
        with mock.patch.object(s04_01_stage.dav, "request", return_value=status):
            self.assertEqual(s04_01_stage._foreign(None, "h", "auth", "pool0", "baidupan", None),
                             {"evil.txt"})
            with self.assertRaises(OSError):
                s04_01_stage.remove_staging(None, "h", "auth", "pool0")


class TreeDav:
    """按「路径 → 一级子条目」响应 PROPFIND 的假 WebDAV（真实解析器仍然在用）。"""

    def __init__(self, tree, top_code=207):
        self.tree = {path.rstrip("/"): list(children) for path, children in tree.items()}
        self.top_code = top_code
        self.calls = []

    def request(self, context, host, auth, method, path, headers=None, body=None,
                timeout=20, server_name=None):
        self.calls.append((method, path, dict(headers or {})))
        if method != "PROPFIND":
            return 204, b""
        url = path.rstrip("/")
        children = self.tree.get(url)
        if children is None:
            if url == "/pool0/plugin/pluginsrc" and self.top_code != 207:
                return self.top_code, b""
            return 404, b""
        hrefs = [url + "/"] + ["%s/%s/" % (url, name) for name in children]
        return 207, propfind_xml(*hrefs)

    def methods(self):
        return [call[0] for call in self.calls]


class RollbackTests(GuardBase):
    BACKUP = "pluginsrc_bak_20261221_ab12"
    SRC = "/pool0/plugin/pluginsrc"

    def _rollback(self, fake):
        with mock.patch.object(s05_01_swap.dav, "request", side_effect=fake.request):
            return s05_01_swap._rollback(None, "h", "auth", "pool0", self.BACKUP)

    def test_refuses_to_delete_foreign_pluginsrc(self):
        fake = TreeDav({self.SRC: ["baidupan", "thirddockstore"]})
        self.assertFalse(self._rollback(fake))
        self.assertTrue(fake.calls)
        self.assertEqual(set(fake.methods()), {"PROPFIND"})    # 一个 DELETE/MOVE 都不能发
        self.assertTrue(all(call[2].get("Depth") == "1" for call in fake.calls))

    def test_refuses_when_leaf_is_not_ours(self):
        fake = TreeDav({
            self.SRC: ["baidupan"],
            self.SRC + "/baidupan": ["ui"],
            self.SRC + "/baidupan/ui": ["baidupan.cgi", "index.html"],
        })
        self.assertFalse(self._rollback(fake))
        self.assertEqual(set(fake.methods()), {"PROPFIND"})

    def test_refuses_when_deeper_probe_fails(self):
        fake = TreeDav({self.SRC: ["baidupan"]})
        self.assertFalse(self._rollback(fake))
        self.assertEqual(set(fake.methods()), {"PROPFIND"})

    def test_allows_delete_for_own_empty_tree(self):
        fake = TreeDav({
            self.SRC: ["baidupan"],
            self.SRC + "/baidupan": ["ui"],
            self.SRC + "/baidupan/ui": ["baidupan.cgi"],
        })
        self.assertTrue(self._rollback(fake))
        self.assertEqual(fake.methods(),
                         ["PROPFIND", "PROPFIND", "PROPFIND", "DELETE", "MOVE"])
        self.assertTrue(all(call[2].get("Depth") == "1" for call in fake.calls[:3]))

    def test_allows_delete_for_empty_dir_and_skips_delete_on_404(self):
        empty = TreeDav({self.SRC: []})
        self.assertTrue(self._rollback(empty))
        self.assertEqual(empty.methods(), ["PROPFIND", "DELETE", "MOVE"])

        missing = TreeDav({})
        self.assertTrue(self._rollback(missing))
        self.assertEqual(missing.methods(), ["PROPFIND", "MOVE"])

    def test_propfind_error_refuses_delete(self):
        with mock.patch.object(s05_01_swap.dav, "request", return_value=(500, b"")) as request:
            self.assertFalse(s05_01_swap._rollback(None, "h", "auth", "pool0", self.BACKUP))
        self.assertEqual(request.call_count, 1)


if __name__ == "__main__":
    unittest.main()
