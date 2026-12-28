"""test_c06_webui — 本地可视化控制台（WebConsole / HTTP+SSE / 资产加载 / HyperWeb 静态门禁）离线单测。"""
import http.client
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

from minas_root.webui import console as c06_01_console, server as c06_02_server, assets_loader as c06_03_assets
import minas_root.cli as minas_main

HEX_COLOR_RE = re.compile(r"#[0-9a-fA-F]{3,8}\b")
EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def _http_request(port, method, path, headers=None, body=None, timeout=5):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        hdrs = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, dict(resp.getheaders()), raw
    finally:
        conn.close()


class WebConsoleTests(unittest.TestCase):
    def test_events_and_report_subscription(self):
        ui = c06_01_console.WebConsole()
        sub = ui.subscribe()
        self.addCleanup(ui.unsubscribe, sub)

        ui.step("检查环境")
        ui.ok("证书就绪")
        ui.warn("存在提醒")
        ui.fail("模拟错误")
        ui.info("提示信息")
        ui.detail("行1\n行2")
        ui.blank()
        ui.emit_report({"verdict": "未发现异常", "checks": []}, ["a：1 → 2"])

        events = ui.snapshot_events()
        types = [e["type"] for e in events]
        self.assertEqual(types, ["step", "ok", "warn", "fail", "info", "detail", "detail", "blank", "report"])
        self.assertEqual(events[0]["step_no"], 1)
        self.assertEqual(ui.last_report["report"]["verdict"], "未发现异常")
        self.assertEqual(ui.last_report["diff"], ["a：1 → 2"])

        first = sub.get(timeout=1)
        self.assertEqual(first["type"], "step")

    def test_ask_confirm_accept_and_reject(self):
        ui = c06_01_console.WebConsole(confirm_timeout=5.0)
        result = []

        def worker():
            result.append(ui.ask("确认写入设备吗？", default=False))

        t = threading.Thread(target=worker)
        t.start()
        deadline = time.time() + 2.0
        while ui.pending_confirm() is None and time.time() < deadline:
            time.sleep(0.01)
        pending = ui.pending_confirm()
        self.assertIsNotNone(pending)
        self.assertTrue(ui.resolve_confirm(pending["confirm_id"], True))
        t.join(timeout=2.0)
        self.assertEqual(result, [True])
        self.assertIsNone(ui.pending_confirm())

    def test_ask_cancel_prevents_deadlock(self):
        ui = c06_01_console.WebConsole(confirm_timeout=5.0)
        result = []

        def worker():
            result.append(ui.ask("确认继续？", default=False))

        t = threading.Thread(target=worker)
        t.start()
        deadline = time.time() + 2.0
        while ui.pending_confirm() is None and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(ui.cancel_pending())
        t.join(timeout=2.0)
        self.assertEqual(result, [False])


