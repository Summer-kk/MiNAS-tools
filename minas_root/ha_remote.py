"""s09_01_remote — 通过小米智能存储 App 的 443 nginx 反代 + WebSocket 透传远程访问 HA。

业务目标：
1. 把设备已有的 443 nginx 里挂一段 Home Assistant 反代配置（`location = /api/websocket`
   单独透传 WebSocket，`location /` 普通反代），这样通过小米智能存储 App 打开设备时，
   同源页面里的 HA 前端与 WebSocket 也能随 App 的 443 通道一起到达。
2. 让 HA 信任这段本机反代：优先直接改 HA 已迁移的 `.storage/http`（`yaml_migration_done` 为真），
   避免 HA 2026.12 对 `configuration.yaml` 里 `http:` 块报迁移警告；没有迁移过才回退到 YAML。
3. 在 s08 的 App 入口卡片里幂等插入一个同源远程按钮（`href="/"`），并同步到 App UI。

本模块只负责「渲染设备端资产、生成部署/卸载/核验命令、解析核验结果」，不直接连设备。
所有设备操作经 2323 root shell，由 `main.run_ha_remote` 执行；参数一律动态传入并严格校验，
源码与单测不写真实 UID、内网 IP 或本机路径。
"""
import base64
import re

REMOTE_DIR = "/data/ha-remote"
APPLY_NAME = "apply.py"
APPLY_PATH = REMOTE_DIR + "/" + APPLY_NAME
NGINX_CONF = "/etc/nginx/conf.d/luci/ha_proxy.conf"
B64_PATH = "/tmp/haremote.b64"
DEFAULT_HA_PORT = 8123
CHUNK_SIZE = 200

_UID_RE = re.compile(r"[0-9]{1,20}\Z")
_POOL_RE = re.compile(r"[A-Za-z0-9_]{1,16}\Z")
_STATUS_RE = re.compile(r"__(HA_REMOTE_[A-Z_]+)__=([^\r\n]*)")
_STATUS_PREFIX = "HA_REMOTE_"


def _valid_uid(uid):
    if isinstance(uid, int) and not isinstance(uid, bool):
        uid = str(uid)
    if not isinstance(uid, str) or not _UID_RE.fullmatch(uid):
        raise ValueError("uid 必须是 1~20 位纯数字")
    return uid


def _valid_pool(pool):
    if not isinstance(pool, str) or not _POOL_RE.fullmatch(pool):
        raise ValueError("pool 只允许字母、数字与下划线，长度 1~16")
    return pool


def _valid_port(ha_port):
    if (isinstance(ha_port, bool) or not isinstance(ha_port, int)
            or not 1 <= ha_port <= 65535):
        raise ValueError("ha_port 必须是 1~65535 的整数")
    return ha_port


_HA_PROXY_CONF = r'''# Home Assistant 反向代理（由 minas-root-oneshot 生成；删掉本文件并 reload nginx 即可回退）
location = /api/websocket {
    proxy_pass http://127.0.0.1:__HA_PORT__;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $http_host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
    proxy_read_timeout 86400s;
    proxy_send_timeout 86400s;
    proxy_buffering off;
}

location / {
    proxy_pass http://127.0.0.1:__HA_PORT__;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "";
    proxy_buffering off;
}
'''

