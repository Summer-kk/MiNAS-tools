"""c01_01_ui — 控制台输出与交互。

只负责「怎么显示」，不含任何业务判断：分步计数、颜色、确认框、暂停。
颜色在非 tty 或设置了 NO_COLOR 时自动关闭，避免日志里出现转义序列。
"""
import os
import shutil
import sys

_COLORS = {
    "step": "\033[1m",
    "ok": "\033[32m",
    "warn": "\033[33m",
    "fail": "\033[31m",
    "info": "\033[36m",
    "reset": "\033[0m",
}


def _color_enabled(stream):
    if os.environ.get("NO_COLOR"):
        return False
    if not getattr(stream, "isatty", lambda: False)():
        return False
    if os.name == "nt":
        # Windows 10+ 的控制台默认支持 ANSI，但需要在进程内显式开启
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                return False
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            return False
    return True


class Console:
    """分步进度输出器。step() 自增计数器，其余方法只打印一行。"""

    def __init__(self, stream=None):
        self.stream = stream or sys.stdout
        self.use_color = _color_enabled(self.stream)
        self.count = 0

    def _write(self, text):
        self.stream.write(text + "\n")
        self.stream.flush()

    def _paint(self, kind, text):
        if not self.use_color or kind not in _COLORS:
            return text
        return _COLORS[kind] + text + _COLORS["reset"]

    def step(self, title):
        self.count += 1
        self._write(self._paint("step", "[%02d] %s" % (self.count, title)))

    def ok(self, text):
        self._write("     " + self._paint("ok", "OK: %s" % text))

    def warn(self, text):
        self._write("     " + self._paint("warn", "注意: %s" % text))

    def fail(self, text):
        self._write("     " + self._paint("fail", "失败: %s" % text))

    def info(self, text):
        self._write("     " + text)

    def detail(self, text):
        """缩进一级的细节行，用于列出候选/指纹等清单。"""
        for line in str(text).splitlines():
            self._write("       " + line)

    def blank(self):
        self._write("")

    def ask(self, question, default=False):
        """y/N 确认。非交互环境（如管道）直接返回默认值，避免卡死。"""
        if not getattr(sys.stdin, "isatty", lambda: False)():
            return default
        hint = " [Y/n] " if default else " [y/N] "
        try:
            answer = input(question + hint).strip().lower()
        except EOFError:
            return default
        if not answer:
            return default
        return answer in ("y", "yes", "是")

    def choose(self, title, options, default):
        """编号菜单：打印标题与选项，返回所选的 key。非交互环境直接返回默认值。"""
        if not getattr(sys.stdin, "isatty", lambda: False)():
            return default
        keys = [key for key, _label in options]
        self._write(self._paint("step", title))
        for key, label in options:
            self._write("  [%s] %s" % (key, label))
        while True:
            try:
                answer = input("请输入编号（直接回车选 %s）: " % default).strip()
            except EOFError:
                return default
            if not answer:
                return default
            if answer in keys:
                return answer
            self._write("     " + self._paint("warn", "没有 [%s] 这个选项，请输入 %s。"
                                              % (answer, "/".join(keys))))

    def wait_return(self, prompt="按任意键返回主菜单..."):
        """菜单收尾等待：按键后才返回，避免结果一闪而过；非 tty 直接返回不阻塞。"""
        if not getattr(sys.stdin, "isatty", lambda: False)():
            return
        if os.name == "nt":
            import msvcrt

            self.stream.write("\n" + prompt)
            self.stream.flush()
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                msvcrt.getwch()            # 方向键等扩展键：消费第二字节后忽略
            elif ch == "\x03":
                raise KeyboardInterrupt
            self.stream.write("\n")
            self.stream.flush()
            return
        try:
            input("\n按回车返回主菜单...")
        except EOFError:
            pass

    def top_view(self):
        """把视图置顶并把历史输出推进 scrollback；仅 ANSI tty 生效。

        先打满一屏空行把历史推入 scrollback 缓冲区，再清屏置顶——绝不用
        ``\\033[3J``（会连 scrollback 一起清掉），保证上翻仍能看历史日志。
        """
        if not self.use_color:
            return
        rows = shutil.get_terminal_size(fallback=(80, 24)).lines
        if rows < 1:
            rows = 1
        self.stream.write("\n" * rows)
        self.stream.write("\033[2J\033[H")
        self.stream.flush()
