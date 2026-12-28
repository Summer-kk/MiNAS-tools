"""test_s09_ha_remote — HA 远程访问（443 nginx 反代 + WebSocket）的离线单测（不联网、不连真机）。"""
import base64
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

import minas_root.cli as app
from minas_root.transport import guard
from minas_root import ha_remote as remote

UID = "100001"
POOL = "pool0"
PORT = 8123
HOST = "192.168.1.100"

FOUND = {"cert_dir": "minasCert", "cert_count": 1, "host": HOST,
         "server_name": "nas.u.d.0", "item": {"uid": UID, "did": "d1"},
         "attempts": [], "context": None, "auth": "Basic x"}

CARD_HTML = """<!doctype html>
<html lang="zh-CN">
<body>
  <main class="card">
    <h1>Home Assistant</h1>
    <a class="open" href="http://192.168.1.100:8123/" target="_blank" rel="noopener">打开 Home Assistant</a>
    <div id="ha-status"></div>
  </main>
</body>
</html>
"""
CONFIG_TEXT = """default_config:

frontend:
  themes: !include_dir_merge_named themes
"""
INSTALL_FIELDS = {
    "CONF": "1", "APPLY": "1", "DIR": "1", "NGINX": "1", "PROXY": "1",
    "BTN": "1", "UI": "1", "CARD": "1", "HA": "1",
}
UNINSTALL_FIELDS = {
    "CONF": "0", "APPLY": "0", "DIR": "0", "BACKUPS": "0",
    "CARDMARK": "0", "UIMARK": "0", "PORT": "2",
}


def markers(fields):
    return "".join("__HA_REMOTE_%s__=%s\n" % (key, value) for key, value in fields.items())


class Isolation:
    """每个用例独立的临时目录。"""

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        return Path(self._tmp.name)

    def __exit__(self, *exc):
        self._tmp.cleanup()


def load_module(text, name="apply.py"):
    namespace = {"__name__": "ha_remote_test_%s" % name.replace(".", "_")}
    exec(compile(text, name, "exec"), namespace)
    return namespace


class ApplyEnv:
    """在临时目录里搭一套与设备同构的路径，并把 apply.py 的模块级路径改到临时目录。"""

    def __init__(self, root, migrated=True, storage=True,
                 config_text=CONFIG_TEXT, card=True, storage_stable=None):
        self.root = root
        self.conf_dir = root / "ha-config"
        self.storage_dir = self.conf_dir / ".storage"
        self.storage_dir.mkdir(parents=True)
        self.keep_dir = root / "ha-keep"
        self.keep_dir.mkdir()
        self.ui_dir = root / "ui"
        self.ui_dir.mkdir()
        self.http = self.storage_dir / "http"
        if storage:
            stable = {"server_port": 8123} if storage_stable is None else dict(storage_stable)
            payload = {"version": 3, "minor_version": 2, "key": "http",
                       "data": {"stable": stable, "pending": None,
                                "yaml_migration_done": migrated}}
            self.http.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.chmod(self.http, 0o600)
        self.config = self.conf_dir / "configuration.yaml"
        self.config.write_text(config_text, encoding="utf-8")
        self.card = self.keep_dir / "index.html"
        self.ui_card = self.ui_dir / "index.html"
        if card:
            self.card.write_text(CARD_HTML, encoding="utf-8")
            self.ui_card.write_text("<p>old ui</p>", encoding="utf-8")
        self.nginx = root / "ha_proxy.conf"
        self.ns = load_module(remote.render_assets(UID, POOL, PORT)["apply.py"])
        self.ns.update({
            "CONFIG_DIR": str(self.conf_dir),
            "STORAGE_HTTP": str(self.http),
            "STORAGE_BACKUP": str(self.http) + ".bak-ha-remote",
            "CONFIG_YAML": str(self.config),
            "CONFIG_BACKUP": str(self.config) + ".bak-ha-remote",
            "NGINX_CONF": str(self.nginx),
            "KEEP_DIR": str(self.keep_dir),
            "CARD_PATH": str(self.card),
            "CARD_BACKUP": str(self.card) + ".bak-ha-remote",
            "UI_DIR": str(self.ui_dir),
            "UI_CARD": str(self.ui_card),
        })


def verify_fields(namespace):
    out = io.StringIO()
    with mock.patch.object(sys, "stdout", out):
        namespace["_verify"]()
    return remote.parse_status(out.getvalue())


