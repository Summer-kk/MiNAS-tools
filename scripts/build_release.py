"""把公开源码打包成单文件 zipapp（dist/minas-root.pyz）与双击启动脚本（dist/运行.cmd）。

启动脚本必须是 CRLF 且内容全 ASCII：cmd.exe 只按 CRLF 切行，GBK 控制台下中文会变成乱命令。
中文提示全部交给 Python（`-X utf8`）输出，这里只负责启动。
"""
import shutil
import tempfile
import zipapp
from pathlib import Path

ENTRY = "minas-root.pyz"
LAUNCHER = "运行.cmd"

LAUNCHER_TEXT = r"""@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
rem Runtime data (runs baseline) goes to LocalAppData, never into the dist folder.
set "MINAS_HOME=%LOCALAPPDATA%\minas-root-oneshot"
if not exist "%MINAS_HOME%" mkdir "%MINAS_HOME%" >nul 2>nul
set "PY="
where py >nul 2>nul && set "PY=py"
if not defined PY where python >nul 2>nul && set "PY=python"
if not "%~1"=="" goto withargs

rem No arguments (double-click): prefer the windowless launcher, leave no console behind.
set "PYW="
where pyw >nul 2>nul && set "PYW=pyw"
if not defined PYW where pythonw >nul 2>nul && set "PYW=pythonw"
if not defined PYW goto gui_console
start "" "%PYW%" -X utf8 "{entry}" --gui
exit /b 0

:gui_console
if not defined PY goto nopython
"%PY%" -X utf8 "{entry}" --gui
set RC=%ERRORLEVEL%
goto after_run

:withargs
if not defined PY goto nopython
"%PY%" -X utf8 "{entry}" %*
set RC=%ERRORLEVEL%
goto after_run

:after_run
if "%RC%"=="0" exit /b 0
echo.
echo exit code %RC% -- send the lines above to the maintainer.
pause
exit /b %RC%

:nopython
echo Python 3.9 - 3.14 not found. Install it (Add to PATH) and run this again.
pause
exit /b 3
"""


def _summary_crlf(text):
    """统一成 CRLF：cmd.exe 只认 CRLF。"""
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


def build(root=None, out=None):
    """生成单文件与双击包装，返回两个产物的路径。"""
    root = Path(root or Path(__file__).resolve().parents[1])
    out = Path(out or root / "dist")
    package = root / "minas_root"
    if not (package / "__init__.py").is_file():
        raise FileNotFoundError("找不到公开包：%s" % package)
    out.mkdir(parents=True, exist_ok=True)
    entry = out / ENTRY
    if entry.exists():
        entry.unlink()
    with tempfile.TemporaryDirectory(prefix="minas-public-bundle-") as tmp:
        staging = Path(tmp)
        shutil.copytree(package, staging / "minas_root",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (staging / "__main__.py").write_text(
            '"""zipapp 入口。"""\nimport sys\n\nfrom minas_root.cli import main\n\n'
            'if __name__ == "__main__":\n    sys.exit(main())\n',
            encoding="utf-8")
        zipapp.create_archive(staging, entry, interpreter="/usr/bin/env python3")
    launcher = out / LAUNCHER
    launcher.write_text(_summary_crlf(LAUNCHER_TEXT.replace("{entry}", ENTRY)),
                        encoding="ascii", newline="")
    return entry, launcher


if __name__ == "__main__":
    built = build()
    print("已生成：%s 与 %s" % built)
