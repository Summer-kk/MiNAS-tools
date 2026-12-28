"""c01_console 的离线单测：异常转人话、分步进度、非交互确认。"""
import io
import ssl
import sys
import unittest
from pathlib import Path
from unittest import mock


from minas_root.console import ui as c01_01_ui
from minas_root.console.ui import Console
from minas_root.console.errors import ToolError, friendly

OPTIONS = [("1", "只读体检（默认）"), ("2", "只读预检"), ("0", "退出")]


class Tty:
    def isatty(self):
        return True


class NotATty:
    def isatty(self):
        return False


class FakeMsvcrt:
    """msvcrt 替身：按给定按键序列返回，不给按键时视作“不该被调用”。"""

    def __init__(self, keys):
        self.keys = list(keys)

    def kbhit(self):
        return bool(self.keys)

    def getwch(self):
        if not self.keys:
            raise AssertionError("不应在没有按键时阻塞等待")
        return self.keys.pop(0)


class FriendlyTest(unittest.TestCase):
    def test_cert_error_tells_what_to_do(self):
        text = friendly(ssl.SSLCertVerificationError(1, "certificate verify failed"))
        self.assertIn("证书", text)
        self.assertIn("下一步", text)

    def test_refused_connection(self):
        self.assertIn("拒绝连接", friendly(ConnectionRefusedError("boom")))

    def test_tool_error_keeps_next_step(self):
        text = friendly(ToolError("设备停在中间态", next_step="执行 --restore"))
        self.assertIn("设备停在中间态", text)
        self.assertIn("--restore", text)


class ConsoleTest(unittest.TestCase):
    def test_step_counter_and_ok_line(self):
        buffer = io.StringIO()
        ui = Console(stream=buffer)
        ui.step("定位证书")
        ui.step("探测服务器名")
        ui.ok("通过")
        out = buffer.getvalue()
        self.assertIn("[01] 定位证书", out)
        self.assertIn("[02] 探测服务器名", out)
        self.assertIn("OK: 通过", out)
        self.assertEqual(ui.count, 2)

    def test_no_ansi_when_stream_is_not_tty(self):
        buffer = io.StringIO()
        ui = Console(stream=buffer)
        ui.step("x")
        ui.fail("y")
        self.assertFalse(ui.use_color)
        self.assertNotIn("\033", buffer.getvalue())

    def test_ask_returns_default_without_tty(self):
        class NotATty:
            def isatty(self):
                return False

        original = sys.stdin
        sys.stdin = NotATty()
        try:
            self.assertFalse(Console().ask("继续？"))
            self.assertTrue(Console().ask("继续？", default=True))
        finally:
            sys.stdin = original

    def test_choose_returns_default_without_tty(self):
        buffer = io.StringIO()
        with mock.patch.object(sys, "stdin", NotATty()), \
                mock.patch("builtins.input", side_effect=AssertionError("不应读输入")):
            self.assertEqual(Console(stream=buffer).choose("菜单", OPTIONS, "1"), "1")
        self.assertEqual(buffer.getvalue(), "")

    def test_choose_prints_options_and_enter_takes_default(self):
        buffer = io.StringIO()
        with mock.patch.object(sys, "stdin", Tty()), \
                mock.patch("builtins.input", return_value=""):
            self.assertEqual(Console(stream=buffer).choose("菜单", OPTIONS, "1"), "1")
        out = buffer.getvalue()
        self.assertIn("菜单", out)
        self.assertIn("[1] 只读体检（默认）", out)
        self.assertIn("[0] 退出", out)

    def test_choose_returns_valid_key(self):
        with mock.patch.object(sys, "stdin", Tty()), \
                mock.patch("builtins.input", return_value=" 2 "):
            self.assertEqual(Console(stream=io.StringIO()).choose("菜单", OPTIONS, "1"), "2")

    def test_choose_retries_after_invalid_input(self):
        buffer = io.StringIO()
        with mock.patch.object(sys, "stdin", Tty()), \
                mock.patch("builtins.input", side_effect=["9", "0"]) as fake_input:
            self.assertEqual(Console(stream=buffer).choose("菜单", OPTIONS, "1"), "0")
        self.assertEqual(fake_input.call_count, 2)
        self.assertIn("没有 [9] 这个选项", buffer.getvalue())

    def test_choose_eof_returns_default(self):
        with mock.patch.object(sys, "stdin", Tty()), \
                mock.patch("builtins.input", side_effect=EOFError):
            self.assertEqual(Console(stream=io.StringIO()).choose("菜单", OPTIONS, "1"), "1")

    def test_wait_return_is_noop_without_tty(self):
        buffer = io.StringIO()
        with mock.patch.object(sys, "stdin", NotATty()), \
                mock.patch("builtins.input", side_effect=AssertionError("不应读输入")):
            Console(stream=buffer).wait_return()
        self.assertEqual(buffer.getvalue(), "")

    def test_wait_return_on_windows_tty_waits_one_key(self):
        buffer = io.StringIO()
        keyboard = FakeMsvcrt(["x"])
        with mock.patch.object(sys, "stdin", Tty()), \
                mock.patch.object(c01_01_ui.os, "name", "nt"), \
                mock.patch.dict(sys.modules, {"msvcrt": keyboard}):
            Console(stream=buffer).wait_return()
        self.assertEqual(keyboard.keys, [])
        self.assertIn("按任意键返回主菜单...", buffer.getvalue())

    def test_wait_return_consumes_extended_key_and_exits_on_ctrl_c(self):
        buffer = io.StringIO()
        keyboard = FakeMsvcrt(["\x00", "H"])
        with mock.patch.object(sys, "stdin", Tty()), \
                mock.patch.object(c01_01_ui.os, "name", "nt"), \
                mock.patch.dict(sys.modules, {"msvcrt": keyboard}):
            Console(stream=buffer).wait_return()
        self.assertEqual(keyboard.keys, [])

        keyboard = FakeMsvcrt(["\x03"])
        with mock.patch.object(sys, "stdin", Tty()), \
                mock.patch.object(c01_01_ui.os, "name", "nt"), \
                mock.patch.dict(sys.modules, {"msvcrt": keyboard}):
            with self.assertRaises(KeyboardInterrupt):
                Console(stream=io.StringIO()).wait_return()

    def test_wait_return_on_posix_tty_uses_input(self):
        with mock.patch.object(sys, "stdin", Tty()), \
                mock.patch.object(c01_01_ui.os, "name", "posix"), \
                mock.patch("builtins.input", return_value="") as fake_input:
            Console(stream=io.StringIO()).wait_return()
        fake_input.assert_called_once_with("\n按回车返回主菜单...")

    def test_top_view_is_noop_when_color_disabled(self):
        buffer = io.StringIO()
        ui = Console(stream=buffer)
        with mock.patch.object(c01_01_ui.shutil, "get_terminal_size") as size:
            ui.top_view()
        size.assert_not_called()
        self.assertEqual(buffer.getvalue(), "")

    def test_top_view_pushes_history_to_scrollback_and_homes_cursor(self):
        buffer = io.StringIO()
        ui = Console(stream=buffer)
        ui.use_color = True
        with mock.patch.object(c01_01_ui.shutil, "get_terminal_size",
                               return_value=mock.Mock(lines=24)):
            ui.top_view()
        out = buffer.getvalue()
        self.assertEqual(out, "\n" * 24 + "\033[2J\033[H")
        self.assertNotIn("\033[3J", out)


if __name__ == "__main__":
    unittest.main()