class ValidationTests(unittest.TestCase):
    def test_valid_inputs_and_asset_keys(self):
        assets = remote.render_assets(UID, POOL, PORT)
        self.assertEqual(set(assets), {"ha_proxy.conf", "apply.py"})
        self.assertIn('UID = "100001"', assets["apply.py"])
        self.assertIn('POOL = "pool0"', assets["apply.py"])
        self.assertIn("HA_PORT = 8123", assets["apply.py"])
        self.assertIn('UID = "100001"', remote.render_assets(100001)["apply.py"])

    def test_uid_pool_port_validation(self):
        for bad in ("", "abc", "12a", "1" * 21, "12 3", "１２３", None, True):
            with self.subTest(uid=bad):
                with self.assertRaises(ValueError):
                    remote.render_assets(bad)
                with self.assertRaises(ValueError):
                    remote.uninstall_commands(bad)
        for bad in ("", "pool-0", "a" * 17, "pool 0", None):
            with self.subTest(pool=bad):
                with self.assertRaises(ValueError):
                    remote.render_assets(UID, bad)
                with self.assertRaises(ValueError):
                    remote.verify_commands(UID, bad)
        for bad in (0, 65536, -1, "8123", True, None, 1.5):
            with self.subTest(port=bad):
                with self.assertRaises(ValueError):
                    remote.render_assets(UID, POOL, bad)
                with self.assertRaises(ValueError):
                    remote.verify_commands(UID, POOL, bad)
        with self.assertRaises(ValueError):
            remote.install_commands("abc")


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.assets = remote.render_assets(UID, POOL, PORT)

    def test_nginx_conf_websocket_and_proxy_headers(self):
        conf = self.assets["ha_proxy.conf"]
        for needle in (
            "location = /api/websocket",
            "location /",
            "proxy_http_version 1.1",
            "proxy_set_header Upgrade $http_upgrade",
            'proxy_set_header Connection "upgrade"',
            "proxy_read_timeout 86400s",
            "proxy_send_timeout 86400s",
            "proxy_buffering off",
            "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for",
            "proxy_set_header X-Forwarded-Proto https",
            "proxy_set_header Host $http_host",
            "proxy_pass http://127.0.0.1:8123",
        ):
            self.assertIn(needle, conf)
        self.assertNotIn("__HA_PORT__", conf)
        self.assertNotIn("__UID__", conf)

    def test_apply_script_is_stdlib_and_has_expected_contract(self):
        source = self.assets["apply.py"]
        compile(source, "apply.py", "exec")
        for needle in (
            "yaml_migration_done",
            "use_x_forwarded_for",
            "trusted_proxies",
            "127.0.0.1",
            "::1",
            "HA_REMOTE_BTN_START",
            "HA_REMOTE_BTN_END",
            'href="/"',
            "0o600",
            "os.replace",
            "CONFIG_BACKUP = CONFIG_YAML +",
            ".storage",
            "--enable",
            "--disable",
            "--verify",
        ):
            self.assertIn(needle, source)
        self.assertNotIn("import yaml", source)
        self.assertNotIn("__UID__", source)
        self.assertNotIn("__POOL__", source)
        self.assertNotIn("__HA_PORT__", source)


