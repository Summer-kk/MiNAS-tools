"""s08_01_keep — Home Assistant 挂载修复与 App 入口/图标双保活。

业务目标：
1. 设备重启后 `docker.service` 可能早于 `nas-<pool>.mount`，导致 `homeassistant`
   容器的 `/config` 错挂在 tmpfs 空目录；巡检时发现即重启容器恢复挂载。
2. 小米插件服务会按云端清单同步 `/data/plugin/u<uid>.list`，清除非白名单的
   `homeassistant` 入口/软链接；巡检时缺什么补什么，存在时不写盘。

本模块只负责「渲染资产、生成部署/卸载/核验命令、解析核验结果」，不直接连设备。
所有设备操作经 2323 root shell，由 `main.run_ha_keep` 执行；参数一律动态传入并
严格校验，源码与单测不写真实 UID、内网 IP 或本机路径。
"""
import base64
import re

KEEP_DIR = "/data/ha-keep"
SERVICE_NAME = "ha-keep.service"
TIMER_NAME = "ha-keep.timer"
DEFAULT_HA_PORT = 8123
CHUNK_SIZE = 200

_UID_RE = re.compile(r"[0-9]{1,20}\Z")
_HOST_RE = re.compile(r"[A-Za-z0-9._:-]{1,64}\Z")
_POOL_RE = re.compile(r"[A-Za-z0-9_]{1,16}\Z")
_STATUS_RE = re.compile(r"__(HA_[A-Z_]+)__=([^\r\n]*)")


def _valid_uid(uid):
    if isinstance(uid, int) and not isinstance(uid, bool):
        uid = str(uid)
    if not isinstance(uid, str) or not _UID_RE.fullmatch(uid):
        raise ValueError("uid 必须是 1~20 位纯数字")
    return uid


def _valid_host(host):
    if not isinstance(host, str) or not _HOST_RE.fullmatch(host):
        raise ValueError("host 只允许字母、数字、点、下划线、冒号与短横，长度 1~64")
    return host


def _valid_pool(pool):
    if not isinstance(pool, str) or not _POOL_RE.fullmatch(pool):
        raise ValueError("pool 只允许字母、数字与下划线，长度 1~16")
    return pool


def _valid_port(ha_port):
    if (isinstance(ha_port, bool) or not isinstance(ha_port, int)
            or not 1 <= ha_port <= 65535):
        raise ValueError("ha_port 必须是 1~65535 的整数")
    return ha_port


