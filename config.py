#!/usr/bin/env python3
"""config.py — one config.json for the whole tool (device + series).

Everything personal lives in config.json (created by `farmer.py connect` and
`farmer.py series`); the code itself carries no device or series defaults.
Environment variables ADB_SERIAL / ADB_WIFI override the config when set, so
a systemd unit or shell can still pin a device without editing the file.

config.json layout:
{
  "device": {
    "serial": "",        # USB serial (adb devices), or "" to auto-pick
    "wifi":   "",        # "<phone-ip>:5555"-style wifi-adb address, or ""
    "auto":   true       # fall back to the single attached device
  },
  "series": {
    "title":       "",   # series title exactly as the app shows it (required)
    "show_hash":   "",   # PocketFM show hash, i.e. the id in the show URL
    "deeplink":    "",   # optional override; derived from show_hash when empty
    "wall_season": null, # last unlocked season (set by the series selector /
    "wall_ep":     null  # edge scanner; null until known)
  },
  "options": {             # both off unless the user turns them on
    "uiautomator2": false, # faster taps / screen reads through a phone helper
    "root":         false  # read PocketFM's episode cache with su (read-only)
  }
}
"""
import importlib.util
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# True when running inside the frozen Windows exe (PyInstaller).
FROZEN = bool(getattr(sys, "frozen", False))


def _data_dir():
    """Where user data lives (config.json, state.json, logs/, .cache/).
    Dev checkout: next to the code. Frozen exe: the per-user app-data dir,
    so moving or updating the exe never loses settings."""
    if FROZEN:
        if os.name == "nt":
            base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        else:
            base = (os.environ.get("XDG_DATA_HOME")
                    or os.path.join(os.path.expanduser("~"), ".local", "share"))
        d = os.path.join(base, "PocketFMFarmer")
        os.makedirs(d, exist_ok=True)
        return d
    return HERE


DATA_DIR = _data_dir()
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")

PKG = "com.radio.pocketfm"
ROUTING_ACT = PKG + "/.app.mobile.ui.routing.RoutingActivity"

_DEFAULTS = {
    "device": {"serial": "", "wifi": "", "auto": True},
    "series": {"title": "", "show_hash": "", "deeplink": "",
               "wall_season": None, "wall_ep": None},
    "options": {"uiautomator2": False, "root": False},
}


def load():
    """Load config.json merged over defaults. Missing/corrupt file = defaults."""
    cfg = json.loads(json.dumps(_DEFAULTS))  # deep copy
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            disk = json.load(f)
        for section in cfg:
            for k, v in (disk.get(section) or {}).items():
                if k in cfg[section]:
                    cfg[section][k] = v
    except (OSError, ValueError):
        pass
    return cfg


def save(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    os.replace(tmp, CONFIG_PATH)


def python_cmd(script, *args):
    """Command list that runs one of the tool's scripts (e.g. edge_scan).
    Dev checkout: the script file itself. Frozen exe: this executable in
    worker mode (the scripts are bundled inside the exe)."""
    args = [str(a) for a in args]
    if FROZEN:
        return [sys.executable, "--worker", script] + args
    return [sys.executable, os.path.join(HERE, script + ".py")] + args


def deeplink_for(show_hash):
    return f"https://pocketfm.com/show/{show_hash}"


def device(cfg):
    """Device settings with env overrides applied."""
    d = dict(cfg["device"])
    d["serial"] = os.environ.get("ADB_SERIAL") or d.get("serial") or ""
    d["wifi"] = os.environ.get("ADB_WIFI") or d.get("wifi") or ""
    return d


def option(cfg, name):
    """True only when an optional feature is switched on in config.json."""
    return cfg["options"].get(name) is True


def set_option(name, on):
    if name not in _DEFAULTS["options"]:
        raise KeyError(name)
    cfg = load()
    cfg["options"][name] = bool(on)
    save(cfg)


def uiautomator2_available():
    """Is the optional package installed (or bundled in this exe)?"""
    try:
        return importlib.util.find_spec("uiautomator2") is not None
    except (ImportError, ValueError):
        return False


def remove_u2_helper(serial):
    """Undo everything uiautomator2 leaves on the phone: stop its helper,
    delete the helper file, and uninstall its keyboard app if present (this
    tool never installs that one). True when nothing is left."""
    def sh(*args):
        r = subprocess.run(["adb", "-s", serial, "shell", *args],
                           capture_output=True, text=True, errors="ignore",
                           timeout=30)
        return (r.stdout or "") + (r.stderr or "")

    app = "com.github.uiautomator2"
    try:
        # [e]: keeps pkill from matching its own command line
        sh("pkill", "-f", "'" + app + ".Consol[e]'")
        sh("rm", "-f", "/data/local/tmp/u2.apk", "/data/local/tmp/u2.jar")
        if "package:" + app in sh("pm", "list", "packages", app).split():
            sh("pm", "uninstall", app)
        left = sh("ls /data/local/tmp/u2.* 2>/dev/null; "
                  "pm list packages " + app + "; echo checked").split()
    except (OSError, subprocess.SubprocessError):
        return False
    return left == ["checked"]


def series(cfg):
    """Series settings; deeplink derived from show_hash when not overridden."""
    s = dict(cfg["series"])
    s["deeplink"] = s.get("deeplink") or (
        deeplink_for(s["show_hash"]) if s.get("show_hash") else "")
    wall = (s.get("wall_season"), s.get("wall_ep"))
    s["wall"] = wall if (wall[0] is not None and wall[1] is not None) else None
    return s


def require_series(cfg):
    """Return series settings or exit with a friendly pointer."""
    s = series(cfg)
    if not s["title"] or not s["show_hash"]:
        raise SystemExit(
            "no series configured yet.\n"
            "  run:  python3 farmer.py series\n"
            "to pick the PocketFM series to farm (needs the phone connected).")
    return s


def show_hash_valid(h):
    return bool(re.fullmatch(r"[0-9a-f]{32,64}", h or ""))


def hash_from_url(url):
    """Accept a full pocketfm.com/show/<hash> URL or a bare hash."""
    m = re.search(r"pocketfm\.com/show/([0-9a-f]{16,64})", url or "", re.I)
    if m:
        return m.group(1)
    url = (url or "").strip()
    return url if show_hash_valid(url) else None


def adb_devices():
    """-> {serial: state} from `adb devices` ({} when adb is unavailable)."""
    try:
        out = subprocess.run(["adb", "devices"], capture_output=True,
                             text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    devs = {}
    for line in out.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) == 2 and parts[1].strip():
            devs[parts[0].strip()] = parts[1].strip()
    return devs


def pick_serial(cfg):
    """Best concrete serial right now: configured USB, configured wifi, or the
    single attached device when auto is on. None when nothing is usable.

    A configured device that is NOT attached wins over auto-pick only when
    auto is on; otherwise auto may select someone else's phone, so the caller
    should treat a missing configured device as 'unreachable' when auto=False.
    """
    d = device(cfg)
    devs = adb_devices()
    if d["serial"] and devs.get(d["serial"]) == "device":
        return d["serial"]
    if d["wifi"] and devs.get(d["wifi"]) == "device":
        return d["wifi"]
    if d["auto"]:
        attached = [s for s, st in devs.items() if st == "device"]
        if len(attached) == 1:
            return attached[0]
    return None