class ApplyStorageTests(unittest.TestCase):
    def test_enable_merges_storage_without_touching_yaml_then_disable_restores(self):
        with Isolation() as tmp:
            env = ApplyEnv(tmp)
            original_config = env.config.read_bytes()
            original_http = env.http.read_bytes()
            original_card = env.card.read_text(encoding="utf-8")
            self.assertEqual(env.ns["enable"](), 0)
            doc = json.loads(env.http.read_text(encoding="utf-8"))
            stable = doc["data"]["stable"]
            self.assertIs(stable["use_x_forwarded_for"], True)
            self.assertEqual(stable["trusted_proxies"], ["127.0.0.1", "::1"])
            self.assertEqual(env.config.read_bytes(), original_config,
                             "优先改 .storage/http 时不得碰 configuration.yaml")
            self.assertEqual(Path(str(env.http) + ".bak-ha-remote").read_bytes(), original_http)
            if os.name != "nt":
                self.assertEqual(env.http.stat().st_mode & 0o777, 0o600)
            card = env.card.read_text(encoding="utf-8")
            self.assertIn("HA_REMOTE_BTN_START", card)
            self.assertIn("HA_REMOTE_BTN_END", card)
            self.assertIn('href="/"', card)
            self.assertEqual(env.ui_card.read_text(encoding="utf-8"), card)
            self.assertEqual(Path(str(env.card) + ".bak-ha-remote").read_text(encoding="utf-8"),
                             original_card)

            http_after = env.http.read_text(encoding="utf-8")
            self.assertEqual(env.ns["enable"](), 0)
            self.assertEqual(env.http.read_text(encoding="utf-8"), http_after)
            self.assertEqual(env.card.read_text(encoding="utf-8").count("HA_REMOTE_BTN_START"), 1)

            self.assertEqual(env.ns["disable"](), 0)
            self.assertEqual(env.http.read_bytes(), original_http)
            if os.name != "nt":
                self.assertEqual(env.http.stat().st_mode & 0o777, 0o600)
            self.assertEqual(env.config.read_bytes(), original_config)
            self.assertNotIn("HA_REMOTE_BTN", env.card.read_text(encoding="utf-8"))
            self.assertEqual(env.card.read_text(encoding="utf-8"), original_card)
            self.assertEqual(env.ui_card.read_text(encoding="utf-8"), original_card)
            for path in (str(env.http) + ".bak-ha-remote",
                         str(env.config) + ".bak-ha-remote",
                         str(env.card) + ".bak-ha-remote"):
                self.assertFalse(os.path.exists(path), path)
            self.assertEqual(env.ns["disable"](), 0)

    def test_storage_already_configured_creates_no_backup(self):
        with Isolation() as tmp:
            env = ApplyEnv(tmp, storage_stable={
                "server_port": 8123,
                "use_x_forwarded_for": True,
                "trusted_proxies": ["203.0.113.5", "127.0.0.1", "::1"],
            })
            before = env.http.read_bytes()
            self.assertEqual(env.ns["enable"](), 0)
            self.assertEqual(env.http.read_bytes(), before)
            self.assertFalse(Path(str(env.http) + ".bak-ha-remote").exists())
            self.assertEqual(env.ns["disable"](), 0)
            self.assertEqual(env.http.read_bytes(), before,
                             "没有本工具改动时卸载不得还原掉用户原有配置")

    def test_storage_with_existing_proxies_is_deduped(self):
        with Isolation() as tmp:
            env = ApplyEnv(tmp, storage_stable={
                "server_port": 8123,
                "trusted_proxies": ["203.0.113.5", "127.0.0.1"],
            })
            self.assertEqual(env.ns["enable"](), 0)
            stable = json.loads(env.http.read_text(encoding="utf-8"))["data"]["stable"]
            self.assertEqual(stable["trusted_proxies"], ["203.0.113.5", "127.0.0.1", "::1"])

    def test_not_migrated_storage_falls_back_to_yaml(self):
        with Isolation() as tmp:
            env = ApplyEnv(tmp, migrated=False)
            before_http = env.http.read_bytes()
            before_config = env.config.read_bytes()
            self.assertEqual(env.ns["enable"](), 0)
            self.assertEqual(env.http.read_bytes(), before_http,
                             "yaml_migration_done 未完成时不得改 .storage/http")
            text = env.config.read_text(encoding="utf-8")
            self.assertIn("http:\n", text)
            self.assertIn("use_x_forwarded_for: true", text)
            self.assertIn("- 127.0.0.1", text)
            self.assertIn("- ::1", text)
            self.assertEqual(Path(str(env.config) + ".bak-ha-remote").read_bytes(), before_config)
            self.assertFalse(Path(str(env.http) + ".bak-ha-remote").exists())
            self.assertEqual(env.ns["disable"](), 0)
            self.assertEqual(env.config.read_bytes(), before_config)
            self.assertEqual(env.http.read_bytes(), before_http)

    def test_enable_without_config_and_storage_fails_explicitly(self):
        with Isolation() as tmp:
            env = ApplyEnv(tmp, storage=False)
            env.config.unlink()
            with mock.patch.object(sys, "stdout", io.StringIO()), \
                    mock.patch.object(sys, "stderr", io.StringIO()):
                self.assertEqual(env.ns["main"](["--enable"]), 1)


