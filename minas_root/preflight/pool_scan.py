"""s03_01_pool_scan — 确认存储池与插件目录，列出 pluginsrc 的一级条目。"""
from minas_root.transport import dav

SRC_NAME = "pluginsrc"


def scan(context, host, auth, pool, server_name=None):
    """返回 {'has_src': bool, 'names': [...]}；池不存在时抛 OSError（带 HTTP 码）。"""
    plugin_dir = dav.dav_path(pool, "plugin")
    entries = dav.list_dir(context, host, auth, plugin_dir, server_name=server_name)
    names = [name for name, _is_dir in entries]
    return {"has_src": SRC_NAME in names, "names": names}


def src_entries(context, host, auth, pool, server_name=None):
    """pluginsrc 下的一级条目名（按名称排序）。"""
    url = dav.dav_path(pool, "plugin", SRC_NAME)
    return sorted(name for name, _is_dir in dav.list_dir(context, host, auth, url,
                                                         server_name=server_name))
