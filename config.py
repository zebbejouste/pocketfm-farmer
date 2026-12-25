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
  "options": {             # all off unless the user turns them on
    "uiautomator2": false, # faster taps / screen reads through a phone helper
    "root":         false, # read PocketFM's episode cache with su (read-only)
    "keep_playing": false  # play the series while no ads are available
  }
}
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))

# True when running as the built program (PyInstaller): exe, Mac or Linux app.
FROZEN = bool(getattr(sys, "frozen", False))


DATA_NAME = "PocketFMFarmer-data"


def _app_data_dir():
    """The per-user folder: used by versions before the data folder moved
    beside the exe, and still where the exe's own folder is read-only."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = (os.environ.get("XDG_DATA_HOME")
                or os.path.join(os.path.expanduser("~"), ".local", "share"))
    return os.path.join(base, "PocketFMFarmer")


def _adopt_old_data(old, new):
    """Move the files an earlier version left in `old` to `new`. Only files
    this program makes; config.json goes last, so an interrupted move is
    picked up at the next start."""
    if (os.path.exists(os.path.join(new, "config.json"))
            or not os.path.exists(os.path.join(old, "config.json"))):
        return
    try:
        names = [n for n in os.listdir(old) if n == "state.json"
                 or re.fullmatch(r"progress-[0-9a-fA-F]+\.json", n)]
        logs = os.path.join(old, "logs")
        if os.path.isdir(logs):
            os.makedirs(os.path.join(new, "logs"), exist_ok=True)
            names += [os.path.join("logs", n) for n in os.listdir(logs)]
        for n in names + ["config.json"]:
            if not os.path.exists(os.path.join(new, n)):
                shutil.move(os.path.join(old, n), os.path.join(new, n))
        # leftovers without value; then the folder, if nothing else is in it
        shutil.rmtree(os.path.join(old, ".cache"), ignore_errors=True)
        lock = os.path.join(old, ".watcher.lock")
        if os.path.exists(lock):
            os.remove(lock)
        if os.path.isdir(logs):
            os.rmdir(logs)
        os.rmdir(old)
    except OSError:
        pass


def _data_dir():
    """Where user data lives (config.json, state.json, logs/, .cache/).
    Dev checkout: next to the code. Frozen exe or Mac app: a folder beside
    it, so everything stays together; the per-user folder if that place is
    read-only (such as the .dmg)."""
    if not FROZEN:
        return HERE
    old = _app_data_dir()
    program = os.path.abspath(sys.executable)
    if sys.platform == "darwin":
        # X.app/Contents/MacOS/program -> X.app. Never inside the app:
        # updating it would delete the data.
        program = os.path.dirname(os.path.dirname(os.path.dirname(program)))
    d = os.path.join(os.path.dirname(program), DATA_NAME)
    try:
        os.makedirs(d, exist_ok=True)
        probe = os.path.join(d, ".write-test-%d" % os.getpid())
        with open(probe, "w"):
            pass
        os.remove(probe)
    except OSError:
        os.makedirs(old, exist_ok=True)
        return old
    _adopt_old_data(old, d)
    here = os.path.dirname(program)
    if (sys.platform.startswith("linux")
            and os.path.exists(os.path.join(here, "adwatch.py"))):
        # Unpacked over version 1.0, which kept its data among its scripts
        _adopt_old_data(here, d)
    return d


DATA_DIR = _data_dir()
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")

PKG = "com.radio.pocketfm"
ROUTING_ACT = PKG + "/.app.mobile.ui.routing.RoutingActivity"

_DEFAULTS = {
    "device": {"serial": "", "wifi": "", "auto": True},
    "series": {"title": "", "show_hash": "", "deeplink": "",
               "wall_season": None, "wall_ep": None},
    "options": {"uiautomator2": False, "root": False, "keep_playing": False},
    # every series set up so far, newest first: {"show_hash", "title"}
    "library": {"shows": []},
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


def ep_label(season, episode):
    """Episode name as the app shows it. Season 0 = this app version numbers
    the episodes straight through ("E1165") instead of by season ("S3 E49")."""
    return f"S{season} E{episode}" if season else f"E{episode}"


def wall_label(d):
    """The last unlocked episode in checkpoint `d`, or "?". The unlock sheet
    names it after every ad round, but only by its running number ("E678").
    In a series with seasons that number is newer than the season and episode,
    which come from PocketFM's list and lag behind."""
    s, e, total = (d.get(k) for k in ("wall_season", "wall_ep", "wall_total"))
    if total and (s or e is None):
        return ep_label(0, total)
    return "?" if s is None or e is None else ep_label(s, e)


