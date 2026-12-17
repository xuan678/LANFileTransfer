# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（由 packaging/build_exe.py 调用）。

环境变量：
  LANCHAT_ONEFILE=1  单文件 dist/LanChat.exe（默认）
  LANCHAT_ONEFILE=0  目录模式 dist/LanChat/LanChat.exe
"""

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parent
ONEFILE = os.environ.get("LANCHAT_ONEFILE", "1") == "1"
ICON = ROOT / "packaging" / "lanchat.ico"
VERSION_FILE = ROOT / "packaging" / "version_info.txt"
STATIC_DIR = ROOT / "static"


def _submodules(package: str, skip: tuple[str, ...] = ()) -> list[str]:
    """收集包内全部子模块，供 uvicorn 这类运行时动态 import 的库使用。"""
    return collect_submodules(
        package,
        filter=lambda name: not any(name == p or name.startswith(p + ".") for p in skip),
    )


hiddenimports = sorted(
    set(
        _submodules("uvicorn")
        + _submodules("zeroconf")
        + _submodules("ifaddr")
        + _submodules("websockets", ("websockets.tests",))
        + _submodules("python_multipart")
        + [
            "multipart",
            "httptools",
            "h11",
            "anyio._backends._asyncio",
            "encodings.idna",
            "qrcode",
            "qrcode.main",
            "qrcode.constants",
            "qrcode.util",
            "qrcode.base",
        ]
    )
)

# 体积较大且服务端运行完全用不到的库，直接排除。
excludes = [
    "tkinter",
    "pytest",
    "_pytest",
    "playwright",
    "IPython",
    "matplotlib",
    "numpy",
    "pandas",
    "PIL",
]

a = Analysis(
    [str(ROOT / "server.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[(str(STATIC_DIR), "static")],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

_exe_kwargs = dict(
    name="LanChat",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,  # 控制台程序：启动日志需要打印访问地址
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON) if ICON.exists() else None,
    version=str(VERSION_FILE) if os.name == "nt" and VERSION_FILE.exists() else None,
)

if ONEFILE:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        runtime_tmpdir=None,
        **_exe_kwargs,
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        runtime_tmpdir=None,
        **_exe_kwargs,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name="LanChat",
    )