class ApplyYamlTests(unittest.TestCase):
    def test_append_http_block_when_absent_and_restore(self):
        with Isolation() as tmp:
            env = ApplyEnv(tmp, storage=False)
            original = env.config.read_bytes()
            self.assertEqual(env.ns["enable"](), 0)
            text = env.config.read_text(encoding="utf-8")
            self.assertIn("http:\n  use_x_forwarded_for: true\n  trusted_proxies:\n"
                          "    - 127.0.0.1\n    - ::1\n", text)
            self.assertEqual(env.ns["enable"](), 0)
            self.assertEqual(env.config.read_text(encoding="utf-8").count("http:\n"), 1)
            self.assertEqual(env.ns["disable"](), 0)
            self.assertEqual(env.config.read_bytes(), original)

    def test_existing_http_block_is_merged_preserving_other_keys(self):
        with Isolation() as tmp:
            config = ("default_config:\n\nhttp:\n  server_port: 8123\n"
                      "  use_x_forwarded_for: false\n  trusted_proxies:\n"
                      "    - 203.0.113.5\n")
            env = ApplyEnv(tmp, storage=False, config_text=config)
            original = env.config.read_bytes()
            self.assertEqual(env.ns["enable"](), 0)
            text = env.config.read_text(encoding="utf-8")
            self.assertIn("server_port: 8123", text)
            self.assertIn("use_x_forwarded_for: true", text)
            self.assertNotIn("use_x_forwarded_for: false", text)
            self.assertIn("- 203.0.113.5", text)
            self.assertIn("- 127.0.0.1", text)
            self.assertIn("- ::1", text)
            self.assertEqual(env.ns["enable"](), 0)
            self.assertEqual(env.config.read_text(encoding="utf-8").count("trusted_proxies:"), 1)
            self.assertEqual(env.ns["disable"](), 0)
            self.assertEqual(env.config.read_bytes(), original)

    def test_inline_trusted_proxies_list_is_converted_safely(self):
        with Isolation() as tmp:
            config = "http:\n  trusted_proxies: [203.0.113.5]\n"
            env = ApplyEnv(tmp, storage=False, config_text=config)
            self.assertEqual(env.ns["enable"](), 0)
            text = env.config.read_text(encoding="utf-8")
            self.assertEqual(text.count("trusted_proxies:"), 1)
            self.assertIn("- 203.0.113.5", text)
            self.assertIn("- 127.0.0.1", text)
            self.assertIn("- ::1", text)

    def test_unparseable_trusted_proxies_fails_without_writing(self):
        with Isolation() as tmp:
            config = "http:\n  trusted_proxies: 203.0.113.5\n"
            env = ApplyEnv(tmp, storage=False, config_text=config)
            original = env.config.read_bytes()
            with mock.patch.object(sys, "stdout", io.StringIO()), \
                    mock.patch.object(sys, "stderr", io.StringIO()):
                self.assertEqual(env.ns["main"](["--enable"]), 1)
            self.assertEqual(env.config.read_bytes(), original)
            self.assertFalse(Path(str(env.config) + ".bak-ha-remote").exists())


class ApplyCardAndVerifyTests(unittest.TestCase):
    def test_card_absent_skips_button_and_proxy_still_ok(self):
        with Isolation() as tmp:
            env = ApplyEnv(tmp, card=False)
            self.assertEqual(env.ns["enable"](), 0)
            fields = verify_fields(env.ns)
            self.assertEqual(fields["CARD"], "0")
            self.assertEqual(fields["BTN"], "0")
            self.assertEqual(fields["PROXY"], "1")

    def test_card_insert_and_remove_are_idempotent(self):
        with Isolation() as tmp:
            env = ApplyEnv(tmp)
            original = env.card.read_text(encoding="utf-8")
            self.assertEqual(env.ns["_enable_card"](), "added")
            once = env.card.read_text(encoding="utf-8")
            self.assertEqual(once.count("HA_REMOTE_BTN_START"), 1)
            self.assertEqual(once.count("HA_REMOTE_BTN_END"), 1)
            self.assertEqual(env.ns["_enable_card"](), "present")
            self.assertEqual(env.card.read_text(encoding="utf-8"), once)
            self.assertEqual(env.ns["_disable_card"](), "removed")
            self.assertEqual(env.card.read_text(encoding="utf-8"), original)
            self.assertEqual(env.ns["_disable_card"](), "absent")
            self.assertEqual(env.card.read_text(encoding="utf-8"), original)
            self.assertEqual(env.ui_card.read_text(encoding="utf-8"), original)

    def test_verify_markers_before_and_after_enable(self):
        with Isolation() as tmp:
            env = ApplyEnv(tmp)
            env.nginx.write_text(remote.render_assets(UID, POOL, PORT)["ha_proxy.conf"],
                                 encoding="utf-8")
            env.ns["_port_open"] = lambda: True
            self.assertEqual(env.ns["enable"](), 0)
            fields = verify_fields(env.ns)
            self.assertEqual(fields, {
                "NGINX": "1", "PROXY": "1", "BTN": "1", "UI": "1",
                "CARD": "1", "BACKUP": "1", "HA": "1",
            })
            env.nginx.unlink()
            self.assertEqual(env.ns["disable"](), 0)
            fields = verify_fields(env.ns)
            self.assertEqual(fields["NGINX"], "0")
            self.assertEqual(fields["PROXY"], "0")
            self.assertEqual(fields["BTN"], "0")
            self.assertEqual(fields["UI"], "0")
            self.assertEqual(fields["CARD"], "1")
            self.assertEqual(fields["BACKUP"], "0")
            self.assertEqual(fields["HA"], "1")

    def test_verify_subcommand_returns_zero(self):
        with Isolation() as tmp:
            env = ApplyEnv(tmp)
            with mock.patch.object(sys, "stdout", io.StringIO()):
                self.assertEqual(env.ns["main"](["--verify"]), 0)
                self.assertEqual(env.ns["main"](["--bogus"]), 2)


