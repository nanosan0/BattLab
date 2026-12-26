# -*- mode: python ; coding: utf-8 -*-
# BattLab 图形界面版打包配置：PyQt6 单文件、无控制台窗口（BattLab.exe）。
# 重建：python -m PyInstaller --noconfirm --clean battlab-gui.spec

a = Analysis(
    ['main_gui.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('assets/battlab-icon.png', 'assets'),
        ('assets/battlab.ico', 'assets'),
    ],
    hiddenimports=['win32com', 'win32com.client', 'pythoncom', 'pywintypes'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'unittest', 'pydoc', 'test'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='BattLab',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='assets/version_info.txt',
    icon=['assets/battlab.ico'],
)
