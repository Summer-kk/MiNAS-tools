# 小米 NAS 安装 Home Assistant 指南

> 适用设备：小米智能存储 RP05（`aarch64` / Yocto 定制 Linux，固件自带 `Docker 20.10.17`，无 compose）。
> 本文是一份**自包含、可直接照抄执行**的操作指南：覆盖「连接设备 → 环境核查 → 准备配置与镜像 → 启动容器 → 首次引导 → 米家集成 → 接入小米 App 入口/保活/远程 → 加固验收 → 升级回滚 → 故障对照」。
> 仅限自有设备：流程依赖 root，可能影响保修与系统稳定性，操作前先备份重要数据；固件版本与资源占用以「步骤 1 环境核查」的实际输出为准。

---

## 一、先看红线与环境

### 1. 必须知道的约束

1. **Docker 固定不修改**：不升级、不替换、不覆盖 `/data/docker/` 下的二进制，也不改 `/etc/config/mi_docker` 和 `/lib/systemd/system/docker.service`。这套组件由固件签名托管（`docker.version`、`docker.sign`），固件更新会还原，替换后出问题没有官方支持，还可能影响小米自带的容器功能。固件自带 `Docker 20.10.17`（无 compose，不支持 zstd 镜像层）；镜像层不兼容时，在 PC 侧转换后再 `docker load`。
2. **只能跑 HA Container**：HA OS 需要 KVM/独占设备，Supervised 需要 Debian + systemd，本机都不满足。容器版没有加载项商店，米家集成作为自定义组件安装。
3. **Docker 命令写全路径**：默认 `PATH` 不含 Docker，统一用 `/data/docker/docker`。
4. **配置与数据库放数据盘**：`/nas/pool0/u<UID>/ha-config`；容量有限的 `/data` 只放镜像与 tar 暂存。
5. **核心容器禁动**：`miot_central` 禁止停止、修改或删除。
6. **2323 是裸 root shell**：连上即 root，无鉴权，仅本次开机有效；装完请在小米 App 重启设备关闭 2323（或用本项目的 `--clean` 清理公钥后再重启）。

### 2. 环境基线

| 项目 | 约束 / 说明 |
| :--- | :--- |
| 设备 | 小米智能存储 RP05 |
| 架构 / 系统 | `aarch64` / Yocto 定制 Linux |
| 系统分区 | `/data` 容量有限（Docker 数据在 `/data/docker_data`），只放镜像与 tar 暂存 |
| 数据盘 | `/nas/pool0`（FUSE），放配置目录与数据库 |
| Docker | 固件自带 `20.10.17`，**无 compose**，不支持 zstd 镜像层 |
| 镜像 | `ghcr.io/home-assistant/home-assistant:stable`（PC 侧拉取并转换后导入） |
| 配置目录 | `/nas/pool0/u<UID>/ha-config` |

---

## 二、步骤 0：开启 root 并连上 2323

前置条件同 [README.md](../README.md)：电脑已安装并登录过小米智能存储桌面端（存在 `minasCert`），与设备同网段；设备上至少安装一个带网页入口的第三方插件（如迅雷、百度网盘），提权链路会借用它的入口。

```powershell
python -m minas_root --host <NAS_IP>          # 一键获取 root：写设备前二次确认，结束自动还原官方插件目录
python -m minas_root --shell --host <NAS_IP>  # 内置 2323 root 终端，无需额外安装 nc
```

- 也可用任何已开启的 2323 shell（如 `nc <NAS_IP> 2323`）；发现 IP 与连接 2323 的写法见 [DOCKER_APP_GUIDE.md](DOCKER_APP_GUIDE.md) 第二节。
- 本文所有 `bash` 代码块都在这个 root shell 里以 `root` 执行。
- 可选：`dockerctl` 插件（9302）用于日常查看容器、日志、镜像；它只监听 `127.0.0.1`，局域网直连 9302 会被拒绝。

---

## 三、步骤 1：环境核查（只读）

```bash
id; uname -m; uname -r
/data/docker/docker version
df -h /data; free -m
curl -s -o /dev/null -w "%{http_code}" https://ghcr.io/v2/    # 401 表示可达
```

