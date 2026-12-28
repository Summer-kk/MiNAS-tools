"""c02_04_dav — WebDAV 客户端（5000 端口，TLS + Basic 认证）。

设备上的 WebDAV 根是用户数据目录，`pool*/plugin` 是指向插件目录的软链。
这里只提供最小动作集：PROPFIND 列目录、GET/PUT 传文件、MKCOL 建目录、MOVE/DELETE 改名与删除。
解析 PROPFIND 时按 XML 片段取 href，再做 URL 与 HTML 实体解码。
"""
import html
import urllib.parse

from minas_root.transport import http_client as c02_02_http, guard as c02_05_guard

DAV_PORT = 5000
DAV_OK = (200, 201, 204)
DAV_FOUND = (200, 207)


def dav_path(*parts):
    """拼 WebDAV 路径：每一段单独 URL 编码，分隔用的 '/' 保持原样。"""
    return "/" + "/".join(urllib.parse.quote(str(part), safe="") for part in parts if part)


def items(body):
    """PROPFIND 207 正文 → [(href, 是否目录)]，href 已解码且目录保留尾斜杠。"""
    text = body.decode("utf-8", "replace")
    result = []
    for block in _responses(text):
        match = _first(block, "href")
        if not match:
            continue
        href = html.unescape(urllib.parse.unquote(match))
        is_dir = href.endswith("/") or bool(_is_collection(block))
        result.append((href, is_dir))
    return result


def list_dir(context, host, auth, url, server_name=None):
    """列一层目录：返回 [(名称, 是否目录)]，不含 url 自身。"""
    base = url.rstrip("/") + "/"
    code, body = request(context, host, auth, "PROPFIND", base, {"Depth": "1"},
                         server_name=server_name)
    if code not in DAV_FOUND:
        raise OSError("读取目录 %s 失败（HTTP %d）" % (base, code))
    entries = []
    for href, is_dir in items(body):
        if href.rstrip("/") == base.rstrip("/") or not href.startswith(base):
            continue
        entries.append((href[len(base):].rstrip("/"), is_dir))
    return entries


def request(context, host, auth, method, path, headers=None, body=None, timeout=20,
            server_name=None):
    """发一个 WebDAV 请求，返回 (状态码, 正文)。"""
    c02_05_guard.check_dav(method, path, headers)
    fields = {"Authorization": auth}
    fields.update(headers or {})
    return c02_02_http.request(context, host, DAV_PORT, method, path, fields, body, timeout,
                               server_name=server_name)


# ---- 轻量 XML 片段解析（不引入 xml 解析器：PROPFIND 正文结构固定，正则足够） ----

def _responses(text):
    import re
    pattern = r"<[A-Za-z]*:?response(?:\s[^>]*)?>(.*?)</[A-Za-z]*:?response>"
    return re.findall(pattern, text, re.S)


def _first(block, tag):
    import re
    match = re.search(r"<[A-Za-z]*:?%s>(.*?)</[A-Za-z]*:?%s>" % (tag, tag), block, re.S)
    return match.group(1).strip() if match else None


def _is_collection(block):
    import re
    return bool(re.search(r"<[A-Za-z]*:?collection\s*/?>", block))
