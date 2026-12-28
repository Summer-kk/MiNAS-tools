# 小米 NAS 安装 Docker 应用与接入 App 入口指南

> 适用设备：小米智能存储 RP05（`aarch64` / Yocto 定制 Linux，实测固件 `1.0.10.499`，内置 `Docker 20.10.17`）。
> 本文档已通过多轮实机复现验收，覆盖：**连接与体检 → 镜像源自动加速 → 通过 Dockge 堆栈部署应用 → 统一 `app-keep` 接入小米 App 入口与保活 → 验收 → 卸载**。

---

## 一、设备环境特点与红线

1. **架构与系统**：`aarch64`（ARM64）嵌入式 Yocto Linux，无 `apt/yum`，根分区 `/` 为只读满载（约 306 MB），**不要往宿主机装面板类软件**（如 1Panel），统一容器化部署。
2. **绝对路径约定**：
   - Docker 二进制：**`/data/docker/docker`**（默认 `PATH` 与 systemd 环境下均无裸 `docker`）；Docker 根目录 `/data/docker_data`；Socket `/var/run/docker.sock`。
   - Python：`/usr/bin/python3`。
3. **存储分区选择**：
   - `/data`：剩余空间约数 GB，仅放轻量配置、工具脚本与保活资产（如 `/data/bin`、`/data/dockge`、`/data/app-keep`）。
   - `/nas/pool0/...`：大容量数据盘，Compose 堆栈与业务数据（`/nas/pool0/dockge/stacks/<app>/`）**务必放这里**。
4. **最小权限与核心禁动**：
   - `miot_central` 为小米 NAS 核心容器，**禁止停止、修改或删除**。
   - 非容器管理类应用（如导航页、监控、笔记等）默认**不要挂载** `/var/run/docker.sock`，防止越权影响核心容器。
5. **官方 12 小时对账机制**：小米系统每日 **11:05 / 23:05** 运行 `plugincenter update`，会把非官方插件从 `/data/plugin/u<UID>.list` 移除。统一保活 `app-keep.timer` 每 5 分钟巡检一次，会在 5 分钟内自动补回；验收时避开 11:05 / 23:05 对账瞬间即可。

---

## 二、步骤 1：连接设备与前置只读体检

### 1. 发现 NAS IP 并连 2323 root shell

- **开发仓交互终端**：`python -m minas_root --shell`（公开仓 / 单文件包为 `python -m minas_root --shell`）。
- **脚本自动化连接**：从本机 `arp -a` 取私有 IPv4，探测开放 `2323` 端口的设备，用标准 TCP socket 发送命令并以标记行截断读取（经 PTY 传大文件统一采用 **200 字符分块 `base64`** 写入 `/tmp/<APP_ID>-keep.b64` 再解码，避免 4KB 截断与并发撞名）。

### 2. 前置只读体检（端口 / 堆栈 / UID / SORT_ID 查重）

```bash
# 1. 检查 Docker、Dockge 与现有容器端口
/data/docker/docker --version
/data/docker/docker ps -a --format "{{.Names}} | {{.Image}} | {{.Status}} | {{.Ports}}"
/data/docker/docker exec dockge docker compose ls 2>/dev/null || echo NO_DOCKGE

# 2. 检查磁盘剩余空间
df -h / /data /nas/pool0

# 3. 通用端口查重（替换 <PORT>；注意 127.0.0.1:9000 被本机服务占用）
PATH=/usr/sbin:/sbin:$PATH ss -ltn | grep -E ":(<PORT>)\b" || echo PORT_FREE

# 4. 确认主账号 UID（多账号设备优先选 /data/plugin/www/u<UID>/ 下软链最全、含 central/homeassistant 的那个）
ls -la /data/plugin/u*.list /data/plugin/www/u*/

# 5. 查看已占用的 sortid，避免新应用撞号
/usr/bin/python3 -c "import json; d=json.load(open('/data/plugin/u<UID>.list')); print({k: v.get('frontend',{}).get('sortid') for k,v in d.items()})"
```

