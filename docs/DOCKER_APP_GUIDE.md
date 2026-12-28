# 小米 NAS 安装 Docker 应用并接入 App 入口指南

> 适用设备：小米智能存储 RP05（`aarch64` / Yocto 定制 Linux，固件自带 `Docker 20.10.17`）。
> 本文覆盖「连接设备 → 只读体检 → 部署容器（Portainer CE / Dockge）→ 接入小米 App 入口与定时保活 → 验收 → 彻底卸载」。6 份保活资产不在本文复贴源码，契约见第四节，模板以项目源码为准。

---

## 一、设备环境特点与红线

1. **架构与系统**：`aarch64`（ARM64）嵌入式 Yocto Linux，无 `apt/yum`；根分区 `/` 只读满载（约 306 MB），**不要把面板类软件装到宿主机**（如 1Panel），统一容器化部署。
2. **Docker 绝对路径**：默认 `PATH` 不含 Docker 目录，命令必须写 **`/data/docker/docker`**；Docker 根目录 `/data/docker_data`，Socket `/var/run/docker.sock`。
3. **Python 路径**：设备内置 `/usr/bin/python3`，保活脚本与 CGI 均依赖它。
4. **存储分区**：
   - `/data`：剩余空间约数 GB，只放轻量配置与保活脚本（如 `/data/portainer`、`/data/dockge`、`/data/<app>-keep`）。
   - `/nas/pool0/...`：大容量数据盘，Compose stacks、影音、下载、图库等大体积数据**必须挂到这里**。
5. **核心容器禁动**：`miot_central` 为小米 NAS 核心容器，**禁止停止、修改或删除**。
6. **插件对账机制**：小米插件服务会按云端清单同步 `/data/plugin/u<UID>.list`，可能清除非白名单条目与软链；因此源资产独立存放在 `/data/<app>-keep/`，由 `systemd timer` 定时巡检自愈。

---

## 二、步骤 1：连接设备与前置只读体检

### 1. 连接 2323 root shell

- **方式 A（推荐）**：用本项目内置终端进入 root shell（写设备前二次确认；提权流程结束自动还原官方插件目录）：

```powershell
python -m minas_root --host <NAS_IP>          # 一键获取 root，结束自动还原官方插件目录
python -m minas_root --shell --host <NAS_IP>  # 进入已开启的 2323 root 交互终端
```

- **方式 B（已有连接）**：`2323` 是已开启的 socat 裸 root shell，无鉴权、连上即 root；已有可用连接（如 `nc <NAS_IP> 2323`）时直接执行本文 bash 代码块即可。`--shell` 内置同一连接，无需本机另装 nc。

### 2. 前置只读体检

```bash
# 1. 确认 Docker 版本与现有容器
/data/docker/docker --version
/data/docker/docker ps -a --format "{{.Names}} | {{.Image}} | {{.Status}} | {{.Ports}}"

# 2. 确认磁盘剩余空间
df -h / /data /nas/pool0

# 3. 通用端口冲突检查（把 <PORT1>|<PORT2> 替换为拟用端口；已知 127.0.0.1:9000 被本机占用）
PATH=/usr/sbin:/sbin:$PATH ss -ltn | grep -E ":(<PORT1>|<PORT2>)\b" || echo PORTS_FREE

# 4. 确认主账号 UID（多账号设备上可能有多个 u<UID>.list；优先选 /data/plugin/www/u<UID>/ 下软链最全、或已含 central/homeassistant 等管理员插件的那个）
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

- **首次初始化**：Portainer `2.45+` 需要启动日志中的 Setup Token（`/data/docker/docker logs portainer 2>&1 | grep -A3 "setup_token="`）；浏览器打开 `http://<NAS_IP>:9001`，在 **5 分钟内** 粘贴 `setup_token` 并创建管理员账号（超时只需 `/data/docker/docker restart portainer` 重置计时）。

### 实例 B：Dockge（原生中文、轻量 Compose 编排）

> **关键注意点**：Dockge 要求 `stacks` 目录在**容器内外路径完全一致**，且通过 `DOCKGE_STACKS_DIR` 传入，否则 Compose 相对路径与挂载会错位。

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

