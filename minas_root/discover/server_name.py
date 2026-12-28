"""s01_02_server_name — 确定服务器证书的完整 CN。

客户端证书的 CN 是 nas.<uid>.<did>.<role>，其中 role 段由设备侧决定，
且客户端与服务端可能不同步（固件升级会轮换）。做法是：拿客户端证书 + CA 链
逐个候选做**完整校验**（含主机名），第一个通过的即服务器 CN。

与上游实现的区别：每个候选的失败原因都会记下来，最后由调用方一起打印，
不再把「证书校验失败」误报成「没有可用的服务器 CN」。
"""
import socket

ROLE_SUFFIXES = ("0", "00", "1", "2", "20")


def _try(host, name, context, timeout):
    """对一个候选做完整握手；成功返回 None，失败原样抛出。"""
    raw = socket.create_connection((host, 443), timeout=timeout)
    try:
        with context.wrap_socket(raw, server_hostname=name):
            return None
    except Exception:
        try:
            raw.close()
        except OSError:
            pass
        raise


def describe(exc):
    """把握手异常压成一行中文，供候选列表展示。"""
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    if isinstance(exc, ConnectionRefusedError):
        return "443 端口拒绝连接"
    if isinstance(exc, socket.timeout) or isinstance(exc, TimeoutError):
        return "连接超时"
    return text[:160]


def discover(host, prefix, context_factory, timeout=8):
    """返回 (server_name, attempts)。attempts = [(候选名, 失败原因)]，最后一项是成功项。"""
    attempts = []
    for role in ROLE_SUFFIXES:
        name = "%s.%s" % (prefix, role)
        try:
            _try(host, name, context_factory(), timeout)
        except Exception as exc:
            attempts.append((name, describe(exc)))
            continue
        attempts.append((name, "通过"))
        return name, attempts
    return None, attempts


def summary(attempts):
    """候选清单 → 多行文本（成功项单独标注）。"""
    lines = []
    for name, reason in attempts:
        lines.append("%-46s %s" % (name, reason))
    return "\n".join(lines)