_APPLY_PY = r'''#!/usr/bin/env python3
"""ha-remote 设备端脚本：让 HA 信任本机 nginx 反代，并给 App 入口卡片注入远程同源按钮。

--enable  优先幂等合并 .storage/http（yaml_migration_done 为真时，不动 configuration.yaml）；
          否则回退备份并安全合并 configuration.yaml 的 http: 块。卡片存在时按标记注入按钮并同步 UI。
--disable 从 .bak-ha-remote 还原 http 配置（.storage/http 保持 0600），移除按钮标记并同步。
--verify  打印 __HA_REMOTE_*__=值 的结构化状态，供 2323 侧核验。
"""
import json
import os
import re
import socket
import stat
import sys
import tempfile

UID = "__UID__"
POOL = "__POOL__"
HA_PORT = __HA_PORT__
CONFIG_DIR = "/nas/%s/u%s/ha-config" % (POOL, UID)
STORAGE_HTTP = os.path.join(CONFIG_DIR, ".storage", "http")
STORAGE_BACKUP = STORAGE_HTTP + ".bak-ha-remote"
CONFIG_YAML = os.path.join(CONFIG_DIR, "configuration.yaml")
CONFIG_BACKUP = CONFIG_YAML + ".bak-ha-remote"
NGINX_CONF = "/etc/nginx/conf.d/luci/ha_proxy.conf"
KEEP_DIR = "/data/ha-keep"
CARD_PATH = os.path.join(KEEP_DIR, "index.html")
CARD_BACKUP = CARD_PATH + ".bak-ha-remote"
UI_DIR = "/home/u%s/plugin/homeassistant/src/ui" % UID
UI_CARD = os.path.join(UI_DIR, "index.html")
BTN_START = "<!-- HA_REMOTE_BTN_START -->"
BTN_END = "<!-- HA_REMOTE_BTN_END -->"
BTN_LINK = '<a class="open" style="margin-top:12px;" href="/">远程访问 Home Assistant</a>'
PROXIES = ("127.0.0.1", "::1")


def _read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def _read_text(path):
    return _read_bytes(path).decode("utf-8")


def _atomic_write(path, data, mode):
    """同目录临时文件 + fsync + replace；写前尽量保留原属主，避免 root 改写用户文件后换属主。"""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    owner = None
    if os.path.exists(path):
        try:
            info = os.stat(path)
            owner = (info.st_uid, info.st_gid)
        except OSError:
            owner = None
    fd, tmp = tempfile.mkstemp(prefix=".ha-remote-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        if owner is not None and hasattr(os, "chown"):
            try:
                os.chown(tmp, owner[0], owner[1])
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _backup(path, backup):
    """首次修改前留一份原件；已有备份绝不覆盖，保证 --disable 能还原到最初状态。"""
    if os.path.exists(backup) or not os.path.isfile(path):
        return False
    _atomic_write(backup, _read_bytes(path), stat.S_IMODE(os.stat(path).st_mode))
    return True


def _remove(path):
    if os.path.lexists(path):
        os.unlink(path)
        return True
    return False


def _dedupe(items):
    result = []
    for item in items:
        if isinstance(item, str) and item and item not in result:
            result.append(item)
    return result


def _load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise ValueError("无法解析 %s：%s" % (path, exc))
    if not isinstance(data, dict):
        raise ValueError("%s 不是 JSON 对象" % path)
    return data


def _json_bytes(doc):
    return json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")


def _merge_storage(doc):
    data = doc.get("data")
    if not isinstance(data, dict):
        raise ValueError(".storage/http 缺少 data 对象")
    stable = data.get("stable")
    if stable is None:
        stable = {}
        data["stable"] = stable
    if not isinstance(stable, dict):
        raise ValueError(".storage/http 的 data.stable 不是对象")
    stable["use_x_forwarded_for"] = True
    proxies = stable.get("trusted_proxies")
    if proxies is None:
        proxies = []
    if not isinstance(proxies, list) or any(not isinstance(item, str) for item in proxies):
        raise ValueError(".storage/http 的 trusted_proxies 不是字符串列表")
    stable["trusted_proxies"] = _dedupe(list(proxies) + list(PROXIES))


def _enable_storage():
    """HA 已把 http 配置迁进 .storage 时只改 .storage/http，不碰 configuration.yaml。"""
    if not os.path.isfile(STORAGE_HTTP):
        return None
    doc = _load_json(STORAGE_HTTP)
    data = doc.get("data")
    if not isinstance(data, dict) or not data.get("yaml_migration_done"):
        return None
    before = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    _merge_storage(doc)
    after = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if before == after:
        print("HA-REMOTE enable: storage http already configured")
        return "storage"
    _backup(STORAGE_HTTP, STORAGE_BACKUP)
    _atomic_write(STORAGE_HTTP, _json_bytes(doc), 0o600)
    print("HA-REMOTE enable: storage http merged")
    return "storage"


def _dedupe_proxies(items):
    return _dedupe(list(items) + list(PROXIES))


def _merge_yaml(text):
    """安全合并 YAML 的顶层 http: 块；已有块只补/改受控两点，解析不了就显式报错。"""
    lines = text.splitlines()
    http_idx = None
    for index, line in enumerate(lines):
        if re.match(r"^http:\s*(#.*)?$", line):
            http_idx = index
            break
    if http_idx is None:
        block = ["http:", "  use_x_forwarded_for: true", "  trusted_proxies:",
                 "    - 127.0.0.1", "    - ::1"]
        base = text.rstrip("\n")
        merged = (base + "\n\n" if base else "") + "\n".join(block) + "\n"
        return merged, True

    end = http_idx + 1
    while end < len(lines):
        line = lines[end]
        if line.strip() and not line[0].isspace() and not line.lstrip().startswith("#"):
            break
        end += 1
    block = lines[http_idx + 1:end]
    indent = "  "
    for line in block:
        match = re.match(r"^(\s+)\S", line)
        if match:
            indent = match.group(1)
            break
    changed = False
    use_idx = None
    proxy_idx = None
    for index, line in enumerate(block):
        if re.match(r"^\s+use_x_forwarded_for\s*:", line):
            use_idx = index
        if re.match(r"^\s+trusted_proxies\s*:", line):
            proxy_idx = index
    if use_idx is not None:
        match = re.match(r"^(\s+)use_x_forwarded_for\s*:", block[use_idx])
        if block[use_idx].strip() != "use_x_forwarded_for: true":
            block[use_idx] = match.group(1) + "use_x_forwarded_for: true"
            changed = True
    else:
        block.insert(0, indent + "use_x_forwarded_for: true")
        changed = True
        if proxy_idx is not None:
            proxy_idx += 1
    if proxy_idx is None:
        position = 0
        for index, line in enumerate(block):
            if re.match(r"^\s+use_x_forwarded_for\s*:", line):
                position = index + 1
                break
        block[position:position] = [indent + "trusted_proxies:", indent + "  - 127.0.0.1",
                                    indent + "  - ::1"]
        changed = True
    else:
        match = re.match(r"^(\s+)trusted_proxies\s*:\s*(.*)$", block[proxy_idx])
        key_indent = match.group(1)
        rest = match.group(2).split("#", 1)[0].strip()
        child_end = proxy_idx + 1
        while child_end < len(block):
            line = block[child_end]
            if line.strip() and (len(line) - len(line.lstrip(" "))) <= len(key_indent):
                break
            child_end += 1
        existing = []
        if rest:
            if rest.startswith("[") and rest.endswith("]"):
                for part in rest[1:-1].split(","):
                    value = part.strip().strip("'\"")
                    if value:
                        existing.append(value)
            else:
                raise ValueError("trusted_proxies 不是列表写法，拒绝自动合并")
        for line in block[proxy_idx + 1:child_end]:
            match_item = re.match(r"^\s*-\s*(\S.*?)\s*$", line)
            if match_item:
                value = match_item.group(1).split("#", 1)[0].strip().strip("'\"")
                if value:
                    existing.append(value)
        merged_items = _dedupe_proxies(existing)
        child_lines = [key_indent + "  - " + item for item in merged_items]
        block[proxy_idx:child_end] = [key_indent + "trusted_proxies:"] + child_lines
        changed = True
    if not changed:
        return text, False
    output = "\n".join(lines[:http_idx + 1] + block + lines[end:])
    if text.endswith("\n") or output:
        output += "\n"
    return output, True


def _enable_yaml():
    if not os.path.isfile(CONFIG_YAML):
        raise ValueError("找不到 %s，且没有已迁移的 .storage/http" % CONFIG_YAML)
    text = _read_text(CONFIG_YAML)
    merged, changed = _merge_yaml(text)
    if not changed:
        print("HA-REMOTE enable: configuration.yaml already configured")
        return "yaml"
    _backup(CONFIG_YAML, CONFIG_BACKUP)
    _atomic_write(CONFIG_YAML, merged.encode("utf-8"), stat.S_IMODE(os.stat(CONFIG_YAML).st_mode))
    print("HA-REMOTE enable: configuration.yaml http merged")
    return "yaml"


def _button_block():
    return BTN_START + "\n    " + BTN_LINK + "\n    " + BTN_END + "\n"


def _has_button(text):
    return BTN_START in text and BTN_END in text and 'href="/"' in text


def _insert_button(text):
    block = _button_block()
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if "打开 Home Assistant" in line and "href=" in line:
            if not line.endswith("\n"):
                lines[index] = line + "\n"
            lines.insert(index + 1, block)
            return "".join(lines)
    for anchor in ("</main>", "</body>"):
        position = text.find(anchor)
        if position >= 0:
            before = text[:position]
            if before and not before.endswith("\n"):
                before += "\n"
            return before + block + text[position:]
    if text and not text.endswith("\n"):
        text += "\n"
    return text + block


def _strip_button(text):
    pattern = re.compile(r"[ \t]*" + re.escape(BTN_START) + r".*?"
                         + re.escape(BTN_END) + r"[ \t]*\r?\n?", re.S)
    stripped, count = pattern.subn("", text, count=1)
    if count:
        return stripped
    return "".join(line for line in text.splitlines(keepends=True)
                   if BTN_START not in line and BTN_END not in line)


def _sync_ui(text):
    data = text.encode("utf-8")
    mode = 0o644
    if os.path.isfile(UI_CARD):
        info = os.stat(UI_CARD)
        mode = stat.S_IMODE(info.st_mode)
        if _read_bytes(UI_CARD) == data:
            return False
    os.makedirs(UI_DIR, exist_ok=True)
    _atomic_write(UI_CARD, data, mode)
    return True


def _enable_card():
    if not os.path.isfile(CARD_PATH):
        print("HA-REMOTE enable: card source absent, skip button")
        return "absent"
    text = _read_text(CARD_PATH)
    if _has_button(text) and BTN_START in text and BTN_END in text:
        _sync_ui(text)
        print("HA-REMOTE enable: card button already present")
        return "present"
    if BTN_START in text or BTN_END in text:
        text = _strip_button(text)
    _backup(CARD_PATH, CARD_BACKUP)
    updated = _insert_button(text)
    _atomic_write(CARD_PATH, updated.encode("utf-8"), stat.S_IMODE(os.stat(CARD_PATH).st_mode))
    _sync_ui(updated)
    print("HA-REMOTE enable: card button added")
    return "added"


def _disable_card():
    changed = False
    if os.path.isfile(CARD_PATH):
        text = _read_text(CARD_PATH)
        if BTN_START in text or BTN_END in text:
            updated = _strip_button(text)
            _atomic_write(CARD_PATH, updated.encode("utf-8"),
                          stat.S_IMODE(os.stat(CARD_PATH).st_mode))
            text = updated
            changed = True
        _sync_ui(text)
    elif os.path.isfile(UI_CARD):
        ui_text = _read_text(UI_CARD)
        if BTN_START in ui_text or BTN_END in ui_text:
            updated = _strip_button(ui_text)
            _atomic_write(UI_CARD, updated.encode("utf-8"),
                          stat.S_IMODE(os.stat(UI_CARD).st_mode))
            changed = True
    _remove(CARD_BACKUP)
    print("HA-REMOTE disable: card button %s" % ("removed" if changed else "absent"))
    return "removed" if changed else "absent"


def _disable_config():
    restored = []
    if os.path.isfile(STORAGE_BACKUP):
        _atomic_write(STORAGE_HTTP, _read_bytes(STORAGE_BACKUP), 0o600)
        _remove(STORAGE_BACKUP)
        restored.append("storage")
    if os.path.isfile(CONFIG_BACKUP):
        _atomic_write(CONFIG_YAML, _read_bytes(CONFIG_BACKUP),
                      stat.S_IMODE(os.stat(CONFIG_BACKUP).st_mode) or 0o644)
        _remove(CONFIG_BACKUP)
        restored.append("yaml")
    print("HA-REMOTE disable: restored=%s" % (",".join(restored) or "none"))
    return restored


def _nginx_ok():
    if not os.path.isfile(NGINX_CONF):
        return False
    text = _read_text(NGINX_CONF)
    needles = (
        "location = /api/websocket",
        "location /",
        "proxy_http_version 1.1",
        "Upgrade",
        'Connection "upgrade"',
        "proxy_read_timeout 86400s",
        "proxy_buffering off",
        "X-Forwarded-For",
        "X-Forwarded-Proto https",
        "proxy_pass http://127.0.0.1:%d" % HA_PORT,
    )
    return all(needle in text for needle in needles)


def _storage_proxy_ok():
    if not os.path.isfile(STORAGE_HTTP):
        return False
    try:
        doc = _load_json(STORAGE_HTTP)
    except ValueError:
        return False
    data = doc.get("data")
    stable = data.get("stable") if isinstance(data, dict) else None
    if not isinstance(stable, dict):
        return False
    if stable.get("use_x_forwarded_for") is not True:
        return False
    proxies = stable.get("trusted_proxies")
    return isinstance(proxies, list) and all(proxy in proxies for proxy in PROXIES)


def _yaml_proxy_ok():
    if not os.path.isfile(CONFIG_YAML):
        return False
    try:
        text = _read_text(CONFIG_YAML)
    except OSError:
        return False
    if not re.search(r"(?m)^http:\s*(#.*)?$", text):
        return False
    return ("use_x_forwarded_for: true" in text and "127.0.0.1" in text
            and "::1" in text)


def _port_open():
    sock = None
    try:
        sock = socket.create_connection(("127.0.0.1", HA_PORT), timeout=2)
        return True
    except OSError:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def _has_button_file(path):
    try:
        return _has_button(_read_text(path))
    except OSError:
        return False


def _verify():
    backups = [path for path in (STORAGE_BACKUP, CONFIG_BACKUP, CARD_BACKUP)
               if os.path.isfile(path)]
    print("__HA_REMOTE_NGINX__=%d" % (1 if _nginx_ok() else 0))
    print("__HA_REMOTE_PROXY__=%d" % (1 if (_storage_proxy_ok() or _yaml_proxy_ok()) else 0))
    print("__HA_REMOTE_BTN__=%d" % (1 if _has_button_file(CARD_PATH) else 0))
    print("__HA_REMOTE_UI__=%d" % (1 if _has_button_file(UI_CARD) else 0))
    print("__HA_REMOTE_CARD__=%d" % (1 if os.path.isfile(CARD_PATH) else 0))
    print("__HA_REMOTE_BACKUP__=%d" % (1 if backups else 0))
    print("__HA_REMOTE_HA__=%d" % (1 if _port_open() else 0))


def enable():
    mode = _enable_storage()
    if mode is None:
        mode = _enable_yaml()
    _enable_card()
    print("HA-REMOTE enable ok mode=%s" % mode)
    return 0


def disable():
    _disable_config()
    _disable_card()
    print("HA-REMOTE disable ok")
    return 0


def main(argv):
    if "--enable" in argv:
        try:
            return enable()
        except Exception as exc:
            print("HA-REMOTE enable error: %s" % exc, file=sys.stderr)
            return 1
    if "--disable" in argv:
        try:
            return disable()
        except Exception as exc:
            print("HA-REMOTE disable error: %s" % exc, file=sys.stderr)
            return 1
    if "--verify" in argv:
        try:
            _verify()
            return 0
        except Exception as exc:
            print("HA-REMOTE verify error: %s" % exc, file=sys.stderr)
            return 1
    print("用法: apply.py --enable | --disable | --verify", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''


def render_assets(uid, pool="pool0", ha_port=DEFAULT_HA_PORT):
    """渲染两份设备端资产：ha_proxy.conf 与 apply.py。"""
    uid = _valid_uid(uid)
    pool = _valid_pool(pool)
    ha_port = _valid_port(ha_port)
    values = (("__UID__", uid), ("__POOL__", pool), ("__HA_PORT__", str(ha_port)))

    def fill(text):
        for key, value in values:
            text = text.replace(key, value)
        return text

    return {"ha_proxy.conf": fill(_HA_PROXY_CONF), "apply.py": fill(_APPLY_PY)}


def _write_file_commands(path, content):
    """按 200 字符分块写 /tmp/haremote.b64，再解码到目标路径（防 PTY 4KB 截断）。"""
    payload = base64.b64encode(content.encode("utf-8")).decode("ascii")
    commands = ["printf '' > %s" % B64_PATH]
    for start in range(0, len(payload), CHUNK_SIZE):
        chunk = payload[start:start + CHUNK_SIZE]
        commands.append("printf '%%s' '%s' >> %s" % (chunk, B64_PATH))
    commands.append("printf '\\n' >> %s" % B64_PATH)
    commands.append("base64 -d %s > %s" % (B64_PATH, path))
    return commands


def install_commands(uid, pool="pool0", ha_port=DEFAULT_HA_PORT):
    """生成部署/更新 HA 远程访问的 2323 shell 命令序列。

    最后一条是复合逻辑：先 nginx -t 并 reload，通过后才让 apply.py --enable 并重启 HA；
    nginx 测试或 reload 失败时删掉 ha_proxy.conf 并打印失败标记，避免半套配置残留。
    """
    assets = render_assets(uid, pool, ha_port)
    commands = ["mkdir -p /etc/nginx/conf.d/luci %s" % REMOTE_DIR]
    commands += _write_file_commands(NGINX_CONF, assets["ha_proxy.conf"])
    commands.append("chmod 644 %s" % NGINX_CONF)
    commands += _write_file_commands(APPLY_PATH, assets["apply.py"])
    commands.append("chmod 755 %s" % APPLY_PATH)
    commands.append("rm -f %s" % B64_PATH)
    commands.append(
        "if /usr/sbin/nginx -t && /usr/sbin/nginx -s reload; then "
        "/usr/bin/python3 %s --enable && /data/docker/docker restart homeassistant "
        "|| echo __HA_REMOTE_APPLY__=fail; "
        "else rm -f %s; echo __HA_REMOTE_NGINX__=fail; fi" % (APPLY_PATH, NGINX_CONF))
    return commands


def uninstall_commands(uid):
    """生成关闭 HA 远程访问的 2323 shell 命令序列（还原配置、删反代与脚本、重启 HA）。"""
    _valid_uid(uid)
    return [
        "/usr/bin/python3 %s --disable 2>/dev/null || true" % APPLY_PATH,
        "rm -f %s" % NGINX_CONF,
        "/usr/sbin/nginx -t && /usr/sbin/nginx -s reload",
        "rm -rf %s" % REMOTE_DIR,
        "/data/docker/docker restart homeassistant",
    ]


def verify_commands(uid=None, pool="pool0", ha_port=DEFAULT_HA_PORT):
    """生成核验命令；uid 省略时用 u* 通配，便于通用检查。"""
    pool = _valid_pool(pool)
    ha_port = _valid_port(ha_port)
    if uid is None:
        user_part = "u*"
    else:
        uid = _valid_uid(uid)
        user_part = "u%s" % uid
    base = "/nas/%s/%s/ha-config" % (pool, user_part)
    backups = (
        "%s/.storage/http.bak-ha-remote" % base,
        "%s/configuration.yaml.bak-ha-remote" % base,
        "/data/ha-keep/index.html.bak-ha-remote",
    )
    ui_card = "/home/%s/plugin/homeassistant/src/ui/index.html" % user_part
    return [
        "echo __HA_REMOTE_CONF__=$(ls %s 2>/dev/null | wc -l)" % NGINX_CONF,
        "echo __HA_REMOTE_APPLY__=$(ls %s 2>/dev/null | wc -l)" % APPLY_PATH,
        "echo __HA_REMOTE_DIR__=$(ls -d %s 2>/dev/null | wc -l)" % REMOTE_DIR,
        "echo __HA_REMOTE_BACKUPS__=$(ls %s 2>/dev/null | wc -l)" % " ".join(backups),
        "echo __HA_REMOTE_CARDMARK__=$(grep -c 'HA_REMOTE_BTN_START' "
        "/data/ha-keep/index.html 2>/dev/null)",
        "echo __HA_REMOTE_UIMARK__=$(grep -c 'HA_REMOTE_BTN_START' %s 2>/dev/null)"
        % ui_card,
        "echo __HA_REMOTE_PORT__=$(netstat -ltn 2>/dev/null | grep -c ':%d ')" % ha_port,
        "/usr/bin/python3 %s --verify 2>/dev/null || true" % APPLY_PATH,
    ]


def parse_status(output):
    """从带标记的输出里取 {NGINX, PROXY, BTN, UI, CARD, BACKUP, HA, CONF, APPLY,
    DIR, BACKUPS, CARDMARK, UIMARK, PORT}；同一标记取最后一次（tty 回显命令在前）。"""
    fields = {}
    for name, value in _STATUS_RE.findall(output or ""):
        fields[name[len(_STATUS_PREFIX):]] = value.strip()
    return fields


def install_ok(fields):
    """部署/更新是否到位：反代配置、apply 脚本、HA 信任、卡片按钮与 HA 存活均正常。"""
    if not isinstance(fields, dict):
        return False
    ok = (fields.get("CONF") == "1"
          and fields.get("APPLY") == "1"
          and fields.get("DIR") == "1"
          and fields.get("NGINX") == "1"
          and fields.get("PROXY") == "1"
          and fields.get("HA") == "1")
    if not ok:
        return False
    if fields.get("CARD") == "1":
        return fields.get("BTN") == "1" and fields.get("UI") == "1"
    return True


def uninstall_ok(fields):
    """彻底关闭是否到位：反代/脚本/目录/备份/卡片标记都消失，且 HA 8123 仍在监听。"""
    if not isinstance(fields, dict):
        return False
    return (fields.get("CONF") == "0"
            and fields.get("APPLY") == "0"
            and fields.get("DIR") == "0"
            and fields.get("BACKUPS") == "0"
            and fields.get("CARDMARK") in ("0", "")
            and fields.get("UIMARK") in ("0", "")
            and fields.get("PORT") not in ("", "0", None))
