# -*- mode: python ; coding: utf-8 -*-
# PocketFMFarmer.spec — builds the single-file GUI program for Windows and
# Linux (build-linux.sh packs that one), and on a Mac "PocketFM Farmer.app"
# (build-mac.command puts that in a .dmg).
#
#   pyinstaller --noconfirm --clean PocketFMFarmer.spec
#
# The adb/ folder (adb.exe + its DLLs, from Google's platform-tools) must
# exist at build time — the build scripts and the GitHub workflows create it
# by downloading platform-tools fresh. Nothing personal is ever bundled:
# config.json / state.json / logs live in PocketFMFarmer-data next to the exe
# on the user's machine, not in the exe.

import os
import sys

exec(open(os.path.join(SPECPATH, 'version.py'), encoding='utf-8').read())  # VERSION

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

MAC = sys.platform == 'darwin'

# On Mac and Linux adb has to go in as a program, so that it may be run (and
# is signed, on a Mac).
WINDOWS = sys.platform == 'win32'
binaries = [] if WINDOWS else [('adb/adb', 'adb')]
datas = [
    ('adb', 'adb'),          # bundled adb (+ AdbWinApi/AdbWinUsbApi DLLs)
] if WINDOWS else []
datas += [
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
    binaries=binaries,
    datas=datas,
    # The worker scripts are bundled as datas and run via runpy.run_path, so
    # PyInstaller never sees their imports on its own. Listing them here makes
    # it scan them; the stdlib modules only they use are named explicitly too.
    hiddenimports=['gui', 'config', 'devui', 'version',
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

# Windows: shown in the file's Properties, under Details
WIN_VERSION = None
if WINDOWS:
    from PyInstaller.utils.win32 import versioninfo as vi
    nums = tuple((list(map(int, VERSION.split('.'))) + [0, 0, 0, 0])[:4])
    WIN_VERSION = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=nums, prodvers=nums),
        kids=[vi.StringFileInfo([vi.StringTable('040904B0', [
                  vi.StringStruct('FileDescription', 'PocketFM Farmer'),
                  vi.StringStruct('ProductName', 'PocketFM Farmer'),
                  vi.StringStruct('FileVersion', VERSION),
                  vi.StringStruct('ProductVersion', VERSION),
                  vi.StringStruct('OriginalFilename', 'PocketFMFarmer.exe')])]),
              vi.VarFileInfo([vi.VarStruct('Translation', [1033, 1200])])])

exe = EXE(
    pyz,
    a.scripts,
    # Mac: the files lie beside the program, inside the app
    *([] if MAC else [a.binaries, a.datas]),
    [],
    exclude_binaries=MAC,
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
    version=WIN_VERSION,
)

if MAC:
    app = BUNDLE(
        COLLECT(exe, a.binaries, a.datas, name='PocketFMFarmer'),
        name='PocketFM Farmer.app',
        icon=None,
        bundle_identifier='local.pocketfm-farmer',
        version=VERSION,
        info_plist={'NSHighResolutionCapable': True,
                    'CFBundleVersion': VERSION},
    )