class AssetsTests(unittest.TestCase):
    def test_read_all_whitelisted_assets_from_source(self):
        for name in c06_03_assets.ALLOWED_ASSETS:
            data, ctype = c06_03_assets.read_asset(name)
            self.assertGreater(len(data), 100, name)
            self.assertIn("charset=utf-8", ctype)

    def test_reject_path_traversal_and_unknown_asset(self):
        for bad in ("../SKILL.md", "foo/bar.js", "secret.txt", "..\\main.py"):
            with self.assertRaises(FileNotFoundError):
                c06_03_assets.read_asset(bad)

    def test_read_asset_from_zipapp_archive(self):
        with tempfile.TemporaryDirectory(prefix="minas-zip-") as tmp:
            z1 = Path(tmp) / "dev.pyz"
            with zipfile.ZipFile(z1, "w") as zf:
                zf.writestr("c06_webui/assets/index.html", "<html>dev</html>")
            data, _ = c06_03_assets.read_asset("index.html", archive_path=z1)
            self.assertEqual(data, b"<html>dev</html>")

            z2 = Path(tmp) / "pub.pyz"
            with zipfile.ZipFile(z2, "w") as zf:
                zf.writestr("minas_root/webui/assets/app.js", "console.log('pub');")
            data2, _ = c06_03_assets.read_asset("app.js", archive_path=z2)
            self.assertEqual(data2, b"console.log('pub');")

    def test_frontend_hyperweb_static_hygiene(self):
        html = c06_03_assets.read_asset("index.html")[0].decode("utf-8")
        css = c06_03_assets.read_asset("styles.css")[0].decode("utf-8")
        js = c06_03_assets.read_asset("app.js")[0].decode("utf-8")

        self.assertIn('<meta name="color-scheme" content="light dark" />', html)
        self.assertIn("localStorage.getItem('hyperweb-theme')", html)
        self.assertIn("data-theme", html)
        self.assertNotIn("backdrop-filter", css)
        self.assertIn(":focus-visible", css)

        for label, text in (("index.html", html), ("styles.css", css), ("app.js", js)):
            self.assertIsNone(HEX_COLOR_RE.search(text), "%s 含硬编码十六进制色值" % label)
            self.assertIsNone(EMOJI_RE.search(text), "%s 含 Emoji" % label)

    def test_open_browser_uses_isolated_maximized_profile(self):
        launched = []

        def fake_popen(args, **kwargs):
            launched.append((args, kwargs))
            return None

        url = "http://127.0.0.1:9/?token=x"
        with tempfile.TemporaryDirectory(prefix="minas-profile-") as tmp:
            profile = Path(tmp) / "webui-profile"
            with mock.patch.object(c06_03_assets, "_find_chromium_app_browser", return_value="msedge"), \
                    mock.patch.object(c06_03_assets, "browser_profile_dir", return_value=profile), \
                    mock.patch.object(c06_03_assets.subprocess, "Popen", fake_popen):
                self.assertTrue(c06_03_assets.open_browser(url))
            self.assertTrue(profile.is_dir(), "profile 目录应在启动前创建")
        self.assertEqual(len(launched), 1)
        self.assertEqual(
            launched[0][0],
            ["msedge", "--user-data-dir=" + str(profile),
             "--start-maximized", "--no-first-run", "--no-default-browser-check",
             "--new-window", "--app=" + url],
        )

    def test_browser_profile_dir_prefers_minas_home_and_fallbacks(self):
        with tempfile.TemporaryDirectory(prefix="minas-home-") as tmp:
            with mock.patch.dict(os.environ, {"MINAS_HOME": tmp}, clear=False):
                self.assertEqual(c06_03_assets.browser_profile_dir(),
                                 Path(tmp) / "webui-profile")
        with tempfile.TemporaryDirectory(prefix="minas-local-") as tmp:
            with mock.patch.dict(os.environ, {"MINAS_HOME": "", "LOCALAPPDATA": tmp},
                                 clear=False):
                self.assertEqual(c06_03_assets.browser_profile_dir(is_windows=True),
                                 Path(tmp) / "minas-root-oneshot" / "webui-profile")
        with mock.patch.dict(os.environ, {"MINAS_HOME": ""}, clear=False):
            self.assertEqual(
                c06_03_assets.browser_profile_dir(is_windows=False),
                Path.home() / ".local" / "share" / "minas-root-oneshot" / "webui-profile",
            )

    def test_open_browser_falls_back_to_webbrowser(self):
        with mock.patch.object(c06_03_assets, "_find_chromium_app_browser", return_value=None), \
                mock.patch.object(c06_03_assets.webbrowser, "open", return_value=True) as opened:
            self.assertTrue(c06_03_assets.open_browser("http://127.0.0.1:9/"))
        opened.assert_called_once_with("http://127.0.0.1:9/")


