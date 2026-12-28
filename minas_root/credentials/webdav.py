"""s02_02_webdav — 取 WebDAV 账号口令，拼成 Basic 认证头。

`filemgr/get_pool_info` 会返回当前用户的 WebDAV 账号与口令；
口令只在内存里拼进请求头，不打印、不落盘。
"""
import base64

from minas_root.transport import api as c02_03_api

API_PATH = "filemgr/get_pool_info"


def fetch(context, host, server_name=None, timeout=15):
    """返回 {'username': str, 'auth': 'Basic ...'}。"""
    response = c02_03_api.post_json(context, host, API_PATH, {"selector": ["webDAV"]}, timeout,
                                    server_name=server_name)
    data = c02_03_api.data_of(response, API_PATH)
    webdav = data.get("webDAV") or {}
    username, password = webdav.get("username"), webdav.get("password")
    if not username or not password:
        raise ValueError("%s 没有返回 WebDAV 凭据（code=%s）" % (API_PATH, response.get("code")))
    token = base64.b64encode(("%s:%s" % (username, password)).encode()).decode()
    return {"username": username, "auth": "Basic " + token}


def describe(credentials):
    """日志允许的内容：账号名，口令一律不显示。"""
    return "WebDAV 账号 %s（口令不显示）" % credentials["username"]
