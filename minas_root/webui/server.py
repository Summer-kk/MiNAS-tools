"""c06_02_server — 本地控制台 HTTP 服务与 SSE 事件流。

安全约束：
- 仅绑定 127.0.0.1:0（本机回环 + 随机端口），不对外暴露；
- 启动生成一次性内存 Token（secrets.token_urlsafe(24)），`/` 与 `/api/*` 必须校验；
- 串行互斥锁保护任务执行，同一时间仅允许一个设备操作运行；
- 不反向导入 s01~s09 或 main.py，所有业务逻辑经 runner / baseline_loader 注入。
"""
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from minas_root.webui.console import WebConsole
from minas_root.webui.assets_loader import open_browser, read_asset

VALID_ACTIONS = (
    "status",
    "dry_run",
    "stage_only",
    "run",
    "restore",
    "clean",
    "ha_keep",
    "ha_unkeep",
    "ha_remote",
    "ha_unremote",
)

ACTION_LABELS = {
    "status": "设备安全体检",
    "dry_run": "提权前试跑检查",
    "stage_only": "暂存验证",
    "run": "一键获取 root 权限",
    "restore": "中断后还原",
    "clean": "清理 SSH 公钥并恢复 /root",
    "ha_keep": "Home Assistant 保活部署",
    "ha_unkeep": "Home Assistant 保活卸载",
    "ha_remote": "Home Assistant 远程访问开启",
    "ha_unremote": "Home Assistant 远程访问关闭",
}

_HOST_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_CMD_META_CHARS = set(" \t&|<>()^%")
MAX_JSON_BODY = 65536


def _console_python_executable(executable=None):
    """Windows 下把 pythonw/pyw 解析回对应的控制台 python/py，避免拉起无控制台子进程闪退。"""
    exe_str = executable or sys.executable
    if os.name != "nt" or not exe_str:
        return exe_str
    exe = Path(exe_str)
    lower = exe.name.lower()
    if lower.startswith("pythonw"):
        candidate = exe.with_name("python" + exe.name[7:])
        if candidate.is_file():
            return str(candidate)
        return shutil.which("python") or shutil.which("py") or exe_str
    if lower == "pyw.exe":
        candidate = exe.with_name("py.exe")
        if candidate.is_file():
            return str(candidate)
        return shutil.which("py") or shutil.which("python") or exe_str
    return exe_str


def _quote_cmd_arg(arg):
    """为 cmd.exe /s /c 子命令安全引用单个参数。"""
    text = str(arg)
    if not text or any(ch in _CMD_META_CHARS for ch in text):
        return '"%s"' % text.replace('"', '\\"')
    return text


def _build_windows_shell_cmdline(py_cmd, comspec=None):
    """构造 Windows 独立终端命令行：UTF-8 + 标题 + 仅在非 0 退出时暂停以便排障。"""
    cmd_exe = comspec or os.environ.get("ComSpec") or "cmd.exe"
    quoted_py = " ".join(_quote_cmd_arg(part) for part in py_cmd)
    inner = (
        "chcp 65001 >nul & title minas-root 2323 & %s & if errorlevel 1 (echo. & pause)"
        % quoted_py
    )
    return '%s /s /c "%s"' % (_quote_cmd_arg(cmd_exe), inner)


def _validate_shell_options(options):
    """校验拉起 2323 终端时的 host 与 shell_port，防止异常字符注入命令行。"""
    options = options or {}
    host = str(options.get("host") or "").strip()
    if host and not _HOST_RE.fullmatch(host):
        raise ValueError("设备地址格式不合法")
    raw_port = options.get("shell_port", 2323)
    if isinstance(raw_port, bool):
        raise ValueError("终端端口必须是 1~65535 的整数")
    try:
        port = int(raw_port) if raw_port not in (None, "") else 2323
    except (TypeError, ValueError):
        raise ValueError("终端端口必须是 1~65535 的整数") from None
    if not (1 <= port <= 65535):
        raise ValueError("终端端口必须是 1~65535 的整数")
    return host, port


def _build_shell_python_cmd(host, port):
    """构造拉起 --shell 的 Python 命令（兼容源码、minas-root.pyz 与 python -m minas_root）。"""
    exe = _console_python_executable()
    argv0 = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else None
    if argv0 and argv0.is_file() and argv0.suffix.lower() == ".pyz":
        base = [exe, "-X", "utf8", str(argv0)]
    elif __package__ and __package__.startswith("minas_root"):
        base = [exe, "-X", "utf8", "-m", "minas_root"]
    elif argv0 and argv0.is_file() and argv0.name == "main.py":
        base = [exe, "-X", "utf8", str(argv0)]
    else:
        base = [exe, "-X", "utf8", "-m", "minas_root"]
    cmd = base + ["--shell", "--shell-port", str(port)]
    if host:
        cmd.extend(["--host", host])
    return cmd


