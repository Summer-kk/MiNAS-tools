"""s07_01_collect — 只读采集：能拿到什么就采什么，拿不到的显式记为 None。

三条通道各管一段：
    LuCI API（mTLS）     版本、电源、应用清单
    WebDAV（账号）       插件目录条目、入口可达性、残留备份、暂存目录、（可选）可写性
    裸 root shell（2323） 系统状态、监听端口、root 的 home/shell、公钥与 socat
"""
from minas_root.transport import api as c02_03_api, dav
from minas_root.shell import raw as c04_01_raw
from minas_root.preflight import pool_scan as s03_01_pool_scan, fingerprint as s03_03_fingerprint
from minas_root import stage as s04_01_stage
from minas_root.swap import swap as s05_01_swap

PLUGIN_API = "plugincenter/get_app_list"

ROOT_COMMANDS = [
    "echo __UNAME__=$(uname -sr)",
    "echo __UPTIME__=$(uptime | sed 's/^ *//')",
    "echo __DISK__=$(df -h /data /nas/pool0 2>/dev/null | tail -n +2 | tr -s ' ' '|' | tr '\\n' ';')",
    "echo __MEM__=$(free -m | awk '/Mem:/{print $3\"/\"$2\"MB\"}')",
    "echo __FAILED__=$(systemctl --failed --no-legend 2>/dev/null | wc -l)",
    "echo __FAILEDNAMES__=$(systemctl --failed --plain --no-legend 2>/dev/null | awk '{print $1}' "
    "| tr '\\n' ' ')",
    # 设备上的精简 PATH 可能不含 /usr/sbin:/sbin，补上前缀确保能找到 ss
    "echo __PORTS__=$(PATH=/usr/sbin:/sbin:$PATH ss -ltn 2>/dev/null "
    "| awk 'NR>1{print $4}' | tr '\\n' ' ')",
    "echo __ROOTHOME__=$(getent passwd root | cut -d: -f6)",
    "echo __ROOTSHELL__=$(getent passwd root | cut -d: -f7)",
    "echo __AK_DROPBEAR__=$(grep -F 'ssh-' /etc/dropbear/authorized_keys 2>/dev/null | wc -l)",
    "echo __AK_HOME__=$(grep -F 'ssh-' \"$(getent passwd root | cut -d: -f6)/.ssh/authorized_keys\" "
    "2>/dev/null | wc -l)",
    "echo __SOCAT__=$(pgrep -f 'TCP-LISTEN:' 2>/dev/null | wc -l)",
    "echo __DOCKER__=$(command -v docker 2>/dev/null || echo none)",
]


def _safe(call, *args, **kwargs):
    """单个探测失败不能影响整份报告：返回 (值, 错误)。"""
    try:
        return call(*args, **kwargs), None
    except (OSError, ValueError) as exc:
        return None, str(exc)[:120]


def api_facts(context, host, server_name):
    """LuCI 侧的只读事实，每个接口单独容错。"""
    errors = []
    version, err = _safe(c02_03_api.post_json, context, host, "system/get_system_version", {},
                         server_name=server_name)
    errors += [err] if err else []
    power, err = _safe(c02_03_api.post_json, context, host, "system/get_power_status", {},
                       server_name=server_name)
    errors += [err] if err else []
    apps, err = _safe(c02_03_api.post_json, context, host, PLUGIN_API, {"widget_only": False},
                      server_name=server_name)
    errors += [err] if err else []
    installed = [app for app in (((apps or {}).get("data") or {}).get("app") or [])
                 if app.get("installed")]
    return {
        "version": ((version or {}).get("data") or {}).get("version"),
        "power": ((power or {}).get("data") or {}).get("power"),
        "apps_installed": len(installed),
        "errors": errors,
    }


def webdav_facts(context, host, auth, pool, server_name, probe_write=False):
    """插件目录与暂存目录的现状；可写性要一次试探性建目录，默认不做。"""
    facts = {"pool": pool, "plugins": [], "src_entries": [], "src_probes": {},
             "leftover_backups": [], "staging_present": False, "writable": None, "errors": []}
    try:
        facts["plugins"] = s03_01_pool_scan.scan(context, host, auth, pool, server_name)["names"]
        facts["src_entries"] = s03_01_pool_scan.src_entries(context, host, auth, pool, server_name)
    except OSError as exc:
        facts["errors"].append(str(exc)[:120])
    if facts["src_entries"]:
        try:
            facts["src_probes"] = s03_03_fingerprint.probe(context, host, auth, pool,
                                                           facts["src_entries"],
                                                           server_name=server_name)
        except OSError as exc:
            facts["errors"].append(str(exc)[:120])
    try:
        facts["leftover_backups"] = s05_01_swap.backups(context, host, auth, pool, server_name)
    except OSError:
        pass
    try:
        code, _body = dav.request(context, host, auth, "PROPFIND",
                                  s04_01_stage.base_url(pool) + "/", {"Depth": "1"},
                                  server_name=server_name)
        facts["staging_present"] = code == 207
    except OSError:
        pass
    if probe_write:
        facts["writable"], _code = s05_01_swap.probe_writable(context, host, auth, pool,
                                                              server_name=server_name)
    return facts


def root_facts(host, port, shell_timeout=4):
    """裸 shell 可用时返回系统事实，连不上返回 None（调用方据此标注「未检查」）。"""
    try:
        text = c04_01_raw.run(host, port, ROOT_COMMANDS, timeout=shell_timeout)
    except OSError:
        return None
    facts = c04_01_raw.markers(text)
    facts["alive"] = bool(facts.get("UNAME"))
    return facts


def collect(context, host, auth, identity, pool, shell_port=2323, server_name=None,
            probe_write=False):
    """汇总三条通道。identity = {'uid', 'did', 'server_name', 'webdav_user', 'host'}。"""
    return {
        "identity": identity,
        "api": api_facts(context, host, server_name),
        "webdav": webdav_facts(context, host, auth, pool, server_name, probe_write),
        "root": root_facts(host, shell_port),
    }
