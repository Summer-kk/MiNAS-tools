"""s03_03_fingerprint — 给官方插件源码目录取指纹。

指纹 = 一级条目清单 + 每个插件 `ui/<插件>.cgi` 的 sha256。
运行前取一次、还原后再取一次，两次必须完全一致；这是「设备被原样还回去」的凭据。
"""
import hashlib

from minas_root.transport import dav
from minas_root.preflight import plugin_choice as choice

SRC_NAME = "pluginsrc"


def _entry_url(pool, name):
    return dav.dav_path(pool, "plugin", SRC_NAME, name, "ui", name + ".cgi")


def probe(context, host, auth, pool, names, timeout=15, server_name=None):
    """探测每个插件的网页入口，返回 {插件名: HTTP 状态码}；异常记为 `ERR:<类型>`。"""
    result = {}
    for name in names:
        if not choice.PLUGIN_NAME.fullmatch(name):
            continue
        try:
            code, _body = dav.request(context, host, auth, "GET", _entry_url(pool, name),
                                      timeout=timeout, server_name=server_name)
            result[name] = code
        except OSError as exc:
            result[name] = "ERR:%s" % type(exc).__name__
    return result


def capture(context, host, auth, pool, names, timeout=15, server_name=None):
    """返回 {'names': 排序后的条目, 'digests': {插件名: sha256 或 HTTP-xxx}}。"""
    ordered = sorted(names)
    digests = {}
    for name in ordered:
        if not choice.PLUGIN_NAME.fullmatch(name):
            continue
        code, data = dav.request(context, host, auth, "GET", _entry_url(pool, name),
                                 timeout=timeout, server_name=server_name)
        digests[name] = hashlib.sha256(data).hexdigest() if code == 200 else "HTTP-%d" % code
    return {"names": ordered, "digests": digests}


def compare(before, after):
    """比对两次指纹：返回不一致的说明列表（空列表表示完全一致）。"""
    problems = []
    if before.get("names") != after.get("names"):
        problems.append("条目清单不同：运行前 %s / 还原后 %s"
                        % (before.get("names"), after.get("names")))
    left, right = before.get("digests") or {}, after.get("digests") or {}
    for name in sorted(set(left) | set(right)):
        if left.get(name) != right.get(name):
            problems.append("%s 的 cgi 指纹不同：%s → %s"
                            % (name, str(left.get(name))[:16], str(right.get(name))[:16]))
    return problems
