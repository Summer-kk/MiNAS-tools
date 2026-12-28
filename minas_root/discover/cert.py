"""s01_01_cert — 定位桌面端证书目录，并解析出设备身份。

桌面端 App 登录后会在本机生成一套 mTLS 材料：
    <uid>_<did>_cert.pem   客户端证书，CN 形如 nas.<uid>.<did>.<role>
    <uid>_<did>_private_key.pem
    ca_chain.pem           设备侧的 CA 链（用于校验服务器证书）
本模块只做「找得到、解得开」，不联网。
"""
import base64
import os
import re
from pathlib import Path

_CERT_SUFFIX = "_cert.pem"
_CN_RE = re.compile(rb"nas\.(\d+)\.([0-9a-f]{8,64})")


def candidate_dirs():
    """按平台给出证书目录候选，顺序即优先级。"""
    dirs = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        dirs.append(Path(local) / "minasCert")
    home = Path.home()
    dirs.append(home / "AppData" / "Local" / "minasCert")
    dirs.append(home / ".config" / "minasCert")
    dirs.append(home / "Library" / "Application Support" / "minasCert")
    dirs.append(Path("/Applications") / "小米智能存储.app" / "Contents" / "Resources" / "extraResources" / "cert")
    return dirs


def identity(cert_path):
    """从证书 DER 里取 (uid, did)。取不到说明不是这套证书体系。"""
    text = Path(cert_path).read_text(encoding="ascii", errors="ignore")
    body = "".join(line.strip() for line in text.splitlines() if not line.startswith("-----"))
    der = base64.b64decode(body + "=" * (-len(body) % 4))
    match = _CN_RE.search(der)
    if not match:
        raise ValueError("证书里没有 nas.<uid>.<did> 形式的 CN")
    return match.group(1).decode(), match.group(2).decode()


def bundles(cert_dir):
    """枚举目录里的证书三元组：每个 <base>_cert.pem 配同名私钥 + 共享 ca_chain.pem。"""
    directory = Path(cert_dir)
    if not directory.is_dir():
        return []
    ca = directory / "ca_chain.pem"
    items = []
    for cert in sorted(directory.glob("*" + _CERT_SUFFIX)):
        key = cert.with_name(cert.name[: -len(_CERT_SUFFIX)] + "_private_key.pem")
        if not key.is_file() or not ca.is_file():
            continue
        try:
            uid, did = identity(cert)
        except (OSError, ValueError):
            continue
        items.append({"cert": cert, "key": key, "ca": ca, "uid": uid, "did": did,
                      "prefix": "nas.%s.%s" % (uid, did)})
    return items


def find_dir(explicit=None):
    """定位证书目录：显式路径优先；否则按候选顺序找第一个含完整三元组的目录。"""
    if explicit:
        directory = Path(explicit).expanduser()
        if not directory.is_dir():
            raise FileNotFoundError("证书目录不存在: %s" % directory)
        if not bundles(directory):
            raise FileNotFoundError(
                "目录里没有可用的证书三元组（需要 *_cert.pem、同名 _private_key.pem、ca_chain.pem）: %s"
                % directory)
        return directory
    for directory in candidate_dirs():
        try:
            if directory.is_dir() and bundles(directory):
                return directory
        except OSError:
            continue
    return None
