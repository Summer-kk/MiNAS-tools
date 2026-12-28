"""c02_05_guard — 进程内安全护栏：按运行模式把底层写操作限制在受控区域。

模块级状态是最后一道闸门，默认 ``swap`` 以兼容既有离线单测直接调用 s04/s05/s06；
``main()`` 在任何网络操作之前按参数调用 ``configure(mode, pool=...)``。三个底层出口
（``c02_04_dav.request`` / ``c02_03_api.post_json`` / ``c04_01_raw.run``）都在发包或
建连之前调用本模块的检查函数；越界一律抛 ``PermissionError``（``OSError`` 子类，
现有的 ``except OSError`` 照样接得住，但请求根本不会发出去）。

六种模式（只拦写，读不改变设备；``--stage-only`` 的预检仍要读 ``plugin/``）：

- ``readonly``：禁止一切 WebDAV 写方法与写 API；2323 只允许只读命令。
- ``sandbox``：WebDAV 写只允许 ``/<pool>/data/minas-root`` 及其子路径；
  ``filemgr/decompress`` 的源、目标都必须在 ``/home/<user>/<pool>/data/minas-root`` 下。
- ``swap``：在 sandbox 基础上只额外放行 ``plugin/pluginsrc``、
  ``plugin/plugintmp/pluginsrc_bak_*``、``plugin/plugintmp/__status_probe`` 这些受控插件路径。
- ``clean``：禁 WebDAV 写与写 API；2323 只放行清理命令（写目标限定 ``/tmp/``、两处
  ``authorized_keys``、``/dev/null`` 与 ``sed -i`` 的 ``/etc/passwd``），``rm``/``mv``
  只允许 ``/tmp/`` 下的临时文件，``/nas``、``/data``、``/*`` 等危险路径一律拒绝。
- ``ha_keep``：禁 WebDAV 写与写 API；2323 在只读命令之外只放行 Home Assistant 保活
  白名单路径（``/tmp/hakeep.b64``、``/data/ha-keep*``、``/etc/systemd/system/ha-keep.*``、
  ``/home/u*/plugin/homeassistant*``、``/data/plugin/www/u*/homeassistant``、
  ``/data/plugin/www/icon/homeassistant.icon``、``/dev/null``）、
  ``systemctl`` 的 ``daemon-reload``/``ha-keep.*`` 操作与
  ``/usr/bin/python3 /data/ha-keep/ensure.py [--uninstall]``。
- ``ha_remote``：禁 WebDAV 写与写 API；2323 只放行 HA 远程访问白名单路径
  （``/tmp/haremote.b64``、``/etc/nginx/conf.d/luci/ha_proxy.conf``、``/data/ha-remote``
  及其子路径、``/dev/null``）与命令：``/usr/sbin/nginx -t|(-s reload)``、
  ``/usr/bin/python3 /data/ha-remote/apply.py --enable|--disable|--verify``、
  ``/data/docker/docker restart homeassistant``、``base64 -d /tmp/haremote.b64``，
  以及写白名单路径的 ``rm``/``mkdir``/``chmod`` 和只读查看命令。

池名必须是 ``[A-Za-z0-9_]{1,16}``；``configure`` 指定了 ``pool`` 时只放行该池。
URL 路径会先反复 URL 解码再检查，拒绝 ``..``、``.``、空段、根目录 ``/`` 和非白名单路径。
"""
import fnmatch
import posixpath
import re
import shlex
import urllib.parse

MODES = ("readonly", "sandbox", "swap", "clean", "ha_keep", "ha_remote")
DEFAULT_MODE = "swap"

_POOL_RE = re.compile(r"[A-Za-z0-9_]{1,16}\Z")
_USER_RE = re.compile(r"u?[A-Za-z0-9_]{1,32}\Z")
_MAX_DECODE_ROUNDS = 8

_mode = DEFAULT_MODE
_pool = None


def configure(mode, pool=None):
    """设置护栏模式与可选的目标池；参数不合法立即 ValueError（宁可拒绝启动）。"""
    if mode not in MODES:
        raise ValueError("未知的护栏模式: %r" % (mode,))
    if pool is not None and not (isinstance(pool, str) and _POOL_RE.fullmatch(pool)):
        raise ValueError("存储池名不符合预期: %r" % (pool,))
    global _mode, _pool
    _mode, _pool = mode, pool


def reset():
    """恢复模块默认态（swap、不限池），供单测隔离使用。"""
    global _mode, _pool
    _mode, _pool = DEFAULT_MODE, None


def get_mode():
    """当前护栏模式。"""
    return _mode


