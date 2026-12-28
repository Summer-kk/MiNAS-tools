"""cli.py — 唯一薄调度入口。

只做三件事：解析参数、按阶段编排、把异常翻成人话。业务逻辑一律在 minas_root 包里。
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path


def _app_root():
    """源码运行时是仓库根目录；封成单文件 zipapp 后没有真实 __file__，退回当前目录。"""
    try:
        here = Path(__file__).resolve().parent.parent
        if (here / "pyproject.toml").is_file():
            return here
    except (OSError, NameError):
        pass
    return Path.cwd()


ROOT = Path(os.environ.get("MINAS_HOME") or _app_root())

from minas_root.console.ui import Console
from minas_root.console.errors import EXIT_DEVICE, EXIT_INTERRUPTED, EXIT_OK, EXIT_PRECONDITION, EXIT_RESTORE, ToolError, friendly
from minas_root.transport import tls as c02_01_tls, guard as c02_05_guard
from minas_root.payload import root_payload as c03_01_root_payload, cgi as c03_02_cgi, sshkey as c03_03_sshkey
from minas_root.discover import cert as s01_01_cert, server_name as s01_02_server_name, host as s01_03_host
from minas_root.credentials import token as s02_01_token, webdav as s02_02_webdav
from minas_root.preflight import pool_scan as s03_01_pool_scan, plugin_choice as s03_02_plugin_choice, fingerprint as s03_03_fingerprint
from minas_root import stage as s04_01_stage
from minas_root.swap import swap as s05_01_swap, trigger as s05_02_trigger
from minas_root.shell import raw as c04_01_raw
from minas_root.webui import server as c06_02_server
from minas_root.restore import restore as s06_01_restore, clean as s06_02_clean
from minas_root.status import collect as s07_01_collect, report as s07_02_report
from minas_root import ha_keep as s08_01_keep
from minas_root import ha_remote as s09_01_remote

VERSION = "0.5.2"
RESULTS = ROOT / "runs" / "s01_discover" / "results" / "s01_summary.json"
STATUS_BASELINE = ROOT / "runs" / "s07_status" / "results" / "status.json"


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="minas-root",
        description="在自有小米智能存储上恢复维护用 root shell，跑完自动还原。",
        epilog="不带参数直接运行即可；先跑 --dry-run 只读预检更稳妥。")
    parser.add_argument("--dry-run", action="store_true", help="只读预检：只看环境与指纹，不写设备")
    parser.add_argument("--stage-only", action="store_true",
                        help="走到「cgi 解压落地」为止：会往设备写暂存文件，但不改名官方目录、不触发执行")
    parser.add_argument("--restore", action="store_true", help="只把设备恢复原状（中断后使用，不需要 root）")
    parser.add_argument("--clean", action="store_true",
                        help="删除本工具留下的 root 公钥行并把 root 的 home 改回 /root（走 2323 的 root shell）")
    parser.add_argument("--status", action="store_true",
                        help="只读体检：SSH 与 root 现状、系统状态、插件与暴露面；与上次基线对比")
    parser.add_argument("--menu", action="store_true",
                        help="打开中文交互菜单（非交互环境自动回退只读体检）")
    parser.add_argument("--gui", action="store_true",
                        help="启动基于 HyperWeb 的本地可视化控制台（双击 dist/运行.cmd 默认使用）")
    parser.add_argument("--no-browser", action="store_true",
                        help="配合 --gui 使用：只启动本地服务并打印地址，不自动打开浏览器窗口")
    parser.add_argument("--shell", action="store_true",
                        help="直连 2323 端口的 root 交互终端（内置客户端，无需 nc）")
    parser.add_argument("--ha-keep", action="store_true",
                        help="部署/更新 Home Assistant 挂载修复与 App 入口保活（走 2323 root shell）")
    parser.add_argument("--ha-unkeep", action="store_true",
                        help="彻底卸载 Home Assistant 保活与 App 入口（走 2323 root shell）")
    parser.add_argument("--ha-remote", action="store_true",
                        help="开启/更新 Home Assistant 远程访问（nginx 反代 + WebSocket，走 2323 root shell）")
    parser.add_argument("--ha-unremote", action="store_true",
                        help="关闭 Home Assistant 远程访问并还原配置（走 2323 root shell）")
    parser.add_argument("--ha-port", type=int, default=s08_01_keep.DEFAULT_HA_PORT,
                        help="Home Assistant 端口（默认 %d）" % s08_01_keep.DEFAULT_HA_PORT)
    parser.add_argument("--probe-write", action="store_true",
                        help="体检时额外探测插件目录是否可写（会建一个空目录再删掉，需配合 --yes）")
    parser.add_argument("--yes", action="store_true", help="跳过写设备前的确认（脚本化调用用）")
    parser.add_argument("--host", help="设备地址；默认自动发现或交互输入")
    parser.add_argument("--cert-dir", help="桌面端证书目录；默认自动搜索 minasCert")
    parser.add_argument("--pool", default="pool0", help="存储池名（默认 pool0）")
    parser.add_argument("--plugin", help="借用哪个插件的网页入口；默认自动挑选")
    parser.add_argument("--ssh-key", help="专用 SSH 私钥路径；默认 ~/.ssh/id_ed25519_minas")
    parser.add_argument("--shell-port", type=int, default=2323, help="socat 监听端口（默认 2323）")
    return parser.parse_args(argv)


MENU_OPTIONS = (
    ("1", "设备安全体检（只读，看风险与基线变化，默认）"),
    ("2", "提权前预检演习（只读，查证书/插件/指纹）"),
    ("3", "一键提权（写设备前二次确认，跑完自动还原）"),
    ("4", "中断后还原（把官方插件目录恢复原状）"),
    ("5", "清理持久化痕迹（删公钥行并把 root home 改回 /root）"),
    ("6", "进入 root 终端（直连 2323，无需 nc）"),
    ("7", "Home Assistant 保活与 App 图标（部署/卸载，需 2323）"),
    ("8", "Home Assistant 远程访问（nginx 反代 + WebSocket，开启/关闭，需 2323）"),
    ("0", "退出"),
)

HA_MENU_OPTIONS = (
    ("1", "部署/更新"),
    ("2", "彻底卸载"),
    ("0", "返回"),
)

HA_REMOTE_MENU_OPTIONS = (
    ("1", "开启/更新远程访问"),
    ("2", "关闭远程访问"),
    ("0", "返回"),
)


def _has_explicit_mode(args):
    """是否传了明确的子模式（菜单模式下显式子模式优先，不再弹菜单）。"""
    return bool(args.status or args.dry_run or args.stage_only or args.restore
                or args.clean or args.shell or args.ha_keep or args.ha_unkeep
                or args.ha_remote or args.ha_unremote)


def apply_menu(args, ui):
    """--menu：在确定护栏模式之前把菜单选择落到对应参数；返回所选编号或 None。"""
    if not args.menu or _has_explicit_mode(args):
        return None
    while True:
        choice = ui.choose("请选择要执行的操作：", MENU_OPTIONS, default="1")
        if choice == "7":
            sub = ui.choose("Home Assistant 保活与 App 图标：", HA_MENU_OPTIONS, default="0")
            if sub == "1":
                args.ha_keep = True
                return "7"
            if sub == "2":
                args.ha_unkeep = True
                return "7"
            continue                # 0 返回：回到主菜单重新选择
        if choice == "8":
            sub = ui.choose("Home Assistant 远程访问（nginx 反代 + WebSocket）：",
                            HA_REMOTE_MENU_OPTIONS, default="0")
            if sub == "1":
                args.ha_remote = True
                return "8"
            if sub == "2":
                args.ha_unremote = True
                return "8"
            continue                # 0 返回：回到主菜单重新选择
        if choice == "1":
            args.status = True
        elif choice == "2":
            args.dry_run = True
        elif choice == "3":
            pass                    # 正式模式：子模式保持 False，交给 guard_mode 落到 swap
        elif choice == "4":
            args.restore = True
        elif choice == "5":
            args.clean = True
        elif choice == "6":
            args.shell = True
        return choice


def guard_mode(args):
    """参数 → 护栏模式：与实际执行分支同序，冲突的标志组合不会放宽到不会执行的写操作。"""
    if args.clean:
        return "clean"
    if args.shell:
        return "readonly"
    if args.ha_keep or args.ha_unkeep:
        return "ha_keep"
    if args.ha_remote or args.ha_unremote:
        return "ha_remote"
    if args.status:
        return "swap" if args.probe_write else "readonly"
    if args.restore:
        return "swap"
    if args.dry_run:
        return "readonly"
    if args.stage_only:
        return "sandbox"
    return "swap"


def mask(text, keep=8):
    """日志与摘要里只保留前缀，避免把完整设备标识写进文件。"""
    text = str(text)
    return text if len(text) <= keep else text[:keep] + "…"


def mask_name(name):
    """nas.<uid>.<did>.<role> → nas.….….0：只留结构，不落身份。"""
    parts = str(name).split(".")
    if len(parts) == 4:
        return "%s.….….%s" % (parts[0], parts[3])
    return mask(name, 6) + "…"


def pick_bundle(bundles, host, ui):
    """有多个证书时逐个探测，谁通过用谁；返回 (三元组, 服务器名, 上下文, 全部尝试记录)。"""
    triples = []
    for item in bundles:
        factory = lambda item=item: c02_01_tls.make_context(item["ca"], item["cert"], item["key"])
        name, attempts = s01_02_server_name.discover(host, item["prefix"], factory)
        triples.append((item, name, attempts))
        if name:
            context = c02_01_tls.make_context(item["ca"], item["cert"], item["key"])
            return item, name, context, triples
    return None, None, None, triples


def run_discovery(args, ui):
    """s01：证书 → 设备地址 → 服务器 CN。"""
    ui.step("定位桌面端证书")
    cert_dir = s01_01_cert.find_dir(args.cert_dir)
    if cert_dir is None:
        raise ToolError(
            "没找到桌面端证书目录。请先在这台电脑上安装并登录「小米智能存储」桌面端。",
            exit_code=EXIT_PRECONDITION,
            next_step="登录一次 App 后重跑；证书目录不在默认位置时用 --cert-dir 指定。")
    items = s01_01_cert.bundles(cert_dir)
    ui.ok("%s（%d 套证书）" % (cert_dir, len(items)))
    ui.detail(c02_01_tls.describe())

    ui.step("选择设备地址")
    if args.host:
        hosts = [args.host.strip()]
        ui.ok("使用指定地址 %s" % hosts[0])
    else:
        hosts = s01_03_host.detect()
        if not hosts:
            raise ToolError("没自动发现设备。请确认设备已开机并与电脑同一局域网。",
                            exit_code=EXIT_PRECONDITION,
                            next_step="在 App 或路由器里查到设备 IP，用 --host <IP> 再跑。")
        ui.ok("自动发现 %d 个候选：%s（逐个试，证书对得上才算）"
              % (len(hosts), ", ".join(hosts)))

    # 候选可能混着路由器、别的设备：必须按「证书对得上」来选，不能取第一个
    ui.step("探测服务器证书名称")
    item = server_name = context = None
    triples = []
    tried = []
    for host in hosts:
        item, server_name, context, triples = pick_bundle(items, host, ui)
        if server_name:
            break
        reason = triples[0][2][0][1] if triples and triples[0][2] else "无响应"
        tried.append((host, reason))
        ui.detail("%s：证书都不匹配（%s），换下一个候选" % (host, reason))
    if not server_name:
        detail = "; ".join("%s → %s" % pair for pair in tried) or "(无候选)"
        raise ToolError("这些地址都没有通过证书校验：%s" % detail,
                        exit_code=EXIT_PRECONDITION,
                        next_step="用 --host 指定设备 IP；自动发现会把路由器、别的设备也列进来。")
    for candidate_item, name, attempts in triples:
        ui.detail("证书 %s…：%s" % (mask(candidate_item["did"]), "通过" if name else "未通过"))
        if not name:
            ui.detail(s01_02_server_name.summary(attempts))
    ui.ok("设备 %s，服务器名称 %s" % (host, server_name))
    return {"host": host, "server_name": server_name, "context": context, "item": item,
            "cert_dir": str(cert_dir), "cert_count": len(items),
            "attempts": triples[-1][2]}


def run_preflight(args, ui, found):
    """s02 + s03：取凭据、看插件目录、选借用插件、取运行前指纹。全程只读。"""
    host, server_name, context = found["host"], found["server_name"], found["context"]

    ui.step("获取接口凭据")
    try:
        token = s02_01_token.fetch(context, host, server_name)
        credentials = s02_02_webdav.fetch(context, host, server_name)
    except (OSError, ValueError) as exc:
        raise ToolError("设备没有返回凭据：%s" % exc, exit_code=EXIT_PRECONDITION,
                        next_step="确认桌面端已登录这台设备，然后重跑 --dry-run。") from None
    ui.ok(s02_01_token.describe(token))
    ui.ok(s02_02_webdav.describe(credentials))

    ui.step("检查插件目录（%s）" % args.pool)
    try:
        scan = s03_01_pool_scan.scan(context, host, credentials["auth"], args.pool, server_name)
    except OSError as exc:
        raise ToolError("%s。请确认 --pool 是装了插件的那个存储池。" % exc,
                        exit_code=EXIT_PRECONDITION,
                        next_step="在 App 里看一下存储池名，通常就是 pool0。") from None
    if not scan["has_src"]:
        raise ToolError("%s/plugin 下没有 %s，无法借用插件入口。"
                        % (args.pool, s03_01_pool_scan.SRC_NAME),
                        exit_code=EXIT_PRECONDITION,
                        next_step="先在 App 的应用商店里装迅雷或百度网盘这类第三方插件。")
    names = s03_01_pool_scan.src_entries(context, host, credentials["auth"], args.pool, server_name)
    ui.ok("%s/plugin 下有 %d 个条目：%s" % (args.pool, len(names), ", ".join(names) or "(空)"))

    ui.step("选择借用插件并取指纹")
    probes = s03_03_fingerprint.probe(context, host, credentials["auth"], args.pool, names,
                                      server_name=server_name)
    try:
        plugin = s03_02_plugin_choice.choose(names, probes, args.plugin)
    except ValueError as exc:
        raise ToolError(str(exc), exit_code=EXIT_PRECONDITION,
                        next_step="装一个带网页入口的第三方插件后重跑。") from None
    ui.ok("借用插件入口：%s（ui/%s.cgi 返回 %s）" % (plugin, plugin, probes.get(plugin)))
    before = s03_03_fingerprint.capture(context, host, credentials["auth"], args.pool, names,
                                        server_name=server_name)
    ui.ok("运行前指纹：%d 个条目，%d 个 cgi 的 sha256"
          % (len(before["names"]), len(before["digests"])))
    found["auth"] = credentials["auth"]
    found["token"] = token
    found["fingerprint_before"] = before
    return {"pool": args.pool, "plugin": plugin, "token_len": len(token),
            "webdav_user": credentials["username"], "fingerprint_before": before}


def run_stage(args, ui, found, pre):
    """s04：本机密钥 → payload/cgi → 上传 + 原厂解压 → 回读校验。"""
    ui.step("准备本机专用 SSH 密钥")
    try:
        key_path, pubkey = c03_03_sshkey.ensure(args.ssh_key)
    except (RuntimeError, OSError) as exc:
        raise ToolError(str(exc), exit_code=EXIT_PRECONDITION,
                        next_step="确认系统里有 ssh-keygen（Windows 自带的 OpenSSH 客户端即可）。") from None
    ui.ok("私钥 %s 已就绪（内容不显示），公钥 %d 字符" % (key_path, len(pubkey)))

    work = c03_02_cgi.work_real(pre["webdav_user"], pre["pool"])
    payload = c03_01_root_payload.build(pubkey, args.shell_port, work + "/done")
    cgi_text = c03_02_cgi.build(work)
    ui.detail("payload %d 字节 / cgi %d 字节 / 暂存目录 %s" % (len(payload.encode()), len(cgi_text.encode()), work))

    ui.step("上传暂存文件并调用原厂解压")
    try:
        staged = s04_01_stage.stage(found["context"], found["host"], found["auth"], pre["pool"],
                                    pre["webdav_user"], pre["plugin"], payload, cgi_text,
                                    server_name=found["server_name"])
    except OSError as exc:
        raise ToolError("暂存失败：%s" % exc,
                        next_step="设备上没有留下可执行内容；如暂存目录已存在，重跑会先清理自己的残留。") from None
    ui.ok("cgi 已落地 %s" % staged["cgi_url"])
    ui.ok("回读校验通过：%d 字节，sha256 %s…" % (staged["size"], staged["sha256"][:16]))
    staged["key"] = str(key_path)
    return staged


def restore_device(ui, found, pool):
    """s06：还原插件目录、比对指纹、清暂存。返回 (说明字典, 问题清单)。"""
    problems = []
    try:
        outcome = s06_01_restore.restore(found["context"], found["host"], found["auth"], pool,
                                         found["server_name"])
    except OSError as exc:
        ui.fail(str(exc))
        return {"restored": False}, ["还原失败：%s" % exc]

    if not outcome["restored"]:
        ui.ok("没有需要还原的备份（插件目录一直在原位）")
    else:
        ui.ok("官方插件目录已从 %s 改回原名" % outcome["backup"])
    if outcome["leftover"]:
        problems.append("plugintmp 里还有多余的备份，请人工确认后删除: %s"
                        % ", ".join(outcome["leftover"]))
    if not outcome["staging_removed"]:
        problems.append("暂存目录未能删除，重跑 --stage-only 或 --restore 会再试")

    check = s06_01_restore.verify(found["context"], found["host"], found["auth"], pool,
                                  found["server_name"])
    if not check["src_ok"]:
        problems.append("pluginsrc 探测返回 HTTP %s，目录可能不在原位" % check["http"])

    after = s03_03_fingerprint.capture(found["context"], found["host"], found["auth"], pool,
                                       s03_01_pool_scan.src_entries(
                                           found["context"], found["host"], found["auth"], pool,
                                           found["server_name"]),
                                       server_name=found["server_name"])
    before = found.get("fingerprint_before")
    diff = s03_03_fingerprint.compare(before, after) if before else ["没有运行前指纹，无法比对"]
    if diff and before:
        problems.extend(diff)
    elif before:
        ui.ok("指纹比对一致：条目与 cgi 的 sha256 与运行前完全相同")
    else:
        ui.warn("没有运行前指纹，跳过比对（插件目录仍在原位）")
    return {"restored": outcome["restored"], "backup": outcome["backup"],
            "leftover": outcome["leftover"], "after": after}, problems


def run_full(args, ui, found, pre):
    """s04 → s05 → s06：真正下厨。无论中途出什么事，finally 里都会还原。"""
    # 可写性探测放在 try/finally 之外：只读固件在这里直接早退，
    # 既不执行 run_stage()，也不会多做一次 restore_device()
    ui.step("检查插件目录可写性")
    writable, probe_code = s05_01_swap.probe_writable(
        found["context"], found["host"], found["auth"], pre["pool"], found["server_name"])
    if not writable:
        raise ToolError(
            "插件目录对当前账号不可写（HTTP %d）：这版固件把插件目录设成 root 独占只读，"
            "尚未上传任何暂存文件，设备零改动。" % probe_code,
            exit_code=EXIT_PRECONDITION,
            next_step="详见 README「已知限制」；需先用既有 root 调整插件目录属主后才能走通。")
    ui.ok("插件目录可写")

    staged, backup, verdict = None, None, None
    try:
        staged = run_stage(args, ui, found, pre)

        ui.step("换入 cgi（官方插件目录临时改名）")
        try:
            backup = s05_01_swap.swap(found["context"], found["host"], found["auth"], pre["pool"],
                                      pre["plugin"], staged,
                                      c03_02_cgi.pluginsrc_real(pre["webdav_user"], pre["pool"]),
                                      found["server_name"])
        except OSError as exc:
            hint = "如果设备没回到原状，重跑 --restore。"
            if "403" in str(exc):
                hint = ("设备拒绝改名插件目录（HTTP 403）：这版固件把 pluginsrc 设成 root 独占只读，"
                        "当前账号没有写权限。设备没有被改动，也提不了权。")
            raise ToolError("换入失败：%s" % exc, exit_code=EXIT_RESTORE, next_step=hint) from None
        ui.ok("备份名 %s；原位已建最小目录树" % backup)

        ui.step("触发执行")
        try:
            code, text = s05_02_trigger.trigger(found["context"], found["host"],
                                                found["item"]["uid"], pre["plugin"],
                                                found["token"], found["server_name"])
        except OSError as exc:
            raise ToolError("触发请求失败：%s" % exc,
                            next_step="设备会由下面的还原步骤放回原状。") from None
        verdict = s05_02_trigger.analyze(text)
        if not verdict["ok"]:
            # cgi 最多等 60 秒，HTTP 读取可能先结束：以 root 写下的完成标记为准
            marker = s05_02_trigger.fetch_marker(found["context"], found["host"], found["auth"],
                                                pre["pool"], found["server_name"])
            if marker:
                verdict = s05_02_trigger.analyze(text, marker)
                ui.info("补读到完成标记：%s" % marker[:60])
        ui.info("HTTP %d；stage1_uid=%s su_exit=%s"
                % (code, verdict["fields"].get("stage1_uid", "?"),
                   verdict["fields"].get("su_exit", "?")))
        if verdict["ok"]:
            ui.ok("payload 以 root 跑完：%s" % verdict["fields"].get("done", "")[:80])
        else:
            for problem in verdict["problems"]:
                ui.warn(problem)
    finally:
        # 还原本身也可能失败（网络抖动、设备忙）：把原因收进 problems，绝不吞掉原始错误
        ui.step("还原官方插件目录")
        try:
            restored, problems = restore_device(ui, found, pre["pool"])
        except Exception as exc:                       # noqa: BLE001 - 收口，稍后统一报告
            restored, problems = {"restored": False}, ["还原过程中出错：%s" % exc]
        for problem in problems:
            ui.warn(problem)
        found["restore_problems"] = problems
        found["restore_outcome"] = restored

    return {"stage": staged, "backup": backup, "verdict": verdict}


def run_restore(args, ui, found):
    """--restore：只还原。只要证书与 WebDAV 凭据，不需要令牌，也不需要 root。"""
    ui.step("获取 WebDAV 凭据")
    try:
        credentials = s02_02_webdav.fetch(found["context"], found["host"], found["server_name"])
    except (OSError, ValueError) as exc:
        raise ToolError("设备没有返回 WebDAV 凭据：%s" % exc, exit_code=EXIT_PRECONDITION,
                        next_step="确认桌面端 App 仍登录着这台设备。") from None
    found["auth"] = credentials["auth"]
    ui.ok(s02_02_webdav.describe(credentials))

    ui.step("还原官方插件目录")
    outcome = s06_01_restore.restore(found["context"], found["host"], found["auth"], args.pool,
                                     found["server_name"])
    if outcome["restored"]:
        ui.ok("已从 %s 改回原名" % outcome["backup"])
    else:
        ui.ok("没有需要还原的备份，插件目录一直在原位")
    if outcome["leftover"]:
        ui.warn("plugintmp 里还有多余备份：%s" % ", ".join(outcome["leftover"]))
    if outcome["staging_removed"]:
        ui.ok("暂存文件已清理")
    return outcome


def run_shell(args, ui):
    """--shell：直连 2323 的内置 root 交互终端，不需要本机装 nc。"""
    if args.host is not None:
        host = args.host.strip()
        if not host:
            raise ToolError("--host 不能为空。请给出设备 IP。", exit_code=EXIT_PRECONDITION)
    else:
        host = run_discovery(args, ui)["host"]

    ui.step("连接 root 终端 %s:%d" % (host, args.shell_port))
    ui.warn("这是无鉴权的 root 终端，连上就是最高权限：输入 exit 或按 Ctrl+C 退出。")
    ui.warn("请勿误删 /nas 或 /data 下的数据。")
    try:
        c04_01_raw.interactive(host, args.shell_port)
    except OSError as exc:
        raise ToolError("连不上 root 终端（%s:%d）：%s" % (host, args.shell_port, exc),
                        exit_code=EXIT_PRECONDITION,
                        next_step="先选 [3] 一键提权拿到 root shell，再回来进入终端。") from None
    ui.ok("已退出 root 终端。")
    return EXIT_OK


def confirm_writes(args, ui, found, question="在这台设备上写入并尝试提权吗？"):
    """写设备前的一次确认：非交互环境必须显式 --yes，交互环境默认不做。"""
    ui.ok("目标设备 %s（证书名 %s）" % (found["host"], mask_name(found["server_name"])))
    if args.yes:
        return True
    if not getattr(ui, "interactive", False) and not getattr(sys.stdin, "isatty", lambda: False)():
        raise ToolError("没有终端可确认，不会自动写设备。确认无误请加 --yes 重跑。",
                        exit_code=EXIT_PRECONDITION)
    return ui.ask(question, default=False)


def run_clean(args, ui):
    """--clean：删掉持久化的公钥行、把 root 的 home 改回 /root。"""
    ui.step("读取本机专用密钥")
    try:
        _key_path, pubkey = c03_03_sshkey.ensure(args.ssh_key)
    except (RuntimeError, OSError) as exc:
        raise ToolError(str(exc), exit_code=EXIT_PRECONDITION) from None
    ui.ok("公钥 %d 字符（内容不显示）" % len(pubkey))

    if args.host is not None:
        host = args.host.strip()
        if not host:
            raise ToolError("--host 不能为空。请给出设备 IP。", exit_code=EXIT_PRECONDITION)
    else:
        # 不再盲取 detect()[0]（可能连到路由器），按证书校验定位真正的 NAS 设备；
        # run_discovery 只做只读 TLS 探测，不违反 clean 模式的写护栏
        host = run_discovery(args, ui)["host"]

    ui.step("清理 %s 上的持久化痕迹" % host)
    for line in s06_02_clean.commands(pubkey):
        ui.detail(line)
    if not args.yes and not ui.ask("确认执行以上命令吗？", default=False):
        ui.ok("已取消，设备没有被改动。")
        return EXIT_OK
    try:
        c04_01_raw.run(host, args.shell_port, s06_02_clean.commands(pubkey))
        checked = s06_02_clean.parse(
            c04_01_raw.run(host, args.shell_port, s06_02_clean.verify_commands(pubkey)))
    except OSError as exc:
        raise ToolError("连不上 root shell（%s:%d）：%s" % (host, args.shell_port, exc),
                        exit_code=EXIT_PRECONDITION,
                        next_step="本次会话的 socat 已不在；可先用 22 端口登录再手工删掉那两行公钥。") from None

    ui.step("结果")
    if s06_02_clean.clean_ok(checked):
        ui.ok("两处公钥已清空，root 的 home 已回到 /root")
        return EXIT_OK
    ui.warn("检查结果：%s" % checked)
    raise ToolError("还有残留，请按上面的命令手工处理。", exit_code=EXIT_RESTORE)


HA_VERIFY_ATTEMPTS = 5
HA_VERIFY_WAIT = 2


def run_ha_keep(args, ui, found, uninstall):
    """--ha-keep / --ha-unkeep：经 2323 root shell 部署或卸载 HA 保活守护。"""
    uid = found["item"]["uid"]
    host = found["host"]
    try:
        if uninstall:
            commands = s08_01_keep.uninstall_commands(uid)
        else:
            commands = s08_01_keep.install_commands(uid, host, args.pool, args.ha_port)
        verify = s08_01_keep.verify_commands(uid)
    except ValueError as exc:
        raise ToolError("Home Assistant 保活参数不合法：%s" % exc,
                        exit_code=EXIT_PRECONDITION) from None
    action = "卸载" if uninstall else "部署/更新"
    ui.step("%s Home Assistant 保活与 App 图标（%s:%d）" % (action, host, args.shell_port))
    ui.ok("目标 uid=%s，HA 端口 %d，共 %d 条命令（2323 root shell）"
          % (uid, args.ha_port, len(commands)))
    if uninstall:
        ui.detail("移除 /data/ha-keep、systemd ha-keep.*、ui/www 入口与图标，并从插件清单移除 homeassistant")
    else:
        ui.detail("写入 /data/ha-keep、ui 入口与 systemd ha-keep.{service,timer}，"
                  "随后由 ensure.py 补齐软链接/图标/清单")
    question = "确认在这台设备上%s Home Assistant 保活与 App 图标吗？" % action
    if not args.yes and not ui.ask(question, default=False):
        ui.ok("已取消，设备没有被改动。")
        return EXIT_OK

    fields, ok = {}, False
    try:
        c04_01_raw.run(host, args.shell_port, commands, wait=0.15)
        for attempt in range(HA_VERIFY_ATTEMPTS):
            # 服务是 oneshot + systemd 异步启动：轮询核验，容忍刚启动还没跑完的巡检
            text = c04_01_raw.run(host, args.shell_port, verify, wait=0.4)
            fields = s08_01_keep.parse_status(text)
            ok = (s08_01_keep.uninstall_ok(fields) if uninstall
                  else s08_01_keep.install_ok(fields))
            if ok:
                break
            if attempt + 1 < HA_VERIFY_ATTEMPTS:
                time.sleep(HA_VERIFY_WAIT)
    except OSError as exc:
        raise ToolError("连不上 root shell（%s:%d）：%s" % (host, args.shell_port, exc),
                        exit_code=EXIT_PRECONDITION,
                        next_step="先用 [3] 一键提权，或确认 2323 仍在监听。") from None

    ui.step("结果")
    for key in ("TIMER", "SERVICE", "FAILED", "UNITS", "KEEP", "UI", "LINK", "ICON",
                "BOOT_TIMER", "CARD_CENTER", "LIST", "STATUS", "STATUS_OK"):
        if key in fields:
            ui.info("  %s=%s" % (key, fields[key]))
    if ok:
        ui.ok("Home Assistant 保活与 App 图标已%s。" % action)
        return EXIT_OK
    raise ToolError("Home Assistant 保活核验未通过（%s）。" % action,
                    exit_code=EXIT_RESTORE,
                    next_step="若刚部署请稍等数秒重跑 --ha-keep 查看；要撤销则执行 --ha-unkeep。")


HA_REMOTE_VERIFY_ATTEMPTS = 20
HA_REMOTE_VERIFY_WAIT = 3
HA_REMOTE_RUN_HOLD = 30


def run_ha_remote(args, ui, found, uninstall):
    """--ha-remote / --ha-unremote：经 2323 root shell 开启或关闭 HA 远程访问。"""
    uid = found["item"]["uid"]
    host = found["host"]
    try:
        if uninstall:
            commands = s09_01_remote.uninstall_commands(uid)
        else:
            commands = s09_01_remote.install_commands(uid, args.pool, args.ha_port)
        verify = s09_01_remote.verify_commands(uid, args.pool, args.ha_port)
    except ValueError as exc:
        raise ToolError("Home Assistant 远程访问参数不合法：%s" % exc,
                        exit_code=EXIT_PRECONDITION) from None
    action = "关闭" if uninstall else "开启/更新"
    ui.step("%s Home Assistant 远程访问（%s:%d）" % (action, host, args.shell_port))
    ui.ok("目标 uid=%s，HA 端口 %d，共 %d 条命令（2323 root shell）"
          % (uid, args.ha_port, len(commands)))
    if uninstall:
        ui.detail("还原 HA http 配置、移除卡片远程按钮、删除 nginx 反代与 /data/ha-remote，并重启 HA 容器")
    else:
        ui.detail("写入 nginx 反代配置与 /data/ha-remote/apply.py，nginx -t/reload 通过后"
                  "让 HA 信任本机反代并重启容器")
    question = "确认在这台设备上%s Home Assistant 远程访问（nginx 反代 + WebSocket）吗？" % action
    if not args.yes and not ui.ask(question, default=False):
        ui.ok("已取消，设备没有被改动。")
        return EXIT_OK

    fields, ok = {}, False
    try:
        # nginx reload 与 docker restart 都要几秒：hold 让 PTY 保持到命令跑完再关
        c04_01_raw.run(host, args.shell_port, commands, wait=0.15,
                       hold=HA_REMOTE_RUN_HOLD)
        for attempt in range(HA_REMOTE_VERIFY_ATTEMPTS):
            text = c04_01_raw.run(host, args.shell_port, verify, wait=0.4)
            fields = s09_01_remote.parse_status(text)
            ok = (s09_01_remote.uninstall_ok(fields) if uninstall
                  else s09_01_remote.install_ok(fields))
            if ok:
                break
            if attempt + 1 < HA_REMOTE_VERIFY_ATTEMPTS:
                time.sleep(HA_REMOTE_VERIFY_WAIT)
    except OSError as exc:
        raise ToolError("连不上 root shell（%s:%d）：%s" % (host, args.shell_port, exc),
                        exit_code=EXIT_PRECONDITION,
                        next_step="先用 [3] 一键提权，或确认 2323 仍在监听。") from None

    ui.step("结果")
    for key in ("CONF", "APPLY", "DIR", "NGINX", "PROXY", "BTN", "UI", "CARD",
                "BACKUP", "BACKUPS", "CARDMARK", "UIMARK", "HA", "PORT"):
        if key in fields:
            ui.info("  %s=%s" % (key, fields[key]))
    if ok:
        ui.ok("Home Assistant 远程访问已%s。" % action)
        return EXIT_OK
    raise ToolError("Home Assistant 远程访问核验未通过（%s）。" % action,
                    exit_code=EXIT_RESTORE,
                    next_step="若刚开启请等 HA 容器重启完成后重跑 --ha-remote；"
                              "要撤销则执行 --ha-unremote，或看上面各字段定位。")


def run_status(args, ui, found):
    """--status：只读体检 + 与上次基线对比。"""
    if args.probe_write and not args.yes:
        raise ToolError("--probe-write 会临时建一个空目录，请与 --yes 一起用。",
                        exit_code=EXIT_PRECONDITION)

    ui.step("获取 WebDAV 凭据")
    try:
        credentials = s02_02_webdav.fetch(found["context"], found["host"], found["server_name"])
    except (OSError, ValueError) as exc:
        raise ToolError("设备没有返回 WebDAV 凭据：%s" % exc, exit_code=EXIT_PRECONDITION,
                        next_step="确认桌面端 App 仍登录着这台设备。") from None
    ui.ok(s02_02_webdav.describe(credentials))

    ui.step("采集状态（只读）")
    identity = {"uid": found["item"]["uid"], "did": found["item"]["did"],
                "server_name": found["server_name"], "host": found["host"],
                "webdav_user": credentials["username"]}
    try:
        facts = s07_01_collect.collect(found["context"], found["host"], credentials["auth"],
                                       identity, args.pool, args.shell_port,
                                       found["server_name"], args.probe_write)
    except OSError as exc:
        raise ToolError("采集失败：%s" % exc) from None
    ui.ok("通道：API 有、WebDAV 有、root shell %s"
          % ("有" if facts["root"] else "无（相关项标注为未检查）"))

    previous = s07_02_report.load(STATUS_BASELINE)
    report = s07_02_report.build(facts)

    ui.step("体检报告")
    for line in s07_02_report.render(report):
        ui.blank() if not line else ui.info(line)

    changes = []
    if previous:
        ui.step("与上次基线相比")
        changes = s07_02_report.diff(previous, facts)
        if changes:
            for change in changes:
                ui.info("  " + change)
        else:
            ui.ok("没有变化")

    if hasattr(ui, "emit_report"):
        ui.emit_report(report, changes or [])

    path = s07_02_report.save(STATUS_BASELINE, facts)
    ui.step("结果")
    ui.ok("基线已更新：%s" % path.relative_to(ROOT))
    ui.info("判定：%s" % report["verdict"])
    return EXIT_OK


def save_summary(summary):
    """摘要落 runs（运行产物，不入库）。"""
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    RESULTS.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return RESULTS


def _dispatch(args, ui):
    """按已确定的参数执行一次任务；菜单循环与单次入口共用，异常交给调用方收口。"""
    # 参数级拦截放在最前面：不要让用户等到证书、地址都探测完才被告知少个 --yes
    if args.probe_write and not args.yes:
        raise ToolError("--probe-write 会临时建一个空目录，请与 --yes 一起用。",
                        exit_code=EXIT_PRECONDITION)
    # 在发出任何网络请求之前把底层写闸门收进本次运行允许的范围
    mode = guard_mode(args)
    c02_05_guard.configure(mode, pool=None if mode == "clean" else args.pool)
    if args.clean:
        return run_clean(args, ui)
    if args.shell:
        return run_shell(args, ui)

    found = run_discovery(args, ui)

    if args.ha_keep or args.ha_unkeep:
        return run_ha_keep(args, ui, found, args.ha_unkeep)

    if args.ha_remote or args.ha_unremote:
        return run_ha_remote(args, ui, found, args.ha_unremote)

    if args.status:
        return run_status(args, ui, found)

    if args.restore:
        if not confirm_writes(args, ui, found, "确认在这台设备上还原官方插件目录吗？"):
            ui.ok("已取消，设备没有被改动。")
            return EXIT_OK
        outcome = run_restore(args, ui, found)
        ui.step("结果")
        if outcome["leftover"]:
            raise ToolError("plugintmp 里还有多余备份：%s" % ", ".join(outcome["leftover"]),
                            exit_code=EXIT_RESTORE,
                            next_step="确认哪份是真正的官方源码，把多余的删掉。")
        ui.ok("设备已回到运行前的状态。")
        return EXIT_OK

    summary = {
        # 摘要会进仓库：本机路径只留目录名，设备标识一律掩码
        "cert_dir": Path(found["cert_dir"]).name,
        "cert_count": found["cert_count"],
        "uid_prefix": found["item"]["uid"][:4] + "…",
        "did_prefix": mask(found["item"]["did"]),
        "host": mask(found["host"]),
        "server_name": mask_name(found["server_name"]),
        "tls": c02_01_tls.describe(),
        "attempts": [(mask_name(name), reason) for name, reason in found["attempts"]],
        "platform": s01_03_host.platform_note(),
        "checked_at": datetime.now().isoformat(timespec="seconds"),
    }
    summary.update(run_preflight(args, ui, found))

    if args.dry_run:
        path = save_summary(summary)
        ui.step("结果")
        ui.ok("摘要已写入 %s" % path.relative_to(ROOT))
        ui.ok("只读预检通过：本次没有向设备发送任何写请求。")
        return EXIT_OK

    if args.stage_only:
        if not confirm_writes(args, ui, found, "确认在这台设备上写入暂存文件并校验吗？"):
            ui.ok("已取消，设备没有被改动。")
            return EXIT_OK
        summary["stage"] = run_stage(args, ui, found, summary)
        path = save_summary(summary)
        ui.step("清理暂存文件")
        try:
            removed = s04_01_stage.remove_staging(found["context"], found["host"], found["auth"],
                                                  summary["pool"], found["server_name"])
        except OSError as exc:
            raise ToolError("清理暂存目录失败：%s" % exc,
                            next_step="用 --stage-only 重跑时会先清自己的残留。") from None
        ui.ok("暂存目录已删除" if removed else "暂存目录删除未成功，重跑会再试")
        ui.step("结果")
        ui.ok("摘要已写入 %s" % path.relative_to(ROOT))
        ui.ok("本次只到暂存为止：官方插件目录没改名，也没有触发执行。")
        return EXIT_OK

    if not confirm_writes(args, ui, found):
        ui.ok("已取消，设备没有被改动。")
        return EXIT_OK

    result = run_full(args, ui, found, summary)
    summary["backup"] = result["backup"]
    summary["verdict"] = result["verdict"]
    summary["restore"] = found.get("restore_outcome")
    summary["restore_problems"] = found.get("restore_problems")
    path = save_summary(summary)

    ui.step("结果")
    ui.ok("摘要已写入 %s" % path.relative_to(ROOT))
    problems = found.get("restore_problems") or []
    if problems:
        raise ToolError("设备可能没完全回到原状：%s" % "; ".join(problems),
                        exit_code=EXIT_RESTORE,
                        next_step="重跑 --restore；它只需要证书和 WebDAV 凭据。")
    if not (result["verdict"] or {}).get("ok"):
        raise ToolError("root 权限没有拿到（原因见上）。设备已还原，可以放心重试。",
                        exit_code=EXIT_DEVICE,
                        next_step="先跑 --dry-run 确认预检，再重跑一次；连续失败请把上面几行发给维护者。")
    ui.ok("全部完成，设备已还原。")
    ui.blank()
    ui.info("现在可以这样连上去（在另一个窗口执行）：")
    ui.info("  python -m minas_root --shell --host %s   # 内置交互终端，直连 2323，无需 nc（或菜单 [6]）"
            % found["host"])
    ui.info("  ssh -i %s root@%s   # 22 端口，公钥已写入，重启后仍可用；默认壳是受限的 mi-shell"
            % (result["stage"]["key"], found["host"]))
    ui.info("  nc %s %d        # Linux/macOS 可用；原始 shell，连上就是 root 提示符，只在本次开机有效"
            % (found["host"], args.shell_port))
    ui.warn("2323 端口是无鉴权的裸 root shell，公钥持久化（重启不消失）。"
            "用完请立刻执行 --clean --host %s（或菜单 [5]）清除公钥，并重启设备关闭 2323。"
            % found["host"])
    return EXIT_OK


def _run_with_errors(args, ui):
    """执行一次任务并把异常翻成人话；保留既有退出码语义。"""
    try:
        return _dispatch(args, ui)
    except KeyboardInterrupt:
        ui.blank()
        ui.warn("已中断。如果上面已经动过官方插件目录，请重跑 --restore 确认设备回到原状。")
        return EXIT_INTERRUPTED
    except Exception as exc:  # noqa: BLE001 - 统一在这里翻成人话，绝不外泄堆栈
        ui.blank()
        ui.fail(friendly(exc))
        return getattr(exc, "exit_code", EXIT_PRECONDITION)


def _stdin_is_tty():
    return bool(getattr(sys.stdin, "isatty", lambda: False)())


def _build_gui_args(base_args, action, options):
    """把 Web 控制台请求转换成一次独立任务的 Namespace。"""
    opts = options or {}
    task_args = argparse.Namespace(
        dry_run=(action == "dry_run"),
        stage_only=(action == "stage_only"),
        restore=(action == "restore"),
        clean=(action == "clean"),
        status=(action == "status"),
        menu=False,
        gui=False,
        no_browser=False,
        shell=False,
        ha_keep=(action == "ha_keep"),
        ha_unkeep=(action == "ha_unkeep"),
        ha_remote=(action == "ha_remote"),
        ha_unremote=(action == "ha_unremote"),
        ha_port=int(opts.get("ha_port") or base_args.ha_port or s08_01_keep.DEFAULT_HA_PORT),
        probe_write=bool(opts.get("probe_write", False)),
        yes=False,
        host=opts.get("host") if opts.get("host") is not None else base_args.host,
        cert_dir=opts.get("cert_dir") if opts.get("cert_dir") is not None else base_args.cert_dir,
        pool=(opts.get("pool") or base_args.pool or "pool0").strip(),
        plugin=opts.get("plugin") if opts.get("plugin") is not None else base_args.plugin,
        ssh_key=opts.get("ssh_key") if opts.get("ssh_key") is not None else base_args.ssh_key,
        shell_port=int(opts.get("shell_port") or base_args.shell_port or 2323),
    )
    return task_args


def _load_baseline_payload():
    """读取上次体检落盘基线，供控制台首屏展示。"""
    facts = s07_02_report.load(STATUS_BASELINE)
    if not facts:
        return None
    return {
        "report": s07_02_report.build(facts),
        "diff": [],
        "updated_at": "上次基线",
    }


def _webui_env_check(cert_dir=None):
    """只读本地证书自检：发 0 个网络请求，不把本机路径带进返回值。"""
    try:
        directory = s01_01_cert.find_dir(cert_dir)
    except (OSError, ValueError):
        directory = None
    if directory is None:
        return {"ready": False, "count": 0,
                "hint": "未检测到桌面端证书：请先在这台电脑上安装并登录「小米智能存储」桌面端，然后重新打开控制台。"}
    try:
        count = len(s01_01_cert.bundles(directory))
    except (OSError, ValueError):
        count = 0
    if count <= 0:
        return {"ready": False, "count": 0,
                "hint": "证书目录里没有可用证书：请重新登录「小米智能存储」桌面端后再试。"}
    return {"ready": True, "count": count, "hint": ""}


def run_gui(args):
    """--gui：启动基于 HyperWeb 的本地可视化控制台。"""
    def runner(action, options, web_ui):
        c02_05_guard.reset()
        task_args = _build_gui_args(args, action, options)
        if task_args.status and task_args.probe_write:
            if not web_ui.ask("探测插件目录可写性会临时建一个空目录再删掉，确认继续吗？", default=False):
                web_ui.ok("已取消可写性探测，设备没有被改动。")
                return EXIT_OK
            task_args.yes = True
        return _run_with_errors(task_args, web_ui)

    app = c06_02_server.WebApp(
        runner=runner,
        version=VERSION,
        baseline_loader=_load_baseline_payload,
        env_checker=lambda: _webui_env_check(args.cert_dir),
        idle_shutdown_sec=10,
        sse_ping_sec=2.0,
    )
    print("本地控制台已启动：%s" % app.url, flush=True)
    app.serve(open_window=not args.no_browser)
    return EXIT_OK


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parse_args(argv)
    if args.gui:
        return run_gui(args)
    ui = Console()

    if args.menu and not _has_explicit_mode(args):
        if not _stdin_is_tty():
            # 非交互：只执行一次默认项 [1]，不显示菜单也不循环，避免卡死
            args.status = True
            return _run_with_errors(args, ui)
        while True:
            # 每轮用独立的 Namespace，并清掉上一轮的计数与护栏状态
            args = parse_args(argv)
            ui.count = 0
            c02_05_guard.reset()
            try:
                # 菜单选择必须在护栏配置之前：选中的模式立刻锁定对应的读写闸门
                choice = apply_menu(args, ui)
            except KeyboardInterrupt:
                ui.blank()
                ui.ok("已退出，设备没有被改动。")
                return EXIT_OK
            if choice == "0":
                ui.ok("已退出，设备没有被改动。")
                return EXIT_OK
            try:
                _dispatch(args, ui)
            except KeyboardInterrupt:
                # 子任务执行中被中断：按既有口径提醒还原后退出，不悄悄回菜单
                ui.blank()
                ui.warn("已中断。如果上面已经动过官方插件目录，请重跑 --restore 确认设备回到原状。")
                return EXIT_INTERRUPTED
            except Exception as exc:  # noqa: BLE001 - 单次失败打印后回到菜单
                ui.blank()
                ui.fail(friendly(exc))
            try:
                ui.wait_return()
            except KeyboardInterrupt:
                ui.blank()
                ui.ok("已退出，设备没有被改动。")
                return EXIT_OK
            ui.top_view()
    return _run_with_errors(args, ui)


if __name__ == "__main__":
    sys.exit(main())