---

## 三、步骤 2：镜像源自动测活与加速切换（NAS 端）

> Docker 拉取镜像走的是 **小米 NAS 自身网络**，与电脑端是否开代理无关。

设备已部署 `/data/bin/smart-pull` 自动测活与加速工具（同时绕过了小米只读脚本 `/usr/sbin/dockerd_prepare.sh` 中 `json_add_array_string` 导致原生 `registry-mirrors` 恒为空的固件缺陷）：

- **日常拉取任意镜像（支持 Docker Hub + `ghcr.io` 自动测速选源，失败自动降级直连）**：
  ```bash
  /data/bin/smart-pull <image>
  # 例：/data/bin/smart-pull louislam/uptime-kuma:1
  # 例：/data/bin/smart-pull ghcr.io/home-assistant/home-assistant:stable
  ```
  脚本会并发 3 秒 `/v2/` 探活选最快源拉取，校验镜像 ID 后自动 `docker tag` 还原为原镜像名并清理临时 tag，Dockge 与 `compose.yaml` 完全无感知。
- **刷新 Docker 守护进程加速源（对 Dockge 网页点「更新」默认生效）**：
  ```bash
  /data/bin/smart-pull --refresh-daemon && systemctl restart docker
  ```
  自动复核可用源、备份并写入 `/etc/docker/daemon.json` 与 UCI `mi_docker.globals.registry_mirrors`，并通过零入侵 systemd drop-in（`/etc/systemd/system/docker.service.d/10-registry-mirrors.conf` + `/data/bin/docker-mirror-apply`）在 Docker 启动前注入运行时配置。
- **验证加速源生效**：
  ```bash
  /data/docker/docker info --format '{{.RegistryConfig.Mirrors}}'
  ```

---

## 四、步骤 3：通过 Dockge 堆栈部署新应用（标准推荐）

> 宿主机没有独立 `docker compose` 二进制，通过 `dockge` 容器内置的 `docker compose`（v2）在 `/nas/pool0/dockge/stacks/<APP_ID>/` 下拉起，既自动落盘配置，又能被 Dockge 网页直接识别管理。

### 1. 基础底座：Dockge 本体（若尚未安装）

> Dockge 要求 `stacks` 目录在**容器内外路径完全一致**，并同步传入 `DOCKGE_STACKS_DIR`。