- **首次初始化与检查**（容器刚启动时日志可能为空，等 3~5 秒再查）：`/data/docker/docker ps --filter name=^/dockge$`、`/data/docker/docker logs dockge 2>&1 | tail -n 20`；浏览器打开 `http://<NAS_IP>:5001`，页面自带简体中文，按提示创建管理员账号密码即可使用。

---

## 四、步骤 3：接入小米 App 入口与定时保活

把占位符替换为实际值即可套用到任意 Web 容器：

| 占位符 | 含义 | Portainer 示例 | Dockge 示例 |
| :--- | :--- | :--- | :--- |
| `<APP_ID>` | 插件唯一 ID（小写字母） | `portainer` | `dockge` |
| `<APP_NAME>` | App 中显示的名称 | `Portainer CE` | `Dockge` |
| `<DESC>` | 副标题/简介 | `Docker 容器可视化管理中心` | `Docker Compose 轻量编排管理` |
| `<UID>` | 主账号纯数字 UID（从 `u<UID>.list` 获取） | — | — |
| `<NAS_IP>` | 小米 NAS 局域网 IP | 如 `192.168.x.x` | 如 `192.168.x.x` |
| `<PORT>` | 容器对外 Web 端口 | `9001` | `5001` |
| `<SORT_ID>` | 排序与插件 ID（避开已有值） | `97`（HA 为 `98`） | `96` |

### 1. 备份清单与 2323 安全写入

```bash
cp /data/plugin/u<UID>.list /data/plugin/u<UID>.list.bak-$(date +%Y%m%d-%H%M%S)
```

经 `2323` PTY 一次发送长文本会被行缓冲截断，**统一按 200 字符分块 base64 写入**，解码后 `chmod`：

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

### 2. 六份资产契约（源资产放 `/data/<APP_ID>-keep/`，先 `mkdir -p`；两个 systemd unit 放 `/etc/systemd/system/`）

| 文件 | 权限 | 作用与要点 |
| :--- | :--- | :--- |
| `<APP_ID>.icon` | `0644` | 有效 PNG（推荐 `192×192`）；巡检复制到 `/data/plugin/www/icon/<APP_ID>.icon` |
| `index.html` | `0644` | 启动卡片页；`__STATUS_HTML__` 为状态占位；按钮指向 `http://<NAS_IP>:<PORT>/`；图标引用 `/plugin/icon/<APP_ID>.icon` |
| `<APP_ID>.cgi` | `0755` | 标准 CGI：先输出 `Content-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n\r\n`，再读 `index.html`，把 `status.json`（`ok`/`time`/`errors`）渲染为绿点（`ok=true`）或黄点写入占位 |
| `ensure.py` | `0755` | 巡检自愈：查容器状态 → 把 `index.html` 与 `<APP_ID>.cgi` 补到 `/home/u<UID>/plugin/<APP_ID>/src/ui/` → 软链 `/data/plugin/www/u<UID>/<APP_ID>` 指向该 ui 目录 → 复制图标 → 原子写 `/data/plugin/u<UID>.list`（不存在则初始化为 `{}`）→ 原子写 `status.json`；`--uninstall` 只移除清单中的该键 |
| `/etc/systemd/system/<APP_ID>-keep.service` | `0644` | `Type=oneshot`、`ExecStart=/usr/bin/python3 /data/<APP_ID>-keep/ensure.py`、`After=local-fs.target docker.service` |
| `/etc/systemd/system/<APP_ID>-keep.timer` | `0644` | 开机 `OnBootSec=45s` + `OnUnitActiveSec=5min` 触发 `Unit=<APP_ID>-keep.service`，`WantedBy=timers.target` |

注意事项：

