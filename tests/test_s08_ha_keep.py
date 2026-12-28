"""test_s08_ha_keep — HA 挂载修复与 App 图标双保活的离线单测（不联网、不连真机）。"""
import base64
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

import minas_root.cli as app
from minas_root.transport import guard
from minas_root import ha_keep as keep
from minas_root import ha_remote as remote

UID = "100001"
HOST = "192.168.1.100"
POOL = "pool0"
PORT = 8123

FOUND = {"cert_dir": "minasCert", "cert_count": 1, "host": HOST,
         "server_name": "nas.u.d.0", "item": {"uid": UID, "did": "d1"},
         "attempts": [], "context": None, "auth": "Basic x"}

INSTALL_FIELDS = {
    "TIMER": "active", "SERVICE": "inactive", "FAILED": "inactive",
    "UNITS": "2", "KEEP": "5", "UI": "2", "LINK": "1", "ICON": "1",
    "BOOT_TIMER": "1", "CARD_CENTER": "1",
    "LIST": "1", "STATUS": "1", "STATUS_OK": "1",
}
UNINSTALL_FIELDS = {
    "TIMER": "inactive", "SERVICE": "inactive", "FAILED": "inactive",
    "UNITS": "0", "KEEP": "0", "UI": "0", "LINK": "0", "ICON": "0",
    "BOOT_TIMER": "0", "CARD_CENTER": "0",
    "LIST": "0", "STATUS": "0",
}


def markers(fields):
    return "".join("__HA_%s__=%s\n" % (key, value) for key, value in fields.items())


def load_module(text, name):
    """把渲染出的 Python 源码装进独立命名空间，绝不执行 __main__。"""
    namespace = {"__name__": "ha_keep_test_%s" % name.replace(".", "_")}
    exec(compile(text, name, "exec"), namespace)
    return namespace


class Isolation:
    """每个用例独立的临时目录。"""

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        return Path(self._tmp.name)

    def __exit__(self, *exc):
        self._tmp.cleanup()


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.data


class FakeUrlOpen:
    def __init__(self, data=b"\x89PNG fake"):
        self.data = data
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return FakeResponse(self.data)


