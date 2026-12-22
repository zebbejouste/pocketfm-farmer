#!/usr/bin/env python3
"""Playback keeper: keep one series playing in PocketFM on an Android
phone over ADB, unattended.

What it does, every POLL_SECONDS:
  1. Make sure ADB is connected (USB preferred, Wi-Fi fallback, auto-reconnect).
  2. Wake the screen if it is off; close a system "isn't responding" dialog.
  3. Make sure the app is in the foreground.
  4. Make sure the app's media session is playing the target series.
  5. Make sure playback is really progressing (audio active or position moving),
     not just reporting PLAYING while frozen.
If something is wrong it takes the smallest fix first (media key -> on-screen
play button -> reopen the series) and backs off when fixes keep failing.

It only plays while the "keep_playing" option is on. While it is off, the keeper
leaves the phone alone and waits; switching the option works at any time.

It does no ad handling of any kind and does not interact with offer/unlock buttons.

Target series and device come from config.json (see farmer.py); every value can
be overridden by environment variables (ADB_SERIAL, ADB_WIFI, TARGET_MEDIA_REGEX,
TARGET_RESULT_REGEX, EXCLUDE_REGEX, SEARCH_QUERY, TARGET_DEEPLINK, SEARCH_XY,
PLAY_XY, MINI_XY, POLL_SECONDS, MAX_BACKOFF_SECONDS, KEEPER_LOG, KEEPER_STATUS).
Run `python3 keeper.py --probe` to print what it currently sees and exit.
"""
import base64
import json
import logging
import logging.handlers
import os
import re
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import config


def env(name, default=""):
    return os.environ.get(name, default)


def env_xy(name, default):
    raw = env(name, default)
    if not raw:
        return None
    x, y = raw.split(",")
    return int(x), int(y)


# ---------------------------------------------------------------- config
CFG = config.load()
SER = config.require_series(CFG)
DEV = config.device(CFG)

PKG = env("KEEPER_PKG", config.PKG)
USB_SERIAL = env("ADB_SERIAL", DEV["serial"])
WIFI_ADDR = env("ADB_WIFI", DEV["wifi"])

# Media-session description must match this to count as "the target series".
# Default: the configured series title (regex-escaped); env override is a raw regex.
TARGET_MEDIA_RE = re.compile(env("TARGET_MEDIA_REGEX", re.escape(SER["title"])), re.I)
# Search-result text must match this (and not EXCLUDE) to be tapped.
TARGET_RESULT_RE = re.compile(env("TARGET_RESULT_REGEX", env("TARGET_MEDIA_REGEX", re.escape(SER["title"]))), re.I)
# Optional regex for search results to skip (e.g. sequels/spin-offs of the series).
EXCLUDE_RE = re.compile(env("EXCLUDE_REGEX"), re.I) if env("EXCLUDE_REGEX") else None
SEARCH_QUERY = env("SEARCH_QUERY", SER["title"].replace(" ", ""))
# Deep link that opens the series page directly (from config.json).
TARGET_DEEPLINK = env("TARGET_DEEPLINK", SER["deeplink"])

# UI element patterns (matched against text, content-desc and resource-id).
SEARCH_BTN_RE = re.compile(env("SEARCH_BTN_REGEX", r"search"), re.I)
PLAY_BTN_RE = re.compile(env("PLAY_BTN_REGEX", r"^(play|resume|continue|watch)\b"), re.I)
MINI_PLAY_RE = re.compile(env("MINI_PLAY_REGEX", r"^play$|play.?pause|^resume$"), re.I)
MINI_PLAYER_BTN_RE = re.compile(r"player_mini|^mini player|^play button\.?$", re.I)

# Last-resort coordinates ("x,y"), used only if the element is not found in
# the UI dump. Screen layouts differ per phone, so these default to unset —
# set them via env only if you know your phone's coordinates.
SEARCH_XY = env_xy("SEARCH_XY", "")
PLAY_XY = env_xy("PLAY_XY", "")
MINI_XY = env_xy("MINI_XY", "")