**关键判断**：本机固定使用固件自带的 `Docker 20.10.17`（不升级、不替换），它**不支持 zstd 镜像层**；镜像只能走第四节（PC 中转 + 层转换），否则无论直连还是镜像站都会报 `archive/tar: invalid tar header`。本指南只保留这一条路线；固件若更新 Docker，需重新实测后再改文档。

验证可选插件：

```bash
ls -d /home/u<UID>/plugin/dockerctl
curl -s http://127.0.0.1:9302/api/health     # {"ok": true}
```

---

## 四、步骤 2：准备目录并获取镜像

### 1. 配置目录

```bash
mkdir -p /nas/pool0/u<UID>/ha-config
```

配置与数据库放数据盘，不要放在容量有限的 `/data`。

### 2. PC 侧拉取镜像（先下到本地）

**下载策略**：不在 NAS 上直接拉镜像，统一先在 PC 上把 `linux/arm64` 镜像下到本地（国内镜像站优先、官方 `ghcr.io` 兜底），再转换并经局域网传到 NAS。这样既避开 NAS 访问 ghcr 慢/断流，也同时完成 zstd 层转换。

先下载 crane（单文件，免安装）：

```powershell
curl.exe -sSL -o crane.tar.gz https://github.com/google/go-containerregistry/releases/latest/download/go-containerregistry_Windows_x86_64.tar.gz
tar -xzf crane.tar.gz crane.exe
.\crane.exe version
```

再拉取镜像。`$sources` 按顺序尝试：先 `ghcr.nju.edu.cn`，再 `ghcr.m.daocloud.io`，最后官方 `ghcr.io`；三者都失败才会退出：

```powershell
$image = 'home-assistant/home-assistant:stable'
$sources = @('ghcr.nju.edu.cn', 'ghcr.m.daocloud.io', 'ghcr.io')
Remove-Item -ErrorAction SilentlyContinue ha.tar
$ok = $false
foreach ($registry in $sources) {
  Write-Host "==> 从 $registry 拉取 linux/arm64"
  .\crane.exe pull --platform linux/arm64 --cache_path .\crane-cache "$registry/$image" ha.tar
  if ($LASTEXITCODE -eq 0 -and (Test-Path ha.tar)) { $ok = $true; break }
  Remove-Item -ErrorAction SilentlyContinue ha.tar
}
if (-not $ok) { throw '所有来源都失败：检查网络，或把可用的 GHCR 镜像源加入 $sources' }
```

- 必须带 `--platform linux/arm64`，否则可能拉到 amd64。
- `ghcr.nju.edu.cn`、`ghcr.m.daocloud.io` 是第三方 GHCR 镜像站，路径与 `ghcr.io` 相同（只换域名）。镜像站可能波动或下线，失败时脚本自动回退官方；同一镜像在各源的摘要应一致，可用 `crane digest` 复核。
- `--cache_path .\crane-cache` 缓存已下载的层；下载慢或中断时重跑同一条命令即可复用（日志显示各层 `found (compressed) in cache`），不会从零开始。
- 若 `github.com` 下载 crane 太慢：crane 是单文件可执行程序，可在能访问 GitHub 的机器上下载 `crane.exe` 后复制到当前目录；不要用来路不明的可执行文件。

### 3. 转换镜像层

PC 上执行。Python 3.9 及以上均可：3.14+ 直接用标准库 `compression.zstd`；3.9–3.13 先在同一解释器下执行 `python -m pip install zstandard`，脚本会自动回退到该模块。