class ValidationTests(unittest.TestCase):
    def test_valid_inputs(self):
        assets = keep.render_assets(UID, HOST, POOL, PORT)
        self.assertEqual(set(assets), {
            "index.html", "homeassistant.cgi", "ensure.py",
            "ha-keep.service", "ha-keep.timer"})
        # 数字形式的 uid 也接受，统一转成字符串
        self.assertIn('UID = "100001"', keep.render_assets(100001, HOST)["ensure.py"])

    def test_uid_must_be_1_to_20_digits(self):
        for bad in ("", "abc", "12a", "1" * 21, "12 3", "１２３", None, True):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    keep.render_assets(bad, HOST)
                with self.assertRaises(ValueError):
                    keep.uninstall_commands(bad)

    def test_host_pool_port_validation(self):
        for bad in ("", "host name", "host/path", "a" * 65, "host\n", None, 123):
            with self.subTest(host=bad):
                with self.assertRaises(ValueError):
                    keep.render_assets(UID, bad)
        for bad in ("", "pool-0", "a" * 17, "pool 0", None):
            with self.subTest(pool=bad):
                with self.assertRaises(ValueError):
                    keep.render_assets(UID, HOST, bad)
        for bad in (0, 65536, -1, "8123", True, None, 1.5):
            with self.subTest(port=bad):
                with self.assertRaises(ValueError):
                    keep.render_assets(UID, HOST, POOL, bad)
        with self.assertRaises(ValueError):
            keep.install_commands("abc", HOST)


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.assets = keep.render_assets(UID, HOST, POOL, PORT)

    def test_index_is_dark_card_with_button_and_status_slot(self):
        page = self.assets["index.html"]
        self.assertIn("/plugin/icon/homeassistant.icon", page)
        self.assertIn('href="http://%s:%d/"' % (HOST, PORT), page)
        self.assertIn('target="_blank"', page)
        self.assertIn('rel="noopener"', page)
        self.assertIn("打开 Home Assistant", page)
        self.assertIn("overflow: hidden", page)
        self.assertIn("#1c1c1e", page)
        self.assertIn("__STATUS_HTML__", page)
        self.assertNotIn("__HOST__", page)
        self.assertNotIn("__HA_PORT__", page)

    def test_cgi_reads_index_and_status(self):
        cgi = self.assets["homeassistant.cgi"]
        compile(cgi, "homeassistant.cgi", "exec")
        self.assertIn('KEEP_DIR = "/data/ha-keep"', cgi)
        self.assertIn("index.html", cgi)
        self.assertIn("status.json", cgi)
        self.assertIn("green", cgi)
        self.assertIn("yellow", cgi)

    def test_ensure_is_stdlib_patrol_script(self):
        source = self.assets["ensure.py"]
        compile(source, "ensure.py", "exec")
        for needle in ("urllib.request", "--uninstall", "tmpfs", "os.replace",
                       "stale-bind", "--boot", "BOOT_WAIT_SECONDS",
                       "stat\", \"-c\", \"%d:%i\"",
                       "ICON_URL = \"http://127.0.0.1:%d/static/icons/favicon-192x192.png\""
                       " % HA_PORT", "HA_PORT = %d" % PORT):
            self.assertIn(needle, source)
        # 设备 systemd 的 PATH 不含 /data/docker，Docker 调用必须是绝对路径优先
        self.assertIn('DOCKER_BIN = ("/data/docker/docker" if '
                      'os.path.isfile("/data/docker/docker")', source)
        self.assertIn('shutil.which("docker")', source)
        self.assertNotIn('["docker",', source)

    def test_systemd_units(self):
        service = self.assets["ha-keep.service"]
        timer = self.assets["ha-keep.timer"]
        self.assertIn("Type=oneshot", service)
        self.assertIn("ExecStart=/usr/bin/python3 /data/ha-keep/ensure.py --boot", service)
        self.assertIn("After=local-fs.target docker.service nas-%s.mount" % POOL, service)
        self.assertIn("[Install]", service)
        self.assertIn("WantedBy=multi-user.target nas-%s.mount" % POOL, service)
        self.assertNotIn("__POOL__", service)
        self.assertIn("OnBootSec=45s", timer)
        self.assertIn("OnUnitActiveSec=5min", timer)
        self.assertIn("Unit=ha-keep.service", timer)
        self.assertIn("WantedBy=multi-user.target timers.target", timer)

    def test_cgi_renders_green_yellow_and_missing_status(self):
        namespace = load_module(self.assets["homeassistant.cgi"], "homeassistant.cgi")
        with Isolation() as tmp:
            index = tmp / "index.html"
            index.write_text("<p>__STATUS_HTML__</p>", encoding="utf-8")
            status = tmp / "status.json"
            status.write_text(json.dumps({"ok": True, "time": "2026-12-24T23:00:00",
                                          "mount": "bind"}), encoding="utf-8")
            namespace["INDEX_PATH"] = str(index)
            namespace["STATUS_PATH"] = str(status)
            out = io.StringIO()
            with mock.patch.object(sys, "stdout", out):
                namespace["main"]()
            text = out.getvalue()
            self.assertIn("Content-Type: text/html; charset=utf-8", text)
            self.assertNotIn("__STATUS_HTML__", text)
            self.assertIn("dot green", text)
            self.assertIn("保活守护正常 · 挂载正常", text)
            self.assertIn("<br>最近巡检：12-24 23:00", text)
            self.assertNotIn("容器 /config 挂载", text)
            self.assertNotIn("App 清单", text)

            status.write_text(json.dumps({"ok": False, "errors": ["icon fetch: boom"]}),
                              encoding="utf-8")
            self.assertIn("dot yellow", namespace["status_html"]())
            status.unlink()
            self.assertIn("dot yellow", namespace["status_html"]())

    def test_cgi_status_is_two_compact_lines(self):
        namespace = load_module(self.assets["homeassistant.cgi"], "homeassistant.cgi")
        with Isolation() as tmp:
            status = tmp / "status.json"
            namespace["STATUS_PATH"] = str(status)

            status.write_text(json.dumps({
                "ok": True, "time": "2026-12-29T00:59:20", "mount": "bind",
                "restarted": False, "list": "present"}), encoding="utf-8")
            ok_html = namespace["status_html"]()
            self.assertIn('<span class="dot green"></span>保活守护正常 · 挂载正常', ok_html)
            self.assertIn("<br>最近巡检：12-29 00:59", ok_html)
            self.assertNotIn("容器 /config 挂载", ok_html)
            self.assertNotIn("App 清单", ok_html)

            status.write_text(json.dumps({
                "ok": True, "time": "2026-12-29T00:59:20", "mount": "stale-bind",
                "restarted": True}), encoding="utf-8")
            self.assertIn("保活守护正常 · 已修复挂载", namespace["status_html"]())

            status.write_text(json.dumps({
                "ok": True, "time": "2026-12-29T00:59:20", "mount": "tmpfs",
                "restarted": False}), encoding="utf-8")
            self.assertIn("保活守护正常 · 挂载异常", namespace["status_html"]())

            status.write_text(json.dumps({
                "ok": False, "time": "2026-12-29T00:59:20",
                "errors": ["icon fetch: boom", "link: denied", "third: hidden"]}),
                encoding="utf-8")
            bad_html = namespace["status_html"]()
            self.assertIn('<span class="dot yellow"></span>', bad_html)
            self.assertIn("icon fetch: boom", bad_html)
            self.assertIn("link: denied", bad_html)
            self.assertNotIn("third: hidden", bad_html)
            self.assertIn("<br>最近巡检：12-29 00:59", bad_html)

            # 时间格式不符时原样回退，不丢信息
            status.write_text(json.dumps({
                "ok": True, "time": "昨天 12:00", "mount": "bind"}), encoding="utf-8")
            self.assertIn("最近巡检：昨天 12:00", namespace["status_html"]())