POLL_SECONDS = int(env("POLL_SECONDS", "60"))
OPTION_POLL = 5  # s between looks at the keep_playing option
MAX_BACKOFF = int(env("MAX_BACKOFF_SECONDS", "600"))
STALL_TICKS_NUDGE = int(env("STALL_TICKS_NUDGE", "2"))
STALL_TICKS_REOPEN = int(env("STALL_TICKS_REOPEN", "4"))

os.makedirs(os.path.join(config.DATA_DIR, "logs"), exist_ok=True)
LOG_PATH = env("KEEPER_LOG", os.path.join(config.DATA_DIR, "logs", "keeper.log"))
STATUS_PATH = env("KEEPER_STATUS",
                  os.path.join(config.DATA_DIR, "logs", "keeper-status.json"))

ADBKB_IME = "com.android.adbkeyboard/.AdbIME"

KEY_BACK, KEY_ENTER, KEY_WAKE = 4, 66, 224
KEY_MOVE_END, KEY_DEL = 123, 67
KEY_MEDIA_PLAY, KEY_MEDIA_PAUSE = 126, 127

log = logging.getLogger("keeper")


def setup_logging():
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%m-%d %H:%M:%S")
    fh = logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=5_000_000, backupCount=3)
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(fh)
    log.addHandler(sh)


# ---------------------------------------------------------------- systemd
def sd_notify(msg):
    """Minimal sd_notify (no python-systemd dependency). No-op outside systemd."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(msg.encode())
    except OSError:
        pass


# ---------------------------------------------------------------- adb
class DeviceUnavailable(Exception):
    pass


class Adb:
    """ADB wrapper that only ever talks to the configured phone.

    USB is preferred; otherwise Wi-Fi, reconnecting it when it drops.
    Commands are never retried automatically: a retried `input` command is a
    common cause of doubled text/taps over a flaky Wi-Fi link.
    """

    def __init__(self, usb, wifi, auto=True):
        self.usb, self.wifi = usb, wifi
        self.auto = auto
        self._last_connect = 0.0

    def _devices(self):
        try:
            out = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=10).stdout
        except (subprocess.TimeoutExpired, OSError):
            return {}
        devs = {}
        for line in out.splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) == 2:
                devs[parts[0]] = parts[1]
        return devs

    def serial(self):
        devs = self._devices()
        if self.usb and devs.get(self.usb) == "device":
            return self.usb
        if self.wifi:
            if devs.get(self.wifi) == "device":
                return self.wifi
            if time.time() - self._last_connect > 20:
                self._last_connect = time.time()
                if self.wifi in devs:  # listed but offline/unauthorized: reset it
                    subprocess.run(["adb", "disconnect", self.wifi], capture_output=True, timeout=10)
                log.info("adb: connecting %s", self.wifi)
                try:
                    subprocess.run(["adb", "connect", self.wifi], capture_output=True, text=True, timeout=15)
                except subprocess.TimeoutExpired:
                    pass
                if self._devices().get(self.wifi) == "device":
                    return self.wifi
        if self.auto:
            # no usable configured serial: accept the single attached device
            attached = [s for s, st in devs.items() if st == "device"]
            if len(attached) == 1:
                return attached[0]
        raise DeviceUnavailable("phone not reachable over USB or Wi-Fi")

    def run(self, *args, timeout=30):
        cmd = ["adb", "-s", self.serial(), *args]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                               encoding="utf-8", errors="replace")
            return p.stdout
        except subprocess.TimeoutExpired:
            log.warning("adb timeout: %s", " ".join(args[:4]))
            return ""

    def sh(self, *args, timeout=30):
        return self.run("shell", *args, timeout=timeout)

    def key(self, *codes):
        self.sh("input", "keyevent", *map(str, codes))

    def tap(self, x, y):
        self.sh("input", "tap", str(int(x)), str(int(y)))


# ---------------------------------------------------------------- parsing (pure functions; tested offline)
@dataclass
class MediaState:
    state: int = -1            # 3 = PLAYING, 2 = PAUSED, 6 = BUFFERING ...
    position: int = -1         # ms, as last reported by the app
    description: str = ""
    active: bool = False


def parse_media_sessions(text, pkg):
    """Return the MediaState for pkg's session(s), preferring an active one."""
    sessions = []
    # Each session record contains "package=<pkg>" followed by its fields.
    chunks = re.split(r"(?=^\s*package=)", text, flags=re.M)
    for chunk in chunks:
        m = re.match(r"\s*package=(\S+)", chunk)
        if not m or m.group(1) != pkg:
            continue
        ms = MediaState()
        st = re.search(r"state=PlaybackState \{state=(?:[A-Z_]+\()?(\d+)", chunk)
        if st:
            ms.state = int(st.group(1))
        pos = re.search(r"PlaybackState \{[^}]*?position=(-?\d+)", chunk)
        if pos:
            ms.position = int(pos.group(1))
        desc = re.search(r"description=([^\n]*)", chunk)
        if desc:
            ms.description = desc.group(1).strip()
        ms.active = bool(re.search(r"\bactive=true", chunk))
        sessions.append(ms)
    if not sessions:
        return None
    sessions.sort(key=lambda s: (s.active, s.state == 3), reverse=True)
    return sessions[0]


