# 小米 NAS 安装 Docker 应用并接入 App 入口指南

> 适用设备：小米智能存储 RP05（`aarch64` / Yocto 定制 Linux，实测固件 `1.0.10.499`，内置 `Docker 20.10.17`）。
> 本文是一份**自包含、可直接照抄执行**的操作指南：覆盖「连接设备 → 只读体检 → 部署容器（Portainer CE / Dockge）→ 接入小米 App 入口与定时保活 → 验收 → 彻底卸载」。

---

## 一、设备环境特点与红线

1. **架构与系统**：`aarch64`（ARM64）嵌入式 Yocto Linux，无 `apt/yum`，系统根分区 `/` 只读满载（约 306 MB），**不要往宿主机装面板类软件**（如 1Panel），统一使用容器化部署。
2. **Docker 绝对路径**：默认 `PATH` 不含 Docker 目录，命令必须写 **`/data/docker/docker`**；Docker 根目录 `/data/docker_data`；Socket `/var/run/docker.sock`。
3. **Python 路径**：设备内置 `/usr/bin/python3`，保活脚本与 CGI 均依赖它。
4. **存储分区选择**：
   - `/data`：剩余空间约数 GB，仅放轻量配置与保活脚本（如 `/data/portainer`、`/data/dockge`、`/data/<app>-keep`）。
   - `/nas/pool0/...`：大容量数据盘，Compose stacks、影音、下载、图库等大体积数据**必须挂载到这里**。
5. **核心容器禁动**：`miot_central` 为小米 NAS 核心容器，**禁止停止、修改或删除**。
6. **插件对账机制**：小米插件服务会按云端清单同步 `/data/plugin/u<UID>.list`，可能清除非白名单条目/软链；因此源资产需独立存放在 `/data/<app>-keep/`，并由 `systemd timer` 定时巡检自愈。

---

## 二、步骤 1：连接设备与前置只读体检

### 1. 发现 NAS 地址并连接 2323 root shell

- **方式 A（交互终端）**：运行本工具 `--shell` 菜单进入交互 root shell。
- **方式 B（本机自动探测与脚本执行）**：从本机 `arp -a` 中筛选私有 IPv4，探测开放 `2323` 端口的设备（`2323` 为已开启的 socat 裸 root shell，无鉴权，连上即 root）。可用以下 Python 片段执行远端命令：

```python
import socket, time

def run_nas(host, cmd, port=2323, marker="__DONE__", timeout=60):
    s = socket.create_connection((host, port), timeout=10)
    s.settimeout(2)
    time.sleep(0.3)
    try:
        s.recv(4096)
    except Exception:
        pass
    s.sendall(f"{cmd}; echo {marker}=$?\n".encode("utf-8"))
    buf, deadline = [], time.time() + timeout
    while time.time() < deadline:
        try:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf.append(chunk.decode("utf-8", "replace"))
            lines = [ln.strip() for ln in "".join(buf).splitlines()]
            if any(ln.startswith(marker + "=") and not ln.endswith("$?") for ln in lines):
                break
        except socket.timeout:
            continue
    s.close()
    return "".join(buf)
```

### 2. 前置只读体检

```bash
# 1. 确认 Docker 版本与现有容器
/data/docker/docker --version
/data/docker/docker ps -a --format "{{.Names}} | {{.Image}} | {{.Status}} | {{.Ports}}"

# 2. 确认磁盘剩余空间
df -h / /data /nas/pool0

# 3. 通用端口冲突检查（将 <PORT1>|<PORT2> 替换为拟用端口；已知 127.0.0.1:9000 被本机占用）
PATH=/usr/sbin:/sbin:$PATH ss -ltn | grep -E ":(<PORT1>|<PORT2>)\b" || echo PORTS_FREE

# 4. 确认主账号 UID（多账号设备上可能存在多个 u<UID>.list；优先选 /data/plugin/www/u<UID>/ 下软链最全、或已含 central/homeassistant 等管理员插件的那个）
ls -la /data/plugin/u*.list /data/plugin/www/u*/
```

---

## 三、步骤 2：部署 Docker 容器

### 实例 A：Portainer CE（全能容器管理）

```bash
mkdir -p /data/portainer
/data/docker/docker pull portainer/portainer-ce:lts

/data/docker/docker run -d \
  -p 9001:9000 -p 9443:9443 \
  --name portainer \
  --restart=always \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /data/portainer:/data \
  portainer/portainer-ce:lts
```