def get_pool():
    """当前限定的池名；未限定返回 None。"""
    return _pool


def _blocked(message):
    return PermissionError("护栏拦截（%s）：%s" % (_mode, message))


# ---- 路径解码与结构校验 ----

def _unquote_all(value, what):
    """反复 URL 解码到稳定：防 %2e%2e / %252e%252e 这类一次解码看不出来的穿越。"""
    current = value
    for _ in range(_MAX_DECODE_ROUNDS):
        nxt = urllib.parse.unquote(current)
        if nxt == current:
            return current
        current = nxt
    raise _blocked("%s 解码多次仍在变化，拒绝" % what)


def _bad_chars(text):
    return ("\x00" in text or "\\" in text or "?" in text or "#" in text
            or any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in text))


def _split_segments(text, what):
    """把已解码的绝对路径切成段；拒绝空路径、根目录、空段、'.' 与 '..'。"""
    if not text.startswith("/"):
        raise _blocked("%s 必须是绝对路径: %r" % (what, text))
    if _bad_chars(text):
        raise _blocked("%s 含不允许的字符: %r" % (what, text))
    parts = text.split("/")[1:]
    if parts and parts[-1] == "":
        parts = parts[:-1]
    if not parts:
        raise _blocked("%s 不能是根目录或空路径" % what)
    for part in parts:
        if part in ("", ".", ".."):
            raise _blocked("%s 含非法路径段: %r" % (what, text))
    return parts


def _check_pool(pool):
    if not _POOL_RE.fullmatch(pool or ""):
        raise _blocked("存储池名不合法: %r" % (pool,))
    if _pool is not None and pool != _pool:
        raise _blocked("只允许操作存储池 %r，收到 %r" % (_pool, pool))


def _dav_segments(path):
    """WebDAV 路径 → (解码后路径, 段列表)，并校验池段。"""
    if not isinstance(path, str) or not path:
        raise _blocked("WebDAV 路径不能为空")
    decoded = _unquote_all(path, "WebDAV 路径")
    segments = _split_segments(decoded, "WebDAV 路径")
    _check_pool(segments[0])
    return decoded, segments


def _real_segments(value, field):
    """filemgr 真实路径 → 段列表（同样先解码再检查）。"""
    if not isinstance(value, str) or not value:
        raise _blocked("%s 不能为空" % field)
    decoded = _unquote_all(value, field)
    return _split_segments(decoded, field)


# ---- WebDAV ----

_READ_METHODS = frozenset(("GET", "HEAD", "OPTIONS", "PROPFIND"))
_WRITE_METHODS = frozenset(("PUT", "MKCOL", "MOVE", "DELETE"))
_BACKUP_PREFIX = "pluginsrc_bak_"


def _in_sandbox(segments):
    return segments[1:3] == ["data", "minas-root"]


def _in_swap_plugin(segments):
    rel = segments[1:]
    if len(rel) >= 2 and rel[0] == "plugin":
        if rel[1] == "pluginsrc":
            return True
        if len(rel) >= 3 and rel[1] == "plugintmp":
            name = rel[2]
            if name.startswith(_BACKUP_PREFIX) and len(name) > len(_BACKUP_PREFIX):
                return True
            if len(rel) == 3 and name == "__status_probe":
                return True
    return False


def _find_header(headers, name):
    if not isinstance(headers, dict):
        return None
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name.lower():
            return value
    return None


def _destination_segments(source_decoded, destination):
    """解析 MOVE 的 Destination（绝对 URL、绝对路径或相对路径），返回目标段列表。"""
    if not isinstance(destination, str) or not destination.strip():
        raise _blocked("MOVE 缺少 Destination")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in destination):
        raise _blocked("Destination 含控制字符")
    split = urllib.parse.urlsplit(destination.strip())
    if split.scheme and split.scheme.lower() not in ("http", "https"):
        raise _blocked("Destination 协议不受支持: %r" % split.scheme)
    if split.query or split.fragment:
        raise _blocked("Destination 不允许带查询串或片段")
    ref = split.path
    if not ref:
        raise _blocked("MOVE 缺少 Destination 路径")
    decoded_ref = _unquote_all(ref, "Destination")
    if _bad_chars(decoded_ref):
        raise _blocked("Destination 含不允许的字符")
    if decoded_ref.startswith("/"):
        full = decoded_ref
    else:
        parts = decoded_ref.split("/")
        if parts and parts[-1] == "":
            parts = parts[:-1]
        if not parts or any(part in ("", ".", "..") for part in parts):
            raise _blocked("Destination 相对路径含非法路径段: %r" % decoded_ref)
        if source_decoded.endswith("/"):
            base = source_decoded
        else:
            base = source_decoded.rsplit("/", 1)[0] + "/"
        full = base + decoded_ref
    _decoded, segments = _dav_segments(full)
    return segments