def parse_audio_active(text, uid):
    """True if any audio player owned by uid is in state 'started'."""
    if uid is None:
        return None
    for m in re.finditer(r"u/pid:(\d+)/\d+[^\n]*?state:(\w+)", text):
        if int(m.group(1)) == uid and m.group(2) == "started":
            return True
    return False


def parse_top_package(text):
    m = re.search(r"(?:topResumedActivity|mResumedActivity)[=:]\s*ActivityRecord\{[^}]*? u\d+ ([\w.]+)/", text)
    return m.group(1) if m else None


def parse_anr(window_text):
    return bool(re.search(r"mCurrentFocus=Window\{[^}]*(Application Not Responding|isn't responding)", window_text))


def parse_uid(package_text):
    m = re.search(r"\b(?:userId|appId)=(\d+)", package_text)
    return int(m.group(1)) if m else None


@dataclass
class Node:
    attrs: dict = field(default_factory=dict)

    @property
    def center(self):
        b = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", self.attrs.get("bounds", ""))
        if not b:
            return None
        x1, y1, x2, y2 = map(int, b.groups())
        if x2 <= x1 or y2 <= y1:
            return None
        return (x1 + x2) // 2, (y1 + y2) // 2

    @property
    def label(self):
        return self.attrs.get("text") or self.attrs.get("content-desc") or ""

    def matches(self, rx):
        return any(rx.search(self.attrs.get(k, "") or "") for k in ("text", "content-desc", "resource-id"))


def parse_nodes(xml_text):
    end = xml_text.rfind("</hierarchy>")
    if end < 0:
        return []
    try:
        root = ET.fromstring(xml_text[xml_text.find("<"):end + len("</hierarchy>")])
    except ET.ParseError:
        return []
    return [Node(dict(n.attrib)) for n in root.iter("node")]


def find_node(nodes, rx, exclude=None, prefer_clickable=True):
    hits = [n for n in nodes if n.center and n.matches(rx) and not (exclude and n.matches(exclude))]
    if prefer_clickable:
        hits.sort(key=lambda n: n.attrs.get("clickable") != "true")
    return hits[0] if hits else None