- **首次初始化**：Portainer `2.45+` 需要启动日志中的 Setup Token：
  ```bash
  /data/docker/docker logs portainer 2>&1 | grep -A3 "setup_token="
  ```
  浏览器打开 `http://<NAS_IP>:9001`，在 **5 分钟内** 粘贴 `setup_token` 并创建管理员账号（超时只需 `/data/docker/docker restart portainer` 重置计时）。

### 实例 B：Dockge（原生中文、轻量 Compose 编排）

> **关键注意点**：Dockge 要求 `stacks` 目录在**容器内外路径完全一致**，且同步通过 `DOCKGE_STACKS_DIR` 传入，否则 Compose 相对路径与挂载会错位。

```bash
# 先确认 5001 端口空闲
PATH=/usr/sbin:/sbin:$PATH ss -ltn | grep -E ":5001\b" || echo PORTS_FREE

# 轻量配置放 /data/dockge，Compose stacks 放数据盘 /nas/pool0/dockge/stacks
mkdir -p /data/dockge /nas/pool0/dockge/stacks
/data/docker/docker pull louislam/dockge:1

/data/docker/docker run -d \
  -p 5001:5001 \
  --name dockge \
  --restart=always \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /data/dockge:/app/data \
  -v /nas/pool0/dockge/stacks:/nas/pool0/dockge/stacks \
  -e DOCKGE_STACKS_DIR=/nas/pool0/dockge/stacks \
  louislam/dockge:1
```

- **首次初始化与检查**（容器刚启动 1 秒内日志可能为空，等 3~5 秒再查）：
  ```bash
  /data/docker/docker ps --filter name=^/dockge$
  /data/docker/docker logs dockge 2>&1 | tail -n 20
  ```
  浏览器打开 `http://<NAS_IP>:5001`，页面自带简体中文，按提示创建管理员账号密码即可使用。

---

## 四、步骤 3：接入小米 App 入口与定时保活

将下面模板中的占位符替换为实际值即可套用到任意 Web 容器：

| 占位符 | 含义 | Portainer 示例 | Dockge 示例 |
| :--- | :--- | :--- | :--- |
| `<APP_ID>` | 插件唯一 ID（小写字母） | `portainer` | `dockge` |
| `<APP_NAME>` | App 中显示的名称 | `Portainer CE` | `Dockge` |
| `<DESC>` | 副标题/简介 | `Docker 容器可视化管理中心` | `Docker Compose 轻量编排管理` |
| `<UID>` | 主账号纯数字 UID | 从 `u<UID>.list` 获取 | 从 `u<UID>.list` 获取 |
| `<NAS_IP>` | 小米 NAS 局域网 IP | 如 `192.168.x.x` | 如 `192.168.x.x` |
| `<PORT>` | 容器对外 Web 端口 | `9001` | `5001` |
| `<SORT_ID>` | 排序与插件 ID（避开已有值） | `97`（HA 为 `98`） | `96` |

### 1. 修改前先备份插件清单

```bash
cp /data/plugin/u<UID>.list /data/plugin/u<UID>.list.bak-$(date +%Y%m%d-%H%M%S)
```

### 2. 经 2323 PTY 安全写入文件的方法（防 4KB 截断）

经 `2323` PTY 逐行发送长文本容易被行缓冲截断，**统一采用 200 字符分块 `base64` 写入**：

```python
import base64

def upload_cmds(remote_path, raw_bytes, mode="0644"):
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    cmds = ["rm -f /tmp/appkeep.b64"]
    for i in range(0, len(b64), 200):
        cmds.append(f'printf "%s" "{b64[i:i+200]}" >> /tmp/appkeep.b64')
    cmds.append(
        f"base64 -d /tmp/appkeep.b64 > {remote_path} && chmod {mode} {remote_path} && rm -f /tmp/appkeep.b64"
    )
    return cmds
```

### 3. 设备端 6 份资产文件正文

所有源资产统一存放在 `/data/<APP_ID>-keep/`（先执行 `mkdir -p /data/<APP_ID>-keep`）：

#### (1) 图标：`/data/<APP_ID>-keep/<APP_ID>.icon`（权限 `0644`）

