"""s04_01_stage — 暂存：把 payload 与 cgi 送进设备，并经原厂解压接口落地。

顺序不能变：
    ① PUT 到 `<pool>/data/minas-root/`（自己的一级目录，不碰用户文件）
    ② `filemgr/decompress` 解出 `out/p/<插件>.cgi`（这一步才保住 0755）
    ③ 回读 cgi 正文，sha256 必须与本地一致——证明「设备上那份就是我们要的那份」

已知边界：WebDAV 不返回权限位，所以「0755 是否真的落地」只能在 s05 触发时证实；
这里能证实的是「文件存在且内容逐字节一致」。
"""
import hashlib
import time

from minas_root.transport import api as c02_03_api, dav
from minas_root.payload import cgi as c03_02_cgi

SENTINEL = ".minas_sandbox"
_ALLOWED = {"r", "out", "done", SENTINEL}


def _allowed(plugin):
    return _ALLOWED | {c03_02_cgi.archive_name(plugin)}


def base_url(pool):
    return dav.dav_path(pool, "data", c03_02_cgi.WORK_DIR)


def _foreign(context, host, auth, pool, plugin, server_name):
    """暂存目录里不属于本工具的条目。只有 404（还没有这个目录）才算空，其他错误照抛。"""
    base = base_url(pool)
    code, body = dav.request(context, host, auth, "PROPFIND", base + "/", {"Depth": "1"},
                             server_name=server_name)
    if code == 404:
        return set()
    if code not in dav.DAV_FOUND:
        raise OSError("读取暂存目录 %s 失败（HTTP %d）" % (base, code))
    prefix = base + "/"
    names = {href[len(prefix):].rstrip("/") for href, _is_dir in dav.items(body)
             if href.rstrip("/") != base}
    return names - _allowed(plugin)


def _clear(context, host, auth, url, server_name):
    """删掉自己上次留下的目录（不存在也当成功）。"""
    code, _body = dav.request(context, host, auth, "DELETE", url, server_name=server_name)
    if code not in dav.DAV_OK and code != 404:
        raise OSError("清理 %s 失败（HTTP %d）" % (url, code))


def stage(context, host, auth, pool, webdav_user, plugin, payload, cgi_text,
          server_name=None, poll_seconds=30):
    """上传 payload 与 cgi 归档，解压回读校验。返回 webdav 路径、真实路径与摘要。"""
    base = base_url(pool)
    real = c03_02_cgi.work_real(webdav_user, pool)
    archive = c03_02_cgi.archive_name(plugin)

    foreign = _foreign(context, host, auth, pool, plugin, server_name)
    if foreign:
        raise OSError("%s 里有不属于本工具的条目，为避免误动用户目录已停止: %s"
                      % (base, ", ".join(sorted(foreign)[:5])))

    data = c03_02_cgi.build_zip(plugin, cgi_text)
    # 上次中断可能留下 out/ 与归档：先清 out/，否则解压可能报「已存在」或静默不覆盖
    _clear(context, host, auth, base + "/out/", server_name)
    for url in (base + "/", base + "/out/"):
        code, _body = dav.request(context, host, auth, "MKCOL", url, server_name=server_name)
        if code not in (dav.DAV_OK + (405,)):      # 405 = 已存在
            raise OSError("建目录 %s 失败（HTTP %d）" % (url, code))
    # 哨兵：标明这个目录归本工具所有，清理前一眼能认出；它也在 _ALLOWED 里，不算外来条目
    code, _body = dav.request(
        context, host, auth, "PUT", base + "/" + SENTINEL,
        body="minas-root-oneshot 暂存目录；只存放 r / out / <插件>.zip，可整体删除。\n".encode("utf-8"),
        server_name=server_name)
    if code not in dav.DAV_OK:
        raise OSError("写暂存哨兵 %s/%s 失败（HTTP %d）" % (base, SENTINEL, code))
    for name, blob in (("r", payload.encode()), (archive, data)):
        code, _body = dav.request(context, host, auth, "PUT", base + "/" + name, body=blob,
                                  server_name=server_name)
        if code not in dav.DAV_OK:
            raise OSError("上传 %s 失败（HTTP %d）" % (base + "/" + name, code))

    response = c02_03_api.post_json(context, host, "filemgr/decompress",
                                    {"src_path": real + "/" + archive, "dst_path": real + "/out"},
                                    server_name=server_name)
    if response.get("code") not in (0, "0", None):
        raise OSError("filemgr/decompress 返回 code=%s result=%s"
                      % (response.get("code"), response.get("result")))

    # 解压会再建一层以归档名命名的目录：out/<插件>/ui/<插件>.cgi
    cgi_url = "%s/out/%s/ui/%s.cgi" % (base, plugin, plugin)
    deadline = time.time() + poll_seconds
    while True:
        code, body = dav.request(context, host, auth, "GET", cgi_url, server_name=server_name)
        if code == 200 and body:
            break
        if time.time() > deadline:
            raise OSError("解压后没有等到 %s（最后一次 HTTP %d）" % (cgi_url, code))
        time.sleep(1)

    local = hashlib.sha256(cgi_text.encode()).hexdigest()
    remote = hashlib.sha256(body).hexdigest()
    if local != remote:
        raise OSError("设备上的 cgi 与本地不一致：本地 %s / 设备 %s" % (local[:16], remote[:16]))
    return {"base": base, "cgi_url": cgi_url, "sha256": local, "size": len(body),
            "work_real": real, "archive": archive}


def remove_staging(context, host, auth, pool, server_name=None):
    """删掉本工具的暂存目录（只在条目全是自己的时候动手）。返回是否删除成功。"""
    base = base_url(pool)
    code, body = dav.request(context, host, auth, "PROPFIND", base + "/", {"Depth": "1"},
                             server_name=server_name)
    if code == 404:
        return True           # 本来就没有
    if code not in dav.DAV_FOUND:
        return False
    prefix = base + "/"
    names = {href[len(prefix):].rstrip("/") for href, _is_dir in dav.items(body)
             if href.rstrip("/") != base}
    foreign = {name for name in names if name not in _ALLOWED and not name.endswith(".zip")}
    if foreign:
        raise OSError("%s 里有不属于本工具的条目，拒绝删除: %s"
                      % (base, ", ".join(sorted(foreign)[:5])))
    code, _body = dav.request(context, host, auth, "DELETE", base + "/", server_name=server_name)
    return code in dav.DAV_OK or code == 404