```bash
mkdir -p /data/dockge /nas/pool0/dockge/stacks
/data/bin/smart-pull louislam/dockge:1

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

### 2. 标准范式：通过 Dockge 堆栈安装任意新应用

1. **创建堆栈目录与 `compose.yaml`**：`/nas/pool0/dockge/stacks/<APP_ID>/compose.yaml`（权限 `0644`）。

   示例 1（Sun-Panel，端口 `3002`，最小权限仅挂配置）：
   ```yaml
   services:
     sunpanel:
       container_name: sunpanel
       image: hslr/sun-panel:latest
       restart: unless-stopped
       ports:
         - "3002:3002"
       environment:
         - TZ=Asia/Shanghai
       volumes:
         - /nas/pool0/dockge/stacks/sunpanel/conf:/app/conf
   ```

   示例 2（Uptime Kuma，端口 `3001`）：
   ```yaml
   services:
     uptimekuma:
       container_name: uptimekuma
       image: louislam/uptime-kuma:1
       restart: unless-stopped
       ports:
         - "3001:3001"
       environment:
         - TZ=Asia/Shanghai
       volumes:
         - /nas/pool0/dockge/stacks/uptimekuma/data:/app/data
   ```

2. **加速拉取镜像并经 Dockge 拉起**：
   ```bash
   /data/bin/smart-pull <IMAGE>
   /data/docker/docker exec dockge docker compose -f /nas/pool0/dockge/stacks/<APP_ID>/compose.yaml up -d --no-build
   ```

3. **确认堆栈与页面就绪**（容器刚启动 1~3 秒日志可能为空，稍等几秒再查）：
   ```bash
   /data/docker/docker ps --filter name=^/<CONTAINER_NAME>$
   /data/docker/docker exec dockge docker compose ls
   # 页面可达验收（务必带 Accept: text/html，否则如 Sun-Panel v2 会对 Accept: */* 返回 404）
   curl -sSL -H "Accept: text/html" -o /dev/null -w "%{http_code}\n" http://<NAS_IP>:<PORT>/
   ```

> **提示**：部分应用首次启动会生成默认管理员账号（如 Sun-Panel 默认 `admin@sun.cc` / `12345678`），请查看容器日志或登录后第一时间改密。

---

## 五、步骤 4：接入统一 `app-keep`（小米 App 入口 + 保活）

所有自装 Web 应用（`dockge`、`sunpanel`、`uptimekuma` 等；`ha-keep` 仍独立负责 Home Assistant 的 `/config` 挂载修复与 App 入口保活）已合并由单一服务 **`/data/app-keep/`** 统一保活，具备：
- **单一 `app-keep.timer`** + `fcntl.flock` 文件锁，杜绝多定时器并发写覆盖 `u<UID>.list`；
- **`id` 与 `container` 解耦**（支持上游带连字符的容器名）；
- **统一视觉与精简状态栏（与 Home Assistant 保持一致）**：`template.html` 采用极简暗黑居中样式（`#111` 背景、`#1c1c1e` 圆角卡片、`56×56` 图标、`#03a9f4` 按钮、`html, body { width: 100%; height: 100%; margin: 0; padding: 0; overflow: hidden; }`）；`render_cgi.py` 输出单行精简状态（正常：`● 保活正常 · 容器运行中 · MM-DD HH:MM`；异常：`● 保活异常 · <原因> · MM-DD HH:MM`）；
- **内容差异写盘 & 完整字段校验**（自动补齐 `enable`/`install`/`status`/`info`/`frontend`/`resource` 全量字段）；
- **重启错挂自愈（`stale-bind`）**：巡检时扫描每个托管容器的 `/nas/pool0` bind mount，比对宿主与容器内同一文件的 `dev:ino`，不一致即判定错挂并重启该容器（与 `ha-keep` 同一思路，覆盖设备重启后 `/nas` 尚未挂载、容器误挂空目录的情况）。

> **开机自启与挂载顺序要点**：`app-keep.timer` 的 `[Install]` 必须写 `WantedBy=multi-user.target timers.target`；`app-keep.service` 的 `After=` 与 `[Install] WantedBy=multi-user.target` 都绑定 `nas-pool0.mount`，确保设备重启时 FUSE 挂载就绪后再巡检。改动单元文件后执行 `systemctl daemon-reload && systemctl reenable --now app-keep.timer` 重新生成 wants 软链。小米固件重启后不会自动拉起只挂在 `timers.target.wants/` 下的自定义 timer（实测重启后呈 `inactive (dead)`），必须同时挂到 `multi-user.target.wants/` 才能随开机启动。

### 为新应用添加 App 入口只需 3 步

1. **备份插件清单**：
   ```bash
   cp /data/plugin/u<UID>.list /data/plugin/u<UID>.list.bak-$(date +%Y%m%d-%H%M%S)
   ```
2. **放图标并登记进 `/data/app-keep/apps.json`**：
   - 放一张 `192×192` PNG 图标到 `/data/app-keep/icons/<APP_ID>.icon`（权限 `0644`）。
   - 在 `/data/app-keep/apps.json` 的 `"apps"` 数组中追加一项（`sortid` 取未占用值）：
     ```json
     {
       "id": "<APP_ID>",
       "container": "<CONTAINER_NAME>",
       "name": "<APP_NAME>",
       "desc": "<DESC>",
       "port": <PORT>,
       "sortid": <SORT_ID>
     }
     ```