必须为有效 **PNG** 图片（推荐 `192×192`）。可直接从容器 Web 服务抓取 PNG 图标（如 `http://127.0.0.1:<PORT>/icon.svg` 转 PNG 或 `favicon` PNG），或用纯 Python `struct`+`zlib` 生成一张 192×192 简约圆角 PNG 写入，避免依赖外网。

#### (2) 引导页：`/data/<APP_ID>-keep/index.html`（权限 `0644`）

```html
<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title><APP_NAME></title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; }
  body {
    display: flex; align-items: center; justify-content: center;
    min-height: 100vh; padding: 24px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    background: radial-gradient(circle at 50% 0%, #0f3554 0%, #091524 55%, #060d17 100%);
    color: #e8f4fc;
  }
  .card {
    width: min(400px, 100%); padding: 36px 32px 28px; text-align: center;
    border-radius: 24px; border: 1px solid rgba(56, 189, 248, .22);
    background: linear-gradient(160deg, rgba(16, 46, 74, .92), rgba(9, 21, 36, .96));
    box-shadow: 0 24px 70px rgba(0, 0, 0, .55), inset 0 1px 0 rgba(255, 255, 255, .06);
  }
  .icon { width: 72px; height: 72px; margin-bottom: 18px; border-radius: 20px; }
  h1 { margin: 0 0 6px; font-size: 22px; font-weight: 600; }
  .subtitle { margin: 0 0 26px; font-size: 13px; color: #8cb4d4; }
  .open {
    display: inline-flex; align-items: center; justify-content: center;
    width: 100%; padding: 13px 18px; border-radius: 12px;
    font-size: 15px; font-weight: 600; color: #fff; text-decoration: none;
    background: linear-gradient(135deg, #0ea5e9, #38bdf8);
  }
  .status {
    display: flex; align-items: center; justify-content: center; gap: 8px;
    margin-top: 26px; padding-top: 18px; border-top: 1px solid rgba(56, 189, 248, .15);
    font-size: 12px; color: #9ec0dc; line-height: 1.7; flex-wrap: wrap;
  }
  .dot { width: 8px; height: 8px; border-radius: 50%; flex: 0 0 auto; }
  .dot.green { background: #34d399; box-shadow: 0 0 10px rgba(52, 211, 153, .7); }
  .dot.yellow { background: #fbbf24; box-shadow: 0 0 10px rgba(251, 191, 36, .65); }
  .hint { margin-top: 14px; font-size: 11px; color: #6c8eab; }
</style>
</head>
<body>
  <main class="card">
    <img class="icon" src="/plugin/icon/<APP_ID>.icon" alt="<APP_NAME>">
    <h1><APP_NAME></h1>
    <p class="subtitle"><DESC></p>
    <a class="open" href="http://<NAS_IP>:<PORT>/" target="_blank" rel="noopener">打开 <APP_NAME></a>
    <div id="app-status">__STATUS_HTML__</div>
    <p class="hint">保活守护会自动维护 App 入口与图标（局域网访问）</p>
  </main>
</body>
</html>
```

#### (3) 状态 CGI：`/data/<APP_ID>-keep/<APP_ID>.cgi`（权限 `0755`）

小米插件 Web 服务按标准 CGI 协议调用同名 `.cgi`，需输出 `Content-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n\r\n` 后接 HTML 正文；脚本读取 `status.json`（字段见下文 `ensure.py`）并渲染绿点（`ok=true`）或黄点（`ok=false`）：

```python
#!/usr/bin/env python3
import html, json, os, sys

KEEP_DIR = "/data/<APP_ID>-keep"
INDEX_PATH = os.path.join(KEEP_DIR, "index.html")
STATUS_PATH = os.path.join(KEEP_DIR, "status.json")

def status_html():
    try:
        with open(STATUS_PATH, "r", encoding="utf-8") as h:
            data = json.load(h)
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        return '<div class="status"><span class="dot yellow"></span>保活守护尚未完成首次巡检</div>'
    ok = bool(data.get("ok"))
    color = "green" if ok else "yellow"
    title = "保活守护正常" if ok else "保活守护发现待处理项"
    pieces = []
    if data.get("time"):
        pieces.append("最近巡检 %s" % data["time"])
    if data.get("container"):
        pieces.append("容器状态 %s" % data["container"])
    if data.get("list"):
        pieces.append("App 清单 %s" % data["list"])
    errors = data.get("errors") or []
    if errors:
        pieces.append("问题：%s" % "；".join(str(x) for x in errors[:3]))
    text = title + ("：" + "；".join(pieces) if pieces else "")
    return '<div class="status"><span class="dot %s"></span>%s</div>' % (color, html.escape(text))

def main():
    try:
        with open(INDEX_PATH, "r", encoding="utf-8") as h:
            page = h.read()
    except OSError:
        page = "<!doctype html><html><body>__STATUS_HTML__</body></html>"
    sys.stdout.write("Content-Type: text/html; charset=utf-8\r\n")
    sys.stdout.write("Cache-Control: no-store\r\n\r\n")
    sys.stdout.write(page.replace("__STATUS_HTML__", status_html()))
    sys.stdout.flush()

if __name__ == "__main__":
    main()
```

