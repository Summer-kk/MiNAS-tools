"""c01_02_errors — 统一异常类型与「异常转人话」。

设计目标：用户永远看不到 Python 堆栈。任何可预期失败都抛 ToolError，
由 main 捕获后用 friendly() 翻成一句中文 + 下一步建议；意外异常也走同一条路。
"""
import json
import socket
import ssl

# 退出码语义：脚本化调用时靠它判断结果
EXIT_OK = 0
EXIT_RESTORE = 2        # 设备可能停在中间态，需要 --restore
EXIT_PRECONDITION = 3   # 前置条件不满足（没证书、没插件、地址不通）
EXIT_DEVICE = 4         # 设备侧返回了非预期结果
EXIT_INTERRUPTED = 130  # Ctrl+C


class ToolError(RuntimeError):
    """可预期的失败：main 打印人话并以固定退出码结束，不输出堆栈。"""

    def __init__(self, message, exit_code=EXIT_DEVICE, next_step=None):
        super().__init__(message)
        self.exit_code = exit_code
        self.next_step = next_step


def _hint(exc):
    """按异常类型给出「下一步怎么做」；返回 None 表示没有专门建议。"""
    if isinstance(exc, ssl.SSLCertVerificationError):
        return ("设备证书没通过校验。先确认用的是你登录过这台设备的那个桌面端账号；"
                "仍失败就重新登录一次桌面端 App 刷新本地证书，或用 --cert-dir 指向 minasCert。")
    if isinstance(exc, ssl.SSLError):
        return "TLS 握手失败。确认地址指向的是 NAS 本体，且 443 端口可达。"
    if isinstance(exc, ConnectionRefusedError):
        return "对方拒绝连接。确认设备已开机、和电脑在同一局域网，地址没填错。"
    if isinstance(exc, socket.timeout) or isinstance(exc, TimeoutError):
        return "等太久没响应。可能是设备忙或网络不稳，稍后重跑一次。"
    if isinstance(exc, socket.gaierror):
        return "这个地址解析不了。换成设备的 IPv4 地址再试。"
    if isinstance(exc, FileNotFoundError):
        return "找不到文件。检查路径是否写错，或桌面端是否装在默认位置。"
    if isinstance(exc, PermissionError):
        return "没有权限读这个文件。换一个有权限的账户运行，或把文件复制到用户目录。"
    if isinstance(exc, json.JSONDecodeError):
        return "对方返回的不是预期格式。确认连的是小米 NAS，而不是路由器或别的设备。"
    return None


def friendly(exc):
    """异常 → 两句中文：发生了什么 + 接下来怎么办。"""
    if isinstance(exc, ToolError):
        text = str(exc)
        if exc.next_step:
            text += "\n       下一步：" + exc.next_step
        return text
    hint = _hint(exc)
    text = "%s: %s" % (type(exc).__name__, exc)
    if hint:
        text += "\n       下一步：" + hint
    else:
        text += "\n       下一步：把上面的原文发给维护者，或加 --dry-run 再跑一次看卡在哪一步。"
    return text
