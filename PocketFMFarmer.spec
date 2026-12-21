# -*- mode: python ; coding: utf-8 -*-
# PocketFMFarmer.spec — builds the single-file Windows GUI exe.
#
#   pyinstaller --noconfirm --clean PocketFMFarmer.spec
#
# The adb/ folder (adb.exe + its DLLs, from Google's platform-tools) must
# exist at build time — build-windows.bat and the GitHub workflow create it
# by downloading platform-tools fresh. Nothing personal is ever bundled:
# config.json / state.json / logs live in PocketFMFarmer-data next to the exe
# on the user's machine, not in the exe.

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

datas = [
    ('adb', 'adb'),          # bundled adb (+ AdbWinApi/AdbWinUsbApi DLLs)
    ('adwatch.py', '.'),     # worker scripts, run via --worker (runpy)
    ('keeper.py', '.'),
    ('edge_scan.py', '.'),
]

# Optional "faster control" feature: needs its phone helper (u2.apk) too.
# Fails the build when uiautomator2 is missing, rather than shipping an exe
# whose switch cannot work.
datas += collect_data_files('uiautomator2', includes=['assets/u2.apk'])
datas += copy_metadata('uiautomator2')

a = Analysis(
    ['pocketfm_farmer.py'],
    pathex=['.'],
    binaries=[],
    datas=datas,
    # The worker scripts are bundled as datas and run via runpy.run_path, so
    # PyInstaller never sees their imports on its own. Listing them here makes
    # it scan them; the stdlib modules only they use are named explicitly too.
    hiddenimports=['gui', 'config', 'devui',
                   'adwatch', 'keeper', 'edge_scan',
                   'uiautomator2', 'websocket',
                   'logging.handlers', 'xml.etree.ElementTree',
                   'xml.parsers.expat',
                   'tkinter', 'tkinter.ttk', 'tkinter.messagebox',
                   'tkinter.simpledialog'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='PocketFMFarmer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)