3. **触发一次巡检并验收**：
   ```bash
   systemctl start app-keep.service

   # 1. timer 活跃（注意 .service 为 Type=oneshot，跑完呈 inactive 属正常，以 timer 与 status.json 为准）
   systemctl is-active app-keep.timer

   # 2. 状态 JSON（ok=true，目标应用 container="running"、errors=[]）
   cat /data/app-keep/status.json

   # 3. 软链、PNG 图标与 CGI 输出（含 overflow: hidden、HA 同款暗黑背景与绿点「保活正常」）
   ls -la /data/plugin/www/u<UID>/<APP_ID> /data/plugin/www/icon/<APP_ID>.icon
   file /data/plugin/www/icon/<APP_ID>.icon
   /home/u<UID>/plugin/<APP_ID>/src/ui/<APP_ID>.cgi | grep -E "Content-Type|overflow: hidden|background:#111|保活正常"

   # 4. 清单关键字段核验（预期：True True running）
   /usr/bin/python3 -c "import json; p=json.load(open('/data/plugin/u<UID>.list'))['<APP_ID>']; print(p['enable'], p['install'], p['status'], p['info']['name'], p['frontend']['sortid'])"
   ```

无需重启 NAS 或插件服务，在小米 App / 桌面端下拉刷新或退出重进即可看到图标（仅局域网访问有效）。

---

## 六、步骤 5：卸载与回退

### 1. 移除单个应用的 App 入口（保留容器与数据）

1. 先执行单应用卸载移除清单条目并清理其目录：
   ```bash
   /usr/bin/python3 /data/app-keep/ensure.py --uninstall <APP_ID> && \
   rm -rf /data/app-keep/icons/<APP_ID>.icon \
          /home/u<UID>/plugin/<APP_ID> \
          /data/plugin/www/u<UID>/<APP_ID> \
          /data/plugin/www/icon/<APP_ID>.icon
   ```
2. 再从 `/data/app-keep/apps.json` 中删除该应用条目，并执行 `systemctl start app-keep.service` 刷新状态。

### 2. 卸载对应 Docker 容器

```bash
# 通过 Dockge 停止并删除堆栈容器（不动 /nas/pool0/dockge/stacks/<APP_ID>/ 数据目录）
/data/docker/docker exec dockge docker compose -f /nas/pool0/dockge/stacks/<APP_ID>/compose.yaml down
```

### 3. 回退镜像加速配置（如需）

```bash
rm -f /etc/systemd/system/docker.service.d/10-registry-mirrors.conf /data/bin/docker-mirror-apply /etc/docker/daemon.json
cp -p /data/bin/backups/mi_docker.before-smart-pull.bak /etc/config/mi_docker
systemctl daemon-reload && systemctl restart docker
```

---

## 七、常见问题速查

| 现象 | 原因 | 处理方式 |
| :--- | :--- | :--- |
| `docker: 未找到命令` | 系统/systemd 默认 `PATH` 不含 Docker | 改用绝对路径 `/data/docker/docker` |
| 写 `/etc/docker/daemon.json` 不生效 | 固件脚本动态生成 `/tmp/dockerd/daemon.json` 且含 jshn bug | 运行 `/data/bin/smart-pull --refresh-daemon && systemctl restart docker` |
| `curl http://<IP>:3002/` 返回 404 | 部分 SPA（如 Sun-Panel v2）校验 `Accept` 头 | 改用 `curl -H "Accept: text/html" ...` 或浏览器访问 |
| 桌面端系统内置图标变默认黄色文件夹 | Windows 桌面端（Electron）本地缓存异常 | 彻底退出桌面端后清理 `%APPDATA%\SmartStorage\{Cache,Code Cache,GPUCache,blob_storage,Session Storage}` |
| 11:05 / 23:05 后自装 App 图标短暂消失 | 小米官方每日两次插件对账 | 无需干预，`app-keep.timer` 5 分钟内自动补回 |