class CrossModuleCardTests(unittest.TestCase):
    """s08 渲染的卡片交给 s09 远程按钮注入/移除逻辑，必须可精确往返。"""

    def setUp(self):
        self.card = keep.render_assets(UID, HOST, POOL, PORT)["index.html"]
        self.ns = load_module(remote.render_assets(UID, POOL, PORT)["apply.py"], "apply.py")

    def test_remote_button_roundtrip_on_rendered_card(self):
        injected = self.ns["_insert_button"](self.card)
        for needle in ("打开 Home Assistant", "远程访问 Home Assistant",
                       "overflow: hidden", "#1c1c1e", 'href="/"'):
            self.assertIn(needle, injected)
        self.assertNotIn("HA_REMOTE_BTN", self.card)
        self.assertEqual(self.ns["_strip_button"](injected), self.card)
        # 重复注入幂等：先移除再注入与首次结果一致
        self.assertEqual(self.ns["_insert_button"](self.ns["_strip_button"](injected)), injected)

    def test_remote_card_enable_disable_roundtrip(self):
        with Isolation() as tmp:
            keep_dir = tmp / "ha-keep"
            keep_dir.mkdir()
            card_path = keep_dir / "index.html"
            card_path.write_text(self.card, encoding="utf-8")
            ui_dir = tmp / "ui"
            ui_dir.mkdir()
            ns = load_module(remote.render_assets(UID, POOL, PORT)["apply.py"], "apply.py")
            ns.update({
                "KEEP_DIR": str(keep_dir),
                "CARD_PATH": str(card_path),
                "CARD_BACKUP": str(card_path) + ".bak-ha-remote",
                "UI_DIR": str(ui_dir),
                "UI_CARD": str(ui_dir / "index.html"),
            })
            self.assertEqual(ns["_enable_card"](), "added")
            text = card_path.read_text(encoding="utf-8")
            for needle in ("打开 Home Assistant", "远程访问 Home Assistant",
                           "overflow: hidden", "#1c1c1e"):
                self.assertIn(needle, text)
            self.assertEqual((ui_dir / "index.html").read_text(encoding="utf-8"), text)
            self.assertEqual(ns["_enable_card"](), "present")
            self.assertEqual(card_path.read_text(encoding="utf-8"), text)
            self.assertEqual(ns["_disable_card"](), "removed")
            self.assertEqual(card_path.read_text(encoding="utf-8"), self.card)
            self.assertEqual((ui_dir / "index.html").read_text(encoding="utf-8"), self.card)


