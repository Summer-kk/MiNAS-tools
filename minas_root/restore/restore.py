"""s06_01_restore — 把官方插件源码目录放回原位，并清掉本工具的暂存文件。

原则：这一步不考虑根权限是否拿到，也不依赖令牌——只要 WebDAV 凭据在手就必须能跑通。
安全约束：删除原位目录前必须确认它「是本工具建的空壳」，否则可能把设备上新装的
插件回滚成旧版本（App 重装插件后残留备份就会触发这种事）。
"""
import time

from minas_root.transport import dav
from minas_root import stage as s04_01_stage
from minas_root.swap import swap as s05_01_swap

OURS, MISSING, EMPTY = "ours", "missing", "empty"


def _names(context, host, auth, url, server_name):
    """列一层，返回 (状态码, 名称集合)。Depth 只允许 0/1/infinity，用 1 逐层走。"""
    code, body = dav.request(context, host, auth, "PROPFIND", url + "/", {"Depth": "1"},
                             server_name=server_name)
    if code not in dav.DAV_FOUND:
        return code, set()
    prefix = url + "/"
    return code, {href[len(prefix):].rstrip("/") for href, _is_dir in dav.items(body)
                  if href.rstrip("/") != url}


def _state(context, host, auth, pool, server_name):
    """原位目录的形态：ours（只有 <插件>/ui/<插件>.cgi）、missing、empty 或 foreign:<示例>。"""
    source = s05_01_swap.src_url(pool)
    code, top = _names(context, host, auth, source, server_name)
    if code == 404:
        return MISSING
    if code not in dav.DAV_FOUND:
        raise OSError("探测 %s 失败（HTTP %d）" % (source, code))
    if not top:
        return EMPTY
    if len(top) != 1:
        return "foreign:" + ", ".join(sorted(top)[:3])

    plugin = next(iter(top))
    code, middle = _names(context, host, auth, "%s/%s" % (source, plugin), server_name)
    code, leaves = _names(context, host, auth, "%s/%s/ui" % (source, plugin), server_name)
    if middle == {"ui"} and leaves == {"%s.cgi" % plugin}:
        return OURS
    return "foreign:" + ", ".join(sorted(middle | leaves)[:3])


def _move(context, host, auth, source, destination, server_name):
    code, _body = dav.request(context, host, auth, "MOVE", source,
                              {"Destination": destination, "Overwrite": "F"},
                              server_name=server_name)
    return code


def restore(context, host, auth, pool, server_name=None, attempts=15):
    """还原插件目录。返回 {'restored', 'backup', 'leftover', 'staging_removed', 'state'}。"""
    names = s05_01_swap.backups(context, host, auth, pool, server_name)
    if not names:
        removed = s04_01_stage.remove_staging(context, host, auth, pool, server_name)
        return {"restored": False, "backup": None, "leftover": [], "staging_removed": removed,
                "state": MISSING}

    real, leftover = names[0], names[1:]      # 最早的一份才是真正的官方源码
    source = s05_01_swap.src_url(pool)
    backup_url = dav.dav_path(pool, "plugin", s05_01_swap.TMP_DIR, real) + "/"

    state = _state(context, host, auth, pool, server_name)
    if state.startswith("foreign:"):
        raise OSError("%s 现在的内容不像本工具建的（%s），拒绝删除以免覆盖设备上的新插件。"
                      "官方旧备份在 %s，请人工确认后再处理"
                      % (source, state.split(":", 1)[1], backup_url))

    last = "未尝试"
    for _ in range(attempts):
        if state != MISSING:
            code, _body = dav.request(context, host, auth, "DELETE", source + "/",
                                      server_name=server_name)
            if code not in dav.DAV_OK and code != 404:
                last = "删除本工具建的目录返回 HTTP %d" % code
                time.sleep(2)
                continue
        code = _move(context, host, auth, backup_url, source + "/", server_name)
        if code in dav.DAV_OK:
            removed = s04_01_stage.remove_staging(context, host, auth, pool, server_name)
            return {"restored": True, "backup": real, "leftover": leftover,
                    "staging_removed": removed, "state": state}
        last = "把备份改回原名返回 HTTP %d" % code
        time.sleep(2)

    raise OSError("还原插件目录失败（%s）。官方源码仍完好保存在 %s，请重跑 --restore"
                  % (last, backup_url))


def verify(context, host, auth, pool, server_name=None):
    """还原后确认：pluginsrc 存在、且 plugintmp 里没有本工具的备份残留。"""
    source = s05_01_swap.src_url(pool)
    code, _body = dav.request(context, host, auth, "PROPFIND", source + "/", {"Depth": "0"},
                              server_name=server_name)
    leftover = s05_01_swap.backups(context, host, auth, pool, server_name)
    return {"src_ok": code in dav.DAV_FOUND, "leftover": leftover, "http": code}
