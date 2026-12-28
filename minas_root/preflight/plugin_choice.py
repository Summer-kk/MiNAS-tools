"""s03_02_plugin_choice — 选出「有网页入口」的借用插件。

只有 `pluginsrc/<插件>/ui/<插件>.cgi` 存在（GET 返回 200）的插件才能被借用：
入口就是那个 cgi，路径上放着什么就执行什么。没有入口的插件借不了。
"""
import re

PLUGIN_NAME = re.compile(r"[A-Za-z0-9]{1,31}")
PREFERRED = ("xunlei", "baidupan")


def usable(names, probes):
    """probes: {插件名: 状态码}；200 视为有入口。"""
    return [name for name in names if probes.get(name) == 200]


def choose(names, probes, wanted=None):
    """返回要借用的插件名；无法借用时抛 ValueError 并说明可选范围。"""
    entries = [name for name in names if PLUGIN_NAME.fullmatch(name)]
    if wanted:
        if wanted not in entries:
            raise ValueError("指定的插件 %s 不在插件目录里。现有条目: %s"
                             % (wanted, ", ".join(entries) or "(空)"))
        if probes.get(wanted) != 200:
            raise ValueError("插件 %s 没有网页入口（ui/%s.cgi 返回 %s），借用不了。可选: %s"
                             % (wanted, wanted, probes.get(wanted, "无响应"),
                                ", ".join(usable(entries, probes)) or "(无)"))
        return wanted
    candidates = usable(entries, probes)
    if not candidates:
        raise ValueError("插件目录里没有带网页入口的第三方插件，无处借用入口。"
                         "请先在应用商店安装迅雷或百度网盘这类插件")
    for name in PREFERRED:
        if name in candidates:
            return name
    return sorted(candidates)[0]