class CommandTests(unittest.TestCase):
    def setUp(self):
        guard.reset()
        self.assets = remote.render_assets(UID, POOL, PORT)
        self.commands = remote.install_commands(UID, POOL, PORT)

    def tearDown(self):
        guard.reset()

    def test_install_writes_base64_chunks_and_decodes_to_targets(self):
        chunk_re = re.compile(r"^printf '%s' '([A-Za-z0-9+/=]*)' >> /tmp/haremote\.b64$")
        decode_re = re.compile(r"^base64 -d /tmp/haremote\.b64 > (\S+)$")
        buffers = {}
        current = []
        for line in self.commands:
            if line == "printf '' > /tmp/haremote.b64":
                current = []
                continue
            match = chunk_re.match(line)
            if match:
                chunk = match.group(1)
                self.assertLessEqual(len(chunk), remote.CHUNK_SIZE)
                self.assertGreater(len(chunk), 0)
                current.append(chunk)
                continue
            match = decode_re.match(line)
            if match:
                buffers[match.group(1)] = base64.b64decode("".join(current)).decode("utf-8")
        expected = {
            "/etc/nginx/conf.d/luci/ha_proxy.conf": self.assets["ha_proxy.conf"],
            "/data/ha-remote/apply.py": self.assets["apply.py"],
        }
        self.assertEqual(set(buffers), set(expected))
        for path, content in expected.items():
            self.assertEqual(buffers[path], content, path)

    def test_install_order_and_nginx_failure_rollback(self):
        self.assertEqual(self.commands[0], "mkdir -p /etc/nginx/conf.d/luci /data/ha-remote")
        self.assertIn("chmod 644 /etc/nginx/conf.d/luci/ha_proxy.conf", self.commands)
        self.assertIn("chmod 755 /data/ha-remote/apply.py", self.commands)
        self.assertIn("rm -f /tmp/haremote.b64", self.commands)
        last = self.commands[-1]
        for needle in (
            "/usr/sbin/nginx -t",
            "/usr/sbin/nginx -s reload",
            "/usr/bin/python3 /data/ha-remote/apply.py --enable",
            "/data/docker/docker restart homeassistant",
            "rm -f /etc/nginx/conf.d/luci/ha_proxy.conf",
            "__HA_REMOTE_NGINX__=fail",
        ):
            self.assertIn(needle, last)
        self.assertLess(last.index("/usr/sbin/nginx -t"), last.index("/usr/sbin/nginx -s reload"))
        self.assertLess(last.index("/usr/sbin/nginx -s reload"),
                        last.index("/usr/bin/python3 /data/ha-remote/apply.py --enable"))
        self.assertLess(last.index("/usr/bin/python3 /data/ha-remote/apply.py --enable"),
                        last.index("/data/docker/docker restart homeassistant"))
        self.assertLess(last.index("nginx -t"), last.index("rm -f /etc/nginx/conf.d/luci/ha_proxy.conf"))

    def test_uninstall_order_and_paths(self):
        commands = remote.uninstall_commands(UID)
        self.assertEqual(commands, [
            "/usr/bin/python3 /data/ha-remote/apply.py --disable 2>/dev/null || true",
            "rm -f /etc/nginx/conf.d/luci/ha_proxy.conf",
            "/usr/sbin/nginx -t && /usr/sbin/nginx -s reload",
            "rm -rf /data/ha-remote",
            "/data/docker/docker restart homeassistant",
        ])

    def test_verify_commands_markers_and_optional_uid(self):
        lines = remote.verify_commands(UID, POOL, PORT)
        joined = "\n".join(lines)
        for marker in ("__HA_REMOTE_CONF__", "__HA_REMOTE_APPLY__", "__HA_REMOTE_DIR__",
                       "__HA_REMOTE_BACKUPS__", "__HA_REMOTE_CARDMARK__",
                       "__HA_REMOTE_UIMARK__", "__HA_REMOTE_PORT__"):
            self.assertIn(marker, joined)
        self.assertIn("/usr/bin/python3 /data/ha-remote/apply.py --verify", joined)
        self.assertIn("/nas/pool0/u100001/ha-config/.storage/http.bak-ha-remote", joined)
        self.assertIn("/home/u100001/plugin/homeassistant/src/ui/index.html", joined)
        generic = "\n".join(remote.verify_commands())
        self.assertIn("/nas/pool0/u*/ha-config/.storage/http.bak-ha-remote", generic)
        self.assertIn("/home/u*/plugin/homeassistant/src/ui/index.html", generic)

    def test_guard_allows_every_generated_shell_command(self):
        guard.configure("ha_remote", pool=POOL)
        groups = {
            "install": self.commands,
            "uninstall": remote.uninstall_commands(UID),
            "verify": remote.verify_commands(UID, POOL, PORT),
            "verify-noarg": remote.verify_commands(),
        }
        for label, lines in groups.items():
            for line in lines:
                with self.subTest(group=label, line=line):
                    guard.check_shell([line])

    def test_parse_status_prefers_last_occurrence(self):
        output = (
            "root@nas:~# echo __HA_REMOTE_CONF__=$(ls a 2>/dev/null | wc -l)\n"
            "__HA_REMOTE_CONF__=1\n"
            "__HA_REMOTE_NGINX__=fail\n"
            "__HA_REMOTE_NGINX__=1\n"
            "__HA_REMOTE_PROXY__=1\n"
        )
        fields = remote.parse_status(output)
        self.assertEqual(fields["CONF"], "1")
        self.assertEqual(fields["NGINX"], "1")
        self.assertEqual(fields["PROXY"], "1")
        self.assertEqual(remote.parse_status(""), {})

    def test_install_ok_and_uninstall_ok(self):
        self.assertTrue(remote.install_ok(dict(INSTALL_FIELDS)))
        for key in ("CONF", "APPLY", "DIR", "NGINX", "PROXY", "BTN", "UI", "HA"):
            bad = dict(INSTALL_FIELDS)
            bad[key] = "0"
            with self.subTest(install_key=key):
                self.assertFalse(remote.install_ok(bad))
        no_card = dict(INSTALL_FIELDS)
        no_card.update({"CARD": "0", "BTN": "0", "UI": "0"})
        self.assertTrue(remote.install_ok(no_card))
        self.assertTrue(remote.uninstall_ok(dict(UNINSTALL_FIELDS)))
        for key, value in (("CONF", "1"), ("APPLY", "1"), ("DIR", "1"),
                           ("BACKUPS", "1"), ("CARDMARK", "1"), ("UIMARK", "1"),
                           ("PORT", "0"), ("PORT", "")):
            bad = dict(UNINSTALL_FIELDS)
            bad[key] = value
            with self.subTest(uninstall_key=key, value=value):
                self.assertFalse(remote.uninstall_ok(bad))