class StaticUiTests(unittest.TestCase):
    """前端小白友好化改造的静态门禁（不启动浏览器、不连真机）。"""

    @classmethod
    def setUpClass(cls):
        cls.html = c06_03_assets.read_asset("index.html")[0].decode("utf-8")
        cls.css = c06_03_assets.read_asset("styles.css")[0].decode("utf-8")
        cls.js = c06_03_assets.read_asset("app.js")[0].decode("utf-8")

    def test_usage_manual_dialog(self):
        self.assertIn('id="btn-guide"', self.html)
        self.assertIn("使用说明", self.html)
        self.assertIn('id="guide-dialog"', self.html)
        self.assertIn('class="hw-dialog guide-dialog"', self.html)
        for heading in ("使用前准备", "三标签操作顺序", "哪些操作零写入", "常见问题与异常恢复"):
            self.assertIn(heading, self.html)
        self.assertNotIn("推荐 4 步操作顺序", self.html)
        for point in ("小米智能存储", "同一局域网", "重启", "2323", "中断后还原"):
            self.assertIn(point, self.html)
        dialog = re.search(r'<dialog id="guide-dialog"[\s\S]*?</dialog>', self.html)
        self.assertIsNotNone(dialog)
        doc = dialog.group(0)
        for text in (
            "先做一次全局体检", "一次体检，三个标签页共享结果",
            "root 权限与终端", "提权前试跑检查", "一键获取 root 权限", "打开 root 命令行窗口",
            "SSH 与安全收尾", "复制「ssh -i ... root@设备」登录命令",
            "清理 SSH 公钥并恢复 /root", "重启一次设备关闭 2323",
            "Home Assistant 保活", "部署 / 更新 Home Assistant 保活", "彻底卸载 Home Assistant 保活",
            "Home Assistant 保活与远程", "开启 / 更新 Home Assistant 远程访问",
            "关闭 Home Assistant 远程访问",
            "「SSH 与安全收尾」标签页里的清理才算收尾",
            "先到「root 权限与终端」标签页跑「提权前试跑检查」",
        ):
            self.assertIn(text, doc)
        self.assertNotIn("第 4 步", doc)
        self.assertNotIn("用完清理", doc)
        buttons = re.findall(r"<button[^>]*>[\s\S]*?</button>", self.html)
        usage_buttons = [b for b in buttons if "使用说明" in b]
        self.assertEqual(len(usage_buttons), 1, "全页只允许顶栏一个「使用说明」按钮")
        self.assertIn('id="btn-guide"', usage_buttons[0])
        self.assertNotIn("btn-guide-open", self.html)
        self.assertNotIn("btn-guide-open", self.js)

    def test_global_status_strip_replaces_guide_banner(self):
        self.assertNotIn('id="guide-strip"', self.html)
        self.assertNotIn("新手 30 秒上手", self.html)
        self.assertNotIn("btn-guide-toggle", self.html)
        self.assertNotIn("minas-guide-collapsed", self.js)
        self.assertNotIn("applyGuideCollapsed", self.js)
        self.assertNotIn("guide-strip", self.css)
        self.assertIn('class="hw-card status-strip" id="status-strip"', self.html)
        self.assertIn('id="env-check"', self.html)
        self.assertIn('id="env-check-hint"', self.html)
        self.assertEqual(self.html.count('id="env-check"'), 1)
        self.assertIn('id="status-last-check"', self.html)
        self.assertIn('id="status-root"', self.html)
        self.assertIn("最近体检：尚未体检", self.html)
        self.assertIn("2323：未知", self.html)
        self.assertIn("updateStatusStrip", self.js)
        self.assertIn("status-strip", self.css)
        self.assertLess(self.html.index('id="status-strip"'), self.html.index('class="workspace-grid"'))

    def test_three_tab_workflows(self):
        self.assertIn('class="hw-seg tab-seg" id="flow-tabs"', self.html)
        for tab in ("root", "ssh", "ha"):
            self.assertIn('data-tab="%s"' % tab, self.html)
            self.assertIn('id="tab-%s"' % tab, self.html)
            self.assertIn('data-tab-panel="%s"' % tab, self.html)
        for tab, count in (("root", 3), ("ssh", 2), ("ha", 4)):
            for step in range(1, count + 1):
                self.assertIn('id="step-card-%s-%d"' % (tab, step), self.html)
            self.assertNotIn('id="step-card-%s-%d"' % (tab, count + 1), self.html)
        self.assertEqual(self.html.count('id="step-card-'), 9, "root 3 步 + SSH 2 步 + HA 4 步")
        for action in ("status", "dry_run", "run", "clean", "ha_keep", "ha_unkeep",
                       "ha_remote", "ha_unremote", "restore", "stage_only"):
            self.assertIn('data-action="%s"' % action, self.html)
        status_buttons = re.findall(
            r'<button[^>]*class="[^"]*\baction-btn\b[^"]*"[^>]*data-action="status"',
            self.html,
        )
        self.assertEqual(len(status_buttons), 1, "左侧三标签不再重复放体检按钮")
        self.assertIn('id="btn-global-check"', status_buttons[0])
        self.assertEqual(self.html.count('data-action="status"'), 2,
                         "仅全局体检按钮与下一步主按钮保留 status")
        self.assertIn('"step-card-" + targetTab + "-" + stepNo', self.js)
        for text in (
            "提权前试跑检查（只读）", "一键获取 root 权限（写设备 · 自动还原）",
            "打开 root 命令行窗口（需 2323）",
            "SSH 连接命令与清理公钥", "重启设备关闭 2323",
            "部署 / 更新保活", "彻底卸载",
            "提权前试跑检查", "检查证书、插件与指纹，零写入",
            "一键获取 root 权限", "弹窗确认后执行，跑完自动还原官方文件",
            "打开 root 命令行窗口", "弹出系统命令行窗口，直接进入设备 root",
            "清理 SSH 公钥并恢复 /root", "复制命令",
            "部署 / 更新 Home Assistant 保活", "挂载防错乱 + 小米 App 图标保活",
            "彻底卸载 Home Assistant 保活", "彻底清理保活服务、入口与 App 图标",
            "开启远程访问（nginx 反代 + WebSocket）",
            "开启 / 更新 Home Assistant 远程访问",
            "443 反代 + WebSocket 透传，自动处理 HA 信任与卡片按钮",
            "关闭远程访问", "关闭 Home Assistant 远程访问",
            "还原 HA 配置并清理 nginx 反代与卡片按钮",
            "用完后请切到「SSH 与安全收尾」清理公钥并重启设备关闭 2323。",
        ):
            self.assertIn(text, self.html)
        for text in ("HyperWeb.bindSegmented", "minas-active-tab", "switchTab", "readActiveTab"):
            self.assertIn(text, self.js)
        self.assertIn('ha_remote: "Home Assistant 远程访问开启"', self.js)
        self.assertIn('ha_unremote: "Home Assistant 远程访问关闭"', self.js)
        self.assertIn('ha_remote: 3', self.js)
        self.assertIn('ha_unremote: 4', self.js)

    def test_global_check_button_shared_by_all_tabs(self):
        self.assertIn('id="btn-global-check"', self.html)
        self.assertIn("立即体检", self.html)
        self.assertIn("重新体检", self.js)
        self.assertLess(self.html.index('id="report-card"'),
                        self.html.index('id="btn-global-check"'))
        self.assertLess(self.html.index('id="btn-global-check"'),
                        self.html.index('id="step-progress-card"'))
        self.assertNotIn("推荐第一步", self.html)
        self.assertIn("recommendedAction === \"status\"", self.js)
        self.assertIn("btnGlobalCheck", self.js)
        self.assertIn("reportCard", self.js)
        self.assertIn(".report-card.is-recommended", self.css)
        self.assertIn(".global-check-btn", self.css)

    def test_plain_language_copy(self):
        self.assertIn("仅本机运行 · 不保存密码 · 写设备前二次确认", self.html)
        self.assertNotIn("本地回环控制面", self.html)
        self.assertIn("弹出系统命令行窗口，直接进入设备 root", self.html)
        self.assertNotIn("外弹系统终端直连 2323", self.html)
        self.assertIn(
            "22 端口登录后功能受限（完整控制请用 2323）；SSH 公钥重启不会自动消失，不用时请清理",
            self.html,
        )
        self.assertNotIn("mi-shell", self.html)
        self.assertNotIn("overlay", self.html)

    def test_ssh_command_and_ha_port(self):
        self.assertIn('id="ssh-command"', self.html)
        self.assertIn('id="btn-copy-ssh"', self.html)
        self.assertIn("ssh -i", self.html)
        self.assertIn("root@", self.html)
        self.assertIn("&lt;设备IP&gt;", self.html)
        self.assertIn("重启不会自动消失", self.html)
        self.assertIn("<设备IP>", self.js)
        self.assertIn("~/.ssh/id_ed25519_minas", self.js)
        self.assertIn("updateSshCommand", self.js)
        self.assertEqual(self.html.count('id="opt-ha-port"'), 1, "HA 端口输入应只有一处")
        self.assertLess(self.html.index('id="tab-ha"'), self.html.index('id="opt-ha-port"'))
        self.assertLess(self.html.index('id="opt-ha-port"'), self.html.index('id="recovery-panel"'))

    def test_ha_hint_and_ready_linkage(self):
        self.assertIn('id="ha-hint"', self.html)
        self.assertIn("需设备已开启 2323 端口（未开启请先到「root 权限与终端」提权）。", self.html)
        self.assertIn("最近体检显示 2323 端口已连通", self.js)
        self.assertIn("或开启 / 关闭远程访问", self.js)
        self.assertIn("updateHaHint", self.js)

    def test_recovery_panel_collapsed_with_advanced_form(self):
        self.assertIn("故障恢复与高级参数", self.html)
        match = re.search(r'<details[^>]*id="recovery-panel"[^>]*>', self.html)
        self.assertIsNotNone(match, "缺少故障恢复折叠区")
        self.assertNotIn(" open", match.group(0), "故障恢复与高级参数应默认折叠")
        self.assertIn("中断后还原", self.html)
        self.assertIn("仅在提权中途断电/强退后使用", self.html)
        self.assertIn("暂存验证", self.html)
        self.assertIn("只上传解压不改名不触发", self.html)
        for field in ("opt-host", "opt-cert-dir", "opt-pool", "opt-plugin",
                      "opt-ssh-key", "opt-shell-port", "opt-probe-write"):
            self.assertIn('id="%s"' % field, self.html)

    def test_progress_area_and_fail_banner(self):
        self.assertIn('id="step-progress-card"', self.html)
        self.assertIn('id="step-progress-list"', self.html)
        self.assertIn('id="progress-state"', self.html)
        self.assertIn('id="fail-banner"', self.html)
        self.assertIn('id="fail-banner-text"', self.html)
        idx_report = self.html.index('id="report-card"')
        idx_progress = self.html.index('id="step-progress-card"')
        idx_log = self.html.index('id="log-details"')
        self.assertLess(idx_report, idx_progress, "进度区应在体检摘要之后")
        self.assertLess(idx_progress, idx_log, "进度区应在实时日志之前")
        for status in ("running", "done", "warn", "fail"):
            self.assertIn(status, self.js)
        for label in ("进行中", "已完成", "有注意", "失败"):
            self.assertIn(label, self.js)
        self.assertIn('ev.type === "step"', self.js)
        self.assertIn('ev.type === "fail"', self.js)
        self.assertIn("showFailBanner", self.js)
        self.assertIn("progress-node", self.css)
        self.assertIn("log-type-step", self.css)

    def test_progress_card_compact_when_idle(self):
        self.assertRegex(
            self.html,
            r'<section class="hw-card progress-card is-idle" id="step-progress-card"',
        )
        self.assertNotIn('id="progress-empty"', self.html)
        self.assertIn(".progress-card.is-idle", self.css)
        self.assertIn("syncProgressIdle", self.js)
        self.assertIn("taskActive", self.js)
        self.assertIn("is-idle", self.css)

    def test_log_details_collapsed_by_default(self):
        self.assertIn('id="log-details"', self.html)
        self.assertIn("查看详细技术日志（排障用）", self.html)
        self.assertIn('id="log-line-count"', self.html)
        self.assertIn("0 行", self.html)
        match = re.search(r'<details[^>]*id="log-details"[^>]*>', self.html)
        self.assertIsNotNone(match, "缺少日志折叠区")
        self.assertNotIn(" open", match.group(0), "实时执行日志应默认折叠")
        self.assertIn("log-details", self.css)
        self.assertIn("log-summary", self.css)
        self.assertIn("updateLogCount", self.js)
        self.assertIn("log-line-count", self.js)

    def test_next_step_primary_action_and_step_highlight(self):
        self.assertIn('id="next-step-action"', self.html)
        self.assertIn("立即开始：设备安全体检", self.html)
        self.assertIn("data-action=\"status\"", self.html)
        for text in ("setRecommendedStep", "is-recommended", "ACTION_STEPS", "ACTION_TABS",
                     "打开 root 命令行窗口", "去执行：清理 SSH 公钥",
                     "去执行：提权前试跑检查", "去执行：一键获取 root 权限",
                     "targetTab !== activeTab", "switchTab(targetTab, true)"):
            self.assertIn(text, self.js)
        self.assertIn(".step-card.is-recommended", self.css)
        self.assertIn("next-step-action", self.css)

    def test_frontend_maximize_fallback(self):
        self.assertIn("ensureMaximizedWindow", self.js)
        self.assertIn("window.screen.availWidth - 40", self.js)
        self.assertIn("window.screen.availHeight - 80", self.js)
        self.assertIn("window.moveTo(0, 0)", self.js)
        self.assertIn("window.resizeTo(window.screen.availWidth, window.screen.availHeight)", self.js)

    def test_env_check_pill_and_state(self):
        self.assertIn('id="env-check"', self.html)
        self.assertIn('id="env-check-hint"', self.html)
        self.assertIn("桌面端证书就绪（", self.js)
        self.assertIn("未检测到小米桌面端证书，请先登录 App", self.js)
        self.assertIn("renderEnvCheck", self.js)
        self.assertIn("state.env_check", self.js)
        server_source = Path(c06_02_server.__file__).read_text(encoding="utf-8")
        self.assertIn("env_checker", server_source)
        self.assertIn("idle_shutdown_sec", server_source)
        self.assertIn("_idle_monitor", server_source)

    def test_close_window_beacon_and_shutdown_flow(self):
        self.assertIn('window.addEventListener("pagehide", sendCloseBeacon)', self.js)
        self.assertIn('window.addEventListener("beforeunload", sendCloseBeacon)', self.js)
        self.assertIn('navigator.sendBeacon("/api/shutdown?token=" + encodeURIComponent(TOKEN))', self.js)
        self.assertIn("window.navigation", self.js)
        self.assertIn('evt.navigationType === "reload"', self.js)
        self.assertIn("window.close()", self.js)
        self.assertIn("本地服务已关闭，可关闭本标签页。", self.js)
        self.assertIn("}, 300);", self.js)
        match = re.search(
            r'btnShutdown\.addEventListener\("click"[\s\S]*?eventSource\.close\(\)[\s\S]*?apiFetch\("/api/shutdown"',
            self.js,
        )
        self.assertIsNotNone(match, "安全退出应先断 SSE 再 POST /api/shutdown")
        self.assertIn("is-shutdown", self.css)

    def test_next_step_guidance(self):
        self.assertIn('id="next-step-card"', self.html)
        self.assertIn('id="next-step-text"', self.html)
        self.assertIn("点击右上角「立即体检」或本卡片的主按钮开始", self.html)
        self.assertIn("updateNextStepFromReport", self.js)
        self.assertIn("updateNextStepForStart", self.js)
        self.assertIn("updateNextStepForEnd", self.js)
        self.assertIn("channels", self.js)
        self.assertIn("授权公钥", self.js)
        self.assertIn("检测到", self.js)
        self.assertIn("清理 SSH 公钥", self.js)
        self.assertIn("提权前试跑检查", self.js)
        self.assertIn("重启", self.js)
        self.assertNotIn("第 4 步", self.html)
        self.assertNotIn("用完清理", self.html)

    def test_confirm_dialog_safety_notes(self):
        for text in (
            "将会：", "不会：", "保障：",
            "按当前步骤执行受护栏约束的写操作",
            "修改官方插件源码内容，或把凭据写入磁盘",
            "异常时自动触发还原，随时可用「中断后还原」兜底",
        ):
            self.assertIn(text, self.html)

    def test_layout_locked_landscape_dual_column(self):
        self.assertIn("width: 100%", self.css)
        self.assertIn("max-width: 1680px", self.css)
        self.assertIn("min-width: 1080px", self.css)
        self.assertNotIn("max-width: 960px", self.css, "不应再把工作区折叠成单列")
        self.assertNotIn("@media", self.css, "电脑端横屏布局不应保留响应式折叠")
        self.assertNotIn("grid-template-columns: 1fr", self.css)
        match = re.search(
            r"\.workspace-grid\s*\{[^}]*grid-template-columns:\s*400px minmax\(0, 1fr\)",
            self.css,
        )
        self.assertIsNotNone(match, "应保持 400px + 弹性右栏的横屏双栏")
        self.assertIn("tab-seg", self.css)


