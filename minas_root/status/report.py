"""s07_02_report — 把采集结果变成「结论 + 检查项」，并与上一次的基线做对比。

判定只有五档：RISK（暴露面）、WARN（需要处理）、INFO（现状）、OK（正常）、SKIP（没通道，未检查）。
所有结论都必须能指回一条命令或一个接口，不做推测。
"""
import json
import re

RISK, WARN, INFO, OK, SKIP = "RISK", "WARN", "INFO", "OK", "SKIP"

ROOT_ONLY = {"ssh_22", "root_home", "failed_units", "disk", "ports_risk", "socat"}
VOLATILE = {"UPTIME", "MEM", "DISK", "writable", "SOCAT"}   # 每次都会变，不进 diff


def _add(checks, level, cid, title, detail=""):
    checks.append({"level": level, "id": cid, "title": title, "detail": detail})


def _as_int(value, default=0):
    """采集来的计数字段安全转整数：取首个整数片段，没有或解析失败返回 default。

    远端 ``grep -c ... || echo 0`` 在文件缺失时会同时产出两行（``0 0``），直接 int()
    会抛 ValueError 打断整份报告；这里只取第一个整数，兜底不崩。
    """
    if isinstance(value, int):
        return value
    match = re.search(r"-?\d+", str(value if value is not None else ""))
    if not match:
        return default
    try:
        return int(match.group(0))
    except ValueError:
        return default


def _disk_usage(disk):
    """df 行（`|` 分隔）→ [(挂载点, 使用率)]，解析不了就返回空。"""
    result = []
    for line in (disk or "").split(";"):
        parts = [part for part in line.split("|") if part]
        if len(parts) >= 6 and parts[4].endswith("%"):
            try:
                result.append((parts[5], int(parts[4].rstrip("%"))))
            except ValueError:
                continue
    return result


def _ports(ports):
    """`0.0.0.0:9302 ::443 127.0.0.1:5000` → [(地址, 端口)]。"""
    result = []
    for item in (ports or "").split():
        if ":" not in item:
            continue
        host, _, port = item.rpartition(":")
        if port.isdigit():
            result.append((host, int(port)))
    return result


