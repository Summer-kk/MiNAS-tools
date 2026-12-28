"""c04_01_raw — 通过 socat 的裸 shell（默认 2323）执行只读命令。

设备上没有可用的 ssh 命令通道（dropbear 的 exec 有 bug，认证能过但没有输出），
root 侧的信息只能走这条 `socat TCP-LISTEN:2323 EXEC:/bin/bash -li` 起的裸连接：
连上就是 root 提示符。本模块只负责「发几行、收输出」，不做任何判断。
"""
import os
import re
import socket
import sys
import threading
import time

from minas_root.transport import guard as c02_05_guard

_MARK = re.compile(r"__(UNAME|UPTIME|DISK|MEM|FAILED|FAILEDNAMES|PORTS|ROOTHOME|ROOTSHELL"
                   r"|AK_DROPBEAR|AK_HOME|SOCAT|DOCKER)__=([^\r\n]*)")


def _set_timeout(sock, value):
    """给 socket 设超时；替身或 mock 没有 settimeout 时直接跳过，保持兼容。"""
    setter = getattr(sock, "settimeout", None)
    if callable(setter):
        try:
            setter(value)
        except OSError:
            pass


def _drain(sock, out, duration):
    """在 duration 秒内持续收包并返回累计输出。

    每次 recv 前把超时收紧到剩余时间，避免 wait=0.15 之类短等待仍按 0.8 秒硬等；
    remaining <= 0 立即退出，不额外阻塞。
    """
    end = time.time() + duration
    while True:
        remaining = end - time.time()
        if remaining <= 0:
            break
        _set_timeout(sock, min(0.8, max(0.05, remaining)))
        try:
            data = sock.recv(65536)
        except socket.timeout:
            continue
        except OSError:
            break
        if not data:
            break
        out += data
    return out


def run(host, port, lines, wait=1.2, timeout=8, hold=0.0):
    """逐条执行并返回全部输出（含 tty 回显与提示符）。连不上抛 OSError。

    ``hold`` 在最后一行发完后继续守着连接指定秒数：PTY 断开时前台命令会收到挂断，
    像 nginx reload、docker restart 这种需要几秒的命令必须等它跑完再关连接。
    """
    c02_05_guard.check_shell(lines)
    sock = socket.create_connection((host, port), timeout=timeout)
    _set_timeout(sock, 0.8)
    out = b""
    time.sleep(0.4)
    try:
        out += sock.recv(65536)
    except (socket.timeout, OSError):
        pass
    try:
        for line in lines:
            sock.sendall((line + "\n").encode())
            out = _drain(sock, out, wait)
        if hold:
            out = _drain(sock, out, hold)
    finally:
        sock.close()
    return out.decode("utf-8", "replace")


def markers(text):
    """从 `__KEY__=值` 里取事实。tty 会回显命令本身，同一 key 取最后一次出现。"""
    found = {}
    for key, value in _MARK.findall(text or ""):
        found[key] = value.strip()
    return found


def interactive(host, port, timeout=8):
    """直连 2323 打开交互终端：后台线程把对端输出原样吐到 stdout，主线程逐行转发输入。

    面向人机交互，不经过 check_shell（用户输入的任意命令都应送给远端 shell）；
    连不上抛 OSError，由调用方翻成友好提示。EOF、对端关闭与 Ctrl+C 都会优雅收尾。
    """
    sock = socket.create_connection((host, port), timeout=timeout)
    sock.settimeout(0.5)
    closed = threading.Event()
    reader = None

    def pump():
        while not closed.is_set():
            try:
                data = sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            try:
                stream = getattr(sys.stdout, "buffer", None)
                if stream is not None:
                    stream.write(data)
                    stream.flush()
                else:                       # 无 buffer 的文本流（如 StringIO、测试替身）
                    sys.stdout.write(data.decode("utf-8", "replace"))
                    sys.stdout.flush()
            except OSError:
                break
        closed.set()

    def send_text(text):
        """发送一段输入；对端已断开返回 False。"""
        try:
            sock.sendall(text.encode("utf-8"))
            return True
        except OSError:
            return False

    try:
        sock.sendall(b"\n")                 # 触发远端提示符
        reader = threading.Thread(target=pump, name="c04-shell-reader", daemon=True)
        reader.start()
        stdin_is_tty = getattr(sys.stdin, "isatty", lambda: False)()
        if os.name == "nt" and stdin_is_tty:
            # Windows 控制台用 msvcrt 非阻塞轮询：对端断开后立刻退出，不需要用户再按键；
            # getwch 不回显，输入只发给远端 PTY 回显，避免本地+远端双重回显。
            import msvcrt

            while not closed.is_set():
                if not msvcrt.kbhit():
                    closed.wait(0.03)
                    continue
                ch = msvcrt.getwch()
                if ch in ("\x00", "\xe0"):
                    msvcrt.getwch()        # 方向键等扩展键：消费第二字节后忽略
                    continue
                if ch == "\x03":
                    break
                if ch == "\r":
                    ch = "\n"
                elif ch == "\x08":
                    ch = "\x7f"
                if not send_text(ch):
                    break
        elif stdin_is_tty:
            # 非 Windows tty：select 轮询，让对端断开时不必等用户输入下一行
            import select

            while not closed.is_set():
                try:
                    readable, _, _ = select.select([sys.stdin], [], [], 0.05)
                except (OSError, ValueError):
                    break
                if closed.is_set():
                    break
                if not readable:
                    continue
                try:
                    line = sys.stdin.readline()
                except (KeyboardInterrupt, OSError):
                    break
                if line == "":
                    break
                if not send_text(line):
                    break
        else:
            while not closed.is_set():
                try:
                    line = sys.stdin.readline()   # 不用 for line in sys.stdin：Windows 会块缓冲
                except (KeyboardInterrupt, OSError):
                    break
                if line == "":                    # EOF
                    break
                if closed.is_set():
                    break
                if not send_text(line):
                    break
    except KeyboardInterrupt:
        pass
    finally:
        closed.set()
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()
        if reader is not None:
            reader.join(timeout=0.5)