- **`.list` 必需字段**：条目至少含 `name`、`version`、`icon`（`/plugin/icon/<APP_ID>.icon`）、`frontend.url`（相对路径 `/index.html`）、非空 `resource`（`http://<NAS_IP>:<PORT>/`）、`permission: ["admin"]`、`autograde: false`、`progress: "100"`、整型 `timestamp`；缺字段 App 端会解析异常或不显示图标。整份清单必须读改写后原子落盘，不能只追加一行。插件 Web 服务按 `/data/plugin/www/u<UID>/<APP_ID>/<APP_ID>.cgi` 执行同名 CGI。
- **更新资产**：`ensure.py` 只在目标缺失时复制；改了 `index.html` 或 `.cgi` 后，先删 `/home/u<UID>/plugin/<APP_ID>/src/ui/` 下旧文件，再 `systemctl start <APP_ID>-keep.service`。
- **源码模板（本文不再手贴源码）**：开发版 `02_src/s08_ha_keep/tools/s08_01_keep.py`、公开仓 `minas_root/ha_keep.py`。五份模板常量为 `_INDEX_HTML`、`_CGI`、`_ENSURE`、`_SERVICE`、`_TIMER`，由 `render_assets(uid, host, pool, ha_port)` 统一渲染；其中 `list_entry()` 即上面必需字段的已验证样例，HA 版图标由 `ensure.py` 从 `http://127.0.0.1:<HA_PORT>/static/icons/favicon-192x192.png` 拉取并写入 `homeassistant.icon`，其他应用替换图标来源即可。照它替换 `APP_ID`/`APP_NAME`/`PORT` 等占位即可得到 6 份资产。

---

## 五、步骤 4：启用保活与完整验收

```bash
systemctl daemon-reload
systemctl enable --now <APP_ID>-keep.timer
systemctl start <APP_ID>-keep.service

# 1. 定时任务活跃（预期 active；.service 为 Type=oneshot，跑完 inactive 属正常，以 timer 与 status.json 为准）
systemctl is-active <APP_ID>-keep.timer

# 2. 巡检状态 JSON（预期 ok=true、errors=[]）
cat /data/<APP_ID>-keep/status.json

# 3. 软链接与图标格式（预期软链指向 ui 目录，图标为有效 PNG）
ls -la /data/plugin/www/u<UID>/<APP_ID> /data/plugin/www/icon/<APP_ID>.icon
file /data/plugin/www/icon/<APP_ID>.icon 2>/dev/null || true

# 4. CGI 动态渲染正常（预期含 Content-Type 与绿点「保活守护正常」）
/home/u<UID>/plugin/<APP_ID>/src/ui/<APP_ID>.cgi | grep -E "Content-Type|保活守护"

# 5. 清单关键字段核验（预期 False 100 /index.html True）
/usr/bin/python3 -c "import json; p=json.load(open('/data/plugin/u<UID>.list'))['<APP_ID>']; print(p.get('autograde'), p.get('progress'), p['frontend']['url'], bool(p.get('resource')))"
```

- **App 生效方式**：无需重启 NAS 或插件服务；小米 App / 桌面端实时读取 `u<UID>.list`，**下拉刷新或退出重进 App** 即可看到图标。点击入口跳转 `http://<NAS_IP>:<PORT>/`（**仅局域网可用**，外网穿透不转发自定义端口）。

---

![Dockge 小米 App 入口与保活状态](dockge-entry.png)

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

# Dockge（想保留 stacks 目录中的编排文件就只删 /data/dockge）
/data/docker/docker rm -f dockge && rm -rf /data/dockge
```

---

## 七、常见问题速查

| 现象 | 原因 | 处理方式 |
| :--- | :--- | :--- |
| `docker: 未找到命令` | 默认 `PATH` 不含 Docker 目录 | 改用完整路径 `/data/docker/docker` |
| 绑定 `9000` 端口失败 | `127.0.0.1:9000` 已被本机服务占用 | 换用空闲端口（如 `9001:9000`） |
| Portainer 初始化要 `Setup Token` | `2.45+` 版本新增安全校验 | `/data/docker/docker logs portainer` 拷贝 `setup_token=` 后的值 |
| 写入 `.list` 后 App 里看不到图标 | 缺少必需字段（`autograde`/`progress`/`timestamp`/`permission`/非空 `resource`/`frontend.url`），或未整份原子写入 | 用 `render_assets()` 生成的 `ensure.py` 重写条目，退出重进 App 刷新 |
| Portainer 无中文界面 | 官方 CE 版仅提供英文 | 浏览器右键「翻译为中文」，或改用自带原生中文的 Dockge |