# ---------------------------------------------------------------- device-level senses & actions
class Phone:
    def __init__(self, adb):
        self.adb = adb
        self._uid = None

    # senses
    def uid(self):
        if self._uid is None:
            self._uid = parse_uid(self.adb.sh("dumpsys", "package", PKG))
        return self._uid

    def top_package(self):
        return parse_top_package(self.adb.sh("dumpsys", "activity", "activities"))

    def window_dump(self):
        return self.adb.sh("dumpsys", "window")

    def media(self):
        return parse_media_sessions(self.adb.sh("dumpsys", "media_session"), PKG)

    def audio_active(self):
        return parse_audio_active(self.adb.sh("dumpsys", "audio"), self.uid())

    def awake(self):
        return "mWakefulness=Awake" in self.adb.sh("dumpsys", "power")

    def nodes(self):
        self.adb.sh("uiautomator", "dump", "/sdcard/keeper.xml", timeout=45)
        return parse_nodes(self.adb.run("exec-out", "cat", "/sdcard/keeper.xml", timeout=20))

    def wait_nodes(self, rx, timeout=20, exclude=None):
        """Poll UI dumps until a node matching rx appears (or timeout)."""
        deadline = time.time() + timeout
        while True:
            n = find_node(self.nodes(), rx, exclude)
            if n or time.time() > deadline:
                return n
            time.sleep(2)

    # actions
    def ensure_awake(self):
        if self.awake():
            return
        log.info("screen off: waking")
        self.adb.key(KEY_WAKE)
        time.sleep(2)
        win = self.window_dump()
        if re.search(r"(mShowingLockscreen|isKeyguardShowing|mKeyguardShowing)=true", win):
            self.adb.sh("input", "swipe",
                        *config.scaled(self.adb.sh, 540, 2000, 540, 600), "250")
            time.sleep(2)

    def close_anr(self):
        log.warning("app-not-responding dialog: closing app")
        n = find_node(self.nodes(), re.compile(r"android:id/aerr_close"))
        if n:
            self.adb.tap(*n.center)
        else:
            self.adb.key(KEY_BACK)
        time.sleep(3)
        self.adb.sh("am", "force-stop", PKG)

    def launch(self):
        log.info("launching %s", PKG)
        self.adb.sh("monkey", "-p", PKG, "-c", "android.intent.category.LAUNCHER", "1")
        # wait for the app to be on top instead of a fixed sleep
        for _ in range(15):
            time.sleep(2)
            if self.top_package() == PKG:
                time.sleep(3)  # let first screen render
                return True
        return False

    def type_text(self, text):
        """Enter text into the focused field.

        Uses ADBKeyBoard (base64 broadcast) when installed: no per-character
        injection, so no doubled/dropped characters. Falls back to one
        `input text` call (never retried) otherwise.
        """
        if "com.android.adbkeyboard" in self.adb.sh("pm", "list", "packages", "com.android.adbkeyboard"):
            prev = self.adb.sh("settings", "get", "secure", "default_input_method").strip()
            self.adb.sh("ime", "enable", ADBKB_IME)
            self.adb.sh("ime", "set", ADBKB_IME)
            time.sleep(1)
            self.adb.sh("am", "broadcast", "-a", "ADB_CLEAR_TEXT")
            b64 = base64.b64encode(text.encode()).decode()
            self.adb.sh("am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", b64)
            time.sleep(1)
            if prev and prev != "null" and prev != ADBKB_IME:
                self.adb.sh("ime", "set", prev)
        else:
            self.adb.key(KEY_MOVE_END, *([KEY_DEL] * 60))
            escaped = text.replace(" ", "%s")
            escaped = re.sub(r"([\\'\"`$&|;<>()])", r"\\\1", escaped)
            self.adb.sh("input", "text", escaped)
        # verify what landed in the field
        focused = [n for n in self.nodes() if n.attrs.get("focused") == "true" and n.attrs.get("text")]
        got = focused[0].attrs["text"] if focused else None
        if got is not None and got != text:
            log.warning("typed text mismatch: wanted %r got %r", text, got)
            return False
        return True

    def tap_node_or(self, rx, fallback_xy, what, exclude=None, timeout=15):
        n = self.wait_nodes(rx, timeout=timeout, exclude=exclude)
        if n:
            log.info("tap %s %r at %s", what, n.label, n.center)
            self.adb.tap(*n.center)
            return True
        if fallback_xy:
            log.warning("%s not found in UI; using fallback coordinates %s", what, fallback_xy)
            self.adb.tap(*fallback_xy)
            return True
        log.warning("%s not found in UI", what)
        return False


