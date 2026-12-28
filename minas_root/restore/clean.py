"""s06_02_clean — 移除本工具留下的持久化痕迹（公钥行 + 被改过的 root home）。

为什么要单独一步：payload 把公钥写进 `/etc/dropbear/authorized_keys` 与 root 的
`~/.ssh/authorized_keys`，这两处都在 `/etc`、`/home` 的 overlay 上层，重启不消失。
「跑完自动还原」还原的是插件目录，不包括这把钥匙，所以要有一步把它真的删掉。

执行走 socat 的 root shell（2323）：它只在本机当前会话里存在，正好用来收尾。
"""
import re
import shlex

HOME_FALLBACK = "/home/rootx"


def key_line(pubkey):
    """与 payload 写进文件的那一行完全一致（类型 + base64，去掉注释）。"""
    fields = pubkey.split()
    if len(fields) < 2:
        raise ValueError("公钥格式不对")
    return " ".join(fields[:2])


def commands(pubkey, home=HOME_FALLBACK):
    """删两处公钥行，并把 root 的 home 改回 /root（只在确实被改过时才匹配）。"""
    key = shlex.quote(key_line(pubkey))
    strip = ("grep -vF -- %s %s > /tmp/ak.$$ 2>/dev/null; cat /tmp/ak.$$ > %s 2>/dev/null; "
             "rm -f /tmp/ak.$$; chmod 600 %s")
    return [
        strip % (key, "/etc/dropbear/authorized_keys", "/etc/dropbear/authorized_keys",
                 "/etc/dropbear/authorized_keys"),
        strip % (key, home + "/.ssh/authorized_keys", home + "/.ssh/authorized_keys",
                 home + "/.ssh/authorized_keys"),
        "sed -i -E 's#^(root:[^:]*:0:0:[^:]*:)%s:#\\1/root:#' /etc/passwd" % home,
    ]


def verify_commands(pubkey, home=HOME_FALLBACK):
    """带标记的检查命令：输出里 `__AK1__=0` 这种形式，便于稳定解析。"""
    key = shlex.quote(key_line(pubkey))
    return [
        "echo __AK1__=$(grep -F -- %s /etc/dropbear/authorized_keys 2>/dev/null | wc -l)" % key,
        "echo __AK2__=$(grep -F -- %s %s/.ssh/authorized_keys 2>/dev/null | wc -l)" % (key, home),
        "echo __ROOTHOME__=$(getent passwd root | cut -d: -f6)",
    ]


def parse(output):
    """从带标记的输出里取 {AK1, AK2, ROOTHOME}；取不到的键不出现。"""
    return {name: value for name, value in re.findall(r"__(AK1|AK2|ROOTHOME)__=(\S*)", output)}


def clean_ok(fields):
    """收尾是否干净：两处公钥都是 0 行，root home 回到 /root。"""
    return (fields.get("AK1") == "0" and fields.get("AK2") == "0"
            and fields.get("ROOTHOME") == "/root")