class EnsureScriptTests(unittest.TestCase):
    def setUp(self):
        self.assets = keep.render_assets(UID, HOST, POOL, PORT)
        self.ns = load_module(self.assets["ensure.py"], "ensure.py")

    def test_docker_bin_prefers_device_path_then_falls_back_to_path(self):
        with mock.patch.object(os.path, "isfile", return_value=True), \
                mock.patch.object(shutil, "which", return_value="/usr/bin/docker"):
            ns = load_module(self.assets["ensure.py"], "ensure.py")
        self.assertEqual(ns["DOCKER_BIN"], "/data/docker/docker")
        with mock.patch.object(os.path, "isfile", return_value=False), \
                mock.patch.object(shutil, "which", return_value="/usr/bin/docker"):
            ns = load_module(self.assets["ensure.py"], "ensure.py")
        self.assertEqual(ns["DOCKER_BIN"], "/usr/bin/docker")
        with mock.patch.object(os.path, "isfile", return_value=False), \
                mock.patch.object(shutil, "which", return_value=None):
            ns = load_module(self.assets["ensure.py"], "ensure.py")
        self.assertEqual(ns["DOCKER_BIN"], "docker")

    def test_list_entry_is_compatible_and_uninstall_only_removes_key(self):
        with Isolation() as tmp:
            listing = tmp / ("u%s.list" % UID)
            listing.write_text(json.dumps({"baidupan": {"name": "Baidu"}}), encoding="utf-8")
            self.ns["LIST_PATH"] = str(listing)
            self.assertEqual(self.ns["ensure_list"](), "added")
            data = json.loads(listing.read_text(encoding="utf-8"))
            self.assertEqual(sorted(data), ["baidupan", "homeassistant"])
            entry = data["homeassistant"]
            self.assertIs(entry["autograde"], False)
            self.assertIs(entry["enable"], True)
            self.assertIs(entry["install"], True)
            self.assertEqual(entry["status"], "running")
            self.assertEqual(entry["progress"], "100")
            self.assertEqual(entry["frontend"]["permission"], ["admin"])
            self.assertEqual(entry["frontend"]["icon"], "/homeassistant.icon")
            self.assertTrue(entry["frontend"]["url"])
            self.assertEqual(entry["info"]["plugin"], "homeassistant")
            self.assertTrue(entry["resource"]["mpk"])
            self.assertIsInstance(entry["timestamp"], int)
            self.assertEqual(self.ns["ensure_list"](), "present")

            # 模拟小米插件对账将条目降级为 free/disabled 且清空 frontend
            data["homeassistant"] = {
                "enable": False,
                "install": False,
                "status": "free",
                "progress": "0",
                "info": {"plugin": "homeassistant"},
            }
            listing.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(self.ns["ensure_list"](), "repaired")
            repaired = json.loads(listing.read_text(encoding="utf-8"))["homeassistant"]
            self.assertIs(repaired["enable"], True)
            self.assertIs(repaired["install"], True)
            self.assertEqual(repaired["status"], "running")
            self.assertTrue(repaired["frontend"]["url"])
            self.assertEqual(self.ns["ensure_list"](), "present")

            self.assertEqual(self.ns["uninstall"](), "removed")
            data = json.loads(listing.read_text(encoding="utf-8"))
            self.assertEqual(sorted(data), ["baidupan"])
            self.assertEqual(self.ns["uninstall"](), "absent")

    def _mount_env(self, tmp):
        config = tmp / "configuration.yaml"
        config.write_text("homeassistant:\n", encoding="utf-8")
        self.ns["CONFIG_PATH"] = str(config)
        self.ns["DOCKER_BIN"] = "/data/docker/docker"
        st = os.stat(config)
        return config, "%d:%d" % (st.st_dev, st.st_ino)

    @staticmethod
    def _fake_docker(container_out, calls, container_code=0):
        def fake_run(args, timeout=120):
            calls.append(list(args))
            if args[1:3] == ["exec", "homeassistant"]:
                return container_code, container_out
            if args[1:3] == ["restart", "homeassistant"]:
                return 0, ""
            return 1, "unexpected: %r" % (args,)
        return fake_run

    def test_repair_mount_bind_same_inode_does_not_restart(self):
        with Isolation() as tmp:
            _, inode = self._mount_env(tmp)
            calls = []
            self.ns["_run"] = self._fake_docker(inode, calls)
            self.ns["config_mount_type"] = lambda: "bind"
            result = self.ns["repair_mount"]()
            self.assertFalse(result["restarted"])
            self.assertEqual(result["mount"], "bind")
            self.assertIsNone(result["error"])
            self.assertEqual(calls, [["/data/docker/docker", "exec", "homeassistant",
                                      "stat", "-c", "%d:%i",
                                      "/config/configuration.yaml"]])

    def test_repair_mount_bind_mismatch_or_missing_file_marks_stale_and_restarts(self):
        for label in ("mismatch", "missing", "empty"):
            with self.subTest(label=label), Isolation() as tmp:
                _, inode = self._mount_env(tmp)
                if label == "mismatch":
                    code, out = 0, inode + "0"
                elif label == "missing":
                    code = 1
                    out = ("stat: cannot statx '/config/configuration.yaml': "
                           "No such file or directory")
                else:
                    code, out = 0, ""
                calls = []
                self.ns["_run"] = self._fake_docker(out, calls, code)
                self.ns["config_mount_type"] = lambda: "bind"
                result = self.ns["repair_mount"]()
                self.assertTrue(result["restarted"])
                self.assertEqual(result["mount"], "stale-bind")
                self.assertIsNone(result["error"])
                self.assertEqual(calls[0][1:4], ["exec", "homeassistant", "stat"])
                self.assertEqual(calls[-1],
                                 ["/data/docker/docker", "restart", "homeassistant"])

    def test_repair_mount_tmpfs_still_restarts(self):
        with Isolation() as tmp:
            config, _ = self._mount_env(tmp)
            calls = []
            self.ns["_run"] = self._fake_docker("", calls)
            self.ns["config_mount_type"] = lambda: "tmpfs"
            result = self.ns["repair_mount"]()
            self.assertTrue(result["restarted"])
            self.assertEqual(result["mount"], "tmpfs")
            self.assertEqual(calls, [["/data/docker/docker", "restart", "homeassistant"]])

            # 本机没有待检配置时不执行任何 docker 命令
            config.unlink()
            calls.clear()
            result = self.ns["repair_mount"]()
            self.assertFalse(result["config"])
            self.assertIsNone(result["mount"])
            self.assertFalse(result["restarted"])
            self.assertEqual(calls, [])

    def test_wait_config_polls_until_file_appears(self):
        with Isolation() as tmp:
            config = tmp / "configuration.yaml"
            self.ns["CONFIG_PATH"] = str(config)
            sleeps = []

            def fake_sleep(seconds):
                sleeps.append(seconds)
                config.write_text("homeassistant:\n", encoding="utf-8")

            with mock.patch.object(self.ns["time"], "sleep", side_effect=fake_sleep):
                self.assertTrue(self.ns["wait_config"]())
            self.assertEqual(sleeps, [self.ns["BOOT_WAIT_INTERVAL"]])
            self.assertTrue(self.ns["wait_config"]())

    def test_wait_config_times_out_without_sleeping(self):
        with Isolation() as tmp:
            self.ns["CONFIG_PATH"] = str(tmp / "missing.yaml")
            self.ns["BOOT_WAIT_SECONDS"] = 0
            with mock.patch.object(self.ns["time"], "sleep") as sleep:
                self.assertFalse(self.ns["wait_config"]())
            sleep.assert_not_called()

    def test_main_waits_for_config_only_with_boot_flag(self):
        with Isolation() as tmp:
            self.ns["CONFIG_PATH"] = str(tmp / "missing.yaml")
            self.ns["wait_config"] = mock.Mock(return_value=False)
            self.ns["patrol"] = mock.Mock(return_value=0)
            self.assertEqual(self.ns["main"]([]), 0)
            self.ns["wait_config"].assert_not_called()
            self.assertEqual(self.ns["main"](["--boot"]), 0)
            self.ns["wait_config"].assert_called_once_with()

    def test_config_mount_type_uses_docker_bin(self):
        calls = []

        def fake_run(args, timeout=120):
            calls.append(args)
            return 0, "bind"

        self.ns["DOCKER_BIN"] = "/data/docker/docker"
        self.ns["_run"] = fake_run
        self.assertEqual(self.ns["config_mount_type"](), "bind")
        self.assertEqual(calls[0][:2], ["/data/docker/docker", "inspect"])
        self.assertIn('{{if eq .Destination "/config"}}', calls[0][3])
        self.assertEqual(calls[0][-1], "homeassistant")
        self.ns["_run"] = lambda args, timeout=120: (1, "not found")
        self.assertIsNone(self.ns["config_mount_type"]())

    def test_icon_is_fetched_via_urllib_when_missing(self):
        with Isolation() as tmp:
            icon = tmp / "homeassistant.icon"
            self.ns["ICON_KEEP"] = str(icon)
            self.ns["ICON_ATTEMPTS"] = 1
            fake = FakeUrlOpen()
            fake_urllib = mock.Mock()
            fake_urllib.request.urlopen = fake
            self.ns["urllib"] = fake_urllib
            self.assertEqual(self.ns["ensure_icon"](), ("fetched", None))
            self.assertEqual(icon.read_bytes(), b"\x89PNG fake")
            self.assertEqual(fake.calls[0][0],
                             ("http://127.0.0.1:%d/static/icons/favicon-192x192.png" % PORT,))

    def test_entry_restores_missing_files_and_link_without_overwriting(self):
        with Isolation() as tmp:
            keep_dir = tmp / "keep"
            keep_dir.mkdir()
            (keep_dir / "index.html").write_text("<p>new</p>", encoding="utf-8")
            (keep_dir / "homeassistant.cgi").write_text("print('new')", encoding="utf-8")
            (keep_dir / "homeassistant.icon").write_bytes(b"\x89PNG icon")
            ui_dir = (tmp / "home" / ("u%s" % UID) / "plugin" / "homeassistant"
                      / "src" / "ui")
            ui_dir.mkdir(parents=True)
            (ui_dir / "index.html").write_text("<p>old</p>", encoding="utf-8")
            self.ns.update({
                "KEEP_DIR": str(keep_dir),
                "UI_DIR": str(ui_dir),
                "WWW_LINK": str(tmp / "www" / ("u%s" % UID) / "homeassistant"),
                "ICON_KEEP": str(keep_dir / "homeassistant.icon"),
                "ICON_LINK": str(tmp / "www" / "icon" / "homeassistant.icon"),
            })
            with mock.patch.object(os, "symlink", return_value=None):
                result = self.ns["ensure_entry"]()
            self.assertEqual(result["files"], 2)
            self.assertTrue(result["link"])
            self.assertTrue(result["icon"])
            self.assertEqual(result["errors"], [])
            # 已存在的 index.html 不覆盖；缺失的 cgi 补回
            self.assertEqual((ui_dir / "index.html").read_text(encoding="utf-8"), "<p>old</p>")
            self.assertEqual((ui_dir / "homeassistant.cgi").read_text(encoding="utf-8"),
                             "print('new')")
            self.assertTrue((tmp / "www" / "icon" / "homeassistant.icon").is_file())

    def test_patrol_writes_status_and_summary(self):
        with Isolation() as tmp:
            keep_dir = tmp / "keep"
            keep_dir.mkdir()
            (keep_dir / "index.html").write_text(self.assets["index.html"], encoding="utf-8")
            (keep_dir / "homeassistant.cgi").write_text(self.assets["homeassistant.cgi"],
                                                        encoding="utf-8")
            (keep_dir / "homeassistant.icon").write_bytes(b"\x89PNG icon")
            status_path = keep_dir / "status.json"
            self.ns.update({
                "KEEP_DIR": str(keep_dir),
                "ICON_KEEP": str(keep_dir / "homeassistant.icon"),
                "STATUS_PATH": str(status_path),
                "LIST_PATH": str(tmp / ("u%s.list" % UID)),
                "CONFIG_PATH": str(tmp / "missing.yaml"),
                "UI_DIR": str(tmp / "ui"),
                "WWW_LINK": str(tmp / "www" / "homeassistant"),
                "ICON_LINK": str(tmp / "icon" / "homeassistant.icon"),
                "RESOURCE": "http://%s:%d/" % (HOST, PORT),
            })
            with mock.patch.object(os, "symlink", return_value=None), \
                    mock.patch.object(sys, "stdout", io.StringIO()):
                rc = self.ns["patrol"]()
            self.assertEqual(rc, 0)
            status = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertTrue(status["ok"])
            self.assertEqual(status["files"], 2)
            self.assertTrue(status["link"])
            self.assertEqual(status["list"], "added")
            if os.name != "nt":
                self.assertEqual(os.stat(status_path).st_mode & 0o777, 0o644)
            listing = json.loads((tmp / ("u%s.list" % UID)).read_text(encoding="utf-8"))
            self.assertIn("homeassistant", listing)