class HaRemoteGuardTests(unittest.TestCase):
    def setUp(self):
        guard.reset()
        guard.configure("ha_remote", pool=POOL)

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
            "/usr/sbin/nginx -t",
            "/usr/sbin/nginx -s reload",
            "/usr/bin/python3 /data/ha-remote/apply.py --enable",
            "/usr/bin/python3 /data/ha-remote/apply.py --disable 2>/dev/null || true",
            "/usr/bin/python3 /data/ha-remote/apply.py --verify",
            "/data/docker/docker restart homeassistant",
            "base64 -d /tmp/haremote.b64 > /etc/nginx/conf.d/luci/ha_proxy.conf",
            "printf '' > /tmp/haremote.b64",
            "rm -f /etc/nginx/conf.d/luci/ha_proxy.conf",
            "rm -rf /data/ha-remote",
            "chmod 644 /etc/nginx/conf.d/luci/ha_proxy.conf",
            "mkdir -p /etc/nginx/conf.d/luci /data/ha-remote",
            "echo hi > /dev/null",
            "grep -c 'HA_REMOTE_BTN_START' /data/ha-keep/index.html 2>/dev/null",
            "netstat -ltn 2>/dev/null | grep -c ':8123 '",
        ]
        for line in allowed:
            with self.subTest(line=line):
                guard.check_shell([line])

    def test_out_of_bounds_commands_and_paths_are_blocked(self):
        blocked = [
            "rm -rf /nas/pool0/data",
            "rm -rf /data",
            "rm -rf /etc",
            "rm -rf /etc/nginx/conf.d/luci",
            "rm -rf /data/ha-remote/../etc/passwd",
            "rm -rf /data/ha-remote; rm -rf /etc",
            "python3 -c 'print(1)'",
            "/usr/bin/python3 -c 'print(1)'",
            "python3 /data/ha-remote/apply.py --enable",
            "/usr/bin/python3 /virtual/apply.py --enable",
            "/usr/bin/python3 /data/ha-remote/apply.py --evil",
            "/usr/sbin/nginx -s stop",
            "/usr/local/bin/nginx -t",
            "/data/docker/docker restart other",
            "/usr/bin/docker restart homeassistant",
            "base64 -d /etc/passwd",
            "cat /etc/passwd > /etc/nginx/conf.d/luci/ha_proxy.conf",
            "echo x > /etc/passwd",
            "echo x > /data/ha-keep/index.html",
            "cp /tmp/haremote.b64 /etc/nginx/conf.d/luci/ha_proxy.conf",
            "chmod 777 /data/ha-remote/apply.py",
            "mkdir -p /nas/pool0/u1",
            "sh -c 'rm -rf /data/ha-remote'",
            "systemctl stop docker.service",
            "find /data/ha-remote -delete",
            "awk 'BEGIN{system(\"rm -rf /data/ha-remote\")}'",
        ]
        for line in blocked:
            with self.subTest(line=line):
                with self.assertRaises(PermissionError):
                    guard.check_shell([line])

    def test_traversal_and_unauthorized_redirect_targets_are_blocked(self):
        for line in (
            "base64 -d /tmp/haremote.b64 > /tmp/../etc/passwd",
            "base64 -d /tmp/haremote.b64 > /data/ha-remote/../../etc/passwd",
            "base64 -d /tmp/haremote.b64 > /data/ha-remote/*",
            "echo x > /tmp/haremote_other",
        ):
            with self.subTest(line=line):
                with self.assertRaises(PermissionError):
                    guard.check_shell([line])


