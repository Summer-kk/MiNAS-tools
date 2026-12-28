"""c03_01_root_payload — 生成以 root 身份执行的一次性维护脚本。

产物是 POSIX sh：装 root 的 SSH 公钥、起 socat root shell、写一行完成标记。
幂等：公钥已在、端口已在监听时为空操作。只做会话性质改动，不写开机自启。
"""
import re
import shlex

MARKER_PREFIX = "ok uid=0"
_TAG = "minas-root-oneshot"


def _check_pubkey(pubkey):
    """只接受「类型 + base64 正文 [+ 注释]」的单行公钥，拒绝换行与引号。"""
    if not pubkey or "\n" in pubkey or "\r" in pubkey or "'" in pubkey:
        raise ValueError("公钥必须是非空单行、且不含单引号")
    fields = pubkey.split()
    if len(fields) < 2 or not re.fullmatch(r"[A-Za-z0-9+/=]+", fields[1]):
        raise ValueError("公钥格式不对（需要 ssh-ed25519/ssh-rsa 加 base64 正文）")
    return " ".join(fields[:2])


def _check_path(path):
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", path or ""):
        raise ValueError("完成标记路径只能是绝对路径且不含特殊字符: %r" % path)
    return path


def build(pubkey, shell_port, done_path, tag=_TAG):
    """返回 payload 文本。shell_port 为 socat 监听端口，done_path 为完成标记路径。"""
    key_id = _check_pubkey(pubkey)
    done_path = _check_path(done_path)
    if not isinstance(shell_port, int) or not 1 <= shell_port <= 65535:
        raise ValueError("端口必须是 1-65535 的整数")
    quoted_key = shlex.quote(pubkey.strip())

    return "\n".join([
        "#!/bin/sh",
        "# %s — 会话性质的一次性维护脚本（不写开机自启）" % tag,
        "export PATH=/usr/sbin:/usr/bin:/sbin:/bin",
        'RH="$(getent passwd root | cut -d: -f6)"',
        '[ -n "$RH" ] || RH=/root',
        "# 出厂设备的 /root 在只读根文件系统上，放不下 authorized_keys；只有不可写时才换 home。",
        'if ! (mkdir -p "$RH/.ssh" && touch "$RH/.ssh/.rwtest") 2>/dev/null; then',
        "    RH=/home/rootx",
        '    mkdir -p "$RH" && chmod 700 "$RH"',
        r'    sed -i -E "s#^(root:[^:]*:0:0:[^:]*:)[^:]*:#\1$RH:#" /etc/passwd',
        "fi",
        'rm -f "$RH/.ssh/.rwtest"',
        'mkdir -p "$RH/.ssh" /etc/dropbear',
        'grep -qF -- %s "$RH/.ssh/authorized_keys" 2>/dev/null || echo %s >> "$RH/.ssh/authorized_keys"'
        % (shlex.quote(key_id), quoted_key),
        "grep -qF -- %s /etc/dropbear/authorized_keys 2>/dev/null || echo %s >> /etc/dropbear/authorized_keys"
        % (shlex.quote(key_id), quoted_key),
        'chmod 700 "$RH/.ssh" /etc/dropbear',
        'chmod 600 "$RH/.ssh/authorized_keys" /etc/dropbear/authorized_keys',
        "timeout 20 systemctl start dropbear.socket 2>/dev/null",
        'pgrep -f "TCP-LISTEN:%d" >/dev/null || nohup socat TCP-LISTEN:%d,reuseaddr,fork '
        'EXEC:"/bin/bash -li",pty,stderr,setsid,sigint,sane >/dev/null 2>&1 </dev/null &'
        % (shell_port, shell_port),
        'logger -t %s "root shell enabled (home=$RH)"' % tag,
        'echo "%s home=$RH" > %s' % (MARKER_PREFIX, shlex.quote(done_path)),
    ])


def marker_ok(text):
    """完成标记只在以 `ok uid=0` 开头时才算成功。"""
    return bool(text) and text.strip().startswith(MARKER_PREFIX)