def default_shell_launcher(options):
    """在系统独立终端窗口拉起 --shell。"""
    host, port = _validate_shell_options(options)
    py_cmd = _build_shell_python_cmd(host, port)
    if os.name == "nt":
        # Windows 用 CREATE_NEW_CONSOLE 直接拉起单个新控制台，避免 pythonw + cmd /c start 闪窗
        cmdline = _build_windows_shell_cmdline(py_cmd)
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        subprocess.Popen(cmdline, creationflags=flags)
    else:
        subprocess.Popen(py_cmd)
    return {"launched": True, "host": host, "shell_port": port}


class _ThreadedServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


class WebApp:
    """本地控制台服务封装。"""

    def __init__(self, runner, version="0.5.2", baseline_loader=None,
                 shell_launcher=None, console=None, token=None,
                 env_checker=None, idle_shutdown_sec=0.0, sse_ping_sec=15.0):
        self.runner = runner
        self.version = str(version)
        self.baseline_loader = baseline_loader
        self.shell_launcher = shell_launcher or default_shell_launcher
        self.console = console or WebConsole()
        self.token = token or secrets.token_urlsafe(24)
        self.env_checker = env_checker
        self.idle_shutdown_sec = float(idle_shutdown_sec or 0)
        self.sse_ping_sec = float(sse_ping_sec or 15.0)

        self._state_lock = threading.Lock()
        self._running = False
        self._current_action = None
        self._closing = False
        self._idle_lock = threading.Lock()
        self._sse_active = 0
        self._sse_seen = False
        self._idle_since = None
        self._server = _ThreadedServer(("127.0.0.1", 0), self._make_handler())
        if self.idle_shutdown_sec > 0:
            threading.Thread(target=self._idle_monitor, name="minas-webui-idle",
                             daemon=True).start()

    @property
    def port(self):
        return self._server.server_address[1]

    @property
    def base_url(self):
        return "http://127.0.0.1:%d" % self.port

    @property
    def url(self):
        return "%s/?token=%s" % (self.base_url, self.token)

    def _is_authorized(self, header_token, query_params):
        provided = (header_token or "").strip()
        if not provided:
            values = query_params.get("token") or []
            provided = (values[0] if values else "").strip()
        return bool(provided) and secrets.compare_digest(provided, self.token)

    def _state_snapshot(self):
        with self._state_lock:
            running = self._running
            action = self._current_action
        baseline = None
        if self.baseline_loader is not None:
            try:
                baseline = self.baseline_loader()
            except Exception:
                baseline = None
        env_check = None
        if self.env_checker is not None:
            try:
                env_check = self.env_checker()
            except Exception:
                env_check = {"ready": False, "count": 0,
                             "hint": "本地证书自检失败，请重新登录「小米智能存储」桌面端后再试。"}
        return {
            "version": self.version,
            "running": running,
            "current_action": action,
            "current_label": ACTION_LABELS.get(action, "") if action else "",
            "pending_confirm": self.console.pending_confirm(),
            "last_report": self.console.last_report,
            "baseline": baseline,
            "env_check": env_check,
            "events": self.console.snapshot_events(),
        }

    def _sse_connected(self):
        """记录一条 SSE 连接；有过连接后才允许空闲退出倒计时。"""
        with self._idle_lock:
            self._sse_active += 1
            self._sse_seen = True
            self._idle_since = None

    def _sse_disconnected(self):
        with self._idle_lock:
            if self._sse_active > 0:
                self._sse_active -= 1

    def _idle_monitor(self):
        """仅当见过 SSE 客户端、连接归零且无任务运行超过阈值时安全停服。"""
        while True:
            time.sleep(0.1)
            with self._state_lock:
                closing = self._closing
                running = self._running
            if closing:
                return
            with self._idle_lock:
                active = self._sse_active
                seen = self._sse_seen
            if not seen or active > 0 or running:
                with self._idle_lock:
                    self._idle_since = None
                continue
            now = time.monotonic()
            with self._idle_lock:
                if self._idle_since is None:
                    self._idle_since = now
                    continue
                idle_for = now - self._idle_since
            if idle_for < self.idle_shutdown_sec:
                continue
            ok, _ = self.request_shutdown()
            if ok:
                return
            with self._idle_lock:
                self._idle_since = None

    def start_task(self, action, options):
        """串行互斥启动后台任务；已在运行返回 False。"""
        if action not in VALID_ACTIONS:
            raise ValueError("不支持的操作：%s" % action)
        with self._state_lock:
            if self._running or self._closing:
                return False
            self._running = True
            self._current_action = action

        label = ACTION_LABELS.get(action, action)
        self.console.emit_task_start(action, label)

        def worker():
            exit_code = 1
            try:
                result = self.runner(action, dict(options or {}), self.console)
                exit_code = 0 if result is None else int(result)
            except Exception as exc:  # noqa: BLE001 - 兜底汇报，绝不让线程静默崩溃
                self.console.fail("任务异常终止：%s" % exc)
                exit_code = 1
            finally:
                self.console.cancel_pending()
                with self._state_lock:
                    self._running = False
                    self._current_action = None
                self.console.emit_task_end(action, exit_code, label)

        thread = threading.Thread(target=worker, name="minas-webui-task", daemon=True)
        thread.start()
        return True

    def request_shutdown(self):
        """请求安全停止服务；若有任务运行中返回 (False, 提示)。"""
        with self._state_lock:
            if self._running:
                return False, "当前有任务正在运行，请等待完成后再退出。"
            if self._closing:
                return True, "服务正在安全关闭"
            self._closing = True
        self.console.cancel_pending()
        self.console.broadcast_close()
        threading.Thread(target=self._server.shutdown, daemon=True).start()
        return True, "服务正在安全关闭"

    def close(self):
        """主动释放端口与资源（供测试或 finally 调用）。"""
        with self._state_lock:
            self._closing = True
        self.console.cancel_pending()
        self.console.broadcast_close()
        try:
            self._server.shutdown()
        except Exception:
            pass
        self._server.server_close()

    def serve(self, open_window=True):
        """阻塞运行本地 HTTP 服务，直到收到 /api/shutdown 或 Ctrl+C。"""
        if open_window:
            open_browser(self.url)
        try:
            self._server.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            pass
        finally:
            with self._state_lock:
                self._closing = True
            self.console.cancel_pending()
            self.console.broadcast_close()
            self._server.server_close()

    def _make_handler(self):
        app = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):  # noqa: A002 - 标准库签名
                # 禁止打印含 query token 的默认访问日志
                return

            def _send_json(self, status, payload):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _send_bytes(self, status, data, content_type):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def _read_json(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length < 0 or length > MAX_JSON_BODY:
                    raise ValueError("请求体过大")
                if length == 0:
                    return {}
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("请求体必须是 JSON 对象")
                return data

            def _require_token(self, query):
                if app._is_authorized(self.headers.get("X-Minas-Token"), query):
                    return True
                self._send_json(403, {"error": "无效或缺失访问令牌"})
                return False

            def do_GET(self):
                parsed = urlparse(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)

                if path == "/":
                    if not self._require_token(query):
                        return
                    try:
                        data, ctype = read_asset("index.html")
                    except FileNotFoundError as exc:
                        self._send_json(500, {"error": str(exc)})
                        return
                    self._send_bytes(200, data, ctype)
                    return

                if path.startswith("/assets/"):
                    name = path[len("/assets/"):]
                    try:
                        data, ctype = read_asset(name)
                    except FileNotFoundError:
                        self._send_json(404, {"error": "静态资源不存在"})
                        return
                    self._send_bytes(200, data, ctype)
                    return

                if path == "/api/state":
                    if not self._require_token(query):
                        return
                    self._send_json(200, app._state_snapshot())
                    return

                if path == "/api/events":
                    if not self._require_token(query):
                        return
                    self._handle_sse()
                    return

                self._send_json(404, {"error": "未找到接口"})

            def do_POST(self):
                parsed = urlparse(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)

                if not path.startswith("/api/"):
                    self._send_json(404, {"error": "未找到接口"})
                    return
                if not self._require_token(query):
                    return

                try:
                    body = self._read_json()
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(400, {"error": "请求格式错误：%s" % exc})
                    return

                if path == "/api/run":
                    action = body.get("action")
                    options = body.get("options") or {}
                    if not isinstance(options, dict):
                        self._send_json(400, {"error": "options 必须是对象"})
                        return
                    try:
                        started = app.start_task(action, options)
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    if not started:
                        self._send_json(409, {"error": "已有任务正在运行，请等待完成"})
                        return
                    self._send_json(202, {"accepted": True, "action": action})
                    return

                if path == "/api/confirm":
                    confirm_id = str(body.get("confirm_id") or "")
                    accepted = bool(body.get("accepted", False))
                    if not app.console.resolve_confirm(confirm_id, accepted):
                        self._send_json(404, {"error": "确认请求不存在或已处理"})
                        return
                    self._send_json(200, {"ok": True, "confirm_id": confirm_id, "accepted": accepted})
                    return

                if path == "/api/shell":
                    try:
                        result = app.shell_launcher(body)
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    except OSError as exc:
                        self._send_json(500, {"error": "拉起终端失败：%s" % exc})
                        return
                    self._send_json(200, {"ok": True, **(result or {})})
                    return

                if path == "/api/clear":
                    app.console.clear_events()
                    self._send_json(200, {"ok": True})
                    return

                if path == "/api/shutdown":
                    ok, msg = app.request_shutdown()
                    self._send_json(200 if ok else 409, {"ok": ok, "message": msg})
                    return

                self._send_json(404, {"error": "未找到接口"})

            def _handle_sse(self):
                sub = app.console.subscribe()
                app._sse_connected()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while not app._closing:
                        try:
                            event = sub.get(timeout=app.sse_ping_sec)
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                            continue
                        if event is None:
                            break
                        frame = ("event: %s\ndata: %s\n\n"
                                 % (event["type"], json.dumps(event, ensure_ascii=False)))
                        self.wfile.write(frame.encode("utf-8"))
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    app.console.unsubscribe(sub)
                    app._sse_disconnected()

        return Handler