class ATty:
    def isatty(self):
        return True


class RouteTests(unittest.TestCase):
    def setUp(self):
        guard.reset()

    def tearDown(self):
        guard.reset()

    def test_parse_args_defaults(self):
        args = app.parse_args(["--ha-remote"])
        self.assertEqual(args.ha_port, remote.DEFAULT_HA_PORT)
        self.assertTrue(args.ha_remote)
        self.assertFalse(args.ha_unremote)
        args = app.parse_args(["--ha-unremote", "--ha-port", "18123"])
        self.assertTrue(args.ha_unremote)
        self.assertEqual(args.ha_port, 18123)

    def test_guard_mode_maps_to_ha_remote(self):
        self.assertEqual(app.guard_mode(app.parse_args(["--ha-remote"])), "ha_remote")
        self.assertEqual(app.guard_mode(app.parse_args(["--ha-unremote"])), "ha_remote")
        self.assertEqual(app.guard_mode(app.parse_args(["--clean", "--ha-remote"])), "clean")
        self.assertEqual(app.guard_mode(app.parse_args(["--ha-keep", "--ha-remote"])), "ha_keep")
        self.assertEqual(app.guard_mode(app.parse_args(["--shell", "--ha-remote"])), "readonly")

    def test_menu_8_submenu_routes(self):
        for sub, flag, other in (("1", "ha_remote", "ha_unremote"),
                                 ("2", "ha_unremote", "ha_remote")):
            with self.subTest(sub=sub):
                args = app.parse_args(["--menu"])
                ui = mock.Mock()
                ui.choose.side_effect = ["8", sub]
                self.assertEqual(app.apply_menu(args, ui), "8")
                self.assertTrue(getattr(args, flag))
                self.assertFalse(getattr(args, other))
                self.assertEqual(app.guard_mode(args), "ha_remote")
                self.assertEqual(ui.choose.call_count, 2)

    def test_menu_8_submenu_back_returns_to_main_menu(self):
        args = app.parse_args(["--menu"])
        ui = mock.Mock()
        ui.choose.side_effect = ["8", "0", "0"]
        self.assertEqual(app.apply_menu(args, ui), "0")
        self.assertFalse(args.ha_remote or args.ha_unremote or args.status)
        self.assertEqual(ui.choose.call_count, 3)

    def test_explicit_ha_remote_mode_skips_menu(self):
        for flag in ("--ha-remote", "--ha-unremote"):
            with self.subTest(flag=flag):
                args = app.parse_args(["--menu", flag])
                ui = mock.Mock()
                self.assertIsNone(app.apply_menu(args, ui))
                ui.choose.assert_not_called()

    def test_dispatch_routes_to_run_ha_remote_in_ha_remote_mode(self):
        for flag, uninstall in (("--ha-remote", False), ("--ha-unremote", True)):
            with self.subTest(flag=flag):
                found = dict(FOUND)
                args = app.parse_args([flag, "--host", HOST, "--yes"])
                ui = mock.MagicMock()
                with mock.patch.object(app, "run_discovery", return_value=found), \
                        mock.patch.object(app, "run_ha_remote", return_value=app.EXIT_OK) as remote_fn, \
                        mock.patch.object(app.c02_05_guard, "configure") as configure:
                    rc = app._dispatch(args, ui)
                self.assertEqual(rc, app.EXIT_OK)
                configure.assert_called_once_with("ha_remote", pool=POOL)
                remote_fn.assert_called_once_with(args, ui, found, uninstall)

    def test_menu_8_dispatches_to_ha_remote(self):
        found = dict(FOUND)
        ui = mock.Mock()
        ui.choose.side_effect = ["8", "1", "0"]
        with mock.patch.object(sys, "stdin", ATty()), \
                mock.patch.object(app, "Console", return_value=ui), \
                mock.patch.object(app, "run_discovery", return_value=found), \
                mock.patch.object(app, "run_ha_remote", return_value=app.EXIT_OK) as remote_fn, \
                mock.patch.object(app.c02_05_guard, "configure") as configure:
            rc = app.main(["--menu"])
        self.assertEqual(rc, app.EXIT_OK)
        configure.assert_called_once_with("ha_remote", pool=POOL)
        remote_fn.assert_called_once()
        self.assertIs(remote_fn.call_args.args[3], False)
        self.assertTrue(remote_fn.call_args.args[0].ha_remote)

    def test_run_ha_remote_asks_before_writing(self):
        args = app.parse_args(["--ha-remote", "--host", HOST])
        ui = mock.MagicMock()
        ui.ask.return_value = False
        with mock.patch.object(app.c04_01_raw, "run") as shell:
            rc = app.run_ha_remote(args, ui, dict(FOUND), False)
        self.assertEqual(rc, app.EXIT_OK)
        ui.ask.assert_called_once_with(
            "确认在这台设备上开启/更新 Home Assistant 远程访问（nginx 反代 + WebSocket）吗？",
            default=False)
        shell.assert_not_called()

    def _fake_shell(self, fields, calls):
        def run(host, port, lines, **kwargs):
            calls.append((host, port, list(lines), kwargs))
            if lines and lines[0].startswith("echo __HA_REMOTE_CONF__"):
                return markers(fields)
            return ""
        return run

    def test_run_ha_remote_install_executes_commands_then_verifies(self):
        args = app.parse_args(["--ha-remote", "--yes", "--host", HOST])
        ui = mock.MagicMock()
        calls = []
        with mock.patch.object(app.c04_01_raw, "run",
                               side_effect=self._fake_shell(INSTALL_FIELDS, calls)):
            rc = app.run_ha_remote(args, ui, dict(FOUND), False)
        self.assertEqual(rc, app.EXIT_OK)
        self.assertEqual(calls[0][2], remote.install_commands(UID, POOL, PORT))
        self.assertEqual(calls[0][3].get("hold"), app.HA_REMOTE_RUN_HOLD)
        self.assertEqual(calls[1][2], remote.verify_commands(UID, POOL, PORT))
        self.assertEqual(calls[1][3].get("wait"), 0.4)
        self.assertIn("已开启/更新", ui.ok.call_args_list[-1].args[0])

    def test_run_ha_remote_uninstall_executes_commands_then_verifies(self):
        args = app.parse_args(["--ha-unremote", "--yes", "--host", HOST])
        ui = mock.MagicMock()
        calls = []
        with mock.patch.object(app.c04_01_raw, "run",
                               side_effect=self._fake_shell(UNINSTALL_FIELDS, calls)):
            rc = app.run_ha_remote(args, ui, dict(FOUND), True)
        self.assertEqual(rc, app.EXIT_OK)
        self.assertEqual(calls[0][2], remote.uninstall_commands(UID))
        self.assertEqual(calls[1][2], remote.verify_commands(UID, POOL, PORT))
        self.assertIn("已关闭", ui.ok.call_args_list[-1].args[0])

    def test_run_ha_remote_rejects_bad_port_before_writing(self):
        args = app.parse_args(["--ha-remote", "--yes", "--ha-port", "70000"])
        ui = mock.MagicMock()
        with mock.patch.object(app.c04_01_raw, "run") as shell:
            with self.assertRaises(app.ToolError) as ctx:
                app.run_ha_remote(args, ui, dict(FOUND), False)
        self.assertEqual(ctx.exception.exit_code, app.EXIT_PRECONDITION)
        shell.assert_not_called()

    def test_run_ha_remote_connection_failure_tells_to_escalate(self):
        args = app.parse_args(["--ha-remote", "--yes", "--host", HOST])
        ui = mock.MagicMock()
        with mock.patch.object(app.c04_01_raw, "run", side_effect=OSError("refused")):
            with self.assertRaises(app.ToolError) as ctx:
                app.run_ha_remote(args, ui, dict(FOUND), False)
        self.assertEqual(ctx.exception.exit_code, app.EXIT_PRECONDITION)
        self.assertIn("2323", ctx.exception.next_step)

    def test_run_ha_remote_verify_failure_raises_restore_error(self):
        args = app.parse_args(["--ha-remote", "--yes", "--host", HOST])
        ui = mock.MagicMock()
        calls = []
        bad = dict(INSTALL_FIELDS)
        bad["HA"] = "0"
        with mock.patch.object(app, "HA_REMOTE_VERIFY_ATTEMPTS", 1), \
                mock.patch.object(app.c04_01_raw, "run",
                                  side_effect=self._fake_shell(bad, calls)):
            with self.assertRaises(app.ToolError) as ctx:
                app.run_ha_remote(args, ui, dict(FOUND), False)
        self.assertEqual(ctx.exception.exit_code, app.EXIT_RESTORE)
        self.assertIn("--ha-unremote", ctx.exception.next_step)


if __name__ == "__main__":
    unittest.main()
