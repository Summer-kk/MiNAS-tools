# AI Agent 协助部署操作守则（MiNAS-tools）

> 本文件面向协助用户在自有小米智能存储（RP05）上完成体检、Docker 应用或 Home Assistant 部署的 AI Agent（如 Claude Code、Codex、Cursor、Antigravity 等）。
> **在执行任何操作前，请先通读本文档与对应专题指南。**
> **命令前缀按仓库形态区分**：本开发仓（根目录含 `main.py`）统一用 `python -m minas_root <参数>`；公开源码仓与单文件发布包（根目录无 `main.py`）用 `python -m minas_root <参数>`。下文按公开仓写法给出。

---

## 执行前 / 收尾 3 步必检清单

1. **执行前**：确认设备为本人自有、桌面端已登录且与 NAS 同局域网；先跑 `python -m minas_root --status` 只读体检；任何写设备动作先向用户说明「改什么 / 不改什么 / 怎么回退」并取得确认（仅脚本化调用才用 `--yes`）。
2. **执行中**：只走本工具内置子命令，不手写高风险覆盖脚本；Docker 命令一律 `/data/docker/docker` 全路径；重跑 `--ha-keep` 会覆写卡片 `index.html`，已开启远程访问的设备必须紧跟补跑 `python -m minas_root --ha-remote --host <NAS_IP>`。
3. **收尾**：核验容器、页面与 App 入口；执行 `python -m minas_root --clean --host <NAS_IP>` 清理公钥；提醒用户在「小米智能存储」App 中重启一次设备以关闭 2323 端口。

---

## 一、必须遵守的 5 条硬红线

1. **仅限自有设备，写前必须由人类二次确认**：任何会写入设备文件系统、创建/重启容器、修改配置或开启 2323 端口的命令，执行前必须用直白语言向用户说明「将会改什么、不会改什么、怎么回退」，获得明确确认后再执行。
2. **禁止破坏原厂核心组件**：
   - 严禁停止、修改、覆盖或删除核心容器 `miot_central`；
   - 严禁修改、升级或替换 `/data/docker/` 下的原厂 Docker 二进制与 `/etc/config/mi_docker`、`/lib/systemd/system/docker.service`；
   - 严禁往只读满载的根分区 `/` 安装宿主机面板（如 1Panel、宝塔等），所有扩展应用一律容器化。
3. **优先调用本仓库自带护栏的受控命令**：
   - 安全体检、提权、还原、清理、Home Assistant 保活与远程访问，**优先调用本工具的内置子命令（开发仓 `python -m minas_root`，公开仓/发布包 `python -m minas_root`）**，不要手写高危覆盖脚本绕过 6 档安全护栏。
4. **凭据与隐私零泄漏**：
   - 禁止把用户设备的真实内网 IP、账号 UID、设备 DID、桌面端证书、WebDAV 口令、SSH 私钥写入仓库文件、公开 Issue 或对话外发记录。
5. **收尾必做安全提醒**：
   - 2323 端口为无鉴权裸 root shell（仅本次开机有效），SSH 公钥写入 overlay 上层重启不会消失；
   - 全部部署验收完成后，**必须提醒用户执行 `--clean` 清理公钥，并在小米智能存储 App 中重启一次设备以关闭 2323 端口**。

---

## 二、标准协助流程（推荐主模式）

> 当用户让你「帮忙部署」但未说明具体目标时，先用 1 句话列出 4 个常见目标请用户选一个：**（1）只读安全体检**、**（2）安装 Home Assistant + 保活 + 远程访问**、**（3）安装其他 Docker 应用（如 Portainer/Dockge）**、**（4）清理公钥并安全收尾**，确认后再开始第 1 步。

### 第 1 步：只读前置检查（零写入）
在动手前，先确认本机已安装并登录「小米智能存储」桌面端，且电脑与 NAS 在同一局域网，然后执行只读体检：

```powershell
python -m minas_root --status
```

根据体检输出确认：
- 是否能定位桌面端证书与设备地址；
- `2323` 端口当前是否已连通（已连通可直接跳到第 3 步；未连通按第 2 步处理）。

### 第 2 步：按需获取维护 root 权限（需用户确认）
先跑只读预检确认插件目录可写，再在用户确认后执行提权：

```powershell
python -m minas_root --dry-run
python -m minas_root --host <NAS_IP>
```

> 若提示插件目录只读（HTTP 403），立刻停止并如实告知用户，不要强行覆盖。

### 第 3 步：按用户目标查阅对应专题指南并执行
- **安装 / 迁移 Home Assistant + 米家集成**：先完整阅读 [HA_INSTALL_GUIDE.md](HA_INSTALL_GUIDE.md)，严格遵循：
  - Docker 命令一律写全路径 `/data/docker/docker`；
  - 配置与数据盘挂载到 `/nas/pool0/u<UID>/ha-config`，不要撑爆 `/data`；
  - 部署完成后，优先用本工具内置命令一键开启保活与远程访问：
    ```powershell
    python -m minas_root --ha-keep --host <NAS_IP>
    python -m minas_root --ha-remote --host <NAS_IP>
    ```
  - **注意**：重跑 `--ha-keep` 会覆写卡片 `/data/ha-keep/index.html`（连同远程按钮标记），已开启远程访问的设备必须在部署保活后紧跟补跑 `python -m minas_root --ha-remote --host <NAS_IP>` 再验收。
- **安装其他 Docker 应用（如 Portainer / Dockge 或任意 Compose 服务）并接入小米 App 入口**：先完整阅读 [DOCKER_APP_GUIDE.md](DOCKER_APP_GUIDE.md)，按第四节通过 Dockge 堆栈部署（大体积数据挂载到 `/nas/pool0/...`），再按第五节接入统一 `app-keep` 实现小米 App 入口与保活。

### 第 4 步：逐项验收与安全收尾
1. 核验目标容器状态（`/data/docker/docker ps`）、页面可访问性与预期功能；
2. 向用户确认无需再调试后，执行公钥清理：
   ```powershell
   python -m minas_root --clean --host <NAS_IP>
   ```
3. 明确提醒用户在「小米智能存储」App 中**重启一次设备**以关闭 2323 端口（已部署的 `--ha-keep` / `--ha-remote` 重启后仍自动生效）。

---

## 三、异常与回退指引

- **提权中途断电 / 强退**：运行 `python -m minas_root --restore` 将官方插件目录恢复原状（不需要 root）。
- **撤销 Home Assistant 远程访问**：运行 `python -m minas_root --ha-unremote --host <NAS_IP>`。
- **彻底卸载 Home Assistant 保活与 App 图标**：运行 `python -m minas_root --ha-unkeep --host <NAS_IP>`。
- 同一排障方向连续失败 2 次无新增证据时，停止盲试，整理脱敏后的报错信息与已排除项交由用户决策。
