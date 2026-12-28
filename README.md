<div align="center">

# MiNAS-tools

**面向自有小米智能存储（RP05）的零依赖小白友好一键维护工具箱**

安全体检 · 临时 root 终端 · SSH 公钥清理 · Home Assistant 保活与远程访问 · HyperWeb 本地可视化控制台

[![CI](https://github.com/Summer-kk/MiNAS-tools/actions/workflows/ci.yml/badge.svg)](https://github.com/Summer-kk/MiNAS-tools/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-v0.5.0-0D6EFF?style=flat-square)](pyproject.toml)
[![Python](https://img.shields.io/badge/Python-3.9%E2%80%933.14-3776AB?style=flat-square)](pyproject.toml)
[![Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-2E7D32?style=flat-square)](pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-4B5563?style=flat-square)](LICENSE)

</div>

[30 秒上手](#30-秒上手) · [核心功能](#核心功能) · [实战指南与 AI 协助部署](#实战指南与-ai-协助部署) · [使用前提与安全边界](#使用前提与安全边界) · [安全护栏](#安全护栏) · [命令行与打包参考](#命令行与打包参考)

> **免责声明**：本工具仅限**自有设备**维护，风险自负。写设备前会弹出二次确认，主流程结束自动还原官方插件文件；请先阅读「[使用前提与安全边界](#使用前提与安全边界)」与 [SECURITY.md](SECURITY.md) 确认可接受后再运行。

## 为什么做这个工具箱

小米智能存储固件更新封掉了早期注入链。`MiNAS-tools` 复用官方桌面端自身的信任链（本地客户端证书 + WebDAV + 原厂解压接口 + 插件网页入口），把复杂的维护流程封装成**双击即开的本地可视化控制台**：

- **零安装、零依赖**：纯 Python 3.9–3.14 标准库实现，无需 `pip install`，Windows 下直接双击 `运行.cmd` 无黑框拉起最大化横屏控制台。
- **小白友好三流程**：顶部状态条自动检测本地桌面端证书与设备状态；一次全局体检三页共享，左侧分段切换 **root 权限与终端 / SSH 与安全收尾 / Home Assistant 保活与远程**，配「下一步推荐」直达主按钮与「使用说明」手册。
- **安全可逆**：证书、令牌与 WebDAV 口令只在内存使用不落盘；6 档底层护栏 + 写前二次确认；提权流程用 `try/finally` 兜底，跑完自动还原官方目录并逐项校验指纹。

## 界面预览

![MiNAS-tools 本地可视化控制台（无真实设备数据演示态）](docs/preview.png)

## 30 秒上手

### 1. 使用前准备

- 电脑已安装并登录过「小米智能存储」桌面端（本机存在 `minasCert` 证书目录），且与设备在同一局域网。
- 电脑已安装 Python **3.9–3.14**（安装时勾选 `Add to PATH`）。
- 如需执行「一键获取 root 权限」，设备上至少安装一个带网页入口的第三方插件（如迅雷、百度网盘）。

### 2. 一键启动控制台

- **Windows（推荐）**：下载或克隆本仓库后，直接双击根目录的 `运行.cmd`（无黑框打开本地控制台，关闭窗口自动退出本地服务）。
- **命令行 / macOS / Linux**：

```powershell
python -m minas_root --gui
```

### 3. 首次成功路径

1. 打开控制台后，确认顶部状态条显示**「桌面端证书就绪」**。
2. 点击右侧「体检结果摘要」里的**「立即体检」**（纯只读、不改设备），约 10 秒即可看到设备状态、暴露面与基线变化。
3. 在左侧按需选择对应标签，顺着「下一步推荐」主按钮完成操作：
   - **root 权限与终端**：试跑检查 → 一键获取 root 权限 → 打开 root 命令行窗口。
   - **SSH 与安全收尾**：复制 SSH 连接命令 → 清理 SSH 公钥并恢复 `/root` → 在小米 App 重启设备关闭 2323。
   - **Home Assistant 保活与远程**：设置端口（默认 `8123`）→ 部署 / 更新保活 → 需要时开启 / 更新远程访问（443 nginx 反代 + WebSocket）；不再需要时分别彻底卸载或关闭远程访问。

## 核心功能

| 功能 | 说明 | 是否写设备 |
| :--- | :--- | :--- |
| **全局设备安全体检** | 检查提权面、系统、插件与数据风险（`RISK/WARN/INFO/OK`），保存脱敏基线并对比变化 | 否（只读） |
| **提权前试跑检查** | 检查证书、服务器 CN、插件入口与运行前指纹 | 否（只读） |
| **一键获取 root 权限** | 二次确认后执行，拿到 root shell 后立刻还原官方目录并逐项校验指纹 | 是（自动还原） |
| **root 命令行窗口** | 内置客户端外弹系统终端直连 2323，无需安装 `nc` | 否 |
| **SSH 与安全收尾** | 一键复制 SSH 命令；清理持久化 root 公钥并把 root home 改回 `/root` | 是（需 2323） |
| **Home Assistant 保活** | 修复开机错挂 `tmpfs` 并保活小米 App 入口与图标；支持一键彻底卸载 | 是（需 2323） |
| **Home Assistant 远程访问** | 通过小米智能存储 App 的 443 nginx 反代与 WebSocket 透传同源访问 HA；让 HA 信任本机反代并给 App 卡片加远程按钮；支持一键关闭还原 | 是（需 2323） |
| **故障恢复（折叠区）** | 提权中途断电/强退后的「中断后还原」（无需 root）与调试用「暂存验证」 | 是 |

## 实战指南与 AI 协助部署

仓库 `docs/` 内置了面向小米智能存储 RP05 的实测避坑与部署指南：

- [Home Assistant 完整安装指南](docs/HA_INSTALL_GUIDE.md)：环境核查、容器部署、米家集成、保活与远程访问全流程。
- [Docker 应用与 App 入口接入指南](docs/DOCKER_APP_GUIDE.md)：Portainer / Dockge 等容器部署与小米 App 入口定时保活。
- [AI Agent 协助部署操作守则](docs/AGENT_DEPLOY_GUIDE.md)：给外部 AI 编程助手（Claude Code / Codex / Cursor 等）阅读的安全红线与标准流程。

<details>
<summary>小白如何让 AI 助手帮你安全部署？（复制一句话即可）</summary>

把下面这段提示词直接发给你正在使用的 AI 助手（先在仓库根目录打开它）：

```text
请先完整阅读 docs/AGENT_DEPLOY_GUIDE.md 和 docs/HA_INSTALL_GUIDE.md（如需装其他 Docker 应用请看 docs/DOCKER_APP_GUIDE.md）。严格遵守文档中的 5 条红线：先执行 python -m minas_root --status 做只读体检，每一步写入设备前先用通俗语言说明并等我确认后再执行，全部完成后提醒我清理公钥并重启设备关闭 2323 端口。
```

</details>

## 使用前提与安全边界

- **本地回环隔离**：控制台仅监听 `127.0.0.1` 随机端口并用一次性内存 Token 校验所有接口；关闭窗口或点「安全退出」自动停服。
- **插件目录只读的固件提不了权（HTTP 403）**：正式流程会在上传前探测插件目录可写性，不可写时直接停下，设备零改动。若有既有 root，可执行 `chown -R u<账号>:u<账号> /nas/pool0/u<账号>/plugin/pluginsrc /nas/pool0/u<账号>/plugin/plugintmp` 修复。
- **公钥是持久的**：提权写入的公钥位于 `/etc/dropbear/authorized_keys` 与 root 的 `~/.ssh/authorized_keys`，重启不消失；用完务必清理。
- **2323 是无鉴权裸 root shell**：仅在本次开机内有效；清理公钥后请在小米 App 重启设备关闭 2323，请勿误删 `/nas` 或 `/data`。
- **Home Assistant 保活是显式持久化**：仅在主动部署时安装 `systemd timer`，随时可彻底卸载，不改官方插件与 nginx。
- **Home Assistant 远程访问也是显式持久化**：`--ha-remote` 会写入设备 nginx 反代配置、修改 HA 的 http 信任配置并给 App 入口卡片加同源按钮，重启后仍生效；不需要时用 `--ha-unremote` 还原并清理（只动本工具自己的配置与备份）。

## 安全护栏

每次运行前按模式锁定底层写闸门，越界请求在发出之前即被拒绝：

| 模式 | 适用场景 | 允许的写操作 |
| :--- | :--- | :--- |
| `readonly` | `--dry-run`、`--status`（未加 `--probe-write`）、`--shell` | 禁止一切 WebDAV / API 写；2323 只允许只读命令 |
| `sandbox` | `--stage-only` | WebDAV 写与解压只允许 `/<pool>/data/minas-root` 下 |
| `swap` | 正式提权、`--restore`、`--status --probe-write` | 在 `sandbox` 上额外放行受控插件路径与状态探测目录 |
| `clean` | `--clean` | 只放行清理命令与两处 `authorized_keys`、`/tmp/` 等白名单目标 |
| `ha_keep` | `--ha-keep` / `--ha-unkeep` | 只放行 Home Assistant 保活白名单路径与 systemd 单元 |
| `ha_remote` | `--ha-remote` / `--ha-unremote` | 只放行 HA 远程访问白名单路径、nginx / apply.py / docker restart 与只读查看命令 |

## 命令行与打包参考

<details>
<summary>展开查看完整 CLI 命令与可选安装</summary>

支持直接使用 `python -m minas_root`（或 `运行.cmd <参数>` 透传），也可以 `pip install -e .` 后使用 `minas-tools` / `minas-root` 命令：

```powershell
python -m minas_root --gui                        # 启动本地可视化控制台（HyperWeb）
python -m minas_root --menu                       # 打开终端中文交互菜单
python -m minas_root --status                     # 只读体检，与上次基线对比
python -m minas_root --dry-run                    # 只读预检，零写入
python -m minas_root --host 192.168.1.100         # 正式执行（写前确认）
python -m minas_root --shell --host 192.168.1.100 # 内置 2323 终端
python -m minas_root --clean --host 192.168.1.100 # 清理持久化公钥
python -m minas_root --restore                    # 中断后还原
python -m minas_root --ha-keep                    # 部署/更新 Home Assistant 保活
python -m minas_root --ha-unkeep                  # 彻底卸载 Home Assistant 保活
python -m minas_root --ha-remote                  # 开启/更新 Home Assistant 远程访问
python -m minas_root --ha-unremote                # 关闭 Home Assistant 远程访问
```

</details>

<details>
<summary>展开查看本地单测与单文件打包</summary>

```powershell
python -m unittest discover -s tests
python -X utf8 scripts/build_release.py
```

第二条命令会在 `dist/` 生成单文件 zipapp（`dist/minas-root.pyz`）与双击启动脚本（`dist/运行.cmd`，全 ASCII + CRLF，无参数双击无黑框启动控制台）。运行摘要与体检基线写入 `runs/`（或 `MINAS_HOME` 指定的目录），不纳入版本管理。

</details>

## 安全与许可证

- 安全披露与边界说明见 [SECURITY.md](SECURITY.md)。
- 本项目基于 [MIT License](LICENSE) 开源。
