"""s01_03_host — 收集设备地址候选。

不扫描网段：只取「本机最近真的通信过」的私有地址（ARP 表），再用 443 可达性过滤。
这样既不会打扰邻居设备，也不需要知道网段与掩码。
"""
import ipaddress
import os
import re
import socket
import subprocess
import sys

_IPV4 = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
# 只有带 MAC 的行才是「真的通信过」的邻居；接口头、统计行没有 MAC，必须排除
_MAC = re.compile(r"(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}")


def _run_arp():
    """执行系统 arp 表命令；失败返回空串（Windows/macOS/Linux 命令一致）。"""
    try:
        result = subprocess.run(["arp", "-a"], capture_output=True, text=True,
                                errors="replace", timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout or ""


def _private(ip):
    try:
        return ipaddress.ip_address(ip).is_private
    except ValueError:
        return False


def arp_addresses(text=None):
    """从 arp 输出里取私有 IPv4，去重并保持出现顺序。"""
    text = _run_arp() if text is None else text
    seen = []
    for line in text.splitlines():
        match = _IPV4.search(line)
        if not match or not _MAC.search(line):
            continue
        ip = match.group(1)
        if _private(ip) and ip not in seen:
            seen.append(ip)
    return seen


def reachable(host, port=443, timeout=1.2):
    """TCP 探测：只判断端口是否接受连接，不做 TLS。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def candidates(explicit=None):
    """候选列表：显式地址 → ARP 表，去重。"""
    ordered = []
    if explicit and explicit.strip():
        ordered.append(explicit.strip())
    for ip in arp_addresses():
        if ip not in ordered:
            ordered.append(ip)
    return ordered


def detect(port=443, explicit=None):
    """候选里真的开着 443 的那些；用于给交互层一个「默认值」。"""
    return [host for host in candidates(explicit) if reachable(host, port)]


def platform_note():
    """平台差异提示（用于诊断输出）。"""
    return "platform=%s python=%s" % (sys.platform, sys.version.split()[0])