```python
# convert.py —— 把 zstd 层转换为 Docker 20.10 可读的普通 tar 层
import json
import os
import shutil
import sys
import tarfile

try:                                # Python 3.14+ 标准库
    from compression import zstd as _zstd
except ImportError:                 # 3.9–3.13 先 pip install zstandard
    try:
        import zstandard as _zstd
    except ImportError:
        sys.exit("缺少 zstd 解压模块：请用 Python 3.14+，或先执行 pip install zstandard")

SRC = r"ha.tar"                 # crane 导出的镜像包
WORK = r"work"                  # 中间目录
DST = r"ha-plain.tar"           # 输出：普通层镜像包

os.makedirs(WORK, exist_ok=True)

# 1) 解出外层 tar
with tarfile.open(SRC, "r|") as tf:
    for member in tf:
        if member.isfile():
            tf.extract(member, WORK, set_attrs=False)

# 2) zstd 层解压为普通 tar
for name in os.listdir(WORK):
    path = os.path.join(WORK, name)
    if name.endswith(".tar.zst") and os.path.isfile(path):
        out = path[: -len(".zst")]
        with _zstd.open(path, "rb") as fsrc, open(out, "wb") as fdst:
            shutil.copyfileobj(fsrc, fdst, 4 * 1024 * 1024)
        os.remove(path)

# 3) 改写 manifest 中的层文件名
mpath = os.path.join(WORK, "manifest.json")
with open(mpath, "r", encoding="utf-8") as f:
    manifest = json.load(f)
for entry in manifest:
    entry["Layers"] = [x.replace(".tar.zst", ".tar") for x in entry["Layers"]]
with open(mpath, "w", encoding="utf-8") as f:
    json.dump(manifest, f)

# 4) 重新打包：层在前，config 次之，manifest.json 最后
layers = manifest[0]["Layers"]
config = manifest[0]["Config"]
with tarfile.open(DST, "w") as out:
    for name in layers + [config, "manifest.json"]:
        out.add(os.path.join(WORK, name), arcname=name)
```

### 4. 传输与导入

```powershell
# PC：把转换结果目录挂成临时 HTTP 服务
python -m http.server 8766 --bind 0.0.0.0 --directory <转换输出目录>
```

```bash
# NAS：下载并导入
curl -sS -o /data/ha-plain.tar http://<PC_IP>:8766/ha-plain.tar
/data/docker/docker load -i /data/ha-plain.tar
/data/docker/docker images | grep home-assistant
```

导入成功后删除 `/data/ha-plain.tar`，释放系统分区空间。

---

## 五、步骤 3：启动容器与首次引导

```bash
/data/docker/docker run -d --name homeassistant \
  --privileged --restart=unless-stopped --network=host \
  -e TZ=Asia/Shanghai \
  -v /nas/pool0/u<UID>/ha-config:/config \
  -v /run/dbus:/run/dbus:ro \
  ghcr.io/home-assistant/home-assistant:stable
```

| 参数 | 原因 |
| :--- | :--- |
| `--network=host` | HA 的设备发现依赖 mDNS；8123 直接绑定 NAS IP |
| `--privileged` | 官方推荐，访问硬件与后续 USB 适配器需要 |
| `-v /run/dbus:/run/dbus:ro` | 访问宿主 D-Bus |
| `--restart=unless-stopped` | NAS 重启后自动恢复 |
| `-e TZ=Asia/Shanghai` | 时区与日志时间 |

验证：

```bash
/data/docker/docker ps --filter name=homeassistant
/data/docker/docker inspect -f '{{.State.Status}} {{.Config.Image}}' homeassistant
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8123/onboarding.html
```

- `/onboarding.html` 返回 `200` 表示前端已就绪；根路径 `/` 返回 `302` 或 `200` 都说明 HTTP 已起来（完成引导后为 `200`）。
- 首次启动到可访问约需 1 分钟。

**首次引导**：浏览器打开 `http://<NAS_IP>:8123`，创建账号，设置位置与时区。

---

## 六、步骤 4：安装米家集成

设备上 `github.com` 与 `raw.githubusercontent.com` 通常不可达，但 `codeload.github.com` 可用；NAS 没有 git，所以用 zip：

```bash
curl -L -o /tmp/ha.zip https://codeload.github.com/XiaoMi/ha_xiaomi_home/zip/refs/heads/main
mkdir -p /tmp/ha-src && unzip -q /tmp/ha.zip -d /tmp/ha-src
mkdir -p /nas/pool0/u<UID>/ha-config/custom_components
cp -r /tmp/ha-src/ha_xiaomi_home-main/custom_components/xiaomi_home \
      /nas/pool0/u<UID>/ha-config/custom_components/
/data/docker/docker restart homeassistant
```

固定版本时把 `heads/main` 换成 `tags/vX.Y.Z`。

日志里出现下面这行是正常的（自定义组件提示，不是错误）：

```text
We found a custom integration xiaomi_home which has not been tested by Home Assistant
```