#### (4) 巡检自愈脚本：`/data/<APP_ID>-keep/ensure.py`（权限 `0755`）

自动完成：检查容器状态 → 建 `/home/u<UID>/plugin/<APP_ID>/src/ui` 并对齐 `u<UID>` 属主 → 建 `/data/plugin/www/u<UID>/<APP_ID>` 软链 → 复制图标 → **原子写入完整结构**到 `/data/plugin/u<UID>.list`（文件不存在时自动初始化为 `{}`）→ 原子写 `status.json`。

> **更新资产提示**：为避免无谓写盘，`ensure_entry` 仅在目标文件缺失时才从 `/data/<APP_ID>-keep/` 复制；如果日后修改了 `index.html` 或 `<APP_ID>.cgi`，需先删除 `/home/u<UID>/plugin/<APP_ID>/src/ui/` 下对应旧文件，再执行 `systemctl start <APP_ID>-keep.service` 才会刷新。

```python
#!/usr/bin/env python3
import json, os, pwd, shutil, subprocess, sys, tempfile, time

APP_ID = "<APP_ID>"
APP_NAME = "<APP_NAME>"
DESC = "<DESC>"
UID = "<UID>"
HOST = "<NAS_IP>"
PORT = <PORT>
SORT_ID = <SORT_ID>

KEEP_DIR = "/data/%s-keep" % APP_ID
DOCKER_BIN = "/data/docker/docker"
STATUS_PATH = os.path.join(KEEP_DIR, "status.json")
ICON_KEEP = os.path.join(KEEP_DIR, "%s.icon" % APP_ID)
UI_DIR = "/home/u%s/plugin/%s/src/ui" % (UID, APP_ID)
WWW_LINK = "/data/plugin/www/u%s/%s" % (UID, APP_ID)
ICON_LINK = "/data/plugin/www/icon/%s.icon" % APP_ID
LIST_PATH = "/data/plugin/u%s.list" % UID
RESOURCE = "http://%s:%d/" % (HOST, PORT)
UI_FILES = ("index.html", "%s.cgi" % APP_ID)

def _atomic_write_bytes(path, data, mode):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".%s-keep-" % APP_ID, dir=directory)
    try:
        with os.fdopen(fd, "wb") as h:
            h.write(data)
            h.flush()
            os.fsync(h.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def _atomic_write_json(path, data, mode=0o644):
    _atomic_write_bytes(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), mode)

def _chown_user(path):
    try:
        pw = pwd.getpwnam("u%s" % UID)
        os.chown(path, pw.pw_uid, pw.pw_gid)
    except (KeyError, OSError):
        pass

def check_container():
    try:
        done = subprocess.run(
            [DOCKER_BIN, "inspect", "--format", "{{.State.Status}}", APP_ID],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
        )
        if done.returncode == 0:
            return done.stdout.decode("utf-8", "replace").strip(), None
        return "missing", done.stderr.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return "error", str(exc)

def ensure_entry():
    errors, files = [], 0
    os.makedirs(UI_DIR, exist_ok=True)
    for name in UI_FILES:
        src, dst = os.path.join(KEEP_DIR, name), os.path.join(UI_DIR, name)
        if os.path.isfile(dst):
            _chown_user(dst)
            files += 1
            continue
        if not os.path.isfile(src):
            errors.append("missing asset: %s" % src)
            continue
        with open(src, "rb") as h:
            data = h.read()
        _atomic_write_bytes(dst, data, 0o755 if name.endswith(".cgi") else 0o644)
        _chown_user(dst)
        files += 1
    link_ok = False
    try:
        if os.path.islink(WWW_LINK) and os.readlink(WWW_LINK) == UI_DIR:
            link_ok = True
        else:
            os.makedirs(os.path.dirname(WWW_LINK), exist_ok=True)
            if os.path.lexists(WWW_LINK):
                shutil.rmtree(WWW_LINK) if os.path.isdir(WWW_LINK) and not os.path.islink(WWW_LINK) else os.unlink(WWW_LINK)
            os.symlink(UI_DIR, WWW_LINK)
            link_ok = True
    except OSError as exc:
        errors.append("link: %s" % exc)
    icon_ok = False
    if os.path.isfile(ICON_LINK) and os.path.getsize(ICON_LINK) > 0:
        icon_ok = True
    elif os.path.isfile(ICON_KEEP) and os.path.getsize(ICON_KEEP) > 0:
        try:
            with open(ICON_KEEP, "rb") as h:
                _atomic_write_bytes(ICON_LINK, h.read(), 0o644)
            icon_ok = True
        except OSError as exc:
            errors.append("icon: %s" % exc)
    else:
        errors.append("icon source missing")
    return {"files": files, "link": link_ok, "icon": icon_ok, "errors": errors}

def list_entry():
    now = int(time.time())
    return {
        "autograde": False,
        "changetime": now,
        "enable": True,
        "frontend": {
            "desc": DESC,
            "dev_type": [1, 2, 3, 4],
            "icon": "/%s.icon" % APP_ID,
            "permission": ["admin"],
            "sortid": SORT_ID,
            "title": APP_NAME,
            "type": "url",
            "url": [
                {"dev_type": [1], "url": "/index.html"},
                {"dev_type": [2, 3, 4], "url": "/index.html"},
            ],
            "widget": [],
        },
        "icon": "/icon/%s.icon" % APP_ID,
        "info": {
            "changelog": "",
            "desc": DESC,
            "developer": "local",
            "ext": {"admin": True},
            "forceupgrade": False,
            "id": SORT_ID,
            "name": APP_NAME,
            "plugin": APP_ID,
            "port": str(PORT),
            "publisher": "local",
            "size": 10000,
            "system": False,
            "tags": ["tool"],
            "timestamp": now,
            "type": "standard",
            "version": "1.0",
        },
        "install": True,
        "online": True,
        "progress": "100",
        "resource": {"mpk": RESOURCE, "icon": "", "preview": []},
        "status": "running",
        "timestamp": now,
        "upgrade": False,
    }

def _load_list():
    if not os.path.isfile(LIST_PATH):
        return {}
    with open(LIST_PATH, "r", encoding="utf-8") as h:
        data = json.load(h)
    if not isinstance(data, dict):
        raise ValueError("list is not a JSON object")
    return data

def ensure_list():
    data = _load_list()
    cur = data.get(APP_ID)
    if isinstance(cur, dict) and cur.get("install") is True and isinstance(cur.get("info"), dict):
        return "present"
    data[APP_ID] = list_entry()
    _atomic_write_json(LIST_PATH, data)
    return "updated" if cur is not None else "added"

def uninstall():
    if not os.path.isfile(LIST_PATH):
        return "absent"
    data = _load_list()
    if APP_ID not in data:
        return "absent"
    data.pop(APP_ID)
    _atomic_write_json(LIST_PATH, data)
    return "removed"

def patrol():
    errors = []
    c_state, c_err = check_container()
    if c_err:
        errors.append("container: %s" % c_err)
    elif c_state != "running":
        errors.append("container state=%s" % c_state)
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
        "container": c_state,
        "files": entry["files"],
        "link": bool(entry["link"]),
        "icon": bool(entry["icon"]),
        "list": list_state,
        "errors": errors,
    }
    _atomic_write_json(STATUS_PATH, status, 0o644)
    print("%s-KEEP ok=%s container=%s files=%d link=%s icon=%s list=%s errors=%d"
          % (APP_ID.upper(), status["ok"], c_state, entry["files"], entry["link"], entry["icon"], list_state, len(errors)),
          flush=True)
    return 0 if not errors else 1

if __name__ == "__main__":
    if "--uninstall" in sys.argv[1:]:
        print("%s-KEEP uninstall list=%s" % (APP_ID.upper(), uninstall()), flush=True)
        sys.exit(0)
    sys.exit(patrol())
```