def build(facts):
    """返回 {'checks': [...], 'verdict': str, 'identity': {...}}。"""
    checks = []
    root = facts.get("root")
    webdav = facts.get("webdav") or {}
    api = facts.get("api") or {}
    identity = facts.get("identity") or {}

    if root is None:
        for cid, title in ((("socat"), "2323 的 root shell"),
                           ("ssh_22", "22 端口 SSH"),
                           ("root_home", "root 的 home/shell"),
                           ("failed_units", "失败的 systemd 单元"),
                           ("disk", "磁盘占用"),
                           ("ports_risk", "服务监听面")):
            _add(checks, SKIP, cid, title, "未检查：需要 root 通道（2323 或 22）")
    else:
        ports = _ports(root.get("PORTS"))
        keys = _as_int(root.get("AK_DROPBEAR")) + _as_int(root.get("AK_HOME"))
        if ports:
            shell_open = any(port == 2323 for _host, port in ports)
            _add(checks, RISK if shell_open else OK, "socat",
                 "2323 上有无鉴权的 root shell" if shell_open else "2323 上没有 root shell",
                 "连上即 root，重启消失；socat 进程 %s 个（fork 会按连接临时多出子进程）"
                 % root.get("SOCAT", "?") if shell_open else "本次开机内没有 socat 在监听")

            ssh_open = any(port == 22 for _host, port in ports)
            _add(checks, WARN if ssh_open and keys else (INFO if ssh_open else OK), "ssh_22",
                 "22 端口 SSH" + ("，且存在 %d 条授权公钥" % keys if keys else ""),
                 "监听：%s；公钥：/etc/dropbear %s 条、root home %s 条"
                 % ("是" if ssh_open else "否", root.get("AK_DROPBEAR", "?"), root.get("AK_HOME", "?")))
        else:
            # 未取得 ss 监听列表时不能把「没采到」当成「没有监听」：
            # 2323 通道既然已连通拿到 root 数据，就必须判 RISK
            shell_open = bool(root.get("alive"))
            if shell_open:
                _add(checks, RISK, "socat", "2323 上有无鉴权的 root shell",
                     "2323 已连通（未取得 ss 监听列表）；socat 进程 %s 个"
                     "（fork 会按连接临时多出子进程）" % root.get("SOCAT", "?"))
            else:
                _add(checks, SKIP, "socat", "2323 的 root shell",
                     "未取得 ss 监听列表，无法确认 2323 是否在监听；socat 进程 %s 个"
                     % root.get("SOCAT", "?"))
            _add(checks, WARN if keys else SKIP, "ssh_22",
                 "22 端口 SSH（未取得监听状态）"
                 + ("，且存在 %d 条授权公钥" % keys if keys else ""),
                 "监听：未取得；公钥：/etc/dropbear %s 条、root home %s 条"
                 % (root.get("AK_DROPBEAR", "?"), root.get("AK_HOME", "?")))

        home = root.get("ROOTHOME") or "?"
        _add(checks, WARN if home != "/root" else OK, "root_home",
             "root 的 home 是 %s" % home,
             "shell=%s；home 被改过会写进 overlay 上层，重启仍在"
             % root.get("ROOTSHELL", "?"))

        failed = _as_int(root.get("FAILED"))
        _add(checks, WARN if failed else OK, "failed_units",
             "%d 个 systemd 单元处于失败状态" % failed,
             "%s；首次运行无法判断是否出厂即如此，基线对比可看出是否新增"
             % (root.get("FAILEDNAMES") or "未取得单元名"))

        usage = _disk_usage(root.get("DISK"))
        hot = [(mount, pct) for mount, pct in usage if pct >= 90]
        _add(checks, WARN if hot else OK, "disk",
             "磁盘紧张：%s" % ", ".join("%s %d%%" % item for item in hot) if hot
             else "磁盘占用正常",
             "; ".join("%s %d%%" % item for item in usage) or "未取得 df 输出")

        if ports:
            exposed = [(addr, port) for addr, port in ports
                       if port in (9301, 9302) and not addr.startswith("127.")]
            _add(checks, RISK if exposed else OK, "ports_risk",
                 "dockerctl/sysmon 后端对外暴露且无鉴权" if exposed
                 else "内置插件后端没有对外暴露",
                 "对外：%s" % ", ".join("%s:%d" % item for item in exposed) if exposed
                 else "9301/9302 仅本机或未运行")
        else:
            _add(checks, SKIP, "ports_risk", "服务监听面", "未取得 ss 监听列表")

    writable = webdav.get("writable")
    if writable is True:
        _add(checks, RISK, "pluginsrc_writable",
             "插件目录对账号可写", "任何持有该账号凭据的人都能借它提权（这是一键 root 的前提）")
    elif writable is False:
        _add(checks, OK, "pluginsrc_writable", "插件目录对账号不可写",
             "一键 root 的 s05 会在这台设备上停下（403）")
    else:
        _add(checks, SKIP, "pluginsrc_writable", "插件目录可写性",
             "未探测：默认不写设备，加 --probe-write 可测（会建一个空目录再删掉）")

    backups = webdav.get("leftover_backups") or []
    _add(checks, WARN if backups else OK, "leftover_backups",
         "plugintmp 里有 %d 个备份残留" % len(backups) if backups else "没有备份残留",
         ", ".join(backups[:3]))

    _add(checks, WARN if webdav.get("staging_present") else OK, "staging",
         "暂存目录 data/minas-root 还在" if webdav.get("staging_present") else "没有暂存残留",
         "用 --restore 或 --stage-only 收尾" if webdav.get("staging_present") else "")

    probes = webdav.get("src_probes") or {}
    reachable = [name for name, code in probes.items() if code == 200]
    entries = webdav.get("src_entries") or []
    _add(checks, INFO, "plugins",
         "插件源码目录 %d 个插件，%d 个入口可执行" % (len(entries), len(reachable)),
         "插件：%s；入口 200：%s；存储池 plugin 目录：%s"
         % (", ".join(entries) or "(空)", ", ".join(reachable) or "(无)",
            ", ".join(webdav.get("plugins") or []) or "(空)"))

    _add(checks, INFO, "version", "固件 %s" % (api.get("version") or "未取得"),
         "电源=%s；已安装应用=%s；接口错误=%d"
         % (api.get("power") or "?", api.get("apps_installed"), len(api.get("errors") or [])))

    risks = [check for check in checks if check["level"] == RISK]
    warns = [check for check in checks if check["level"] == WARN]
    verdict = ("有 %d 项风险需要处理" % len(risks) if risks
               else "%d 项需要留意" % len(warns) if warns else "未发现异常")
    return {"checks": checks, "verdict": verdict, "identity": identity,
            "channels": {"root": root is not None}}