class WebServerTests(unittest.TestCase):
    def _start_app(self, runner=None, shell_launcher=None, env_checker=None,
                   idle_shutdown_sec=0.0, sse_ping_sec=15.0):
        started = threading.Event()

        def default_runner(action, options, ui):
            ui.step("执行 " + action)
            ui.ok("完成")
            return 0

        app = c06_02_server.WebApp(
            runner=runner or default_runner,
            version="0.5.2",
            baseline_loader=lambda: {"report": {"verdict": "未发现异常", "checks": []}, "diff": []},
            shell_launcher=shell_launcher or (lambda opts: {"launched": True, "opts": opts}),
            env_checker=env_checker,
            idle_shutdown_sec=idle_shutdown_sec,
            sse_ping_sec=sse_ping_sec,
        )
        t = threading.Thread(target=app.serve, kwargs={"open_window": False}, daemon=True)
        t.start()
        started.set()
        self.addCleanup(app.close)
        return app, t

    def test_token_guard_and_static_routes(self):
        app, _ = self._start_app()
        # 缺失或错误 token 一律 403
        for path in ("/", "/api/state", "/api/events"):
            code, _, _ = _http_request(app.port, "GET", path)
            self.assertEqual(code, 403, path)
            code2, _, _ = _http_request(app.port, "GET", path + "?token=wrong")
            self.assertEqual(code2, 403, path)

        code, _, raw = _http_request(app.port, "GET", "/?token=" + app.token)
        self.assertEqual(code, 200)
        self.assertIn(b"MiNAS-tools", raw)

        code, _, raw = _http_request(app.port, "GET", "/assets/hyperweb.css")
        self.assertEqual(code, 200)
        self.assertIn(b"--accent", raw)

        code, _, _ = _http_request(app.port, "GET", "/assets/../SKILL.md")
        self.assertEqual(code, 404)

    def test_ha_remote_actions_are_dispatched_with_confirmation(self):
        seen = []

        def runner(action, options, ui):
            ok = ui.ask("确认执行 HA 远程访问操作吗？", default=False)
            seen.append((action, options.get("ha_port"), ok))
            return 0 if ok else 3

        app, _ = self._start_app(runner=runner)
        hdrs = {"X-Minas-Token": app.token}
        for action in ("ha_remote", "ha_unremote"):
            code, _, _ = _http_request(app.port, "POST", "/api/run", headers=hdrs,
                                       body={"action": action, "options": {"ha_port": 18123}})
            self.assertEqual(code, 202, action)
            deadline = time.time() + 3.0
            pending = None
            while time.time() < deadline:
                pending = app.console.pending_confirm()
                if pending:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(pending, action)
            code_cf, _, _ = _http_request(
                app.port, "POST", "/api/confirm", headers=hdrs,
                body={"confirm_id": pending["confirm_id"], "accepted": True})
            self.assertEqual(code_cf, 200, action)
            deadline = time.time() + 3.0
            while time.time() < deadline:
                _, _, raw = _http_request(app.port, "GET", "/api/state", headers=hdrs)
                if not json.loads(raw.decode("utf-8"))["running"]:
                    break
                time.sleep(0.02)
        self.assertEqual(seen, [("ha_remote", 18123, True), ("ha_unremote", 18123, True)])

    def test_state_run_confirm_and_shutdown(self):
        gate = threading.Event()
        recorded = []

        def runner(action, options, ui):
            ui.step("准备写入")
            ok = ui.ask("确认执行吗？", default=False)
            recorded.append((action, options.get("pool"), ok))
            gate.set()
            return 0 if ok else 3

        app, thread = self._start_app(runner=runner)
        hdrs = {"X-Minas-Token": app.token}

        code, _, raw = _http_request(app.port, "GET", "/api/state", headers=hdrs)
        self.assertEqual(code, 200)
        state = json.loads(raw.decode("utf-8"))
        self.assertEqual(state["version"], "0.5.2")
        self.assertFalse(state["running"])
        self.assertIsNone(state.get("env_check"))

        code, _, _ = _http_request(app.port, "POST", "/api/run", headers=hdrs,
                                   body={"action": "run", "options": {"pool": "pool0"}})
        self.assertEqual(code, 202)

        # 等待挂起确认
        deadline = time.time() + 3.0
        pending = None
        while time.time() < deadline:
            pending = app.console.pending_confirm()
            if pending:
                break
            time.sleep(0.02)
        self.assertIsNotNone(pending)

        # 运行中再次 /api/run 和 /api/shutdown 均返回 409
        code_dup, _, _ = _http_request(app.port, "POST", "/api/run", headers=hdrs,
                                       body={"action": "status", "options": {}})
        self.assertEqual(code_dup, 409)
        code_busy, _, _ = _http_request(app.port, "POST", "/api/shutdown", headers=hdrs, body={})
        self.assertEqual(code_busy, 409)

        # 通过 /api/confirm 唤醒
        code_cf, _, _ = _http_request(app.port, "POST", "/api/confirm", headers=hdrs,
                                      body={"confirm_id": pending["confirm_id"], "accepted": True})
        self.assertEqual(code_cf, 200)
        self.assertTrue(gate.wait(3.0))
        self.assertEqual(recorded, [("run", "pool0", True)])

        # 等待任务结束标志归位
        deadline = time.time() + 3.0
        while time.time() < deadline:
            _, _, raw = _http_request(app.port, "GET", "/api/state", headers=hdrs)
            if not json.loads(raw.decode("utf-8"))["running"]:
                break
            time.sleep(0.02)

        code_sd, _, _ = _http_request(app.port, "POST", "/api/shutdown", headers=hdrs, body={})
        self.assertEqual(code_sd, 200)
        thread.join(timeout=3.0)
        self.assertFalse(thread.is_alive())

    def test_sse_stream_and_shell_endpoint(self):
        launched = []
        app, _ = self._start_app(shell_launcher=lambda opts: launched.append(opts) or {"launched": True})
        hdrs = {"X-Minas-Token": app.token}

        code, _, _ = _http_request(app.port, "POST", "/api/shell", headers=hdrs,
                                   body={"host": "192.168.1.100", "shell_port": 2323})
        self.assertEqual(code, 200)
        self.assertEqual(len(launched), 1)

        conn = http.client.HTTPConnection("127.0.0.1", app.port, timeout=5)
        try:
            conn.request("GET", "/api/events?token=" + app.token)
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.getheader("Content-Type", ""))
            first_line = resp.readline()
            self.assertEqual(first_line, b": connected\n")
            resp.readline()  # 空行

            app.console.step("SSE 测试步骤")
            ev_line = resp.readline().decode("utf-8")
            data_line = resp.readline().decode("utf-8")
            self.assertEqual(ev_line, "event: step\n")
            self.assertIn("SSE 测试步骤", data_line)
        finally:
            conn.close()

    def test_state_exposes_env_check_callback(self):
        payload = {"ready": True, "count": 2, "hint": ""}
        app, _ = self._start_app(env_checker=lambda: payload)
        hdrs = {"X-Minas-Token": app.token}
        code, _, raw = _http_request(app.port, "GET", "/api/state", headers=hdrs)
        self.assertEqual(code, 200)
        state = json.loads(raw.decode("utf-8"))
        self.assertEqual(state["env_check"], payload)

    def test_shutdown_accepts_query_token_and_empty_body(self):
        app, thread = self._start_app()
        code, _, _ = _http_request(app.port, "POST", "/api/shutdown?token=" + app.token)
        self.assertEqual(code, 200)
        thread.join(timeout=3.0)
        self.assertFalse(thread.is_alive())

    def _open_sse(self, app):
        conn = http.client.HTTPConnection("127.0.0.1", app.port, timeout=5)
        conn.request("GET", "/api/events?token=" + app.token)
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.readline(), b": connected\n")
        resp.readline()  # 空行
        return conn

    def test_idle_shutdown_after_last_sse_client_leaves(self):
        app, thread = self._start_app(idle_shutdown_sec=0.4, sse_ping_sec=0.1)
        time.sleep(0.7)
        self.assertTrue(thread.is_alive(), "没有 SSE 连接时不应触发空闲退出")
        conn = self._open_sse(app)
        conn.close()
        deadline = time.time() + 5.0
        while time.time() < deadline and thread.is_alive():
            time.sleep(0.05)
        self.assertFalse(thread.is_alive(), "SSE 断开且空闲超时后服务应自动退出")

    def test_sse_reconnect_cancels_idle_countdown(self):
        app, thread = self._start_app(idle_shutdown_sec=0.6, sse_ping_sec=0.05)
        first = self._open_sse(app)
        time.sleep(0.15)
        first.close()
        time.sleep(0.15)
        second = self._open_sse(app)
        try:
            time.sleep(0.7)
            self.assertTrue(thread.is_alive(), "重新连上 SSE 后应取消空闲倒计时")
        finally:
            second.close()
        deadline = time.time() + 5.0
        while time.time() < deadline and thread.is_alive():
            time.sleep(0.05)
        self.assertFalse(thread.is_alive(), "最终断开后应自动退出")