def check_dav(method, path, headers=None):
    """WebDAV 写闸门：在 c02_04_dav.request 发包之前调用；不通过抛 PermissionError。"""
    if not isinstance(method, str) or not method:
        raise _blocked("WebDAV 方法不能为空")
    verb = method.upper()
    if verb not in _READ_METHODS and verb not in _WRITE_METHODS:
        raise _blocked("不认识的 WebDAV 方法 %r（默认拒绝）" % method)
    decoded, segments = _dav_segments(path)

    if verb in _READ_METHODS:
        return None
    if _mode in ("readonly", "clean", "ha_keep", "ha_remote"):
        raise _blocked("%s 模式禁止 WebDAV 写方法 %s %s" % (_mode, verb, path))

    if _mode == "sandbox":
        allowed = _in_sandbox(segments)
    else:                                   # swap：始终强制白名单
        allowed = _in_sandbox(segments) or _in_swap_plugin(segments)
    if not allowed:
        raise _blocked("WebDAV %s 不在受控区域: %s" % (verb, path))

    if verb == "MOVE":
        destination = _find_header(headers, "Destination")
        target = _destination_segments(decoded, destination)
        if _mode == "sandbox":
            ok = _in_sandbox(target)
        else:
            ok = _in_sandbox(target) or _in_swap_plugin(target)
        if not ok:
            raise _blocked("MOVE 目标不在受控区域: %r" % (destination,))
    return None


# ---- LuCI 写 API ----

# 只有明确列入白名单的接口才放行（默认拒绝未知接口）。这些都是本项目实际用到的只读接口：
# 取令牌/凭据与体检读状态；filemgr/decompress 是唯一写接口，参数由下面的真实路径白名单把关。
_READ_APIS = frozenset((
    "plugincenter/get_access_token",
    "filemgr/get_pool_info",
    "system/get_system_version",
    "system/get_power_status",
    "plugincenter/get_app_list",
))
_DECOMPRESS = "filemgr/decompress"


def _api_name(path):
    if not isinstance(path, str) or not path:
        raise _blocked("API 路径不能为空")
    decoded = _unquote_all(path, "API 路径")
    if _bad_chars(decoded) or decoded.strip() != decoded:
        raise _blocked("API 路径含不允许的字符: %r" % path)
    if decoded.startswith("/cgi-bin/luci/"):
        decoded = decoded[len("/cgi-bin/luci/"):]
    decoded = decoded.lstrip("/")
    parts = decoded.split("/")
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise _blocked("API 路径含非法路径段: %r" % path)
    return "/".join(parts)


def _home_tail(segments):
    """真实路径 → (user, pool, tail)，不匹配 /home/<user>/<pool>/... 返回 None。"""
    if len(segments) < 5 or segments[0] != "home":
        return None
    user, pool = segments[1], segments[2]
    if not _USER_RE.fullmatch(user) or not _POOL_RE.fullmatch(pool):
        return None
    if _pool is not None and pool != _pool:
        return None
    return user, pool, segments[3:]


def _check_decompress(payload):
    if not isinstance(payload, dict):
        raise _blocked("filemgr/decompress 的 payload 必须是对象")
    src = _real_segments(payload.get("src_path"), "src_path")
    dst = _real_segments(payload.get("dst_path"), "dst_path")
    src_home = _home_tail(src)
    dst_home = _home_tail(dst)
    if src_home is None or dst_home is None:
        raise _blocked("filemgr/decompress 路径不在 /home/<user>/<pool>/ 下")
    if src_home[0] != dst_home[0] or src_home[1] != dst_home[1]:
        raise _blocked("filemgr/decompress 的源与目标必须属于同一账号与存储池")
    src_tail, dst_tail = src_home[2], dst_home[2]
    if src_tail[:2] != ["data", "minas-root"]:
        raise _blocked("filemgr/decompress 的 src_path 必须在 minas-root 下: %r"
                       % (payload.get("src_path"),))
    if _mode == "sandbox":
        if dst_tail[:2] != ["data", "minas-root"]:
            raise _blocked("sandbox 模式下 dst_path 必须在 minas-root 下: %r"
                           % (payload.get("dst_path"),))
    else:                                   # swap
        if dst_tail[:2] != ["data", "minas-root"] and dst_tail != ["plugin", "pluginsrc"]:
            raise _blocked("swap 模式下 dst_path 只允许 minas-root 或 plugin/pluginsrc: %r"
                           % (payload.get("dst_path"),))
    return None