# ---------------------------------------------------------------- keeper logic
class Keeper:
    def __init__(self, phone):
        self.p = phone
        self.failures = 0
        self.stall_ticks = 0
        self.last_position = None
        self.last_ok = None
        self.last_desc = ""
        self.last_status = "starting"

    def is_target(self, ms):
        return bool(ms and TARGET_MEDIA_RE.search(ms.description))

    def playing_now(self):
        ms = self.p.media()
        return ms is not None and ms.state == 3 and self.is_target(ms)

    def open_target(self):
        """Get the target series playing from a cold app start."""
        log.info("opening target series")
        self.p.adb.sh("am", "force-stop", PKG)
        time.sleep(2)
        self.last_position = None

        if TARGET_DEEPLINK:
            log.info("opening via deep link")
            # Explicit component: the plain package can resolve to the launcher,
            # and https URLs otherwise open in a browser (no app-link verification).
            self.p.adb.sh("am", "start", "-W", "-a", "android.intent.action.VIEW",
                          "-d", TARGET_DEEPLINK, PKG + "/.app.mobile.ui.routing.RoutingActivity", timeout=40)
            time.sleep(5)
        else:
            if not self.p.launch():
                log.warning("app did not reach foreground after launch")
                return False
            if not SEARCH_QUERY:
                log.error("SEARCH_QUERY not set and no TARGET_DEEPLINK; cannot open series")
                return False
            if not self.p.tap_node_or(SEARCH_BTN_RE, SEARCH_XY, "search button"):
                return False
            time.sleep(2)
            self.p.type_text(SEARCH_QUERY)
            time.sleep(3)
            n = self.p.wait_nodes(TARGET_RESULT_RE, timeout=15, exclude=EXCLUDE_RE)
            if not n:
                log.warning("target series not found in search results")
                return False
            log.info("tap search result %r", n.label)
            self.p.adb.tap(*n.center)
            time.sleep(6)

        # never the mini-player's button: it plays whatever was on before
        self.p.tap_node_or(PLAY_BTN_RE, PLAY_XY, "play button",
                           exclude=MINI_PLAYER_BTN_RE)
        for _ in range(6):
            time.sleep(3)
            if self.playing_now():
                log.info("target series playing")
                return True
        return False

    def resume(self):
        log.info("resuming playback")
        # PocketFM's own button first: Android may hand the media key to
        # another app (YouTube, ...)
        self.p.tap_node_or(MINI_PLAY_RE, MINI_XY, "mini-player play", timeout=5)
        time.sleep(4)
        if self.playing_now():
            return True
        self.p.adb.key(KEY_MEDIA_PLAY)
        time.sleep(5)
        return self.playing_now()

    def tick(self):
        """One check-and-fix pass. Returns True if the series is playing afterwards."""
        self.p.ensure_awake()

        if parse_anr(self.p.window_dump()):
            self.p.close_anr()
            return self._done(self.open_target(), "recovered from ANR")

        top = self.p.top_package()
        if top != PKG:
            log.info("app not in foreground (top=%s)", top)
            self.p.launch()

        ms = self.p.media()
        if not self.is_target(ms):
            log.info("not playing target (session=%s)", ms.description if ms else None)
            return self._done(self.open_target(), "opened target")
        self.last_desc = ms.description

        if ms.state != 3:
            log.info("media state=%s", ms.state)
            if self.resume():
                return self._done(True, "resumed")
            return self._done(self.open_target(), "reopened after failed resume")

        # Reports PLAYING: confirm it is really progressing.
        audio = self.p.audio_active()
        prev, self.last_position = self.last_position, ms.position
        moved = prev is not None and ms.position != prev
        # audio is None when the app uid could not be read: then position is the only signal,
        # and on the first tick there is nothing to compare against yet.
        if audio or moved or (audio is None and prev is None):
            self.stall_ticks = 0
            return self._done(True, "playing")

        self.stall_ticks += 1
        log.warning("reports PLAYING but no audio and position unchanged (%d)", self.stall_ticks)
        if self.stall_ticks >= STALL_TICKS_REOPEN:
            self.stall_ticks = 0
            return self._done(self.open_target(), "reopened after stall")
        if self.stall_ticks >= STALL_TICKS_NUDGE:
            self.p.adb.key(KEY_MEDIA_PAUSE)
            time.sleep(2)
            self.p.adb.key(KEY_MEDIA_PLAY)
        return self._done(True, "possible stall")

    def go_idle(self):
        """The option is off: stop what is playing, once, then leave the
        phone alone."""
        if self.playing_now():
            log.info("pausing playback")
            self.p.adb.key(KEY_MEDIA_PAUSE)
        self.stall_ticks = 0
        self.last_position = None
        self._done(True, "waiting (keep playing is off)")

    def _done(self, ok, status):
        self.last_status = status if ok else f"failed: {status}"
        if ok:
            self.failures = 0
            self.last_ok = time.time()
        else:
            self.failures += 1
        self.write_status()
        return ok

    def write_status(self):
        data = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "status": self.last_status,
            "playing": self.last_desc,
            "consecutive_failures": self.failures,
            "last_ok": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.last_ok)) if self.last_ok else None,
        }
        tmp = STATUS_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, STATUS_PATH)

    def sleep_time(self):
        if self.failures == 0:
            return POLL_SECONDS
        return min(POLL_SECONDS * 2 ** (self.failures - 1), MAX_BACKOFF)