然后进入 UI：**设置 → 设备与服务 → 添加集成 → Xiaomi Home**，登录米家账号并选择地区（中国大陆），再选择家庭与要导入的设备。

- 本地控制需要小米中枢网关（固件 `3.3.0_0023` 及以上）；没有则走米家云。
- 官方集成不支持蓝牙、红外、虚拟设备。
- HA 启动时会从 PyPI 安装集成依赖，需保证 NAS 可访问 `pypi.org`。

---

## 七、步骤 5：接入小米 App 入口、保活与远程访问

装好容器后，用本项目接入小米 App：

```powershell
python -m minas_root --ha-keep --host <NAS_IP> --ha-port 8123     # 部署/更新保活与 App 入口
python -m minas_root --ha-remote --host <NAS_IP> --ha-port 8123   # 可选：443 nginx 反代 + WebSocket 远程访问
```

两条命令都走 2323 root shell，写设备前确认；图形控制台对应「Home Assistant 保活与远程」标签页。

![Home Assistant 小米 App 入口效果](ha-entry.png)

### 1. 保活与 App 入口（`--ha-keep`）

- 在小米 App 中新增 Home Assistant 卡片/图标；卡片页的「打开 Home Assistant」指向 `http://<NAS_IP>:8123/`（局域网），状态点来自 `/data/ha-keep/status.json`。
- 安装 `ha-keep.service` + `ha-keep.timer`（随 `nas-pool0.mount` 挂载事件开机自动触发 + 每 5 分钟定时兜底）：
  - Docker 启动早于 `nas-pool0.mount` 时，容器 `/config` 虽在 `docker inspect` 中仍显示 `bind`，但实际错绑到了 FUSE 挂载前的空目录（`stale-bind`）；巡检通过比对宿主 `configuration.yaml` 与容器内 `/config/configuration.yaml` 的 `dev:ino`（同时兼容 `tmpfs` 判定），发现不一致或缺失即自动 `docker restart homeassistant` 恢复真配置。
  - 小米插件服务会按云端清单对账 `u<UID>.list`，清除非白名单入口；巡检会从 `/data/ha-keep/` 补回 UI、软链接、图标与清单条目。
- 源资产独立放在 `/data/ha-keep/`，不受小米插件对账影响；卸载用 `python -m minas_root --ha-unkeep --host <NAS_IP>`。

### 2. 远程访问（`--ha-remote`，可选）

- 写入 `/etc/nginx/conf.d/luci/ha_proxy.conf`：443 nginx 反代 + `/api/websocket` WebSocket 透传；让 HA 信任本机反代（优先改 `.storage/http` 的 `use_x_forwarded_for` / `trusted_proxies`，不改 `configuration.yaml`）；首页卡片增加同源远程按钮。
- 关闭用 `python -m minas_root --ha-unremote --host <NAS_IP>`，会还原 HA 配置与卡片并删除反代配置。
- 远程访问也是显式持久化，重启后仍生效；经小米 App 的 443 入口可同源访问 HA。

通用容器接入 App 入口/保活的 6 份资产契约与部署步骤见 [DOCKER_APP_GUIDE.md](DOCKER_APP_GUIDE.md) 第四节（完整源码以项目模板为准）。

---

## 八、步骤 6：加固与验收

### 1. 可选加固（限制数据库增长）

```yaml
# /nas/pool0/u<UID>/ha-config/configuration.yaml 示例
recorder:
  purge_keep_days: 7
  exclude:
    domains:
      - automation
      - updater
```

这是可选加固项，安装时默认不写入（`configuration.yaml` 保持 `default_config` 默认配置）。

### 2. 验收清单

- `docker ps` 中 `homeassistant` 为运行状态，`http://<NAS_IP>:8123` 可从局域网访问并登录。
- 米家设备出现在实体列表并能控制。
- `/nas/pool0/u<UID>/ha-config` 下有 `.HA_VERSION`、`configuration.yaml`、`.storage/`，数据库 `home-assistant_v2.db` 正常增长。
- 重启 NAS 后：`docker ps` 容器自动恢复、8123 可访问、App 入口仍在（`systemctl is-active ha-keep.timer` 为 `active`）。
- 开启远程访问时，经小米 App 的 443 入口能打开 HA，WebSocket 连接正常。
- 备份整个 `ha-config` 目录。

