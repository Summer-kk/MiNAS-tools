"""s05_01_swap — 把官方插件源码目录改名挪走，原位建一棵只含本工具 cgi 的最小树。

为什么整棵换掉而不是覆盖单个文件：`pluginsrc/<插件>/ui/<插件>.cgi` 是设备唯一会执行
我们文件的位置，整棵换掉只需要一次改名 + 一次解压，备份仍是完整的一份官方源码。

为什么不把 cgi MOVE 进去：数据目录与插件目录是两个不同的挂载点（`/data` 与 `/nas` 的
FUSE 挂载），nginx 的 MOVE 走 rename()，跨设备直接 500。改成让 root 的 `filemgr/decompress`
直接解到插件目录：归档名取 `<插件>`、成员是 `ui/<插件>.cgi`，落点正好是
`pluginsrc/<插件>/ui/<插件>.cgi`，0755 也由解压接口保留。
"""
import re
import secrets
import time

from minas_root.transport import api as c02_03_api, dav

SRC_NAME = "pluginsrc"
TMP_DIR = "plugintmp"
BACKUP_PREFIX = "pluginsrc_bak_"
PROBE_NAME = "__status_probe"


def backup_name():
    """带时间戳的备份名：可排序，多次残留时能认出哪份是最早的真实源码。"""
    return "%s%s_%s" % (BACKUP_PREFIX, time.strftime("%Y%m%d%H%M%S"), secrets.token_hex(2))


def src_url(pool):
    return dav.dav_path(pool, "plugin", SRC_NAME)


def probe_writable(context, host, auth, pool, server_name=None):
    """临时在 plugintmp 建一个空目录再删掉，判断当前账号能否写插件目录。

    返回 (是否可写, MKCOL 的状态码)。成功时立刻 DELETE 清理；失败（403/405 等）
    只返回状态码，不再发 DELETE，也不碰任何现有条目。
    """
    probe = dav.dav_path(pool, "plugin", TMP_DIR, PROBE_NAME)
    code, _body = dav.request(context, host, auth, "MKCOL", probe, server_name=server_name)
    if code not in dav.DAV_OK:
        return False, code
    dav.request(context, host, auth, "DELETE", probe + "/", server_name=server_name)
    return True, code


def _move(context, host, auth, source, destination, server_name):
    code, _body = dav.request(context, host, auth, "MOVE", source,
                              {"Destination": destination, "Overwrite": "F"},
                              server_name=server_name)
    return code


def swap(context, host, auth, pool, plugin, staged, dst_real, server_name=None):
    """换入 cgi，返回备份目录名。失败时把设备退回原状并抛 OSError。"""
    source = src_url(pool)
    backup = backup_name()
    backup_url = dav.dav_path(pool, "plugin", TMP_DIR, backup) + "/"

    code = _move(context, host, auth, source + "/", backup_url, server_name)
    if code not in dav.DAV_OK:
        raise OSError("把 %s 改名失败（HTTP %d），设备未被改动" % (SRC_NAME, code))

    code, _body = dav.request(context, host, auth, "MKCOL", source + "/", server_name=server_name)
    if code not in dav.DAV_OK + (405,):
        _rollback(context, host, auth, pool, backup, server_name)
        raise OSError("建目录 %s/ 失败（HTTP %d），已尝试还原" % (source, code))

    response = c02_03_api.post_json(context, host, "filemgr/decompress",
                                    {"src_path": "%s/%s" % (staged["work_real"], staged["archive"]),
                                     "dst_path": dst_real}, server_name=server_name)
    if response.get("code") not in (0, "0", None):
        _rollback(context, host, auth, pool, backup, server_name)
        raise OSError("把 cgi 解到插件目录失败（code=%s result=%s），已尝试还原"
                      % (response.get("code"), response.get("result")))

    cgi_url = "%s/%s/ui/%s.cgi" % (source, plugin, plugin)
    code, _body = dav.request(context, host, auth, "GET", cgi_url, server_name=server_name)
    if code != 200:
        _rollback(context, host, auth, pool, backup, server_name)
        raise OSError("解压后读不到 %s（HTTP %d），已尝试还原" % (cgi_url, code))
    return backup


def _rollback(context, host, auth, pool, backup, server_name=None):
    """建目录、解压或校验失败时用：先确认原位是本工具建的空壳，再删掉并把备份改名回原位。"""
    try:
        source = src_url(pool)
        state = _source_state(context, host, auth, pool, server_name)
        if state == "foreign":
            return False                    # 原位不是本工具建的空壳：绝不删，也不拿备份去覆盖
        if state != "missing":
            code, _body = dav.request(context, host, auth, "DELETE", source + "/",
                                      server_name=server_name)
            if code not in dav.DAV_OK and code != 404:
                return False
        code = _move(context, host, auth, dav.dav_path(pool, "plugin", TMP_DIR, backup) + "/",
                     source + "/", server_name)
        return code in dav.DAV_OK
    except OSError:
        return False


def _children(body, base):
    """PROPFIND 正文 → 相对 base 的一级条目名集合。"""
    prefix = base + "/"
    return {href[len(prefix):].rstrip("/") for href, _is_dir in dav.items(body)
            if href.startswith(prefix) and href.rstrip("/") != base}


def _source_state(context, host, auth, pool, server_name):
    """回滚前逐层（Depth: 1）检查原位 pluginsrc 的形态：missing / empty / ours / foreign。"""
    source = src_url(pool)
    code, body = dav.request(context, host, auth, "PROPFIND", source + "/", {"Depth": "1"},
                             server_name=server_name)
    if code == 404:
        return "missing"
    if code not in dav.DAV_FOUND:
        return "foreign"
    top = _children(body, source)
    if not top:
        return "empty"
    if len(top) != 1:
        return "foreign"
    plugin = next(iter(top))
    if not re.fullmatch(r"[A-Za-z0-9]{1,31}", plugin or ""):
        return "foreign"
    middle_url = "%s/%s" % (source, plugin)
    code, body = dav.request(context, host, auth, "PROPFIND", middle_url + "/", {"Depth": "1"},
                             server_name=server_name)
    if code not in dav.DAV_FOUND or _children(body, middle_url) != {"ui"}:
        return "foreign"
    ui_url = middle_url + "/ui"
    code, body = dav.request(context, host, auth, "PROPFIND", ui_url + "/", {"Depth": "1"},
                             server_name=server_name)
    if code not in dav.DAV_FOUND or _children(body, ui_url) != {"%s.cgi" % plugin}:
        return "foreign"
    return "ours"


def backups(context, host, auth, pool, server_name=None):
    """plugintmp 里本工具的备份目录名（按时间从早到晚）。"""
    tmp = dav.dav_path(pool, "plugin", TMP_DIR)
    try:
        entries = dav.list_dir(context, host, auth, tmp, server_name=server_name)
    except OSError:
        return []
    return sorted(name for name, is_dir in entries if is_dir and name.startswith(BACKUP_PREFIX))