_INDEX_HTML = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Home Assistant</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; }
  body {
    display: flex; align-items: center; justify-content: center;
    min-height: 100vh; padding: 24px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
                 "Microsoft YaHei", sans-serif;
    background: radial-gradient(circle at 50% 0%, #1b2a4a 0%, #0b1220 55%, #070b14 100%);
    color: #e8eefc;
  }
  .card {
    width: min(400px, 100%); padding: 36px 32px 28px; text-align: center;
    border-radius: 24px; border: 1px solid rgba(126, 165, 255, .18);
    background: linear-gradient(160deg, rgba(28, 44, 78, .92), rgba(12, 19, 34, .96));
    box-shadow: 0 24px 70px rgba(0, 0, 0, .55), inset 0 1px 0 rgba(255, 255, 255, .06);
  }
  .icon {
    width: 72px; height: 72px; margin-bottom: 18px; border-radius: 20px;
    box-shadow: 0 10px 30px rgba(56, 132, 255, .35);
  }
  h1 { margin: 0 0 6px; font-size: 22px; font-weight: 600; letter-spacing: .2px; }
  .subtitle { margin: 0 0 26px; font-size: 13px; color: #8fa3c8; }
  .open {
    display: inline-flex; align-items: center; justify-content: center;
    width: 100%; padding: 13px 18px; border-radius: 12px;
    font-size: 15px; font-weight: 600; color: #fff; text-decoration: none;
    background: linear-gradient(135deg, #2f7df6, #5aa2ff);
    box-shadow: 0 10px 26px rgba(47, 125, 246, .32);
  }
  .open:hover { filter: brightness(1.08); }
  .status {
    display: flex; align-items: center; justify-content: center; gap: 8px;
    margin-top: 26px; padding-top: 18px; border-top: 1px solid rgba(126, 165, 255, .14);
    font-size: 12px; color: #9db0d4; line-height: 1.7; flex-wrap: wrap;
  }
  .dot { width: 8px; height: 8px; border-radius: 50%; flex: 0 0 auto; }
  .dot.green { background: #34d399; box-shadow: 0 0 10px rgba(52, 211, 153, .7); }
  .dot.yellow { background: #fbbf24; box-shadow: 0 0 10px rgba(251, 191, 36, .65); }
  .hint { margin-top: 14px; font-size: 11px; color: #6f83a8; }
</style>
</head>
<body>
  <main class="card">
    <img class="icon" src="/plugin/icon/homeassistant.icon" alt="Home Assistant">
    <h1>Home Assistant</h1>
    <p class="subtitle">智能家居控制中心</p>
    <a class="open" href="http://__HOST__:__HA_PORT__/" target="_blank" rel="noopener">打开 Home Assistant</a>
    <div id="ha-status">__STATUS_HTML__</div>
    <p class="hint">保活守护会自动修复挂载与 App 入口</p>
  </main>
</body>
</html>
'''

_CGI = r'''#!/usr/bin/env python3
"""Home Assistant 启动卡片 CGI：读 index.html 与 status.json，动态渲染保活状态。"""
import html
import json
import os
import sys

KEEP_DIR = "/data/ha-keep"
INDEX_PATH = os.path.join(KEEP_DIR, "index.html")
STATUS_PATH = os.path.join(KEEP_DIR, "status.json")


def status_html():
    try:
        with open(STATUS_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        return ('<div class="status"><span class="dot yellow"></span>'
                '保活守护尚未完成首次巡检</div>')
    ok = bool(data.get("ok"))
    color = "green" if ok else "yellow"
    title = "保活守护正常" if ok else "保活守护发现待处理项"
    pieces = []
    if data.get("time"):
        pieces.append("最近巡检 %s" % data["time"])
    if data.get("mount"):
        pieces.append("容器 /config 挂载 %s" % data["mount"])
    if data.get("restarted"):
        pieces.append("已自动重启 Home Assistant")
    if data.get("list"):
        pieces.append("App 清单 %s" % data["list"])
    errors = data.get("errors") or []
    if errors:
        pieces.append("问题：%s" % "；".join(str(item) for item in errors[:3]))
    detail = "；".join(pieces)
    text = title + ("：" + detail if detail else "")
    return '<div class="status"><span class="dot %s"></span>%s</div>' % (
        color, html.escape(text))


def main():
    try:
        with open(INDEX_PATH, "r", encoding="utf-8") as handle:
            page = handle.read()
    except OSError:
        page = ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                '<title>Home Assistant</title></head><body>__STATUS_HTML__</body></html>')
    sys.stdout.write("Content-Type: text/html; charset=utf-8\r\n")
    sys.stdout.write("Cache-Control: no-store\r\n\r\n")
    sys.stdout.write(page.replace("__STATUS_HTML__", status_html()))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
'''

_ENSURE = r'''#!/usr/bin/env python3
"""ha-keep 巡检：修 Home Assistant 挂载，并自愈 App 入口与图标。

普通巡检：挂载修复 -> 拉取图标 -> 补齐入口/软链接/图标 -> 补回 u<uid>.list ->
原子写 status.json。`--uninstall` 只从 u<uid>.list 原子移除 homeassistant 键。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

KEEP_DIR = "/data/ha-keep"
UID = "__UID__"
HOST = "__HOST__"
POOL = "__POOL__"
HA_PORT = __HA_PORT__
CONTAINER = "homeassistant"
STATUS_PATH = os.path.join(KEEP_DIR, "status.json")
ICON_KEEP = os.path.join(KEEP_DIR, "homeassistant.icon")
ICON_URL = "http://127.0.0.1:%d/static/icons/favicon-192x192.png" % HA_PORT
ICON_ATTEMPTS = 6
ICON_RETRY_SECONDS = 3
# 开机事件触发时 FUSE 挂载可能晚于服务启动：短间隔等待 CONFIG_PATH 出现，最多 60 秒。
BOOT_WAIT_SECONDS = 60
BOOT_WAIT_INTERVAL = 3
# 小米 NAS 的 systemd 默认 PATH 不含 /data/docker，必须优先用设备绝对路径；
# 离线单测或其它环境没有该文件时回退 PATH 查找，保持原有替身可注入。
DOCKER_BIN = ("/data/docker/docker" if os.path.isfile("/data/docker/docker")
              else (shutil.which("docker") or "docker"))
CONFIG_PATH = "/nas/%s/u%s/ha-config/configuration.yaml" % (POOL, UID)
UI_DIR = "/home/u%s/plugin/homeassistant/src/ui" % UID
WWW_LINK = "/data/plugin/www/u%s/homeassistant" % UID
ICON_LINK = "/data/plugin/www/icon/homeassistant.icon"
LIST_PATH = "/data/plugin/u%s.list" % UID
RESOURCE = "http://%s:%d/" % (HOST, HA_PORT)
UI_FILES = ("index.html", "homeassistant.cgi")


def _atomic_write_bytes(path, data, mode):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ha-keep-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _atomic_write_json(path, data, mode=0o644):
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_bytes(path, text.encode("utf-8"), mode)


def _run(args, timeout=120):
    try:
        done = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return done.returncode, done.stdout.decode("utf-8", "replace").strip()


def config_mount_type():
    code, out = _run(
        [DOCKER_BIN, "inspect", "--format",
         '{{range .Mounts}}{{if eq .Destination "/config"}}{{.Type}}{{end}}{{end}}',
         CONTAINER], timeout=30)
    return out if code == 0 else None


def host_config_inode():
    st = os.stat(CONFIG_PATH)
    return "%d:%d" % (st.st_dev, st.st_ino)


def container_config_inode():
    code, out = _run(
        [DOCKER_BIN, "exec", CONTAINER, "stat", "-c", "%d:%i",
         "/config/configuration.yaml"], timeout=30)
    if code != 0:
        return None
    lines = out.strip().splitlines()
    return lines[0].strip() if lines else None


def wait_config():
    deadline = time.monotonic() + BOOT_WAIT_SECONDS
    while not os.path.isfile(CONFIG_PATH):
        if time.monotonic() >= deadline:
            return False
        time.sleep(BOOT_WAIT_INTERVAL)
    return True


def repair_mount():
    result = {"config": os.path.isfile(CONFIG_PATH), "mount": None,
              "restarted": False, "error": None}
    if not result["config"]:
        return result
    result["mount"] = config_mount_type()
    stale = result["mount"] == "tmpfs"
    # FUSE 未挂载前启动的容器，Mounts.Type 仍是 bind，但 /config 指向空目录或
    # tmpfs；比对宿主与容器内 configuration.yaml 的 dev:ino 识别这种错挂。
    if not stale and result["mount"] == "bind":
        try:
            host_inode = host_config_inode()
        except OSError as exc:
            result["error"] = "stat config: %s" % exc
            return result
        if container_config_inode() != host_inode:
            result["mount"] = "stale-bind"
            stale = True
    if stale:
        code, out = _run([DOCKER_BIN, "restart", CONTAINER], timeout=180)
        result["restarted"] = code == 0
        if code != 0:
            result["error"] = "restart: %s" % out
    return result


def ensure_icon():
    if os.path.isfile(ICON_KEEP) and os.path.getsize(ICON_KEEP) > 0:
        return "present", None
    last = None
    for attempt in range(ICON_ATTEMPTS):
        try:
            with urllib.request.urlopen(ICON_URL, timeout=15) as response:
                data = response.read()
            if not data:
                raise ValueError("empty response")
            _atomic_write_bytes(ICON_KEEP, data, 0o644)
            return "fetched", None
        except Exception as exc:
            last = exc
            if attempt + 1 < ICON_ATTEMPTS:
                time.sleep(ICON_RETRY_SECONDS)
    return "error", str(last)


def ensure_entry():
    errors = []
    files = 0
    os.makedirs(UI_DIR, exist_ok=True)
    for name in UI_FILES:
        source = os.path.join(KEEP_DIR, name)
        target = os.path.join(UI_DIR, name)
        if os.path.isfile(target):
            files += 1
            continue
        if not os.path.isfile(source):
            errors.append("missing asset: %s" % source)
            continue
        with open(source, "rb") as handle:
            data = handle.read()
        _atomic_write_bytes(target, data, 0o755 if name.endswith(".cgi") else 0o644)
        files += 1
    link_ok = False
    try:
        if os.path.islink(WWW_LINK) and os.readlink(WWW_LINK) == UI_DIR:
            link_ok = True
        else:
            os.makedirs(os.path.dirname(WWW_LINK), exist_ok=True)
            if os.path.lexists(WWW_LINK):
                if os.path.isdir(WWW_LINK) and not os.path.islink(WWW_LINK):
                    shutil.rmtree(WWW_LINK)
                else:
                    os.unlink(WWW_LINK)
            os.symlink(UI_DIR, WWW_LINK)
            link_ok = True
    except OSError as exc:
        errors.append("link: %s" % exc)
    icon_ok = False
    if os.path.isfile(ICON_LINK) and os.path.getsize(ICON_LINK) > 0:
        icon_ok = True
    elif os.path.isfile(ICON_KEEP) and os.path.getsize(ICON_KEEP) > 0:
        try:
            os.makedirs(os.path.dirname(ICON_LINK), exist_ok=True)
            with open(ICON_KEEP, "rb") as handle:
                data = handle.read()
            _atomic_write_bytes(ICON_LINK, data, 0o644)
            icon_ok = True
        except OSError as exc:
            errors.append("icon: %s" % exc)
    else:
        errors.append("icon source missing")
    return {"files": files, "link": link_ok, "icon": icon_ok, "errors": errors}


def list_entry():
    return {
        "name": "Home Assistant",
        "version": "1.0.0",
        "icon": "/plugin/icon/homeassistant.icon",
        "frontend": {"url": "/index.html"},
        "resource": RESOURCE,
        "permission": ["admin"],
        "autograde": False,
        "progress": "100",
        "timestamp": int(time.time()),
    }


def _load_list():
    if not os.path.isfile(LIST_PATH):
        return {}
    with open(LIST_PATH, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("list is not a JSON object")
    return data


def ensure_list():
    data = _load_list()
    if "homeassistant" in data:
        return "present"
    data["homeassistant"] = list_entry()
    _atomic_write_json(LIST_PATH, data)
    return "added"


def uninstall():
    if not os.path.isfile(LIST_PATH):
        return "absent"
    data = _load_list()
    if "homeassistant" not in data:
        return "absent"
    data.pop("homeassistant")
    _atomic_write_json(LIST_PATH, data)
    return "removed"


def patrol():
    errors = []
    result = repair_mount()
    if result.get("error"):
        errors.append(result["error"])
    icon_state, icon_error = ensure_icon()
    if icon_error:
        errors.append("icon fetch: %s" % icon_error)
    entry = ensure_entry()
    errors.extend(entry["errors"])
    try:
        list_state = ensure_list()
    except (OSError, ValueError) as exc:
        list_state = "error"
        errors.append("list: %s" % exc)
    status = {
        "ok": not errors,
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "mount": result.get("mount"),
        "restarted": bool(result.get("restarted")),
        "icon": icon_state if icon_error or icon_state != "present" else "present",
        "files": entry["files"],
        "link": bool(entry["link"]),
        "list": list_state,
        "errors": errors,
    }
    _atomic_write_json(STATUS_PATH, status, 0o644)
    print("HA-KEEP ok=%s mount=%s restarted=%s icon=%s files=%d link=%s list=%s errors=%s"
          % (status["ok"], status["mount"], status["restarted"], status["icon"],
             status["files"], status["link"], status["list"], len(errors)), flush=True)
    for message in errors:
        print("HA-KEEP error: %s" % message, flush=True)
    return 0 if not errors else 1


def main(argv):
    if "--uninstall" in argv:
        try:
            print("HA-KEEP uninstall list=%s" % uninstall(), flush=True)
            return 0
        except (OSError, ValueError) as exc:
            print("HA-KEEP uninstall error: %s" % exc, file=sys.stderr, flush=True)
            return 1
    if "--boot" in argv and not os.path.isfile(CONFIG_PATH):
        wait_config()
    return patrol()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''

_SERVICE = r'''[Unit]
Description=Home Assistant mount and App entry keepalive
After=local-fs.target docker.service nas-__POOL__.mount

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /data/ha-keep/ensure.py --boot
TimeoutStartSec=180

[Install]
WantedBy=multi-user.target nas-__POOL__.mount
'''

_TIMER = r'''[Unit]
Description=Run Home Assistant keepalive patrol at boot and every 5 minutes

[Timer]
OnBootSec=45s
OnUnitActiveSec=5min
AccuracySec=30s
Unit=ha-keep.service

[Install]
WantedBy=timers.target
'''


def render_assets(uid, host, pool="pool0", ha_port=DEFAULT_HA_PORT):
    """渲染五份设备端资产：index.html / homeassistant.cgi / ensure.py / service / timer。"""
    uid = _valid_uid(uid)
    host = _valid_host(host)
    pool = _valid_pool(pool)
    ha_port = _valid_port(ha_port)
    values = (("__UID__", uid), ("__HOST__", host), ("__POOL__", pool),
              ("__HA_PORT__", str(ha_port)))

    def fill(text):
        for key, value in values:
            text = text.replace(key, value)
        return text

    return {
        "index.html": fill(_INDEX_HTML),
        "homeassistant.cgi": fill(_CGI),
        "ensure.py": fill(_ENSURE),
        "ha-keep.service": fill(_SERVICE),
        "ha-keep.timer": fill(_TIMER),
    }


def _write_file_commands(path, content):
    """按 200 字符分块写 /tmp/hakeep.b64，再解码到目标路径（防 PTY 4KB 截断）。"""
    payload = base64.b64encode(content.encode("utf-8")).decode("ascii")
    commands = ["printf '' > /tmp/hakeep.b64"]
    for start in range(0, len(payload), CHUNK_SIZE):
        chunk = payload[start:start + CHUNK_SIZE]
        commands.append("printf '%%s' '%s' >> /tmp/hakeep.b64" % chunk)
    commands.append("printf '\\n' >> /tmp/hakeep.b64")
    commands.append("base64 -d /tmp/hakeep.b64 > %s" % path)
    return commands


def install_commands(uid, host, pool="pool0", ha_port=DEFAULT_HA_PORT):
    """生成部署/更新 HA 保活的 2323 shell 命令序列。"""
    assets = render_assets(uid, host, pool, ha_port)
    uid = _valid_uid(uid)
    ui_dir = "/home/u%s/plugin/homeassistant/src/ui" % uid
    targets = (
        ("index.html", "/data/ha-keep/index.html", "644"),
        ("homeassistant.cgi", "/data/ha-keep/homeassistant.cgi", "755"),
        ("ensure.py", "/data/ha-keep/ensure.py", "755"),
        (SERVICE_NAME, "/data/ha-keep/" + SERVICE_NAME, "644"),
        (TIMER_NAME, "/data/ha-keep/" + TIMER_NAME, "644"),
    )
    commands = ["mkdir -p %s %s" % (KEEP_DIR, ui_dir)]
    for name, path, mode in targets:
        commands += _write_file_commands(path, assets[name])
        commands.append("chmod %s %s" % (mode, path))
    commands += [
        "cp /data/ha-keep/index.html %s/index.html" % ui_dir,
        "cp /data/ha-keep/homeassistant.cgi %s/homeassistant.cgi" % ui_dir,
        "chmod 644 %s/index.html" % ui_dir,
        "chmod 755 %s/homeassistant.cgi" % ui_dir,
        "ln -sfn %s /data/plugin/www/u%s/homeassistant" % (ui_dir, uid),
    ]
    for unit in (SERVICE_NAME, TIMER_NAME):
        commands += [
            "cp /data/ha-keep/%s /etc/systemd/system/%s" % (unit, unit),
            "chmod 644 /etc/systemd/system/%s" % unit,
        ]
    commands += [
        "rm -f /tmp/hakeep.b64",
        "systemctl daemon-reload",
        "systemctl enable --now %s" % TIMER_NAME,
        "systemctl enable %s" % SERVICE_NAME,
        "systemctl start %s" % SERVICE_NAME,
    ]
    return commands


def uninstall_commands(uid):
    """生成彻底卸载 HA 保活的 2323 shell 命令序列（只删本工具自己的路径）。"""
    uid = _valid_uid(uid)
    return [
        "/usr/bin/python3 /data/ha-keep/ensure.py --uninstall 2>/dev/null || true",
        "systemctl disable --now %s %s 2>/dev/null || true" % (TIMER_NAME, SERVICE_NAME),
        "rm -rf /etc/systemd/system/ha-keep.*",
        "rm -rf /data/ha-keep",
        "rm -rf /home/u%s/plugin/homeassistant" % uid,
        "rm -rf /data/plugin/www/u%s/homeassistant" % uid,
        "rm -rf /data/plugin/www/icon/homeassistant.icon",
        "systemctl daemon-reload",
    ]


def verify_commands(uid=None):
    """生成核验命令；不传 uid 时用 u* 通配，便于通用检查。"""
    if uid is None:
        home_ui = "/home/u*/plugin/homeassistant/src/ui"
        link = "/data/plugin/www/u*/homeassistant"
        list_path = "/data/plugin/u*.list"
    else:
        uid = _valid_uid(uid)
        home_ui = "/home/u%s/plugin/homeassistant/src/ui" % uid
        link = "/data/plugin/www/u%s/homeassistant" % uid
        list_path = "/data/plugin/u%s.list" % uid
    units = "/etc/systemd/system"
    keep = KEEP_DIR
    return [
        "echo __HA_TIMER__=$(systemctl is-active %s 2>/dev/null)" % TIMER_NAME,
        "echo __HA_SERVICE__=$(systemctl is-active %s 2>/dev/null)" % SERVICE_NAME,
        "echo __HA_FAILED__=$(systemctl is-failed %s 2>/dev/null)" % SERVICE_NAME,
        "echo __HA_UNITS__=$(ls %s/%s %s/%s 2>/dev/null | wc -l)"
        % (units, SERVICE_NAME, units, TIMER_NAME),
        "echo __HA_KEEP__=$(ls %s/index.html %s/homeassistant.cgi %s/ensure.py "
        "%s/%s %s/%s 2>/dev/null | wc -l)"
        % (keep, keep, keep, keep, SERVICE_NAME, keep, TIMER_NAME),
        "echo __HA_UI__=$(ls %s/index.html %s/homeassistant.cgi 2>/dev/null | wc -l)"
        % (home_ui, home_ui),
        "echo __HA_LINK__=$(ls -l %s 2>/dev/null | grep -c '^l')" % link,
        "echo __HA_ICON__=$([ -s /data/plugin/www/icon/homeassistant.icon ] "
        "&& echo 1 || echo 0)",
        "echo __HA_STATUS__=$([ -s %s/status.json ] && echo 1 || echo 0)" % keep,
        "echo __HA_STATUS_OK__=$(cat %s/status.json 2>/dev/null "
        "| grep -c '\"ok\": true')" % keep,
        "echo __HA_LIST__=$(cat %s 2>/dev/null | grep -c '\"homeassistant\"')" % list_path,
    ]


def parse_status(output):
    """从带标记的输出里取 {TIMER, SERVICE, FAILED, UNITS, KEEP, UI, LINK, ICON,
    LIST, STATUS, STATUS_OK}；同一标记取最后一次（tty 回显命令在前）。"""
    fields = {}
    for name, value in _STATUS_RE.findall(output or ""):
        fields[name[3:]] = value.strip()
    return fields


def install_ok(fields):
    """部署/更新是否到位：定时器启用、单元/资产/入口/图标/清单/状态齐全且健康。"""
    if not isinstance(fields, dict):
        return False
    return (fields.get("TIMER") == "active"
            and fields.get("SERVICE") != "failed"
            and fields.get("FAILED") != "failed"
            and fields.get("UNITS") == "2"
            and fields.get("KEEP") == "5"
            and fields.get("UI") == "2"
            and fields.get("LINK") == "1"
            and fields.get("ICON") == "1"
            and fields.get("LIST") == "1"
            and fields.get("STATUS") == "1"
            and fields.get("STATUS_OK") == "1")


def uninstall_ok(fields):
    """彻底卸载是否到位：定时器停止、单元/资产/入口/图标/状态/清单条目全部消失。"""
    if not isinstance(fields, dict):
        return False
    return (fields.get("TIMER") in ("inactive", "unknown", "")
            and fields.get("FAILED") != "failed"
            and fields.get("UNITS") == "0"
            and fields.get("KEEP") == "0"
            and fields.get("UI") == "0"
            and fields.get("LINK") == "0"
            and fields.get("ICON") == "0"
            and fields.get("STATUS") == "0"
            and fields.get("LIST") == "0")