def render(report):
    """报告 → 终端文本行（分四段，每行带等级标签）。"""
    identity = report["identity"]
    lines = [
        "身份与连接",
        "  uid=%s  did=%s…  主机=%s" % (identity.get("uid", "?"),
                                     str(identity.get("did", ""))[:8],
                                     identity.get("host", "?")),
        "  服务器名=%s  WebDAV=%s" % (identity.get("server_name", "?"),
                                    identity.get("webdav_user", "?")),
        "  通道：API=有  WebDAV=有  root shell=%s"
        % ("有" if report["channels"]["root"] else "无（相关项标注为未检查）"),
        "",
    ]
    grouped = {"提权面": ("socat", "ssh_22", "root_home", "pluginsrc_writable"),
               "系统": ("disk", "failed_units", "ports_risk"),
               "插件与数据": ("plugins", "leftover_backups", "staging", "version")}
    for title, ids in grouped.items():
        lines.append(title)
        for check in report["checks"]:
            if check["id"] in ids:
                detail = ("  " + check["detail"]) if check["detail"] else ""
                lines.append("  [%s] %s%s" % (check["level"], check["title"], detail))
        lines.append("")
    lines.append("判定：%s" % report["verdict"])
    return lines


def flatten(facts, prefix=""):
    """嵌套 dict → {'a.b': 值}，列表按逗号拼；跳过硬编码的易变字段。"""
    flat = {}
    for key, value in (facts or {}).items():
        if key in VOLATILE:
            continue
        path = "%s.%s" % (prefix, key) if prefix else key
        if isinstance(value, dict):
            flat.update(flatten(value, path))
        elif isinstance(value, list):
            flat[path] = ", ".join(str(item) for item in value)
        else:
            flat[path] = value
    return flat


def diff(previous, current):
    """与基线比较：返回 ['字段：旧 → 新', ...]，最多 12 条。"""
    # 基线落盘时已脱敏，现值也按同样规则脱敏后再比，否则 identity 永远算「变化」
    before, after = flatten(previous), flatten(public(current))
    changes = []
    for key in sorted(set(before) | set(after)):
        if before.get(key) != after.get(key):
            changes.append("%s：%s → %s" % (key, before.get(key, "(无)"), after.get(key, "(无)")))
    return changes[:12]


def public(facts):
    """落盘用的脱敏副本：主机与设备名不写进文件。"""
    import copy

    masked = copy.deepcopy(facts)
    identity = masked.get("identity") or {}
    server_name = str(identity.get("server_name") or "")
    parts = server_name.split(".")
    if len(parts) == 4:
        identity["server_name"] = "%s.….….%s" % (parts[0], parts[3])
    if identity.get("host"):
        host = str(identity["host"])
        identity["host"] = host.rsplit(".", 1)[0] + ".…" if "." in host else host[:6] + "…"
    if identity.get("did"):
        identity["did"] = str(identity["did"])[:8]
    return masked


def save(path, facts):
    """写基线（脱敏后），目录不存在时创建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(public(facts), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load(path):
    """读基线；不存在或坏掉时返回 None（当作第一次运行）。"""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