---

## 九、升级、回滚与卸载

### 1. 升级 HA

1. 先备份配置：`/data/docker/docker stop homeassistant` 后整目录备份 `/nas/pool0/u<UID>/ha-config`（含 `.storage` 与数据库），再启动容器。
2. 按第四节重新拉取（PC 中转；脚本自动国内镜像优先并复用 `crane-cache`）→ 转换 → 传输 → `docker load`。
3. 删旧容器并重建（沿用第五节的 `docker run` 命令）：

```bash
/data/docker/docker rm -f homeassistant
# 然后重新执行第五节的 docker run 命令
```

4. 启动约 1 分钟后核对 `.HA_VERSION`、日志与 8123。
- 需要可复现版本时，把 `stable` 换成具体版本标签（例如 `2026.12.1`）；`stable` 会随上游发布变化。

### 2. 回滚与卸载

先在 PC 上卸载本项目写入的 App 入口、保活与远程访问（如部署过）：

```powershell
python -m minas_root --ha-unremote --host <NAS_IP>   # 如开启过远程访问
python -m minas_root --ha-unkeep --host <NAS_IP>     # 如部署过保活
```

再在 2323 root shell 里删除容器并处理配置：

```bash
/data/docker/docker rm -f homeassistant
# 删除或还原 /nas/pool0/u<UID>/ha-config
```

NAS 系统无改动；镜像可用 `/data/docker/docker rmi ghcr.io/home-assistant/home-assistant:stable` 清理。

### 3. 清理临时产物

- NAS：`/data/ha-plain.tar`、`/tmp/ha*`（导入/安装后即可删）。
- PC：crane 二进制、`ha.tar`、`work/`、`ha-plain.tar`。

---

## 十、故障对照

| 现象 | 原因 | 处理 |
| :--- | :--- | :--- |
| `archive/tar: invalid tar header` | 镜像层是 zstd，Docker 20.10 不支持 | 走第四节转换 |
| 下载慢、0 字节或中断 | ghcr 大文件被限速/断流，NAS 直连更明显 | 走第四节第 2 步：国内镜像优先、自动回退官方；中断后重跑同一条命令会复用 `crane-cache` |
| 国内镜像站不可用 | 第三方服务波动或下线 | 脚本自动回退 `ghcr.io`；也可在 `$sources` 中换成你网络可用的 GHCR 镜像站 |
| 镜像站拉到一半失败 | 第三方镜像站波动 | 脚本会自动换下一个来源，最后回退官方 `ghcr.io` |
| 局域网访问 9302 失败 | dockerctl 只绑 `127.0.0.1` | 经 Nginx 路径或本机访问 |
| `database is locked` | 配置目录在 FUSE 上 | 把 `ha-config` 临时迁回 `/data`（会占用系统分区空间） |
| 容器重启后消失 | `restart` 策略未生效或 Docker 未自启 | 检查 `docker inspect` 的 `RestartPolicy` |
| 重启后 HA 配置变空/进入初次引导 | Docker 早于 `nas-pool0.mount` 启动，`/config` 错绑到挂载前空目录（`stale-bind`） | 确认已部署新版 `--ha-keep`（按 `dev:ino` 判错挂并绑定 `nas-pool0.mount` 触发）；手动可 `docker restart homeassistant` |
| `xiaomi_home` 日志每 13 秒报 `on mips request timeout` / `master/proxy/getDevList` | 内置中枢（`miot_central`）本地 `proxy_service` 僵死，或与 HA 同时开机抢跑（官方要求内置中枢软件 ≥ `0.8.0`） | 在小米 App 重启 NAS 恢复中枢（等 HA 起来 2 分钟后必要时重载 `Xiaomi Home`）；若仍持续超时则将集成控制模式切到云端 |
| App 卡片或图标消失 | 小米插件服务对账清除了非白名单入口 | 等 `ha-keep.timer` 下次巡检，或执行 `systemctl start ha-keep.service` |
| 8123 暂时连不上 | 容器正在重启 | 等约 1 分钟；`/data/docker/docker logs homeassistant` 查看日志 |
