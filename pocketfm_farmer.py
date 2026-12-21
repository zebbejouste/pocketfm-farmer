#!/usr/bin/env python3
"""pocketfm_farmer.py — single entry point for the whole tool.

Windows (frozen exe): double-click PocketFMFarmer.exe -> GUI. The GUI runs
the supervisor and spawns hidden workers through this file's --worker mode.
Dev checkout: python3 pocketfm_farmer.py opens the same GUI (optional —
the farmer.py CLI works too).

--worker modes (used internally, not by humans):
    --worker adwatch | keeper | edge_scan [args...]
runs the matching script as __main__ (from the exe bundle when frozen,
from this folder in a dev checkout).
"""
import os
import runpy
import subprocess
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

WORKERS = ("adwatch", "keeper", "edge_scan")


class _NullStream:
    """Stands in for stdout/stderr inside the windowed exe (they are None)."""

    def write(self, _s):
        return 0

    def flush(self):
        pass


def _setup_streams():
    if getattr(sys, "frozen", False):
        if sys.stdout is None:
            sys.stdout = _NullStream()
        if sys.stderr is None:
            sys.stderr = _NullStream()


def _hide_console_windows():
    """The exe has no console, so Windows would open a new black window for
    every adb command. Make "no window" the default for all of them."""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return

    class QuietPopen(subprocess.Popen):
        def __init__(self, *args, creationflags=0, **kw):
            super().__init__(*args, creationflags=creationflags
                             | subprocess.CREATE_NO_WINDOW, **kw)

    subprocess.Popen = QuietPopen


def _bundle_adb_on_path():
    """Put the adb bundled inside the exe first on PATH (frozen only)."""
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return
    d = os.path.join(base, "adb")
    if not os.path.isdir(d):
        return
    path = os.environ.get("PATH", "")
    if d.lower() not in [p.lower() for p in path.split(os.pathsep)]:
        os.environ["PATH"] = d + os.pathsep + path


def _crash_log(name):
    import config
    try:
        logs = os.path.join(config.DATA_DIR, "logs")
        os.makedirs(logs, exist_ok=True)
        with open(os.path.join(logs, "crash-%s.log" % name), "a",
                  encoding="utf-8") as f:
            f.write("\n=== %s ===\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
            traceback.print_exc(file=f)
    except Exception:
        pass


def _worker(name, argv):
    bundle = getattr(sys, "_MEIPASS", HERE)
    script = os.path.join(bundle, name + ".py")
    if not os.path.exists(script):
        sys.stderr.write("worker script not found: %s\n" % script)
        return 2
    sys.argv = [script] + list(argv)
    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit as e:
        if e.code is None:
            return 0
        if isinstance(e.code, int):
            return e.code
        sys.stderr.write(str(e.code) + "\n")
        return 1
    except BaseException:
        _crash_log(name)
        raise
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    _setup_streams()
    _hide_console_windows()
    _bundle_adb_on_path()
    if argv and argv[0] == "--version":
        from version import VERSION
        print("PocketFM Farmer " + VERSION)
        return 0
    if argv and argv[0] == "--worker":
        if len(argv) < 2 or argv[1] not in WORKERS:
            sys.stderr.write(
                "usage: pocketfm_farmer.py --worker {%s} [args...]\n"
                % "|".join(WORKERS))
            return 2
        return _worker(argv[1], argv[2:])
    import gui
    return gui.main()


if __name__ == "__main__":
    sys.exit(main())