def edge_episode(info):
    """(season, episode) from an edge-scan entry, or None. Titles without a
    season prefix use the running number the app displays (season 0)."""
    info = info or {}
    if info.get("season") is not None and info.get("episode") is not None:
        return info["season"], info["episode"]
    if info.get("natural") is not None:
        return 0, info["natural"]
    return None


_SCREEN = None


def screen_size(sh):
    """(width, height) of the phone's screen. sh runs an adb shell command
    and returns its output."""
    global _SCREEN
    if _SCREEN is None:
        dims = re.findall(r"(\d+)x(\d+)", sh("wm", "size") or "")
        if not dims:
            return 1080, 2340
        _SCREEN = tuple(map(int, dims[-1]))  # "Override size" comes last
    return _SCREEN


def screen_locked(sh):
    """Is the lock screen up? None when the phone doesn't say."""
    said = re.findall(r"(?:mShowingLockscreen|isKeyguardShowing|"
                      r"mKeyguardShowing)=(true|false)",
                      sh("dumpsys", "window") or "")
    return "true" in said if said else None


def unlock(sh):
    """Wake the phone and open its lock screen. False when it stays locked:
    it wants a PIN, pattern or password."""
    sh("input", "keyevent", "224")
    time.sleep(1)
    if screen_locked(sh) is False:
        return True
    for step in (("wm", "dismiss-keyguard"),
                 ("input", "swipe", *scaled(sh, 540, 2000, 540, 600), "250")):
        sh(*step)
        time.sleep(2)
        if screen_locked(sh) is False:
            return True
    return not screen_locked(sh)


def scaled(sh, *xy):
    """x, y, x, y ... measured on a 1080x2340 screen -> strings for `input`
    on this phone's screen."""
    w, h = screen_size(sh)
    return [str(round(v * (h / 2340 if i % 2 else w / 1080)))
            for i, v in enumerate(xy)]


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


def saved_shows(cfg):
    """[(show_hash, title)] of the series set up before, newest first. The
    current one is always in it, also in configs from before this list."""
    listed = cfg["library"].get("shows")
    out = {}
    for e in listed if isinstance(listed, list) else []:
        if isinstance(e, dict) and e.get("show_hash") and e.get("title"):
            out.setdefault(e["show_hash"], e["title"])
    h, title = cfg["series"]["show_hash"], cfg["series"]["title"]
    if h and title:
        out = {**out, h: title} if h in out else {h: title, **out}
    return list(out.items())


def remember_show(cfg, show_hash, title):
    """Put a series at the top of the saved list (the caller saves cfg)."""
    rest = [(h, t) for h, t in saved_shows(cfg) if h != show_hash]
    cfg["library"]["shows"] = [{"show_hash": h, "title": t}
                               for h, t in [(show_hash, title)] + rest]


def _progress_path(show_hash):
    return os.path.join(DATA_DIR, "progress-%s.json" % show_hash)


def switch_progress(old, new, wall=None):
    """Put the watcher's checkpoint of series `old` away and bring back the
    one of `new`. Only what belongs to the series is kept: the last unlocked
    episode, the numbers of ad rounds and unlocked episodes, and the time of
    the last unlock. `wall` is a fresh reading, which wins.
    -> the restored checkpoint ({} if none)."""
    if not new or old == new:
        return {}
    state = os.path.join(DATA_DIR, "state.json")
    keep = ("wall_season", "wall_ep", "wall_total", "chains", "unlocked_at",
            "unlocked", "unlocked_to")

    def read(path):
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            return {k: d[k] for k in keep if k in d}
        except (OSError, ValueError, TypeError):
            return {}

    def write(path, d):
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(path + ".tmp", path)

    now = read(state)
    if old and now.get("wall_ep") is not None:
        write(_progress_path(old), now)
    back = read(_progress_path(new))
    if back and wall:
        back["wall_season"], back["wall_ep"] = wall
    if back:
        write(state, back)
    elif os.path.exists(state):
        os.remove(state)
    return back