class CommandTests(unittest.TestCase):
    def setUp(self):
        guard.reset()
        self.assets = keep.render_assets(UID, HOST, POOL, PORT)
        self.commands = keep.install_commands(UID, HOST, POOL, PORT)

    def tearDown(self):
        guard.reset()

    def test_install_writes_base64_chunks_and_decodes_to_targets(self):
        chunk_re = re.compile(r"^printf '%s' '([A-Za-z0-9+/=]*)' >> /tmp/hakeep\.b64$")
        decode_re = re.compile(r"^base64 -d /tmp/hakeep\.b64 > (\S+)$")
        buffers = {}
        current = []
        for line in self.commands:
            if line == "printf '' > /tmp/hakeep.b64":
                current = []
                continue
            match = chunk_re.match(line)
            if match:
                chunk = match.group(1)
                self.assertLessEqual(len(chunk), keep.CHUNK_SIZE)
                self.assertGreater(len(chunk), 0)
                current.append(chunk)
                continue
            match = decode_re.match(line)
            if match:
                buffers[match.group(1)] = base64.b64decode("".join(current)).decode("utf-8")
        expected = {
            "/data/ha-keep/index.html": self.assets["index.html"],
            "/data/ha-keep/homeassistant.cgi": self.assets["homeassistant.cgi"],
            "/data/ha-keep/ensure.py": self.assets["ensure.py"],
            "/data/ha-keep/ha-keep.service": self.assets["ha-keep.service"],
            "/data/ha-keep/ha-keep.timer": self.assets["ha-keep.timer"],
        }
        self.assertEqual(set(buffers), set(expected))
        for path, content in expected.items():
            self.assertEqual(buffers[path], content, path)

    def test_install_syncs_ui_link_units_and_activates(self):
        ui_dir = "/home/u%s/plugin/homeassistant/src/ui" % UID
        joined = "\n".join(self.commands)
        self.assertIn("cp /data/ha-keep/index.html %s/index.html" % ui_dir, self.commands)
        self.assertIn("cp /data/ha-keep/homeassistant.cgi %s/homeassistant.cgi" % ui_dir,
                      self.commands)
        self.assertIn("ln -sfn %s /data/plugin/www/u%s/homeassistant" % (ui_dir, UID),
                      self.commands)
        self.assertIn("chmod 755 /data/ha-keep/ensure.py", self.commands)
        self.assertIn("cp /data/ha-keep/ha-keep.service /etc/systemd/system/ha-keep.service",
                      self.commands)
        self.assertEqual(self.commands[-5:], [
            "rm -f /tmp/hakeep.b64",
            "systemctl daemon-reload",
            "systemctl reenable ha-keep.service",
            "systemctl reenable --now ha-keep.timer",
            "systemctl start --no-block ha-keep.service",
        ])
        self.assertIn("chmod 755 /data/ha-keep/homeassistant.cgi", joined)

    def test_uninstall_order_and_paths(self):
        commands = keep.uninstall_commands(UID)
        self.assertTrue(commands[0].startswith(
            "/usr/bin/python3 /data/ha-keep/ensure.py --uninstall"))
        self.assertEqual(commands[-1], "systemctl daemon-reload")
        expected_order = [
            "/usr/bin/python3 /data/ha-keep/ensure.py --uninstall",
            "systemctl disable --now ha-keep.timer ha-keep.service",
            "rm -rf /etc/systemd/system/ha-keep.*",
            "rm -rf /data/ha-keep",
            "rm -rf /home/u%s/plugin/homeassistant" % UID,
            "rm -rf /data/plugin/www/u%s/homeassistant" % UID,
            "rm -rf /data/plugin/www/icon/homeassistant.icon",
            "systemctl daemon-reload",
        ]
        self.assertEqual(len(commands), len(expected_order))
        for line, prefix in zip(commands, expected_order):
            self.assertTrue(line.startswith(prefix), (line, prefix))
            self.assertNotIn("/nas/", line)
            self.assertNotIn("/data/plugin/u%s.list" % UID, line)

    def test_verify_commands_markers_and_optional_uid(self):
        lines = keep.verify_commands(UID)
        joined = "\n".join(lines)
        for marker in ("__HA_TIMER__", "__HA_SERVICE__", "__HA_FAILED__", "__HA_UNITS__",
                       "__HA_KEEP__", "__HA_UI__", "__HA_LINK__", "__HA_ICON__",
                       "__HA_BOOT_TIMER__", "__HA_CARD_CENTER__",
                       "__HA_STATUS__", "__HA_STATUS_OK__", "__HA_LIST__"):
            self.assertIn(marker, joined)
        self.assertIn("__HA_BOOT_TIMER__=$([ -L "
                      "/etc/systemd/system/multi-user.target.wants/ha-keep.timer ] "
                      "&& echo 1 || echo 0)", joined)
        self.assertIn("__HA_CARD_CENTER__=$(grep -c 'overflow: hidden' "
                      "/data/ha-keep/index.html 2>/dev/null)", joined)
        self.assertIn("/home/u%s/plugin/homeassistant/src/ui/index.html" % UID, joined)
        generic = "\n".join(keep.verify_commands())
        self.assertIn("/home/u*/plugin/homeassistant/src/ui/index.html", generic)
        self.assertIn("/data/plugin/u*.list", generic)

    def test_guard_allows_every_generated_shell_command(self):
        guard.configure("ha_keep", pool=POOL)
        groups = {
            "install": self.commands,
            "uninstall": keep.uninstall_commands(UID),
            "verify": keep.verify_commands(UID),
            "verify-noarg": keep.verify_commands(),
        }
        for label, lines in groups.items():
            for line in lines:
                with self.subTest(group=label, line=line):
                    guard.check_shell([line])

    def test_parse_status_prefers_last_occurrence(self):
        output = (
            "root@nas:~# echo __HA_TIMER__=$(systemctl is-active ha-keep.timer 2>/dev/null)\n"
            "__HA_TIMER__=active\n"
            "root@nas:~# echo __HA_UNITS__=$(ls a b 2>/dev/null | wc -l)\n"
            "__HA_UNITS__=2\n"
            "__HA_STATUS_OK__=1\n"
        )
        fields = keep.parse_status(output)
        self.assertEqual(fields["TIMER"], "active")
        self.assertEqual(fields["UNITS"], "2")
        self.assertEqual(fields["STATUS_OK"], "1")
        self.assertEqual(keep.parse_status(""), {})

    def test_install_ok_and_uninstall_ok(self):
        self.assertTrue(keep.install_ok(dict(INSTALL_FIELDS)))
        for key, value in (("TIMER", "inactive"), ("FAILED", "failed"),
                           ("UNITS", "1"), ("KEEP", "4"), ("UI", "1"), ("LINK", "0"),
                           ("ICON", "0"), ("BOOT_TIMER", "0"), ("CARD_CENTER", "0"),
                           ("LIST", "0"), ("STATUS", "0"), ("STATUS_OK", "0")):
            bad = dict(INSTALL_FIELDS)
            bad[key] = value
            with self.subTest(install_key=key):
                self.assertFalse(keep.install_ok(bad))
        no_boot_timer = dict(INSTALL_FIELDS)
        no_boot_timer.pop("BOOT_TIMER")
        no_card = dict(INSTALL_FIELDS)
        no_card.pop("CARD_CENTER")
        self.assertFalse(keep.install_ok(no_boot_timer))
        self.assertFalse(keep.install_ok(no_card))
        self.assertTrue(keep.uninstall_ok(dict(UNINSTALL_FIELDS)))
        for key, value in (("TIMER", "active"), ("FAILED", "failed"), ("UNITS", "1"),
                           ("KEEP", "1"), ("UI", "1"), ("LINK", "1"), ("ICON", "1"),
                           ("BOOT_TIMER", "1"), ("CARD_CENTER", "1"),
                           ("LIST", "1"), ("STATUS", "1")):
            bad = dict(UNINSTALL_FIELDS)
            bad[key] = value
            with self.subTest(uninstall_key=key):
                self.assertFalse(keep.uninstall_ok(bad))
        empty_card = dict(UNINSTALL_FIELDS)
        empty_card["CARD_CENTER"] = ""          # index.html 已删时 grep -c 无输出
        self.assertTrue(keep.uninstall_ok(empty_card))


