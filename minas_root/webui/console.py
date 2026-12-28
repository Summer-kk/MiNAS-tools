"""c06_01_console — WebConsole 适配器与线程安全事件总线。

与 c01_01_ui.Console 保持同接口（step/ok/warn/fail/info/detail/blank/ask/
choose/wait_return/top_view），把输出转成结构化事件推送给 SSE 订阅者，
并把 ask() 桥接为浏览器原生弹窗确认。
"""
import queue
import secrets
import threading
from datetime import datetime

MAX_HISTORY = 1000
DEFAULT_CONFIRM_TIMEOUT = 300.0


class WebConsole:
    """线程安全的 Web 控制台输出适配器。"""

    interactive = True

    def __init__(self, confirm_timeout=DEFAULT_CONFIRM_TIMEOUT):
        self.count = 0
        self._confirm_timeout = float(confirm_timeout)
        self._lock = threading.Lock()
        self._seq = 0
        self._events = []
        self._subscribers = set()
        self._pending = None
        self._last_report = None

    def _emit(self, kind, text="", **extra):
        with self._lock:
            self._seq += 1
            event = {
                "id": self._seq,
                "ts": datetime.now().strftime("%H:%M:%S"),
                "type": kind,
                "text": str(text),
            }
            if extra:
                event.update(extra)
            self._events.append(event)
            if len(self._events) > MAX_HISTORY:
                self._events = self._events[-MAX_HISTORY:]
            subscribers = list(self._subscribers)
        for sub in subscribers:
            try:
                sub.put_nowait(event)
            except queue.Full:
                # 单个慢消费者队列满时丢弃最旧一条，避免阻塞任务线程
                try:
                    sub.get_nowait()
                    sub.put_nowait(event)
                except queue.Empty:
                    pass
        return event

    def step(self, title):
        self.count += 1
        self._emit("step", title, step_no=self.count)

    def ok(self, text):
        self._emit("ok", text)

    def warn(self, text):
        self._emit("warn", text)

    def fail(self, text):
        self._emit("fail", text)

    def info(self, text):
        self._emit("info", text)

    def detail(self, text):
        for line in str(text).splitlines():
            self._emit("detail", line)

    def blank(self):
        self._emit("blank", "")

    def emit_report(self, report, diff_lines=None):
        """推送结构化体检报告与基线差异。"""
        payload = {
            "report": report,
            "diff": list(diff_lines or []),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        with self._lock:
            self._last_report = payload
        self._emit("report", report.get("verdict", ""), payload=payload)

    def emit_task_start(self, action, label=""):
        """标记新任务开始，重置步骤计数器。"""
        self.count = 0
        self._emit("task_start", label or action, action=action, label=label or action)

    def emit_task_end(self, action, exit_code, label=""):
        """标记任务结束并携带退出码。"""
        self._emit("task_end", label or action, action=action,
                   label=label or action, exit_code=int(exit_code), ok=(int(exit_code) == 0))

    def ask(self, question, default=False):
        """推送 confirm_request 并阻塞等待前端提交 confirm 结果。"""
        confirm_id = secrets.token_hex(8)
        gate = threading.Event()
        record = {
            "confirm_id": confirm_id,
            "question": str(question),
            "default": bool(default),
            "accepted": bool(default),
            "resolved": False,
            "event": gate,
        }
        with self._lock:
            self._pending = record
        self._emit("confirm_request", question,
                   confirm_id=confirm_id, question=str(question), default=bool(default))

        signaled = gate.wait(self._confirm_timeout)
        with self._lock:
            accepted = record["accepted"] if (signaled and record["resolved"]) else bool(default)
            was_resolved = record["resolved"]
            if self._pending is record:
                self._pending = None
        if not was_resolved:
            self._emit("confirm_resolved", "确认已超时或取消",
                       confirm_id=confirm_id, accepted=accepted, timed_out=True)
        return bool(accepted)

    def resolve_confirm(self, confirm_id, accepted):
        """由 HTTP 接口调用，唤醒正在等待的 ask()。"""
        with self._lock:
            record = self._pending
            if not record or record["confirm_id"] != confirm_id or record["resolved"]:
                return False
            record["accepted"] = bool(accepted)
            record["resolved"] = True
            gate = record["event"]
        self._emit("confirm_resolved", "已确认" if accepted else "已取消",
                   confirm_id=confirm_id, accepted=bool(accepted), timed_out=False)
        gate.set()
        return True

    def cancel_pending(self):
        """取消当前挂起的确认请求（如服务退出时防止工作线程死锁）。"""
        with self._lock:
            record = self._pending
            if not record or record["resolved"]:
                return False
            record["accepted"] = False
            record["resolved"] = True
            gate = record["event"]
            confirm_id = record["confirm_id"]
        self._emit("confirm_resolved", "服务退出，已取消确认",
                   confirm_id=confirm_id, accepted=False, timed_out=False)
        gate.set()
        return True

    def choose(self, title, options, default):
        """Web 模式不走编号菜单，直接返回默认项。"""
        self.info("%s（使用默认项 %s）" % (title, default))
        return default

    def wait_return(self, prompt="按任意键返回主菜单..."):
        """Web 模式无需按键等待。"""
        return None

    def top_view(self):
        """Web 模式无需清屏。"""
        return None

    def subscribe(self, maxsize=256):
        """注册一个新的 SSE 订阅队列。"""
        sub = queue.Queue(maxsize=maxsize)
        with self._lock:
            self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub):
        """注销 SSE 订阅队列。"""
        with self._lock:
            self._subscribers.discard(sub)

    def broadcast_close(self):
        """通知所有 SSE 订阅者结束连接。"""
        with self._lock:
            subscribers = list(self._subscribers)
        for sub in subscribers:
            try:
                sub.put_nowait(None)
            except queue.Full:
                try:
                    sub.get_nowait()
                    sub.put_nowait(None)
                except queue.Empty:
                    pass

    def snapshot_events(self):
        with self._lock:
            return list(self._events)

    def clear_events(self):
        with self._lock:
            self._events.clear()

    def pending_confirm(self):
        with self._lock:
            record = self._pending
            if not record or record["resolved"]:
                return None
            return {
                "confirm_id": record["confirm_id"],
                "question": record["question"],
                "default": record["default"],
            }

    @property
    def last_report(self):
        with self._lock:
            return self._last_report