def page_title(xml):
    """The title in the bar at the top of a series page, beside its Back
    button; "" if there is none. Android's own Back button, at the bottom of
    the screen, can be in the dump too, so the topmost one counts. Page text
    scrolled underneath the bar (writer, narrator) comes before the button."""
    backs = [(int(m.group(1)), int(m.group(2)), m.end()) for m in re.finditer(
        r'content-desc="Back"[^>]*bounds="\[\d+,(\d+)\]\[\d+,(\d+)\]"',
        xml or "")]
    if not backs:
        return ""
    y1, y2, end = min(backs)
    for tag in re.findall(r"<node[^>]*>", xml[end:]):
        text = re.search(r'\btext="([^"]*[^\W\d_][^"]*)"', tag)
        b = re.search(r'bounds="\[\d+,(\d+)\]\[\d+,(\d+)\]"', tag)
        if text and b and y1 <= (int(b.group(1)) + int(b.group(2))) / 2 <= y2:
            return text.group(1).strip()
    return ""


def reset_series():
    """Forget every series and all progress, e.g. for another PocketFM
    account. The phone connection, the options and the logs stay."""
    for n in os.listdir(DATA_DIR):
        if n == "state.json" or re.fullmatch(
                r"progress-[0-9a-fA-F]+\.json", n):
            os.remove(os.path.join(DATA_DIR, n))
    cfg = load()
    for section in ("series", "library"):
        cfg[section] = json.loads(json.dumps(_DEFAULTS[section]))
    save(cfg)


def option(cfg, name):
    """True only when an optional feature is switched on in config.json."""
    return cfg["options"].get(name) is True


def set_option(name, on):
    if name not in _DEFAULTS["options"]:
        raise KeyError(name)
    cfg = load()
    cfg["options"][name] = bool(on)
    save(cfg)


def keep_playing():
    """Play the series while no ads are available? Read from disk each time,
    so switching it takes effect in a farmer that is already running."""
    return option(load(), "keep_playing")


def uiautomator2_available():
    """Is the optional package installed (or bundled in this exe)?"""
    try:
        return importlib.util.find_spec("uiautomator2") is not None
    except (ImportError, ValueError):
        return False


KEEP_PLAYING_WHY = (
    "Why: PocketFM only gives out a limited number of ads a day. Listening "
    "on while you wait for more unlocks the free chapters.")

U2_ABOUT = """\
What it is: uiautomator2 is a free, open-source tool for controlling an \
Android phone from a computer.

What it does here: the farmer reads the screen and taps through it, which is \
faster than the normal way.

What gets installed: one script file (about 4 MB, /data/local/tmp/u2.apk). \
It is not an app, so no icon appears, and it does not need root. The farmer \
starts it when farming with Faster control on.

Without it, farming still works. It uses the slower normal control instead. \
You can remove the script at any time."""


def u2_phone_state(serial):
    """What uiautomator2 has on the phone: "installed" (its script),
    "leftovers" (only other parts of it), "none", or None = could not check."""
    try:
        r = subprocess.run(
            ["adb", "-s", serial, "shell",
             "ls /data/local/tmp/u2.* 2>/dev/null; "
             "pm list packages --user 0 com.github.uiautomator2; echo checked"],
            capture_output=True, text=True, errors="ignore", timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    # Match exact lines: some phones (Samsung's Secure Folder) mix error text in
    found = (r.stdout or "").split()
    if "checked" not in found:
        return None
    if "/data/local/tmp/u2.apk" in found:
        return "installed"
    if any(w.startswith("/data/local/tmp/u2.")
           or w == "package:com.github.uiautomator2" for w in found):
        return "leftovers"
    return "none"


def install_u2_helper(serial):
    """Copy uiautomator2's script to the phone and try it once. Returns "" when
    it works, else what went wrong. Only ever called when the user asks."""
    try:
        import uiautomator2
        d = uiautomator2.connect(serial)
        d.info  # copies the script, starts it, asks it something
    except Exception as e:
        return str(e) or repr(e)
    try:
        d.stop_uiautomator()
    except Exception:
        pass
    return "" if u2_phone_state(serial) == "installed" else \
        "the script is not on the phone after copying it"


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
    except (OSError, subprocess.SubprocessError):
        return False
    return u2_phone_state(serial) == "none"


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
    """The show's hash from a link (the app's Share → Copy link, or the
    address of the series' page on pocketfm.com), or from a bare hash."""
    text = (url or "").strip()
    m = re.search(r"pocketfm\.com/show/([^?#\s]*)", text, re.I)
    if m:
        ids = re.findall(r"(?<![0-9a-z])[0-9a-f]{16,64}(?![0-9a-z])",
                         m.group(1).lower())
        return ids[-1] if ids else None
    return text.lower() if show_hash_valid(text.lower()) else None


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