class HaKeepGuardTests(unittest.TestCase):
    def setUp(self):
        guard.reset()
        guard.configure("ha_keep", pool=POOL)

    def tearDown(self):
        guard.reset()

    def test_webdav_and_api_writes_are_blocked_but_reads_allowed(self):
        for method in ("PUT", "MKCOL", "MOVE", "DELETE"):
            with self.subTest(method=method):
                with self.assertRaises(PermissionError):
                    guard.check_dav(method, "/pool0/data/minas-root/x",
                                    {"Destination": "/pool0/data/minas-root/y"})
        with self.assertRaises(PermissionError):
            guard.check_api("filemgr/decompress", {
                "src_path": "/home/u1/pool0/data/minas-root/a.zip",
                "dst_path": "/home/u1/pool0/data/minas-root/out"})
        guard.check_dav("PROPFIND", "/pool0/plugin/")
        guard.check_api("system/get_system_version", {})

    def test_whitelisted_commands_are_allowed(self):
        allowed = [
            "systemctl daemon-reload",
            "systemctl enable --now ha-keep.timer",
            "systemctl reenable ha-keep.service",
            "systemctl reenable --now ha-keep.timer",
            "systemctl disable --now ha-keep.timer ha-keep.service",
            "systemctl is-active ha-keep.timer",
            "/usr/bin/python3 /data/ha-keep/ensure.py",
            "/usr/bin/python3 /data/ha-keep/ensure.py --uninstall 2>/dev/null || true",
            "rm -f /tmp/hakeep.b64",
            "rm -rf /data/ha-keep",
            "chmod 644 /data/ha-keep/index.html",
            "echo hi > /dev/null",
            "cat /data/ha-keep/status.json 2>/dev/null",
        ]
        for line in allowed:
            with self.subTest(line=line):
                guard.check_shell([line])

    def test_out_of_bounds_commands_are_blocked(self):
        blocked = [
            "rm -rf /nas/pool0/data",
            "rm -rf /data",
            "rm -rf /etc",
            "rm -rf /data/ha-keep/../etc/passwd",
            "python3 -c 'print(1)'",
            "/usr/bin/python3 -c 'print(1)'",
            "python3 /data/ha-keep/ensure.py",
            "/usr/bin/python3 /tmp/x.py",
            "/usr/bin/python3 /data/ha-keep/ensure.py --uninstall extra",
            "systemctl stop docker.service",
            "systemctl restart sshd",
            "systemctl daemon-reload extra",
            "systemctl enable --now docker.service",
            "systemctl reenable docker.service",
            "echo x > /nas/pool0/data/x",
            "echo x > /etc/passwd",
            "cp /tmp/hakeep.b64 /etc/passwd",
            "chmod 777 /etc/passwd",
            "ln -s / /data/ha-keep/x",
            "mkdir -p /nas/pool0/u%s" % UID,
            "sh -c 'rm -rf /data/ha-keep'",
        ]
        for line in blocked:
            with self.subTest(line=line):
                with self.assertRaises(PermissionError):
                    guard.check_shell([line])

    def test_fd_redirect_is_not_treated_as_command_argument(self):
        guard.check_shell(["/usr/bin/python3 /data/ha-keep/ensure.py --uninstall "
                           "2>/dev/null || true"])
        guard.check_shell(["systemctl is-active ha-keep.timer 2>/dev/null"])


