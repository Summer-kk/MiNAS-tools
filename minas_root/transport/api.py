"""c02_03_api — LuCI JSON 接口（POST）。

设备把管理接口挂在 `/cgi-bin/luci/<path>`，只接受 mTLS。这里只做「发一个 JSON、收一个 JSON」，
把状态码与非 JSON 响应统一翻成可读错误，不碰业务语义。
"""
import json

from minas_root.transport import http_client as c02_02_http, guard as c02_05_guard


def post_json(context, host, path, payload=None, timeout=15, server_name=None):
    """POST JSON 到 LuCI，返回解析后的 dict（非 200 或非 JSON 抛 OSError/ValueError）。"""
    c02_05_guard.check_api(path, payload)
    body = json.dumps({} if payload is None else payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    code, data = c02_02_http.request(context, host, 443, "POST", "/cgi-bin/luci/" + path,
                                     headers, body, timeout, server_name=server_name)
    if code != 200:
        raise OSError("接口 %s 返回 HTTP %d" % (path, code))
    try:
        parsed = json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        raise ValueError("接口 %s 返回的不是 JSON" % path)
    if not isinstance(parsed, dict):
        raise ValueError("接口 %s 返回的 JSON 不是对象" % path)
    return parsed


def data_of(response, what):
    """取响应里的 data 字段；缺失时说明是哪个接口、返回码是多少。"""
    data = response.get("data")
    if not isinstance(data, dict) or not data:
        raise ValueError("%s 没有返回数据（code=%s）" % (what, response.get("code")))
    return data
