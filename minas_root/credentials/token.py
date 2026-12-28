"""s02_01_token — 取插件入口令牌。

令牌由 `plugincenter/get_access_token` 现场发放，有效期约 30 分钟。
只放在内存里：不打印、不落盘、不写进运行摘要。
"""
from minas_root.transport import api as c02_03_api

API_PATH = "plugincenter/get_access_token"


def fetch(context, host, server_name=None, timeout=15):
    """返回令牌字符串；拿不到就说明是哪个接口、返回码是多少。"""
    response = c02_03_api.post_json(context, host, API_PATH, {}, timeout, server_name=server_name)
    data = c02_03_api.data_of(response, API_PATH)
    token = data.get("token")
    if not isinstance(token, str) or not token.strip():
        raise ValueError("%s 没有返回令牌（code=%s）" % (API_PATH, response.get("code")))
    return token.strip()


def describe(token):
    """只允许出现在日志里的描述：长度，不含内容。"""
    return "令牌 %d 字符（内容不显示）" % len(token)