def check_api(path, payload=None):
    """LuCI 写闸门：在 c02_03_api.post_json 发包之前调用；不通过抛 PermissionError。"""
    name = _api_name(path)
    if name in _READ_APIS:
        return None
    if name != _DECOMPRESS:
        raise _blocked("API %s 不在白名单" % name)
    if _mode in ("readonly", "clean", "ha_keep", "ha_remote"):
        raise _blocked("%s 模式禁止写 API %s" % (_mode, name))
    if _mode not in ("sandbox", "swap"):
        raise _blocked("%s 模式禁止写 API %s" % (_mode, name))
    return _check_decompress(payload)


# ---- 2323 shell ----

_SHELL_SEP_CHARS = ";&|()<>`{}"
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_KEYWORDS = frozenset((
    "if", "then", "elif", "else", "fi", "do", "done", "while", "until",
    "for", "in", "case", "esac", "select", "!", "time", "function",
))
# 这些命令会写设备/执行任意命令，只读模式下按命令名直接拒绝。
_WRITE_COMMANDS = frozenset((
    "rm", "rmdir", "mv", "cp", "ln", "link", "unlink", "touch", "mkdir", "mknod", "mkfifo",
    "chmod", "chown", "chgrp", "chattr", "setfacl", "setfattr",
    "dd", "tee", "truncate", "fallocate", "install", "shred",
    "mkfs", "mkswap", "swapon", "swapoff", "fsck", "mount", "umount",
    "reboot", "shutdown", "halt", "poweroff", "kill", "pkill", "killall", "killall5",
    "useradd", "userdel", "usermod", "groupadd", "groupdel", "groupmod",
    "passwd", "chpasswd", "crontab", "chroot", "nsenter", "unshare", "sysctl",
    "iptables", "ip6tables", "nft", "modprobe", "insmod", "rmmod", "depmod",
    "tar", "unzip", "zip", "gzip", "gunzip", "bzip2", "bunzip2", "xz", "unxz", "patch",
    "curl", "wget", "nc", "ncat", "netcat", "socat", "ssh", "scp", "sftp", "rsync",
    "ftp", "telnet", "python", "python2", "python3", "perl", "ruby", "node", "nodejs",
    "php", "lua", "sh", "bash", "dash", "ash", "zsh", "ksh", "csh", "tcsh", "fish",
    "eval", "exec", "source", ".", "xargs", "busybox", "sudo", "su", "doas", "env",
    "nohup", "nice", "ionice", "setsid", "stdbuf", "taskset", "timeout", "watch",
))
_SYSTEMCTL_WRITES = frozenset((
    "start", "stop", "restart", "try-restart", "reload", "reload-or-restart",
    "force-reload", "enable", "disable", "reenable", "preset", "preset-all",
    "mask", "unmask", "link", "revert", "daemon-reload", "daemon-reexec",
    "kill", "clean", "freeze", "thaw", "set-property", "reset-failed", "edit",
    "default", "rescue", "emergency", "halt", "poweroff", "reboot", "suspend",
    "hibernate", "hybrid-sleep", "suspend-then-hibernate", "set-default",
    "set-environment", "unset-environment", "import-environment", "exit",
))


def _shell_tokens(line):
    try:
        lexer = shlex.shlex(line, posix=True, punctuation_chars=_SHELL_SEP_CHARS)
        lexer.whitespace_split = True
        lexer.commenters = ""
        return list(lexer)
    except ValueError:
        raise _blocked("shell 命令的引号不配对，无法确认是否只读")


def _is_operator(token):
    return bool(token) and all(ch in _SHELL_SEP_CHARS for ch in token)


def _is_redirect(token):
    return _is_operator(token) and ("<" in token or ">" in token)


def _norm_target(target):
    normal = posixpath.normpath(target)
    if normal.startswith("//"):
        normal = "/" + normal.lstrip("/")
    return normal


_AUTH_KEYS_RE = re.compile(r"/(?:etc/dropbear/authorized_keys|root/\.ssh/authorized_keys"
                           r"|home/[A-Za-z0-9_]+/\.ssh/authorized_keys)\Z")


def _clean_target(target, allow_passwd=False):
    """clean 模式的写目标白名单：/tmp 临时文件、两处 authorized_keys、/dev/null（及 sed 的 /etc/passwd）。"""
    if not isinstance(target, str) or not target.startswith("/"):
        return False
    normal = _norm_target(target)
    if normal == "/dev/null" or _AUTH_KEYS_RE.fullmatch(normal):
        return True
    if normal.startswith("/tmp/") and len(normal) > len("/tmp/"):
        return True
    return bool(allow_passwd and normal == "/etc/passwd")