#### (5) systemd 单元：`/etc/systemd/system/<APP_ID>-keep.service`（权限 `0644`）

```ini
[Unit]
Description=<APP_NAME> App entry keepalive
After=local-fs.target docker.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /data/<APP_ID>-keep/ensure.py
TimeoutStartSec=60
```

#### (6) systemd 定时器：`/etc/systemd/system/<APP_ID>-keep.timer`（权限 `0644`）

```ini
[Unit]
Description=Run <APP_NAME> keepalive patrol at boot and every 5 minutes

[Timer]
OnBootSec=45s
OnUnitActiveSec=5min
AccuracySec=30s
Unit=<APP_ID>-keep.service

[Install]
WantedBy=timers.target
```

---

## 五、步骤 4：启用保活与完整验收

```bash
systemctl daemon-reload
systemctl enable --now <APP_ID>-keep.timer
systemctl start <APP_ID>-keep.service

# 1. 定时任务活跃（预期：active；注意 .service 为 Type=oneshot，跑完呈 inactive 属正常，以 timer 与 status.json 为准）
systemctl is-active <APP_ID>-keep.timer

# 2. 巡检状态 JSON（预期：ok=true, container="running", errors=[]）
cat /data/<APP_ID>-keep/status.json

# 3. 软链接与图标格式（预期：软链指向 ui 目录，图标为有效 PNG）
ls -la /data/plugin/www/u<UID>/<APP_ID> /data/plugin/www/icon/<APP_ID>.icon
file /data/plugin/www/icon/<APP_ID>.icon 2>/dev/null || true

# 4. CGI 动态渲染正常（预期含 Content-Type 与 绿点「保活守护正常」）
/home/u<UID>/plugin/<APP_ID>/src/ui/<APP_ID>.cgi | grep -E "Content-Type|保活守护"

# 5. 插件清单关键字段核验（预期：True True running）
/usr/bin/python3 -c "import json; p=json.load(open('/data/plugin/u<UID>.list'))['<APP_ID>']; print(p['enable'], p['install'], p['status'], p['info']['name'])"
```