class ATty:
    def isatty(self):
        return True


class RouteTests(unittest.TestCase):
    def setUp(self):
        guard.reset()

    def tearDown(self):
        guard.reset()

    def test_parse_args_defaults(self):
        args = app.parse_args(["--ha-keep"])
        self.assertEqual(args.ha_port, keep.DEFAULT_HA_PORT)
        self.assertTrue(args.ha_keep)
        self.assertFalse(args.ha_unkeep)
        args = app.parse_args(["--ha-unkeep", "--ha-port", "18123"])
        self.assertTrue(args.ha_unkeep)
        self.assertEqual(args.ha_port, 18123)

    def test_guard_mode_maps_to_ha_keep(self):
        self.assertEqual(app.guard_mode(app.parse_args(["--ha-keep"])), "ha_keep")
        self.assertEqual(app.guard_mode(app.parse_args(["--ha-unkeep"])), "ha_keep")
        # 与执行分支同序：--clean 仍优先
        self.assertEqual(app.guard_mode(app.parse_args(["--clean", "--ha-keep"])), "clean")

    def test_menu_7_submenu_routes(self):
        for sub, flag, other in (("1", "ha_keep", "ha_unkeep"),
                                 ("2", "ha_unkeep", "ha_keep")):
            with self.subTest(sub=sub):
                args = app.parse_args(["--menu"])
                ui = mock.Mock()
                ui.choose.side_effect = ["7", sub]
                self.assertEqual(app.apply_menu(args, ui), "7")
                self.assertTrue(getattr(args, flag))
                self.assertFalse(getattr(args, other))
                self.assertEqual(app.guard_mode(args), "ha_keep")
                self.assertEqual(ui.choose.call_count, 2)

    def test_menu_7_submenu_back_returns_to_main_menu(self):
        args = app.parse_args(["--menu"])
        ui = mock.Mock()
        ui.choose.side_effect = ["7", "0", "0"]
        self.assertEqual(app.apply_menu(args, ui), "0")
        self.assertFalse(args.ha_keep or args.ha_unkeep or args.status)
        self.assertEqual(ui.choose.call_count, 3)

    def test_explicit_ha_mode_skips_menu(self):
        for flag in ("--ha-keep", "--ha-unkeep"):
            with self.subTest(flag=flag):
                args = app.parse_args(["--menu", flag])
                ui = mock.Mock()
                self.assertIsNone(app.apply_menu(args, ui))
                ui.choose.assert_not_called()

    def test_dispatch_routes_to_run_ha_keep_in_ha_keep_mode(self):
        for flag, uninstall in (("--ha-keep", False), ("--ha-unkeep", True)):
            with self.subTest(flag=flag):
                found = dict(FOUND)
                args = app.parse_args([flag, "--host", HOST, "--yes"])
                ui = mock.MagicMock()
                with mock.patch.object(app, "run_discovery", return_value=found), \
                        mock.patch.object(app, "run_ha_keep", return_value=app.EXIT_OK) as keep_fn, \
                        mock.patch.object(app.c02_05_guard, "configure") as configure:
                    rc = app._dispatch(args, ui)
                self.assertEqual(rc, app.EXIT_OK)
                configure.assert_called_once_with("ha_keep", pool=POOL)
                keep_fn.assert_called_once_with(args, ui, found, uninstall)

    def test_menu_7_dispatches_to_ha_keep(self):
        found = dict(FOUND)
        ui = mock.Mock()
        ui.choose.side_effect = ["7", "1", "0"]
        with mock.patch.object(sys, "stdin", ATty()), \
                mock.patch.object(app, "Console", return_value=ui), \
                mock.patch.object(app, "run_discovery", return_value=found), \
                mock.patch.object(app, "run_ha_keep", return_value=app.EXIT_OK) as keep_fn, \
                mock.patch.object(app.c02_05_guard, "configure") as configure:
            rc = app.main(["--menu"])
        self.assertEqual(rc, app.EXIT_OK)
        configure.assert_called_once_with("ha_keep", pool=POOL)
        keep_fn.assert_called_once()
        self.assertIs(keep_fn.call_args.args[3], False)
        self.assertTrue(keep_fn.call_args.args[0].ha_keep)

    def test_run_ha_keep_asks_before_writing(self):
        args = app.parse_args(["--ha-keep", "--host", HOST])
        ui = mock.MagicMock()
        ui.ask.return_value = False
        with mock.patch.object(app.c04_01_raw, "run") as shell:
            rc = app.run_ha_keep(args, ui, dict(FOUND), False)
        self.assertEqual(rc, app.EXIT_OK)
        ui.ask.assert_called_once_with(
            "确认在这台设备上部署/更新 Home Assistant 保活与 App 图标吗？", default=False)
        shell.assert_not_called()

    def _fake_shell(self, fields, calls):
        def run(host, port, lines, **kwargs):
            calls.append((host, port, list(lines), kwargs))
            if lines and lines[0].startswith("echo __HA_TIMER__"):
                return markers(fields)
            return ""
        return run

    def test_run_ha_keep_install_executes_commands_then_verifies(self):
        args = app.parse_args(["--ha-keep", "--yes", "--host", HOST])
        ui = mock.MagicMock()
        calls = []
        with mock.patch.object(app.c04_01_raw, "run",
                               side_effect=self._fake_shell(INSTALL_FIELDS, calls)):
            rc = app.run_ha_keep(args, ui, dict(FOUND), False)
        self.assertEqual(rc, app.EXIT_OK)
        self.assertEqual(calls[0][2], keep.install_commands(UID, HOST, POOL, PORT))
        self.assertEqual(calls[1][2], keep.verify_commands(UID))
        self.assertEqual(calls[1][3].get("wait"), 0.4)
        self.assertIn("已部署/更新", ui.ok.call_args_list[-1].args[0])

    def test_run_ha_keep_uninstall_executes_commands_then_verifies(self):
        args = app.parse_args(["--ha-unkeep", "--yes", "--host", HOST])
        ui = mock.MagicMock()
        calls = []
        with mock.patch.object(app.c04_01_raw, "run",
                               side_effect=self._fake_shell(UNINSTALL_FIELDS, calls)):
            rc = app.run_ha_keep(args, ui, dict(FOUND), True)
        self.assertEqual(rc, app.EXIT_OK)
        self.assertEqual(calls[0][2], keep.uninstall_commands(UID))
        self.assertEqual(calls[1][2], keep.verify_commands(UID))
        self.assertIn("已卸载", ui.ok.call_args_list[-1].args[0])

    def test_run_ha_keep_rejects_bad_port_before_writing(self):
        args = app.parse_args(["--ha-keep", "--yes", "--ha-port", "70000"])
        ui = mock.MagicMock()
        with mock.patch.object(app.c04_01_raw, "run") as shell:
            with self.assertRaises(app.ToolError) as ctx:
                app.run_ha_keep(args, ui, dict(FOUND), False)
        self.assertEqual(ctx.exception.exit_code, app.EXIT_PRECONDITION)
        shell.assert_not_called()

    def test_run_ha_keep_connection_failure_tells_to_escalate(self):
        args = app.parse_args(["--ha-keep", "--yes", "--host", HOST])
        ui = mock.MagicMock()
        with mock.patch.object(app.c04_01_raw, "run", side_effect=OSError("refused")):
            with self.assertRaises(app.ToolError) as ctx:
                app.run_ha_keep(args, ui, dict(FOUND), False)
        self.assertEqual(ctx.exception.exit_code, app.EXIT_PRECONDITION)
        self.assertIn("2323", ctx.exception.next_step)


if __name__ == "__main__":
    unittest.main()