def _check_redirect(token, target, mode):
    """检查输出重定向；输入重定向（<）是只读的，直接放行。"""
    if ">" not in token:
        return
    if target is None:
        raise _blocked("重定向 %s 缺少目标" % token)
    if mode == "clean":
        if not _clean_target(target):
            raise _blocked("clean 模式只允许写清理目标，拒绝重定向到 %r" % target)
        return
    if mode == "ha_keep":
        if target == "/dev/null":
            return
        if token in (">&", ">>&") and (target.isdigit() or target == "-"):
            return
        if not _hakeep_target(target):
            raise _blocked("ha_keep 模式只允许写保活白名单目标，拒绝重定向到 %r" % target)
        return
    if mode == "ha_remote":
        if target == "/dev/null":
            return
        if token in (">&", ">>&") and (target.isdigit() or target == "-"):
            return
        if not _haremote_target(target):
            raise _blocked("ha_remote 模式只允许写远程访问白名单目标，拒绝重定向到 %r" % target)
        return
    # 只读模式：只允许丢弃到 /dev/null 或文件描述符复制（2>&1、>&2、2>&-）
    if target == "/dev/null":
        return
    if token in (">&", ">>&") and (target.isdigit() or target == "-"):
        return
    raise _blocked("只读模式禁止重定向到 %s" % target)


def _substitutions(line):
    """取出 $() 与反引号里的命令替换文本（双引号内的也会执行，必须一并检查）。"""
    found = []
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\":
            i += 2
            continue
        if line.startswith("$(", i):
            depth = 0
            j = i + 1
            quote = None
            while j < len(line):
                c = line[j]
                if quote == "'":
                    if c == "'":
                        quote = None
                    j += 1
                    continue
                if c == "\\":
                    j += 2
                    continue
                if quote == '"':
                    if c == '"':
                        quote = None
                    j += 1
                    continue
                if c in ("'", '"'):
                    quote = c
                    j += 1
                    continue
                if c == "(":
                    depth += 1
                elif c == ")":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if depth != 0:
                raise _blocked("命令替换 $() 的括号不配对")
            found.append(line[i + 2:j])
            i = j + 1
            continue
        if ch == "`":
            j = i + 1
            while j < len(line):
                if line[j] == "\\":
                    j += 2
                    continue
                if line[j] == "`":
                    break
                j += 1
            if j >= len(line):
                raise _blocked("反引号命令替换不配对")
            found.append(line[i + 1:j])
            i = j + 1
            continue
        i += 1
    return found


def _sed_in_place(args):
    for arg in args:
        if arg == "--":
            break
        if arg == "--in-place" or arg.startswith("--in-place="):
            return True
        if arg.startswith("-") and not arg.startswith("--") and len(arg) > 1:
            if "i" in arg[1:]:
                return True
    return False


def _sed_files(args):
    """sed 参数 → 被处理的文件列表（跳过选项；没给 -e/-f 时第一个非选项是脚本）。"""
    files = []
    has_script_option = False
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            files.extend(args[index + 1:])
            break
        if arg in ("-e", "--expression", "-f", "--file"):
            has_script_option = True
            index += 2
            continue
        if arg.startswith(("--expression=", "--file=")):
            has_script_option = True
            index += 1
            continue
        if arg.startswith("-") and arg != "-":
            if arg.startswith(("-e", "-f")):
                has_script_option = True
            index += 1
            continue
        files.append(arg)
        index += 1
    if not has_script_option and files:
        files = files[1:]
    return files


def _find_writes(args):
    for arg in args:
        if arg in ("-delete", "-fls", "-fprint", "-fprint0", "-fprintf"):
            return True
        if arg.startswith(("-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fls")):
            return True
    return False


def _awk_writes(args):
    for arg in args:
        if "system(" in arg:
            return True
        if re.search(r"\b(print|printf)\b[^;}]*>", arg):
            return True
        if re.search(r"\|\s*getline", arg):
            return True
    return False


def _systemctl_writes(args):
    for arg in args:
        if arg.startswith("-") or "=" in arg:
            continue
        if arg in _SYSTEMCTL_WRITES:
            return True
    return False


def _date_writes(args):
    for arg in args:
        if arg.startswith("+"):
            continue
        if arg == "--set" or arg.startswith("--set="):
            return True
        if arg.startswith("-") and not arg.startswith("--") and len(arg) > 1 and "s" in arg[1:]:
            return True
        if not arg.startswith("-"):
            return True
    return False