- **App 生效方式**：无需重启 NAS 或插件服务；小米 App / 桌面端实时读取 `u<UID>.list`，**下拉刷新或退出重进 App** 即可看到图标。点击入口跳转 `http://<NAS_IP>:<PORT>/`（**仅局域网可用**，外网穿透不转发自定义端口）。

---

## 六、步骤 5：彻底卸载

### 1. 仅卸载 App 入口与保活（保留 Docker 容器）

```bash
/usr/bin/python3 /data/<APP_ID>-keep/ensure.py --uninstall && \
systemctl disable --now <APP_ID>-keep.timer && \
rm -rf /etc/systemd/system/<APP_ID>-keep.* \
       /data/<APP_ID>-keep \
       /home/u<UID>/plugin/<APP_ID> \
       /data/plugin/www/u<UID>/<APP_ID> \
       /data/plugin/www/icon/<APP_ID>.icon && \
systemctl daemon-reload
```

### 2. 同时卸载容器与数据

```bash
# Portainer CE
/data/docker/docker rm -f portainer && rm -rf /data/portainer

# Dockge（如想保留 stacks 目录中的编排文件，仅删 /data/dockge）
/data/docker/docker rm -f dockge && rm -rf /data/dockge
```

---

## 七、常见问题速查

| 现象 | 原因 | 处理方式 |
| :--- | :--- | :--- |
| `docker: 未找到命令` | 默认 `PATH` 不含 Docker 目录 | 改用完整路径 `/data/docker/docker` |
| 绑定 `9000` 端口失败 | `127.0.0.1:9000` 已被本机服务占用 | 换用空闲端口（如 `9001:9000`） |
| Portainer 初始化要 `Setup Token` | `2.45+` 版本新增安全校验 | `/data/docker/docker logs portainer` 拷贝 `setup_token=` 后的值 |
| 写入 `.list` 后 App 里看不到图标 | 缺少 `enable`/`install`/`status`/`info`/`frontend` 完整字段 | 使用本文 `ensure.py` 完整结构写入后，退出重进 App 刷新 |
| Portainer 无中文界面 | 官方 CE 版仅提供英文 | 浏览器右键「翻译为中文」，或改用自带原生中文的 Dockge |