def probe(phone):
    """Print every signal the keeper uses, then exit. For setup and debugging."""
    ms = phone.media()
    nodes = phone.nodes()
    print(json.dumps({
        "serial": phone.adb.serial(),
        "awake": phone.awake(),
        "top_package": phone.top_package(),
        "anr": parse_anr(phone.window_dump()),
        "app_uid": phone.uid(),
        "media": ms.__dict__ if ms else None,
        "is_target": bool(ms and TARGET_MEDIA_RE.search(ms.description)),
        "audio_active": phone.audio_active(),
        "ui_nodes": len(nodes),
        "search_button": (find_node(nodes, SEARCH_BTN_RE) or Node()).label or None,
        "play_button": (find_node(nodes, PLAY_BTN_RE) or Node()).label or None,
        "mini_play": (find_node(nodes, MINI_PLAY_RE) or Node()).label or None,
    }, indent=2))


def main():
    setup_logging()
    phone = Phone(Adb(USB_SERIAL, WIFI_ADDR, auto=DEV["auto"]))
    if "--probe" in sys.argv:
        probe(phone)
        return
    keeper = Keeper(phone)
    log.info("=== playback keeper started (pkg=%s) ===", PKG)
    sd_notify("READY=1")
    idle = False
    while True:
        play = config.keep_playing()
        try:
            if play:
                if idle:
                    log.info("keep playing was switched on")
                idle = False
                keeper.tick()
            elif not idle:
                log.info("keep playing is off; waiting without playing")
                keeper.go_idle()
                idle = True
        except DeviceUnavailable as e:
            keeper._done(False, str(e))
            log.warning("%s", e)
        except Exception as e:  # keep running; systemd restarts us if we truly die
            keeper._done(False, f"error {e!r}")
            log.exception("tick error")
        sd_notify("WATCHDOG=1")
        wake_at = time.time() + (OPTION_POLL if idle else keeper.sleep_time())
        while time.time() < wake_at and config.keep_playing() == play:
            time.sleep(min(OPTION_POLL, max(0, wake_at - time.time())))


if __name__ == "__main__":
    main()
