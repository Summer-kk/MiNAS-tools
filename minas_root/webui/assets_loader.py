"""c06_03_assets — 静态前端资产读取（兼容源码 / zipapp / 公开包）与独立窗口启动。"""
import os
import pkgutil
import shutil
import subprocess
import webbrowser
import zipfile
from pathlib import Path

ALLOWED_ASSETS = {
    "index.html": "text/html; charset=utf-8",
    "styles.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "hyperweb.css": "text/css; charset=utf-8",
    "hyperweb.js": "application/javascript; charset=utf-8",
}


def _read_from_zip(archive_path, name):
    """从 zipapp 或 zip 归档内读取前端资产。"""
    candidates = (
        "c06_webui/assets/" + name,
        "minas_root/webui/assets/" + name,
        "assets/" + name,
    )
    with zipfile.ZipFile(archive_path, "r") as zf:
        names = set(zf.namelist())
        for candidate in candidates:
            if candidate in names:
                return zf.read(candidate)
    raise FileNotFoundError("归档中找不到前端资产：%s" % name)


def _find_enclosing_zip(file_path):
    """若当前模块位于 .pyz/.zip 归档内，返回该归档路径，否则返回 None。"""
    current = Path(file_path)
    for parent in (current, *current.parents):
        if parent.is_file() and parent.suffix.lower() in (".pyz", ".zip"):
            return parent
    return None


def read_asset(name, archive_path=None):
    """按白名单读取静态资产，返回 (bytes, content_type)。"""
    if (not isinstance(name, str) or name not in ALLOWED_ASSETS
            or "/" in name or "\\" in name or ".." in name):
        raise FileNotFoundError("不允许或不存在的前端资产：%r" % (name,))
    content_type = ALLOWED_ASSETS[name]

    if archive_path is not None:
        return _read_from_zip(Path(archive_path), name), content_type

    here = Path(__file__).resolve()
    for base in (here.parent, here.parent.parent):
        candidate = base / "assets" / name
        if candidate.is_file():
            return candidate.read_bytes(), content_type

    # 兼容 pkgutil（已安装的 wheel / 公开包 / zipimport）
    packages = []
    if __package__:
        packages.append(__package__)
        if "." in __package__:
            packages.append(__package__.rsplit(".", 1)[0])
    packages.extend(("c06_webui", "minas_root.webui"))
    for pkg in dict.fromkeys(packages):
        try:
            data = pkgutil.get_data(pkg, "assets/" + name)
            if data is not None:
                return data, content_type
        except (OSError, ImportError, ValueError):
            continue

    enclosing = _find_enclosing_zip(__file__)
    if enclosing is not None:
        return _read_from_zip(enclosing, name), content_type

    raise FileNotFoundError("找不到前端资产：%s" % name)


def _find_chromium_app_browser():
    """在 Windows 上优先查找支持 --app 无地址栏窗口模式的 Edge 或 Chrome。"""
    if os.name != "nt":
        return None
    for cmd in ("msedge", "msedge.exe", "chrome", "chrome.exe"):
        found = shutil.which(cmd)
        if found:
            return found
    env_dirs = [
        os.environ.get("PROGRAMFILES(X86)"),
        os.environ.get("PROGRAMFILES"),
        os.environ.get("LOCALAPPDATA"),
    ]
    rel_paths = (
        Path("Microsoft") / "Edge" / "Application" / "msedge.exe",
        Path("Google") / "Chrome" / "Application" / "chrome.exe",
    )
    for base in env_dirs:
        if not base:
            continue
        for rel in rel_paths:
            candidate = Path(base) / rel
            if candidate.is_file():
                return str(candidate)
    return None


def browser_profile_dir(is_windows=None):
    """独立轻量浏览器 profile 目录：不写入仓库，也不污染主浏览器。"""
    home = os.environ.get("MINAS_HOME")
    if home:
        base = Path(home)
    elif (os.name == "nt") if is_windows is None else bool(is_windows):
        local = os.environ.get("LOCALAPPDATA")
        base = (Path(local) if local else Path.home() / "AppData" / "Local") / "minas-root-oneshot"
    else:
        base = Path.home() / ".local" / "share" / "minas-root-oneshot"
    return base / "webui-profile"


def open_browser(url):
    """优先用独立应用窗口打开控制台 URL，失败回退系统默认浏览器。"""
    browser = _find_chromium_app_browser()
    if browser:
        try:
            profile_dir = browser_profile_dir()
            profile_dir.mkdir(parents=True, exist_ok=True)
            subprocess.Popen(
                [browser, "--user-data-dir=" + str(profile_dir),
                 "--start-maximized", "--no-first-run", "--no-default-browser-check",
                 "--new-window", "--app=" + url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except OSError:
            pass
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False