class EnvCheckTests(unittest.TestCase):
    """main 注入的本地证书自检：只读、不联网、不泄露本机路径。"""

    def test_ready_counts_without_exposing_path(self):
        with mock.patch.object(minas_main.s01_01_cert, "find_dir",
                               return_value=Path("C:/secret/minasCert")), \
                mock.patch.object(minas_main.s01_01_cert, "bundles",
                                  return_value=[{"uid": "1"}, {"uid": "2"}]):
            result = minas_main._webui_env_check(None)
        self.assertEqual(result, {"ready": True, "count": 2, "hint": ""})
        self.assertNotIn("secret", result["hint"])

    def test_missing_cert_returns_not_ready_hint(self):
        with mock.patch.object(minas_main.s01_01_cert, "find_dir", return_value=None):
            result = minas_main._webui_env_check(None)
        self.assertFalse(result["ready"])
        self.assertEqual(result["count"], 0)
        self.assertIn("小米智能存储", result["hint"])
        self.assertNotIn("minasCert", result["hint"])

    def test_find_dir_error_is_reported_as_not_ready(self):
        with mock.patch.object(minas_main.s01_01_cert, "find_dir",
                               side_effect=FileNotFoundError("boom")):
            result = minas_main._webui_env_check("C:/nowhere")
        self.assertFalse(result["ready"])
        self.assertEqual(result["count"], 0)