def _check_readonly_command(cmd, args):
    if cmd in _WRITE_COMMANDS or cmd.startswith(("mkfs.", "fsck.")):
        raise _blocked("shell 命令 %s 会写设备或执行任意命令" % cmd)
    if cmd == "sed" and _sed_in_place(args):
        raise _blocked("sed -i 会原地修改文件")
    if cmd == "find" and _find_writes(args):
        raise _blocked("find 的 -delete/-exec 会写设备")
    if cmd in ("awk", "gawk", "mawk", "nawk") and _awk_writes(args):
        raise _blocked("awk 的 system()/写重定向会写设备")
    if cmd == "systemctl" and _systemctl_writes(args):
        raise _blocked("systemctl 的写子命令不在只读范围")
    if cmd == "service":
        if len(args) < 2 or args[1] not in ("status", "--status-all"):
            raise _blocked("service 只允许 status")
    if cmd == "date" and _date_writes(args):
        raise _blocked("date 改时间不在只读范围")
    if cmd == "hostname" and args:
        raise _blocked("改主机名不在只读范围")


def _rm_mv_operands(args):
    operands = []
    after = False
    for arg in args:
        if not after and arg == "--":
            after = True
            continue
        if not after and arg.startswith("-") and arg != "-":
            continue
        operands.append(arg)
    return operands


def _under_tmp(target):
    if not isinstance(target, str) or not target.startswith("/"):
        return False
    normal = _norm_target(target)
    return normal.startswith("/tmp/") and len(normal) > len("/tmp/")


def _check_clean_command(cmd, args):
    if cmd in ("rm", "mv"):
        operands = _rm_mv_operands(args)
        if not operands:
            raise _blocked("%s 缺少操作目标" % cmd)
        for target in operands:
            if not _under_tmp(target):
                raise _blocked("clean 模式的 %s 只允许 /tmp/ 下的临时文件: %r" % (cmd, target))
        return
    if cmd == "chmod":
        operands = _rm_mv_operands(args)
        # chmod <mode> <path>...：第一项是权限位，其余必须是清理目标
        if len(operands) < 2 or any(not _clean_target(target) for target in operands[1:]):
            raise _blocked("clean 模式的 chmod 只允许两处 authorized_keys 或 /tmp/")
        return
    if cmd == "sed" and _sed_in_place(args):
        targets = _sed_files(args)
        if not targets or any(not _clean_target(target, allow_passwd=True) for target in targets):
            raise _blocked("clean 模式的 sed -i 只允许 /etc/passwd 或两处 authorized_keys")
        return
    # 其余命令仍套用只读规则：sh/python/curl/tee/cp/chown/xargs 等一律拒绝，
    # find -delete、awk system()、systemctl 写子命令也同样拦截。
    _check_readonly_command(cmd, args)


# ---- ha_keep 模式：只放行 HA 保活自己的路径与命令 ----

_HAKEEP_PATTERNS = (
    "/tmp/hakeep.b64",
    "/data/ha-keep*",
    "/etc/systemd/system/ha-keep.*",
    "/home/u*/plugin/homeassistant*",
    "/data/plugin/www/u*/homeassistant",
    "/data/plugin/www/icon/homeassistant.icon",
    "/dev/null",
)
_HAKEEP_UNITS = frozenset(("ha-keep.service", "ha-keep.timer"))
_HAKEEP_WRITERS = frozenset(("rm", "cp", "ln", "mkdir", "chmod", "mv"))
_HAKEEP_MODE_RE = re.compile(r"[0-7]{3,4}\Z")
_HAKEEP_SYSTEMCTL_SUBCOMMANDS = frozenset((
    "enable", "disable", "start", "stop", "restart", "try-restart", "reload",
    "reenable", "reset-failed", "status", "is-active", "is-enabled", "is-failed",
    "show", "cat", "list-timers", "list-units",
))


def _hakeep_target(target):
    """ha_keep 写目标白名单：只允许 HA 保活路径，拒绝穿越、相对路径与额外通配。"""
    if not isinstance(target, str) or not target.startswith("/"):
        return False
    if any(ch in target for ch in ("\\", "?", "[", "]", "\x00")):
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in target):
        return False
    normal = _norm_target(target)
    return any(fnmatch.fnmatchcase(normal, pattern) for pattern in _HAKEEP_PATTERNS)


