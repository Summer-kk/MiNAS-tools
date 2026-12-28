"""c03_03_sshkey — 本机专用 SSH 密钥对。

为什么单独一把：这把钥匙只在「恢复维护用 root shell」时用，不能复用日常 SSH 密钥；
文件放在 `~/.ssh/id_ed25519_minas`，缺失时用系统 `ssh-keygen` 现场生成。
公钥会写进设备的 authorized_keys，私钥永远不外发。
"""
import shutil
import subprocess
from pathlib import Path

DEFAULT_KEY = Path.home() / ".ssh" / "id_ed25519_minas"


def _ssh_keygen():
    for name in ("ssh-keygen", "ssh-keygen.exe"):
        found = shutil.which(name)
        if found:
            return found
    return None


def ensure(path=None):
    """确保密钥对存在，返回 (私钥路径, 公钥单行文本)。已有则直接读。"""
    key = Path(path).expanduser() if path else DEFAULT_KEY
    pub = key.with_name(key.name + ".pub")
    if key.is_file() and pub.is_file():
        return key, pub.read_text(encoding="utf-8").strip()

    tool = _ssh_keygen()
    if not tool:
        raise RuntimeError("系统里没有 ssh-keygen，无法生成密钥；请手动准备 %s 与 %s" % (key, pub))
    key.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [tool, "-t", "ed25519", "-N", "", "-C", "minas-root-oneshot", "-f", str(key)],
        capture_output=True, text=True, timeout=60)
    if result.returncode != 0 or not pub.is_file():
        raise RuntimeError("ssh-keygen 生成密钥失败: %s" % (result.stderr or result.stdout).strip())
    return key, pub.read_text(encoding="utf-8").strip()