class GuiArgsTests(unittest.TestCase):
    """main 把控制台的 HA 远程访问动作映射成独立任务参数。"""

    def test_ha_remote_actions_map_to_task_flags(self):
        base = minas_main.parse_args(["--gui"])
        for action, flag in (("ha_remote", "ha_remote"), ("ha_unremote", "ha_unremote")):
            with self.subTest(action=action):
                task = minas_main._build_gui_args(base, action,
                                                  {"ha_port": "18123", "pool": "pool1"})
                self.assertIs(getattr(task, flag), True)
                self.assertIs(task.ha_keep, False)
                self.assertIs(task.ha_unkeep, False)
                self.assertEqual(task.ha_port, 18123)
                self.assertEqual(task.pool, "pool1")


class ShellLauncherTests(unittest.TestCase):
    """Windows 独立终端拉起：pythonw 切回 python、含空格路径引号与失败保窗。"""

    def test_console_python_resolves_sibling_from_pythonw(self):
        with tempfile.TemporaryDirectory() as td:
            pyw = Path(td) / "pythonw.exe"
            py = Path(td) / "python.exe"
            pyw.write_bytes(b"")
            py.write_bytes(b"")
            with mock.patch.object(c06_02_server.os, "name", "nt"):
                self.assertEqual(c06_02_server._console_python_executable(str(pyw)), str(py))
                self.assertEqual(c06_02_server._console_python_executable(str(py)), str(py))

    def test_console_python_falls_back_to_which_when_sibling_missing(self):
        with tempfile.TemporaryDirectory() as td:
            pyw = Path(td) / "pythonw.exe"
            pyw.write_bytes(b"")
            with mock.patch.object(c06_02_server.os, "name", "nt"), \
                    mock.patch.object(c06_02_server.shutil, "which", return_value="C:/Py/python.exe"):
                self.assertEqual(c06_02_server._console_python_executable(str(pyw)), "C:/Py/python.exe")

    def test_windows_launcher_uses_new_console_and_pauses_on_error(self):
        py_cmd = [
            "C:\\Program Files\\Python314\\python.exe",
            "-X", "utf8",
            "C:\\01 Projects\\04 minas-root-oneshot\\main.py",
            "--shell", "--shell-port", "2323", "--host", "192.168.1.100",
        ]
        with mock.patch.object(c06_02_server.os, "name", "nt"), \
                mock.patch.object(c06_02_server, "_build_shell_python_cmd", return_value=py_cmd), \
                mock.patch.object(c06_02_server.subprocess, "Popen") as popen_mock:
            res = c06_02_server.default_shell_launcher({"host": "192.168.1.100", "shell_port": 2323})
        self.assertEqual(res, {"launched": True, "host": "192.168.1.100", "shell_port": 2323})
        popen_mock.assert_called_once()
        cmdline = popen_mock.call_args.args[0]
        self.assertIsInstance(cmdline, str)
        self.assertIn('/s /c "chcp 65001 >nul & title minas-root 2323 & ', cmdline)
        self.assertIn('"C:\\Program Files\\Python314\\python.exe"', cmdline)
        self.assertIn('"C:\\01 Projects\\04 minas-root-oneshot\\main.py"', cmdline)
        self.assertIn("if errorlevel 1 (echo. & pause)", cmdline)
        expected_flags = getattr(c06_02_server.subprocess, "CREATE_NEW_CONSOLE", 0)
        self.assertEqual(popen_mock.call_args.kwargs.get("creationflags"), expected_flags)


if __name__ == "__main__":
    unittest.main()