def _check_hakeep_writes(cmd, args):
    """rm/cp/ln/mkdir/chmod/mv 的操作目标必须全部落在白名单内。"""
    operands = _rm_mv_operands(args)
    if not operands:
        raise _blocked("ha_keep 模式的 %s 缺少操作目标" % cmd)
    targets = operands
    if cmd == "chmod":
        # chmod <mode> <path>...：权限位不当作路径
        if len(operands) < 2 or not _HAKEEP_MODE_RE.fullmatch(operands[0]):
            raise _blocked("ha_keep 模式的 chmod 只允许 3~4 位八进制权限与保活目标")
        targets = operands[1:]
    for target in targets:
        if not _hakeep_target(target):
            raise _blocked("ha_keep 模式的 %s 目标越界: %r" % (cmd, target))


def _check_hakeep_systemctl(args):
    """只允许 daemon-reload 或针对 ha-keep.service/ha-keep.timer 的操作。"""
    positional = [arg for arg in args if not arg.startswith("-")]
    if not positional:
        raise _blocked("ha_keep 模式的 systemctl 缺少子命令")
    verb, rest = positional[0], positional[1:]
    if verb == "daemon-reload":
        if rest:
            raise _blocked("ha_keep 模式的 daemon-reload 不接受额外参数")
        return
    if verb not in _HAKEEP_SYSTEMCTL_SUBCOMMANDS:
        raise _blocked("ha_keep 模式的 systemctl 只允许 daemon-reload 或 ha-keep.* 单元")
    if not rest:
        raise _blocked("ha_keep 模式的 systemctl 必须指定 ha-keep.service 或 ha-keep.timer")
    for unit in rest:
        if unit not in _HAKEEP_UNITS:
            raise _blocked("ha_keep 模式的 systemctl 只允许操作 ha-keep.* 单元: %r" % unit)


def _check_hakeep_command(cmd, args, raw=None):
    """ha_keep shell 闸门：只读命令放行，写命令只放行保活白名单。"""
    token = raw if raw is not None else cmd
    if cmd == "systemctl":
        _check_hakeep_systemctl(args)
        return
    if cmd in ("python", "python2", "python3"):
        if (token == "/usr/bin/python3" and args
                and args[0] == "/data/ha-keep/ensure.py"
                and len(args) <= 2
                and all(arg == "--uninstall" for arg in args[1:])):
            return
        raise _blocked("ha_keep 模式的 python 只允许 /usr/bin/python3 /data/ha-keep/ensure.py")
    if cmd in _HAKEEP_WRITERS:
        _check_hakeep_writes(cmd, args)
        return
    _check_readonly_command(cmd, args)


# ---- ha_remote 模式：只放行 HA 远程访问自己的路径与命令 ----

_HAREMOTE_PATTERNS = (
    "/tmp/haremote.b64",
    "/etc/nginx/conf.d/luci/ha_proxy.conf",
    "/data/ha-remote",
    "/data/ha-remote/*",
    "/dev/null",
)
# mkdir 允许创建反代配置所在的父目录；rm/chmod/重定向仍只允许具体文件或 /data/ha-remote 树
_HAREMOTE_MKDIR_PATTERNS = _HAREMOTE_PATTERNS + ("/etc/nginx/conf.d/luci",)
_HAREMOTE_WRITERS = frozenset(("rm", "mkdir", "chmod"))
_HAREMOTE_MODES = frozenset(("644", "755"))
_HAREMOTE_APPLY_FLAGS = frozenset(("--enable", "--disable", "--verify"))
_HAREMOTE_READERS = frozenset((
    "echo", "printf", "ls", "grep", "wc", "netstat", "true",
))


def _haremote_target(target, patterns=_HAREMOTE_PATTERNS):
    """ha_remote 写目标白名单：拒绝穿越段、相对路径、额外通配与越界路径。"""
    if not isinstance(target, str) or not target.startswith("/"):
        return False
    if any(ch in target for ch in ("\\", "?", "[", "]", "*", "\x00")):
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in target):
        return False
    if any(part in ("", ".", "..") for part in target.split("/")[1:]):
        return False
    normal = _norm_target(target)
    return any(fnmatch.fnmatchcase(normal, pattern) for pattern in patterns)


def _check_haremote_writes(cmd, args):
    """rm/mkdir/chmod 的操作目标必须全部落在远程访问白名单内。"""
    operands = _rm_mv_operands(args)
    if not operands:
        raise _blocked("ha_remote 模式的 %s 缺少操作目标" % cmd)
    targets = operands
    if cmd == "chmod":
        if len(operands) < 2 or operands[0] not in _HAREMOTE_MODES:
            raise _blocked("ha_remote 模式的 chmod 只允许 644 或 755 与白名单目标")
        targets = operands[1:]
    patterns = _HAREMOTE_MKDIR_PATTERNS if cmd == "mkdir" else _HAREMOTE_PATTERNS
    for target in targets:
        if not _haremote_target(target, patterns):
            raise _blocked("ha_remote 模式的 %s 目标越界: %r" % (cmd, target))


def _check_haremote_command(cmd, args, raw=None):
    """ha_remote shell 闸门：只放行 HA 远程访问所需的白名单命令与目标。"""
    token = raw if raw is not None else cmd
    if cmd == "nginx":
        if token == "/usr/sbin/nginx" and args in (["-t"], ["-s", "reload"]):
            return
        raise _blocked("ha_remote 模式的 nginx 只允许 /usr/sbin/nginx -t 或 -s reload")
    if cmd in ("python", "python2", "python3"):
        if (token == "/usr/bin/python3" and len(args) == 2
                and args[0] == "/data/ha-remote/apply.py"
                and args[1] in _HAREMOTE_APPLY_FLAGS):
            return
        raise _blocked("ha_remote 模式的 python 只允许 /usr/bin/python3 "
                       "/data/ha-remote/apply.py --enable|--disable|--verify")
    if cmd == "docker":
        if token == "/data/docker/docker" and args == ["restart", "homeassistant"]:
            return
        raise _blocked("ha_remote 模式的 docker 只允许 /data/docker/docker restart homeassistant")
    if cmd == "base64":
        if args == ["-d", "/tmp/haremote.b64"]:
            return
        raise _blocked("ha_remote 模式的 base64 只允许 -d /tmp/haremote.b64")
    if cmd in _HAREMOTE_WRITERS:
        _check_haremote_writes(cmd, args)
        return
    if cmd in _HAREMOTE_READERS:
        _check_readonly_command(cmd, args)
        return
    raise _blocked("ha_remote 模式不允许命令 %s" % cmd)


def _check_command(cmd, args, mode, raw=None):
    if mode == "clean":
        _check_clean_command(cmd, args)
    elif mode == "ha_keep":
        _check_hakeep_command(cmd, args, raw)
    elif mode == "ha_remote":
        _check_haremote_command(cmd, args, raw)
    else:
        _check_readonly_command(cmd, args)


def _check_tokens(tokens, mode):
    expect_cmd = True
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if _is_redirect(token):
            target = tokens[index + 1] if index + 1 < len(tokens) else None
            _check_redirect(token, target, mode)
            index += 2
            continue
        if _is_operator(token):
            expect_cmd = True
            index += 1
            continue
        if expect_cmd:
            if _ASSIGNMENT_RE.match(token):
                index += 1
                continue
            if token in _KEYWORDS:
                index += 1
                continue
            if token == "command":
                # `command [-p] [--] cmd`：选项之后才是真正的命令
                index += 1
                while (index < len(tokens) and tokens[index].startswith("-")
                       and tokens[index] != "--"):
                    index += 1
                if index < len(tokens) and tokens[index] == "--":
                    index += 1
                continue
            if token.isdigit() and index + 1 < len(tokens) and _is_redirect(tokens[index + 1]):
                index += 1
                continue
            command = token.rsplit("/", 1)[-1]
            args = []
            probe = index + 1
            while probe < len(tokens) and not _is_operator(tokens[probe]):
                # `2>/dev/null`：fd 号紧挨着重定向时不算命令参数
                if (tokens[probe].isdigit() and probe + 1 < len(tokens)
                        and _is_redirect(tokens[probe + 1])):
                    break
                args.append(tokens[probe])
                probe += 1
            _check_command(command, args, mode, token)
            expect_cmd = False
            index = probe
            continue
        index += 1


def _check_shell_text(text, mode):
    if "\x00" in text:
        raise _blocked("shell 命令含 NUL 字符")
    for line in re.split(r"\r\n|\r|\n", text):
        if not line.strip():
            continue
        for inner in _substitutions(line):
            _check_shell_text(inner, mode)
        _check_tokens(_shell_tokens(line), mode)


def check_shell(lines):
    """2323 shell 闸门：在 c04_01_raw.run 建连之前调用；不通过抛 PermissionError。

    ``lines`` 是待发送的逐行命令（也接受单个字符串）。嵌在行里的换行同样会被拆开检查，
    避免一行塞多条绕过；``$()`` 与反引号里的命令替换也会递归检查。
    """
    if isinstance(lines, str):
        items = [lines]
    else:
        try:
            items = list(lines)
        except TypeError:
            raise _blocked("shell 命令必须是字符串序列")
    for item in items:
        if not isinstance(item, str):
            raise _blocked("shell 命令行必须是字符串")
        _check_shell_text(item, _mode)
    return None
