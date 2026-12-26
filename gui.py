#!/usr/bin/env python3
"""gui.py — tkinter frontend for PocketFMFarmer (Windows, Linux and Mac).

The GUI *is* the supervisor: Start spawns the adwatch worker; when it exits
cleanly (offers dry) a keeper window runs, which plays the series if the
keep_playing option is on and otherwise waits; then farming resumes —
the same cycle supervisor.sh runs on Linux/mac, in-process here.

All adb/subprocess work happens in worker threads; widget updates are
marshalled back to the Tk main thread through a queue.
"""
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont, messagebox, simpledialog, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import config
from version import VERSION

PKG = config.PKG
ROUTING_ACT = config.ROUTING_ACT
KEEPER_WINDOW = int(os.environ.get("KEEPER_WINDOW", "2700"))

CACHE_DIR = os.path.join(config.DATA_DIR, ".cache")
LOGS_DIR = os.path.join(config.DATA_DIR, "logs")
STATE_PATH = os.path.join(config.DATA_DIR, "state.json")


def ui_font(size, weight="normal"):
    """The system's normal font in another size. Linux does not take
    "TkDefaultFont" as a family name, so its real family is looked up."""
    if sys.platform == "darwin":
        size = -round(size * 4 / 3)  # pixels: points differ between Tk versions
    return (tkfont.nametofont("TkDefaultFont").actual("family"), size, weight)


# ------------------------------------------------------------------ adb helpers

def _adb(serial, *args, timeout=30):
    cmd = ["adb"] + (["-s", serial] if serial else []) + list(args)
    return subprocess.run(cmd, capture_output=True, text=True,
                          errors="ignore", timeout=timeout)


def _dump(serial, tag="gui-ui"):
    """uiautomator dump -> XML string ('' on failure)."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    remote = "/sdcard/%s.xml" % tag
    local = os.path.join(CACHE_DIR, "%s.xml" % tag)
    try:
        # a dump that fails must not leave the previous screen to be read
        _adb(serial, "shell", "rm", "-f", remote, timeout=15)
        if os.path.exists(local):
            os.remove(local)
        _adb(serial, "shell", "uiautomator", "dump", remote, timeout=45)
        _adb(serial, "pull", remote, local, timeout=30)
        with open(local, encoding="utf-8", errors="ignore") as f:
            return f.read()
    except (OSError, subprocess.SubprocessError):
        return ""


def open_deeplink(serial, url):
    try:
        _adb(serial, "shell", "am", "start", "-W", "-a",
             "android.intent.action.VIEW", "-d", url, ROUTING_ACT, timeout=40)
    except (OSError, subprocess.SubprocessError):
        pass
    time.sleep(8)


def pocketfm_installed(serial):
    try:
        r = _adb(serial, "shell", "pm", "list", "packages", PKG, timeout=20)
        return ("package:" + PKG) in (r.stdout or "")
    except (OSError, subprocess.SubprocessError):
        return False


def device_tuning(serial):
    """Keep the screen awake while charging; raise the sleep timeout.
    Best effort: some ROMs hide these settings."""
    for args in (["settings", "put", "global", "stay_on_while_plugged_in", "3"],
                 ["settings", "put", "system", "screen_off_timeout", "1800000"]):
        try:
            _adb(serial, "shell", *args, timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass


def worker_cmd(name, *args):
    """Command list that runs one of the tool's workers."""
    args = [str(a) for a in args]
    if config.FROZEN:
        return [sys.executable, "--worker", name] + args
    return ([sys.executable, os.path.join(HERE, "pocketfm_farmer.py"),
             "--worker", name] + args)


def _spawn(cmd):
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return subprocess.Popen(cmd, **kw)


def root_granted(serial):
    """Ask the phone for su. The first time, its root app shows a prompt."""
    try:
        r = _adb(serial, "shell", "su", "-c", "id", timeout=40)
        return "uid=0" in (r.stdout or "")
    except (OSError, subprocess.SubprocessError):
        return False


def cache_shows(serial, out_path, timeout=300):
    """-> list of show entries from the phone's PocketFM cache, or None."""
    cmd = config.python_cmd("edge_scan", "--list-json", out_path)
    if serial:
        cmd += ["--serial", serial]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           errors="ignore", timeout=timeout)
        if r.returncode != 0:
            return None
        with open(out_path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def set_wall(serial, show_hash, timeout=300):
    """(season, episode) of the last servable episode, or None."""
    out = os.path.join(CACHE_DIR, "wall.json")
    os.makedirs(CACHE_DIR, exist_ok=True)
    cmd = config.python_cmd("edge_scan", "--show", show_hash, "--json", out)
    if serial:
        cmd += ["--serial", serial]
    try:
        subprocess.run(cmd, capture_output=True, text=True,
                       errors="ignore", timeout=timeout)
        with open(out, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if d.get("boundary_found"):
        return config.edge_episode(d.get("last_servable"))
    return None


# ------------------------------------------------------- series title guessing
# (same heuristic as farmer.py: topmost plain-text node in the upper 60%
#  of the screen that is not a known UI label)

_NODE_RE = re.compile(r"<node[^>]*>")
_BOUNDS_RE = re.compile(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"')
_TITLE_SKIP_RE = re.compile(
    r"^(?:resume|continue|episode|season|listen|follow|download|review|watch|"
    r"unlock|play|pause|home|search|library|profile|more|see all|chapter|"
    r"sign ?in|log ?in|upgrade|subscribe|install|open|free|premium|ad-?free|"
    r"novel|audiobook|podcast|stor(?:y|ies)|complete|previous|all)\b", re.I)


def _ui_texts(xml):
    out = []
    for m in _NODE_RE.finditer(xml):
        tag = m.group(0)
        tm = re.search(r'text="([^"]+)"', tag)
        if not tm or not tm.group(1).strip():
            continue
        b = _BOUNDS_RE.search(tag)
        if not b:
            continue
        x1, y1, x2, y2 = map(int, b.groups())
        out.append((tm.group(1), (x1 + x2) // 2, (y1 + y2) // 2))
    return out


def _title_ok(t):
    t = t.strip()
    if not (3 <= len(t) <= 60) or not re.search(r"[A-Za-z]", t):
        return False
    if re.match(r"^(?:S\d+\s*)?E\d+\b", t) or re.match(r"^\d{1,2}:\d{2}$", t):
        return False
    return not _TITLE_SKIP_RE.match(t)


def guess_title(xml):
    if not xml:
        return ""
    # The page's own header first (further down there can be the author,
    # reviews, ...)
    title = config.page_title(xml)
    if _title_ok(title):
        return title
    if not re.search(r'text="(Episodes|Season \d+|[^"]*\bEPISODES)"', xml):
        return ""  # not a series page, e.g. an ad
    dims = re.search(r'bounds="\[0,0\]\[(\d+),(\d+)\]"', xml)
    sh_ = int(dims.group(2)) if dims else 2340
    cands = sorted((cy, text.strip()) for text, _cx, cy in _ui_texts(xml)
                   if cy < sh_ * 0.6 and _title_ok(text))
    return cands[0][1] if cands else ""


# ---------------------------------------------------- right-click edit menu

def _edit_menu(event):
    """Cut / Copy / Paste / Select all at the mouse, for any text box."""
    w = event.widget
    editable = str(w.cget("state")) not in ("disabled", "readonly")
    w.focus_set()
    menu = tk.Menu(w, tearoff=0)
    for label, action, changes in (("Cut", "<<Cut>>", True),
                                   ("Copy", "<<Copy>>", False),
                                   ("Paste", "<<Paste>>", True),
                                   ("Select all", "<<SelectAll>>", False)):
        if label == "Select all":
            menu.add_separator()
        menu.add_command(
            label=label,
            command=lambda a=action: w.event_generate(a),
            state="normal" if editable or not changes else "disabled")
    try:
        menu.tk_popup(event.x_root, event.y_root)
    finally:
        menu.grab_release()
    return "break"


def enable_edit_menu(root):
    """Tk has no right-click menu of its own. Bound per widget class, so the
    pop-up dialogs' text boxes get it too."""
    # Macs call the right button 2 up to Tk 8.6, and 3 from Tk 9
    buttons = ["<Button-3>"]
    if sys.platform == "darwin":
        buttons += ["<Button-2>", "<Control-Button-1>"]
    for cls in ("TEntry", "Entry", "Text"):
        for button in buttons:
            root.bind_class(cls, button, _edit_menu)


# ------------------------------------------------------- hover descriptions

class Tooltip:
    """A short description that pops up while the mouse rests on a widget."""

    def __init__(self, widget, text):
        self.widget, self.text = widget, text
        self.tip = self.job = None
        widget.bind("<Enter>", self._enter, add="+")
        for event in ("<Leave>", "<ButtonPress>", "<Destroy>"):
            widget.bind(event, self._hide, add="+")

    def _enter(self, _event=None):
        self._hide()
        self.job = self.widget.after(400, self._show)

    def _show(self):
        self.job = None
        w = self.widget
        self.tip = tip = tk.Toplevel(w)
        tip.withdraw()
        tip.overrideredirect(True)
        tk.Label(tip, text=self.text, justify="left", wraplength=340,
                 background="#ffffe1", foreground="#000", relief="solid",
                 borderwidth=1, padx=8, pady=5).pack()
        tip.update_idletasks()
        # keep it inside the window's width, also on a second monitor
        top = w.winfo_toplevel()
        right = top.winfo_rootx() + top.winfo_width() - tip.winfo_reqwidth()
        x = max(top.winfo_rootx(), min(w.winfo_rootx(), right))
        y = w.winfo_rooty() + w.winfo_height() + 4
        tip.geometry("+%d+%d" % (x, y))
        tip.deiconify()
        tip.lift()

    def _hide(self, _event=None):
        if self.job:
            self.widget.after_cancel(self.job)
        if self.tip:
            self.tip.destroy()
        self.tip = self.job = None


# ------------------------------------------------------- how to connect

GUIDE_INTRO = (
    "The program controls the phone through adb, Google's own tool for "
    "controlling an Android phone from a computer. It is already set "
    "up here. You only have to allow it on the phone, once.")

# "# " starts a heading; the other lines are shown as they are
GUIDE_USB = """\
# 1. Turn on USB debugging on the phone
Open Settings → About phone. On a Samsung, also open Software information.
Tap Build number 7 times, until it says you are a developer.
Go back to Settings and open Developer options. It is at the very bottom, \
or under System. You can also search Settings for "developer".
Turn on USB debugging.

# 2. Plug the phone into the computer
Use a cable that carries data. Some cheap cables only charge.

# 3. Tap Allow on the phone
The phone asks "Allow USB debugging?". Unlock it if you don't see the \
question. Tick "Always allow from this computer", then tap Allow.

# 4. Press Connect
When the line at the top of this guide says "Connected", press Connect in \
the main window, under 1 · Phone. That saves the phone.

Leave the cable in while farming. It also keeps the phone charged.
"""

GUIDE_WIFI_INTRO = (
    "Wi-Fi has to be set up on the phone first. Put the phone and the "
    "computer on the same Wi-Fi, then choose how:")

GUIDE_WIFI_CABLE_1 = """\
# 1. Plug the phone in with a cable, just this once
Never connected it before? Do steps 1 to 3 of the USB cable tab first.
"""

GUIDE_WIFI_CABLE_2 = """\
# 2. Switch it to Wi-Fi
Press the button. If the phone asks, tap Allow.
"""

GUIDE_WIFI_CABLE_3 = """\
# 3. Unplug the cable
Wait until it says Done below.

After the phone restarts, do these steps again.
"""

GUIDE_WIFI_PAIR_1 = """\
# 1. Turn on Wireless debugging on the phone
Open Settings → Developer options → Wireless debugging. Turn it on, then \
tap its name to open it. No Developer options yet? The USB cable tab shows \
how to get them.
"""

GUIDE_WIFI_PAIR_2 = """\
# 2. Pair, the first time only
On the phone, tap "Pair device with pairing code". Leave that box open, type \
the address and code it shows here, and press Pair.
"""

GUIDE_WIFI_PAIR_3 = """\
# 3. Connect
Close that box. The Wireless debugging screen shows its own "IP address & \
Port". The number after the colon is not the one from step 2. Type it here \
and press Connect.
"""

GUIDE_WIFI_PAIR_NEXT = """\
After the phone restarts, that number changes. Turn Wireless debugging on \
again and repeat step 3.
"""

GUIDE_WIFI_NOTE = (
    "Use Wi-Fi only on a network you trust, such as at home. Keep the phone "
    "on a charger: its screen has to stay on.")

GUIDE_HELP = """\
# The computer doesn't see the phone
Try another cable and another USB port.
Swipe down on the phone, tap the USB notification and choose File transfer.
Check that USB debugging is still on.

# USB debugging can't be turned on (Samsung)
Auto Blocker may be blocking it. It is in Settings → Security and privacy → \
Auto Blocker. It protects the phone, so turn it back on when you stop farming.

# "Allow USB debugging?" never appears
Unlock the phone, unplug the cable and plug it back in.
Still nothing? In Developer options tap Revoke USB debugging authorizations, \
then plug it in again.

# Wi-Fi doesn't connect
Check that both are on the same Wi-Fi. A guest network often keeps devices \
apart, and a VPN on the phone or computer can get in the way.
After the phone restarts, set up Wi-Fi again.

# When you are done farming for good
Turn off USB debugging and Wireless debugging in Developer options.
"""

ADDRESS_RE = r"[^:\s]+:\d+"


def is_wifi(serial):
    """Whether adb reaches this phone over Wi-Fi rather than by cable."""
    return ":" in serial or "._adb" in serial


def phone_wifi_ip(serial):
    """The phone's own address on the Wi-Fi, or None."""
    try:
        r = _adb(serial, "shell", "ip", "-4", "-o", "addr", "show", "wlan0",
                 timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"\binet (\d+\.\d+\.\d+\.\d+)", r.stdout or "")
    return m.group(1) if m else None


# What each option turns on, for its tooltip and messages
U2_FEATURES = (
    "· Screen reads in a fraction of a second instead of several seconds, "
    "and direct taps\n"
    "· Looking for close buttons inside an ad's web page too\n"
    "· The 'Last unlocked' shortcut on phones of every screen size")
ROOT_FEATURES = (
    "· Read phone list: adds the series you have opened in the PocketFM app\n"
    "· Choosing a series: finds right away where your unlocked episodes end\n"
    "· While farming: checks that again every 15 minutes, so it looks for "
    "the next episode in the right place")


# ------------------------------------------------------------------ the app

class App:
    def __init__(self, root):
        self.root = root
        root.title("PocketFM Farmer " + VERSION)
        if sys.platform.startswith("linux"):
            ttk.Style(root).theme_use("clam")  # Tk's default there is dated
            for name in ("TkDefaultFont", "TkTextFont", "TkFixedFont"):
                tkfont.nametofont(name).configure(size=9)  # as on Windows
        root.geometry("880x760")
        self._min_height = 640
        root.minsize(720, 640)

        self.q = queue.Queue()
        self.stop = threading.Event()
        self.proc = None
        self.proc_lock = threading.Lock()
        self.sup_thread = None
        self.shows = []
        self._show_map = {}
        self._tail_offsets = {}

        self._build_ui()
        # Linux fonts can be wider and taller than those on Windows
        root.update_idletasks()
        # Never taller than the screen (less its title bar and taskbar), nor
        # so low that a few lines of the activity log don't fit
        room = root.winfo_screenheight() - 90
        self._min_height = min(room, max(
            560, root.winfo_reqheight() - self.txt.winfo_reqheight() + 60))
        root.minsize(720, self._min_height)
        root.geometry("%dx%d" % (max(880, root.winfo_reqwidth()),
                                 min(room, max(760, root.winfo_reqheight()))))
        enable_edit_menu(root)
        self._load_config_into_ui()
        root.after(150, self._drain)
        root.after(2000, self._poll_state)
        root.after(2500, self._tail_logs)
        self.guide = None  # the "How to connect" window
        self._u2_checking = False
        self._u2_found = None
        self._u2_busy = False  # installing
        root.after(500, self._poll_u2)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._thread(self._refresh_devices)

    # ---- UI construction

    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}

        # status bar
        bar = ttk.Frame(self.root)
        bar.pack(fill="x", **pad)
        self.var_state = tk.StringVar(value="STOPPED")
        self.var_phone = tk.StringVar(value="phone: —")
        self.var_series = tk.StringVar(value="series: not set")
        self.var_wall = tk.StringVar(value="wall: ?")
        self.var_chains = tk.StringVar(value="chains: 0")
        self.var_unlocked = tk.StringVar(value="unlocked: 0")
        self.var_unlock = tk.StringVar(value="last unlock: —")
        self._min_width = 720
        lb = ttk.Label(bar, textvariable=self.var_state,
                       font=ui_font(12, "bold"))
        lb.pack(side="left")
        Tooltip(lb, "What the farmer is doing.\n\n"
                "STOPPED: not farming.\n"
                "NAVIGATING: looking for the ad button.\n"
                "CHAIN: watching a round of ads.\n"
                "PLAYING: playing the series between rounds.\n"
                "WAITING: no ads available right now; it starts again by "
                "itself.\n"
                "ALL UNLOCKED: every episode that is out is unlocked. It "
                "looks for new ones every 30 minutes.\n"
                "NO PHONE: the phone is disconnected. Farming goes on by "
                "itself once it is back.\n"
                "LOCKED: the phone wants its PIN, pattern or password. Unlock "
                "it, and farming goes on.")
        for var, caption, about in (
                (self.var_phone, "the phone in use",
                 "The phone the farmer controls, shown by its serial number "
                 "or Wi-Fi address. Choose it in step 1."),
                (self.var_series, "being farmed",
                 "The PocketFM series whose episodes are being unlocked. "
                 "Choose it in step 2."),
                (self.var_wall, "last unlocked episode",
                 "The last episode you have unlocked. Episodes after it are "
                 "still locked, and the button for watching ads is right "
                 "below it. '?' means the farmer has not found it yet. After "
                 "an unlock it shows PocketFM's own number, such as E678, "
                 "which counts through all seasons."),
                (self.var_chains, "ad rounds started",
                 "How many rounds of ads the farmer has started for this "
                 "series. PocketFM asks for several ads in a row (12, for "
                 "example) before it unlocks the next episodes. A round that "
                 "was interrupted and started again counts twice."),
                (self.var_unlocked, "episodes so far",
                 "How many episodes of this series have been unlocked while "
                 "farming. It counts what PocketFM reports after each round "
                 "of ads, usually 3 at a time. Episodes you unlocked "
                 "yourself while the farmer was stopped are not included."),
                (self.var_unlock, "newest unlock",
                 "When the farmer last saw new episodes unlock. '—' means it "
                 "has not seen an unlock for this series yet.")):
            cell = ttk.Frame(bar)
            cell.pack(side="left", padx=10)
            for lb in (ttk.Label(cell, textvariable=var),
                       ttk.Label(cell, text=caption, foreground="#777",
                                 font=ui_font(8))):
                lb.pack(anchor="w")
                Tooltip(lb, about)

        # 1 — phone
        f_phone = ttk.LabelFrame(self.root, text="1 · Phone")
        f_phone.pack(fill="x", **pad)
        row = ttk.Frame(f_phone)
        row.pack(fill="x", padx=6, pady=4)
        ttk.Label(row, text="device:").pack(side="left")
        self.dev_cb = ttk.Combobox(row, width=28, state="readonly")
        self.dev_cb.pack(side="left", padx=6)
        ttk.Button(row, text="Refresh", width=8,
                   command=self._btn_refresh_devices).pack(side="left", padx=2)
        ttk.Button(row, text="Connect",
                   command=self._btn_connect).pack(side="left", padx=6)
        row2 = ttk.Frame(f_phone)
        row2.pack(fill="x", padx=6, pady=(0, 6))
        b = ttk.Button(row2, text="Set up USB cable ...",
                       command=lambda: self._btn_guide(0))
        b.pack(side="left")
        Tooltip(b, "Shows every step for connecting the phone by cable. "
                "This is the easiest way.")
        b = ttk.Button(row2, text="Set up Wi-Fi ...",
                       command=lambda: self._btn_guide(1))
        b.pack(side="left", padx=6)
        Tooltip(b, "Walks you through connecting without a cable. The phone "
                "has to be set up for it first, which takes a few steps.")
        self.var_wifi = tk.StringVar(value="")
        ttk.Label(row2, textvariable=self.var_wifi).pack(side="left", padx=2)

        # 2 — series
        f_series = ttk.LabelFrame(self.root, text="2 · Series to farm")
        f_series.pack(fill="x", **pad)
        # The main way: paste the series' link
        row3 = ttk.Frame(f_series)
        row3.pack(fill="x", padx=6, pady=(4, 0))
        ttk.Label(row3, text="Series link:", width=13).pack(side="left")
        self.url_entry = ttk.Entry(row3, width=47)
        self.url_entry.pack(side="left")
        ttk.Button(row3, text="Use link",
                   command=self._btn_use_url).pack(side="left", padx=6)
        ttk.Label(f_series,
                  text=("Get it in the PocketFM app (series page → Share → "
                        "Copy link), or copy the series' address from "
                        "pocketfm.com.")
                  ).pack(anchor="w", padx=(86, 8), pady=(2, 6))
        # The series already added, and the phone list for rooted phones
        row4 = ttk.Frame(f_series)
        row4.pack(fill="x", padx=6)
        ttk.Label(row4, text="Your series:", width=13).pack(side="left")
        self.show_cb = ttk.Combobox(row4, width=44, state="readonly")
        self.show_cb.pack(side="left")
        Tooltip(self.show_cb, "Every series you have added, newest first. To "
                "switch, pick one and press 'Use selected'.")
        ttk.Button(row4, text="Use selected",
                   command=self._btn_use_show).pack(side="left", padx=6)
        self.bt_read_shows = ttk.Button(row4, text="Read phone list",
                                        command=self._btn_read_shows)
        self.bt_read_shows.pack(side="left")
        self.var_root_hint = tk.StringVar(value="")
        lb = ttk.Label(f_series, textvariable=self.var_root_hint)
        lb.pack(anchor="w", padx=(86, 8), pady=(2, 6))
        for w in (self.bt_read_shows, lb):
            Tooltip(w, "Adds the series you have opened in the PocketFM app "
                    "to the list. Rooted phones only: tick 'Use root' under "
                    "Options first.\n\nNo root? Paste the series' link "
                    "above instead.")

        # 3 — farm
        f_run = ttk.LabelFrame(self.root, text="3 · Farm")
        f_run.pack(fill="x", **pad)
        ttk.Label(
            f_run, justify="left", wraplength=680,
            text="Tip, to start faster: in the PocketFM app, open your series "
                 "and scroll to the blue \u201cUnlock \u2026 episodes\u201d banner "
                 "just below your last unlocked episode. Leave it on screen and "
                 "press Start farming: the farmer taps it right away. Otherwise "
                 "it scrolls to find the banner, which can take a long time when "
                 "many episodes are unlocked.").pack(anchor="w", padx=10, pady=(6, 0))
        row5 = ttk.Frame(f_run)
        row5.pack(fill="x", padx=6, pady=6)
        self.btn_start = ttk.Button(row5, text="▶  Start farming",
                                    command=self._btn_start)
        self.btn_start.pack(side="left", padx=4)
        self.btn_stop = ttk.Button(row5, text="■  Stop",
                                   command=self._btn_stop, state="disabled")
        self.btn_stop.pack(side="left", padx=4)
        ttk.Label(row5, text="Leave this window open while farming. "
                  "PocketFM's daily ad cap is handled automatically."
                  ).pack(side="left", padx=12)

        # optional features, all off by default
        f_opt = ttk.LabelFrame(self.root, text="Options")
        f_opt.pack(fill="x", **pad)
        self.var_u2 = tk.BooleanVar(value=False)
        self.var_root = tk.BooleanVar(value=False)
        self.var_keep = tk.BooleanVar(value=False)
        cb = ttk.Checkbutton(
            f_opt, variable=self.var_keep, command=self._toggle_keep,
            text="Keep playing episodes when the ads run out — "
                 "unlocks the free chapters while you wait")
        cb.pack(anchor="w", padx=8, pady=(4, 0))
        Tooltip(cb, "When you reach the daily ad limit, or no ads are "
                "available, the farmer plays your series until it can watch "
                "ads again.\n\n" + config.KEEP_PLAYING_WHY + "\n\nYour place "
                "in the series moves on while it plays.\n\nWithout it, the "
                "farmer waits without playing. Farming starts again by itself "
                "either way. You can tick or untick this while farming.")
        cb = ttk.Checkbutton(
            f_opt, variable=self.var_u2, command=self._toggle_u2,
            text="Faster control — reads and taps the screen faster, and "
                 "finds more ad close buttons (uiautomator2 script)")
        cb.pack(anchor="w", padx=8, pady=(4, 0))
        Tooltip(cb, "Uses the uiautomator2 script on the phone: one file of "
                "about 4 MB, not an app, and no root needed. It turns on:\n"
                + U2_FEATURES + "\n\nWithout it, farming still works, with "
                "the slower normal control. If it stops working while "
                "farming, it is tried again every 10 minutes.")
        row7 = ttk.Frame(f_opt)
        row7.pack(fill="x", padx=(28, 8), pady=(0, 4))
        self.btn_install_u2 = ttk.Button(
            row7, text="Install uiautomator2 script ...",
            command=self._btn_install_u2, state="disabled")
        self.btn_install_u2.pack(side="left")
        self.btn_remove_u2 = ttk.Button(
            row7, text="Remove uiautomator2 from phone",
            command=self._btn_remove_u2, state="disabled")
        self.btn_remove_u2.pack(side="left", padx=6)
        self.var_u2_phone = tk.StringVar(value="checking the phone ...")
        ttk.Label(row7, textvariable=self.var_u2_phone,
                  foreground="#666").pack(side="left", padx=4)
        cb = ttk.Checkbutton(
            f_opt, variable=self.var_root, command=self._toggle_root,
            text="Use root — rooted phones only; reads PocketFM's saved lists "
                 "to add series and find your last unlocked episode")
        cb.pack(anchor="w", padx=8, pady=(0, 6))
        Tooltip(cb, "Reads PocketFM's saved lists on a rooted phone. It only "
                "reads, and never changes anything in PocketFM. It turns on:\n"
                + ROOT_FEATURES + "\n\nWithout it, farming still works: it "
                "finds your last unlocked episode on screen instead.")

        # log + buttons. The buttons come first: in a low window, what is
        # packed last loses its space, and that should be the log.
        row6 = ttk.Frame(self.root)
        row6.pack(side="bottom", fill="x", padx=8, pady=(0, 8))
        f_log = ttk.LabelFrame(self.root, text="Activity")
        f_log.pack(fill="both", expand=True, **pad)
        self.txt = tk.Text(f_log, height=8, state="disabled", wrap="none")
        sb = ttk.Scrollbar(f_log, command=self.txt.yview)
        self.txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.txt.pack(side="left", fill="both", expand=True, padx=(6, 0),
                      pady=6)
        ttk.Button(row6, text="Check health",
                   command=self._btn_doctor).pack(side="left", padx=2)
        ttk.Button(row6, text="Open logs folder",
                   command=self._btn_open_logs).pack(side="left", padx=6)
        btn_reset = ttk.Button(row6, text="Reset ...",
                               command=self._btn_reset)
        btn_reset.pack(side="right", padx=2)
        Tooltip(btn_reset, "Start over, for example with another PocketFM "
                "account. Forgets your series and progress; asks first.")

    def _load_config_into_ui(self):
        cfg = config.load()
        d = config.device(cfg)
        self._show_wifi_hint(d["wifi"])
        self.var_u2.set(config.option(cfg, "uiautomator2"))
        self.var_root.set(config.option(cfg, "root"))
        self._show_root_needed()
        self.var_keep.set(config.option(cfg, "keep_playing"))
        s = config.series(cfg)
        if s["title"]:
            self._show_title(s["title"])
        self._refresh_show_list()
        serial = config.pick_serial(cfg)
        if serial:
            self.var_phone.set("phone: " + serial)

    def _show_wifi_hint(self, saved):
        self.var_wifi.set(
            "Saved Wi-Fi phone: %s. Press Connect to use it again." % saved
            if saved else "First time? Pick one and follow the steps.")

    # ---- queue plumbing (thread -> Tk main thread)

    def _thread(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    def _log(self, msg):
        self.q.put(("log", msg))

    def _drain(self):
        try:
            while True:
                kind, *rest = self.q.get_nowait()
                if kind == "log":
                    self._append_log(rest[0])
                elif kind == "state":
                    self.var_state.set(rest[0])
                    self._append_log("— " + rest[0] + " —")
                    self._update_run_buttons()
                    self._check_u2()
                elif kind == "devices":
                    self._fill_devices(rest[0])
                    self._check_u2()
                elif kind == "guide_devices":
                    self._show_guide_status(rest[0])
                elif kind == "phone_saved":
                    self.var_phone.set("phone: " + rest[0])
                    self._show_wifi_hint(
                        config.device(config.load())["wifi"])
                elif kind == "paired":
                    # the same phone, so only the number is still missing
                    if self.guide and not self.guide_wifi.get().strip():
                        self.guide_wifi.insert(0, rest[0] + ":")
                elif kind == "guide_note":
                    self._log(rest[0])
                    if self.guide:
                        self.var_guide_note.set(rest[0])
                elif kind == "u2_phone":
                    self._show_u2_phone(rest[0])
                elif kind == "u2_installed":
                    self._u2_install_done(rest[0])
                elif kind == "shows":
                    self._fill_shows(rest[0])
                elif kind == "series_saved":
                    self._series_saved(rest[0])
                elif kind == "confirm_series":
                    self._ask_confirm_series(*rest)
                elif kind == "info":
                    messagebox.showinfo(rest[0], rest[1], parent=self.root)
                elif kind == "warn":
                    messagebox.showwarning(rest[0], rest[1], parent=self.root)
                elif kind == "err":
                    messagebox.showerror(rest[0], rest[1], parent=self.root)
        except queue.Empty:
            pass
        self.root.after(150, self._drain)

    def _append_log(self, line):
        self.txt.configure(state="normal")
        self.txt.insert("end", line.rstrip() + "\n")
        # keep the widget bounded
        if int(self.txt.index("end-1c").split(".")[0]) > 4000:
            self.txt.delete("1.0", "1000.0")
        self.txt.see("end")
        self.txt.configure(state="disabled")

    def _event(self, msg):
        self._append_log("[%s] %s" % (time.strftime("%H:%M:%S"), msg))

    def _update_run_buttons(self):
        running = self.var_state.get() != "STOPPED"
        self.btn_start.configure(state="disabled" if running else "normal")
        self.btn_stop.configure(state="normal" if running else "disabled")

    def _show_title(self, title):
        """The series in the top row, short enough to leave room there."""
        self.var_series.set("series: " + (
            title if len(title) <= 24 else title[:23].rstrip() + "…"))

    def _fit_width(self):
        """The window can't be narrower than what it shows. The top row grows
        while farming, so this is checked again and again."""
        need = min(self.root.winfo_reqwidth(), self.root.winfo_screenwidth())
        if need > self._min_width:
            self._min_width = need
            self.root.minsize(need, self._min_height)
            if self.root.winfo_width() < need:
                self.root.geometry("%dx%d" % (need, self.root.winfo_height()))

    # ---- status polling

    def _poll_state(self):
        try:
            with open(STATE_PATH, encoding="utf-8") as f:
                d = json.load(f)
            self.var_wall.set("wall: " + config.wall_label(d))
            self.var_chains.set("chains: %s" % d.get("chains", 0))
            self.var_unlocked.set(f"unlocked: {d.get('unlocked') or 0:,}")
            at = time.localtime(d.get("unlocked_at") or 0)
            if d.get("unlocked_at"):
                today = at[:3] == time.localtime()[:3]
                self.var_unlock.set("last unlock: " + time.strftime(
                    "%H:%M:%S" if today else "%b %d %H:%M", at))
            inner = ("NO PHONE" if d.get("phone_lost") else
                     "LOCKED" if d.get("phone_locked") else
                     "ALL UNLOCKED" if d.get("caught_up") and
                     d.get("state") != "CHAIN" else d.get("state"))
            cur = self.var_state.get()
            if inner and cur.startswith("FARMING"):
                self.var_state.set("FARMING · " + inner)
        except (OSError, ValueError):
            pass
        self.root.update_idletasks()
        self._fit_width()
        self.root.after(2000, self._poll_state)

    def _tail_logs(self):
        for name in ("adwatch.log", "keeper.log"):
            path = os.path.join(LOGS_DIR, name)
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            pos = self._tail_offsets.get(path, 0)
            if size < pos:  # rotated or truncated
                pos = 0
            if size == pos:
                continue
            try:
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
            except OSError:
                continue
            self._tail_offsets[path] = pos
            lines = chunk.strip("\n").split("\n")
            # only show the tail on first sight of a log
            if pos == size and len(lines) > 60 and \
                    self._tail_offsets.get("init-" + name) is not True:
                self._tail_offsets["init-" + name] = True
                lines = lines[-60:]
            for ln in lines:
                self._append_log(ln)
        self.root.after(2500, self._tail_logs)

    # ---- phone panel

    def _refresh_devices(self):
        try:
            devs = config.adb_devices()
        except Exception:
            devs = {}
        self.q.put(("devices", devs))

    def _btn_refresh_devices(self):
        self._thread(self._refresh_devices)

    def _fill_devices(self, devs):
        self.dev_cb["values"] = ["%s  [%s]" % (s, st) for s, st in devs.items()]
        if devs:
            usable = [s for s, st in devs.items() if st == "device"]
            saved = config.device(config.load())
            # the saved phone first: one phone can be listed twice, once by
            # USB and once by Wi-Fi
            first = next((s for s in (saved["serial"], saved["wifi"])
                          if s in usable), (usable or list(devs))[0])
            self.dev_cb.set(first)
            self.var_phone.set("phone: " + first)
        else:
            self.dev_cb.set("")
            self.q.put(("log",
                        "no phone connected — press 'Set up USB cable ...' or "
                        "'Set up Wi-Fi ...' in step 1"
                        + (", or Connect for the saved Wi-Fi phone"
                           if config.device(config.load())["wifi"] else "")))

    def _selected_device(self):
        val = self.dev_cb.get()
        return val.split("  [")[0] if val else None

    def _btn_connect(self):
        self._thread(self._connect_flow)

    def _connect_flow(self):
        devs = config.adb_devices()
        usable = [s for s, st in devs.items() if st == "device"]
        wifi = config.device(config.load())["wifi"]
        if not usable and wifi:
            self._reconnect_flow(wifi, wifi in devs)
            return
        if not devs:
            self.q.put(("warn", "No phone visible",
                        "The computer doesn't see a phone.\n\n"
                        "Press 'Set up USB cable ...' or 'Set up Wi-Fi ...' "
                        "in step 1. Each one shows every step."))
            return
        sel = self._selected_device()
        serial = sel if sel in usable else (usable[0] if usable else None)
        if not serial:
            states = ", ".join("%s [%s]" % (s, st) for s, st in devs.items())
            self.q.put(("err", "Phone not usable",
                        "Attached but not usable: " + states +
                        "\n\nAccept the 'Allow USB debugging?' prompt on "
                        "the phone, then Refresh."))
            return
        self._save_phone(serial)

    def _save_phone(self, serial):
        """Make this the phone to farm with, by cable or by Wi-Fi."""
        cfg = config.load()
        if re.fullmatch(ADDRESS_RE, serial):
            # saved as Wi-Fi, so the farmer reconnects it when it drops
            cfg["device"].update(wifi=serial, serial="", auto=False)
        else:
            cfg["device"]["serial"] = serial
        config.save(cfg)
        self._log("device saved: " + serial)
        self.q.put(("phone_saved", serial))
        if pocketfm_installed(serial):
            self._log("PocketFM: installed")
        else:
            self.q.put(("warn", "PocketFM missing",
                        "PocketFM is not installed on this phone.\n\n"
                        "Install it from the Play Store and sign in before "
                        "farming."))
        device_tuning(serial)
        self._log("screen kept awake while charging; sleep timeout raised "
                  "(best effort)")
        self._refresh_devices()

    def _wifi_connect(self, target):
        """"ok", "allow" (the phone is asking) or "failed"."""
        self._log("adb connect %s ..." % target)
        try:
            r = _adb(None, "connect", target, timeout=20)
            out = ((r.stdout or "") + (r.stderr or "")).strip()
        except (OSError, subprocess.SubprocessError):
            out = ""
        self._log(out or "connect failed")
        if "connected to" in out.lower():
            return "ok"
        if "authenticat" in out.lower() or "unauthorized" in out.lower():
            return "allow"
        return "failed"

    def _reconnect_flow(self, target, listed):
        """The saved Wi-Fi phone, after it or this computer was restarted."""
        if listed:  # but offline or unauthorized: start over
            try:
                _adb(None, "disconnect", target, timeout=10)
            except (OSError, subprocess.SubprocessError):
                pass
        result = self._wifi_connect(target)
        if result == "ok":
            self._save_phone(target)
        elif result == "allow":
            self.q.put(("warn", "Tap Allow on the phone",
                        "The phone is asking whether this computer may "
                        "connect. Tap Allow, then press Connect again."))
        else:
            self.q.put(("warn", "Wi-Fi phone not found",
                        "The saved Wi-Fi phone (%s) doesn't answer.\n\n"
                        "· Did the phone restart? Then Wi-Fi has to be set "
                        "up again: press 'Set up Wi-Fi ...'\n"
                        "· Are the phone and the computer on the same "
                        "Wi-Fi?\n"
                        "· Or plug it in by USB and press Connect" % target))

    # ---- how to connect

    def _btn_guide(self, page=0):
        if self.guide:
            self.guide_tabs.select(page)
            self.guide.lift()
            self.guide.focus_set()
            return
        self.guide = win = tk.Toplevel(self.root)
        win.title("How to connect the phone")
        win.geometry("660x660")
        win.minsize(560, 480)
        win.protocol("WM_DELETE_WINDOW", self._close_guide)
        self._guide_label(win, text=GUIDE_INTRO).pack(
            fill="x", padx=12, pady=(10, 4))
        self.var_guide = tk.StringVar(value="Looking for the phone ...")
        self.lb_guide = self._guide_label(win, textvariable=self.var_guide,
                                          font=ui_font(10, "bold"))
        self.lb_guide.pack(fill="x", padx=12, pady=(2, 6))

        # first, so that it stays in view when the pages need more room
        ttk.Button(win, text="Close", command=self._close_guide).pack(
            side="bottom", anchor="e", padx=10, pady=8)
        self.guide_tabs = tabs = ttk.Notebook(win)
        tabs.pack(fill="both", expand=True, padx=10)
        for name, text in (("USB cable (easiest)", GUIDE_USB),
                           ("Wi-Fi", None), ("Not working?", GUIDE_HELP)):
            tab = ttk.Frame(tabs)
            tabs.add(tab, text=name)
            if text:
                self._guide_text(tab, text).pack(fill="both", expand=True)
            else:
                self._build_guide_wifi(tab)
        tabs.select(page)
        tabs.bind("<<NotebookTabChanged>>", self._fit_guide)
        self.var_guide_note.trace_add("write", self._fit_guide)
        self._poll_guide()

    def _fit_guide(self, *_):
        """Make the window large enough for its page. Text is larger on some
        computers, such as Macs."""
        def fit():
            win = self.guide
            if not win:
                return
            win.update_idletasks()
            now = win.winfo_width(), win.winfo_height()
            new = (max(now[0], win.winfo_reqwidth()),
                   max(now[1], min(win.winfo_reqheight(),
                                   win.winfo_screenheight() - 100)))
            if new != now:
                win.geometry("%dx%d" % new)
        # the texts find their own height first
        self.root.after(80, fit)
        self.root.after(400, fit)

    def _close_guide(self):
        win, self.guide = self.guide, None
        if win:
            win.destroy()

    def _guide_label(self, parent, **options):
        """A label whose lines are as wide as the window has room for."""
        label = ttk.Label(parent, wraplength=500, **options)
        label.bind("<Configure>", lambda e: label.configure(
            wraplength=max(e.width - 4, 200)))
        return label

    def _guide_text(self, parent, text):
        """Read-only text, as tall as it needs to be. "# " lines are bold."""
        box = tk.Text(parent, wrap="word", relief="flat", padx=10, pady=4,
                      font="TkDefaultFont", spacing3=2, height=1, width=40,
                      background="#fafafa", foreground="#000")
        box.tag_configure("head", font=ui_font(10, "bold"),
                          spacing1=4)
        for line in text.splitlines():
            head = line.startswith("# ")
            box.insert("end", (line[2:] if head else line) + "\n",
                       "head" if head else ())
        box.delete("end-1c")  # no empty line below the text
        box.configure(state="disabled")
        line_height = tkfont.nametofont("TkDefaultFont").metrics("linespace")

        def fit(_event=None):
            tall = box.count("1.0", "end", "update", "ypixels")
            tall = tall[0] if isinstance(tall, tuple) else tall
            lines = -(-(tall or 1) // line_height)  # rounded up
            box.configure(height=min(max(lines, 1), 40))
        box.bind("<Configure>", fit, add="+")
        return box

    def _build_guide_wifi(self, page):
        self._guide_label(page, text=GUIDE_WIFI_INTRO).pack(
            fill="x", padx=10, pady=(8, 2))
        self.var_wifi_way = tk.StringVar(value="cable")
        for value, text in (
                ("cable", "With a cable, once (easiest)"),
                ("pair", "Without a cable (Android 11 or newer)")):
            ttk.Radiobutton(page, text=text, value=value,
                            variable=self.var_wifi_way,
                            command=self._show_wifi_way).pack(anchor="w",
                                                              padx=18)
        box = ttk.Frame(page)
        box.pack(fill="x", pady=(6, 0))
        self.wifi_ways = {"cable": ttk.Frame(box), "pair": ttk.Frame(box)}

        way = self.wifi_ways["cable"]
        self._guide_text(way, GUIDE_WIFI_CABLE_1).pack(fill="x")
        self.var_wifi_usb = tk.StringVar(value="")
        self.lb_wifi_usb = self._guide_label(way,
                                             textvariable=self.var_wifi_usb)
        self.lb_wifi_usb.pack(fill="x", padx=10, pady=(0, 4))
        self._guide_text(way, GUIDE_WIFI_CABLE_2).pack(fill="x")
        self.bt_wifi_switch = ttk.Button(
            way, text="Switch the plugged-in phone to Wi-Fi",
            command=self._btn_wifi_setup, state="disabled")
        self.bt_wifi_switch.pack(anchor="w", padx=10, pady=(0, 4))
        self._guide_text(way, GUIDE_WIFI_CABLE_3).pack(fill="x")

        way = self.wifi_ways["pair"]
        self._guide_text(way, GUIDE_WIFI_PAIR_1).pack(fill="x")
        self._guide_text(way, GUIDE_WIFI_PAIR_2).pack(fill="x")
        row = ttk.Frame(way)
        row.pack(anchor="w", padx=10)
        ttk.Label(row, text="IP address & Port:").pack(side="left")
        self.pair_entry = ttk.Entry(row, width=22)
        self.pair_entry.pack(side="left", padx=4)
        ttk.Label(row, text="code:").pack(side="left")
        self.pair_code = ttk.Entry(row, width=8)
        self.pair_code.pack(side="left", padx=4)
        ttk.Button(row, text="Pair", command=self._btn_pair).pack(side="left")
        self._guide_text(way, GUIDE_WIFI_PAIR_3).pack(fill="x")
        row = ttk.Frame(way)
        row.pack(anchor="w", padx=10)
        ttk.Label(row, text="IP address & Port:").pack(side="left")
        self.guide_wifi = ttk.Entry(row, width=22)
        self.guide_wifi.pack(side="left", padx=4)
        ttk.Button(row, text="Connect",
                   command=self._btn_guide_wifi).pack(side="left")
        self._guide_text(way, GUIDE_WIFI_PAIR_NEXT).pack(fill="x")

        self.var_guide_note = tk.StringVar(value="")
        self._guide_label(page, textvariable=self.var_guide_note,
                          font=ui_font(9, "bold")).pack(fill="x", padx=10,
                                                        pady=(6, 0))
        self._guide_label(page, text=GUIDE_WIFI_NOTE,
                          foreground="#666").pack(fill="x", padx=10,
                                                  pady=(4, 6))
        self._show_wifi_way()

    def _show_wifi_way(self):
        """Only the steps of the chosen way."""
        for way in self.wifi_ways.values():
            way.pack_forget()
        self.wifi_ways[self.var_wifi_way.get()].pack(fill="x")
        self.var_guide_note.set("")  # also makes room for these steps

    def _poll_guide(self):
        if self.guide:
            self._thread(lambda: self.q.put(
                ("guide_devices", config.adb_devices())))
            self.root.after(2500, self._poll_guide)

    def _show_guide_status(self, devs):
        if not self.guide:
            return
        ready = [s for s, st in devs.items() if st == "device"]
        if ready:
            text, color = "✔ Connected: " + ", ".join(
                s + (" (Wi-Fi)" if is_wifi(s) else " (cable)")
                for s in ready), "#107c10"
        elif "unauthorized" in devs.values():
            text = "Phone found. Now tap Allow on the phone."
            color = "#9a5b00"
        elif devs:
            text = "Phone found, but it doesn't answer. Unplug it and plug " \
                   "it back in."
            color = "#9a5b00"
        else:
            text, color = "The computer doesn't see a phone yet.", "#a4262c"
        self.var_guide.set(text)
        self.lb_guide.configure(foreground=color)
        cable = {s: st for s, st in devs.items() if not is_wifi(s)}
        plugged = "device" in cable.values()
        self.var_wifi_usb.set(
            "✔ Plugged in and allowed." if plugged else
            "Plugged in. Now tap Allow on the phone."
            if "unauthorized" in cable.values() else
            "Waiting for the phone on the cable ...")
        self.lb_wifi_usb.configure(
            foreground="#107c10" if plugged else "#9a5b00")
        self.bt_wifi_switch.configure(
            state="normal" if plugged else "disabled")

    def _btn_guide_wifi(self):
        target = self.guide_wifi.get().strip()
        if not re.fullmatch(ADDRESS_RE, target):
            self.var_guide_note.set(
                "Type the address with its number, such as "
                "192.168.1.50:41999.")
            return
        self.var_guide_note.set("Connecting ...")
        self._thread(lambda: self._guide_wifi_flow(target))

    def _guide_wifi_flow(self, target):
        result = self._wifi_connect(target)
        if result == "ok":
            self._save_phone(target)
        self.q.put(("guide_note", {
            "ok": "Done. Connected over Wi-Fi and saved: %s. You can close "
                  "this window." % target,
            "allow": "Tap Allow on the phone, then press Connect again.",
            "failed": "Could not connect. Check the number after the colon: "
                      "it is the one on the Wireless debugging screen, not "
                      "the one from pairing. Paired this computer yet? "
                      "Otherwise do step 2 first."}[result]))

    def _btn_pair(self):
        target = self.pair_entry.get().strip()
        code = re.sub(r"\s", "", self.pair_code.get())
        if not re.fullmatch(ADDRESS_RE, target) or \
                not re.fullmatch(r"\d{6}", code):
            self.var_guide_note.set(
                "Type the address with its number, such as "
                "192.168.1.50:37123, and the 6-digit code.")
            return
        self.var_guide_note.set("Pairing ...")
        self._thread(lambda: self._pair_flow(target, code))

    def _pair_flow(self, target, code):
        try:
            r = _adb(None, "pair", target, code, timeout=30)
            out = (r.stdout or "") + (r.stderr or "")
        except (OSError, subprocess.SubprocessError):
            out = ""
        if "successfully paired" in out.lower():
            self.q.put(("paired", target.rsplit(":", 1)[0]))
            self.q.put(("guide_note", "Paired. Now do step 3."))
        elif "unknown command" in out.lower():
            self.q.put(("guide_note",
                        "The adb on this computer is too old for "
                        "pairing. Choose 'With a cable, once' above "
                        "instead."))
        else:
            self.q.put(("guide_note",
                        "Pairing did not work. Leave the box with the code "
                        "open on the phone, and check the address and code. "
                        "A code works only once."))

    def _btn_wifi_setup(self):
        if self.sup_thread and self.sup_thread.is_alive():
            # it restarts the connection the farmer is using
            self.var_guide_note.set("Farming is running. Press Stop first.")
            return
        self.var_guide_note.set("Switching to Wi-Fi ...")
        self._thread(self._wifi_setup_flow)

    def _wifi_setup_flow(self):
        def note(text):
            self.q.put(("guide_note", text))
        usb = [s for s, st in config.adb_devices().items()
               if st == "device" and not is_wifi(s)]
        if len(usb) != 1:
            note("Plug in one phone by USB first, and allow USB debugging."
                 if not usb else "Several phones are plugged in. Leave only "
                 "the one to use.")
            return
        ip = phone_wifi_ip(usb[0])
        if not ip:
            note("The phone is not on Wi-Fi. Turn its Wi-Fi on and try again.")
            return
        target = ip + ":5555"
        try:
            _adb(usb[0], "tcpip", "5555", timeout=20)
            out = ""
            for _ in range(5):  # the phone needs a moment to switch
                time.sleep(2)
                r = _adb(None, "connect", target, timeout=20)
                out = ((r.stdout or "") + (r.stderr or "")).lower()
                if "connected to" in out or "authenticat" in out:
                    break
        except (OSError, subprocess.SubprocessError):
            out = ""
        if "connected to" not in out:
            note("Tap Allow on the phone, then press the button again."
                 if "authenticat" in out else
                 "Could not reach the phone over Wi-Fi. Are both on the same "
                 "Wi-Fi? USB still works.")
            return
        self._save_phone(target)
        note("Done. Connected over Wi-Fi and saved: %s. Unplug the cable; "
             "you can close this window." % target)

    # ---- options panel

    def _toggle_keep(self):
        on = self.var_keep.get()
        config.set_option("keep_playing", on)
        self._event("keep playing: on — when the ads run out, the farmer plays "
                    "your series to unlock the free chapters" if on else
                    "keep playing: off — when the ads run out, the farmer "
                    "waits without playing")

    def _toggle_u2(self):
        on = self.var_u2.get()
        if self._u2_busy:
            self.var_u2.set(not on)
            return
        if on and self._u2_found != "installed":
            self.var_u2.set(False)  # the install switches it on when it works
            self._btn_install_u2()
            return
        config.set_option("uiautomator2", on)
        self._event("faster control (uiautomator2): %s%s" % (
            "on" if on else "off", self._restart_hint()))
        self._show_u2_phone(self._u2_found)

    def _poll_u2(self):
        self._check_u2()
        self.root.after(15000, self._poll_u2)

    def _check_u2(self):
        """Look on the phone, in the background, for the two buttons."""
        if not self._u2_checking:
            self._u2_checking = True
            self._thread(self._check_u2_flow)

    def _check_u2_flow(self):
        found = "no phone"
        try:
            serial = config.pick_serial(config.load())
            if serial:
                found = config.u2_phone_state(serial)
        except Exception:
            pass
        finally:
            self._u2_checking = False
            self.q.put(("u2_phone", found))

    def _show_u2_phone(self, found):
        self._u2_found = found
        if self._u2_busy:
            install = remove = False
            note = "installing ..."
        else:
            install = found in ("none", "leftovers")
            remove = found in ("installed", "leftovers")
            if found == "installed":
                note = ("installed" if self.var_u2.get() else
                        "installed, but Faster control is off")
            elif install:
                note = "not installed — using the slower normal control"
            elif found is None:
                note = "could not check the phone"
            else:
                note = "no phone connected"
        self.btn_install_u2.configure(state="normal" if install else "disabled")
        self.btn_remove_u2.configure(state="normal" if remove else "disabled")
        self.var_u2_phone.set(note)

    def _btn_install_u2(self):
        """Explain the script, then install it only if the user says yes."""
        if self.sup_thread and self.sup_thread.is_alive():
            messagebox.showwarning("Farming is running",
                                   "Press Stop first, then install it.",
                                   parent=self.root)
            return
        if not config.uiautomator2_available():
            messagebox.showwarning(
                "uiautomator2 not available",
                "This computer does not have uiautomator2 yet.\n\n"
                "Get it with:  py -m pip install uiautomator2",
                parent=self.root)
            return
        if not messagebox.askyesno(
                "Install the uiautomator2 script?",
                config.U2_ABOUT + "\n\nInstall it on the phone now and switch "
                "Faster control on?", parent=self.root):
            return
        self._u2_busy = True
        self._show_u2_phone(self._u2_found)
        self._event("installing the uiautomator2 script on the phone ...")
        self._thread(self._install_u2_flow)

    def _install_u2_flow(self):
        error = "no phone is connected"
        try:
            serial = config.pick_serial(config.load())
            if serial:
                error = config.install_u2_helper(serial)
        except Exception as e:
            error = str(e) or repr(e)
        self.q.put(("u2_installed", error))

    def _u2_install_done(self, error):
        self._u2_busy = False
        if error:
            self._event("uiautomator2 script: install failed (%s)" % error)
        else:
            self.var_u2.set(True)
            config.set_option("uiautomator2", True)
            self._event("uiautomator2 script installed and working; faster "
                        "control is on")
            self._show_u2_phone("installed")
        self._check_u2()
        if error:
            messagebox.showwarning(
                "Could not install it",
                "The uiautomator2 script is not working on the phone:\n\n"
                "%s\n\nFarming still works, with the slower normal control."
                % error[:300], parent=self.root)

    def _btn_remove_u2(self):
        if self.sup_thread and self.sup_thread.is_alive():
            messagebox.showwarning("Farming is running",
                                   "Press Stop first, then remove it.",
                                   parent=self.root)
            return
        self.var_u2.set(False)
        config.set_option("uiautomator2", False)
        self._thread(self._remove_u2_flow)

    def _remove_u2_flow(self):
        serial = config.pick_serial(config.load())
        if not serial:
            self.q.put(("err", "No phone",
                        "Connect the phone first (step 1)."))
        elif config.remove_u2_helper(serial):
            self._log("uiautomator2 removed from the phone; faster control "
                      "is off")
        else:
            self.q.put(("warn", "Could not remove it",
                        "uiautomator2 may still be on the phone. Check the "
                        "connection, then try again."))
        self._check_u2()

    def _show_root_needed(self):
        """Reading the phone list works only with 'Use root' on."""
        on = self.var_root.get()
        self.bt_read_shows.configure(state="normal" if on else "disabled")
        self.var_root_hint.set(
            "Read phone list adds the series you have opened in the PocketFM "
            "app." if on else
            "Read phone list is only for rooted phones. To turn it on, tick "
            "Use root under Options.")

    def _toggle_root(self):
        on = self.var_root.get()
        config.set_option("root", on)
        self._show_root_needed()
        self._event("root: %s%s" % ("on" if on else "off", self._restart_hint()))
        if on:
            self._thread(self._check_root)
        else:
            self._event("without root, 'Read phone list' does not work, and "
                        "the farmer finds your last unlocked episode on screen")

    def _restart_hint(self):
        running = self.sup_thread and self.sup_thread.is_alive()
        return " — press Stop, then Start to apply it" if running else ""

    def _check_root(self):
        serial = config.pick_serial(config.load())
        restart = ("\n\nFarming is running: press Stop, then Start, to use "
                   "it." if self._restart_hint() else "")
        if not serial:
            self._log("root will be checked once a phone is connected "
                      "(Check health)")
            self.q.put(("info", "Use root is on",
                        "Root turns on:\n" + ROOT_FEATURES + "\n\nIt will "
                        "be checked once a phone is connected (Check health)."
                        + restart))
            return
        self._log("asking the phone for root — if it shows a prompt, "
                  "allow it ...")
        if root_granted(serial):
            self._log("root works")
            self.q.put(("info", "Root works",
                        "Root is now on. It turns on:\n" + ROOT_FEATURES
                        + restart))
        else:
            self.q.put(("warn", "No root access",
                        "The phone did not give root access.\n\n"
                        "· The phone must be rooted (e.g. with Magisk)\n"
                        "· In its root app, allow 'Shell' (com.android.shell)"
                        "\n\nUntil it does, these stay off:\n" + ROOT_FEATURES
                        + "\n\nFarming still works without root."))

    # ---- series panel

    def _btn_read_shows(self):
        self._thread(self._read_shows_flow)

    def _read_shows_flow(self):
        cfg = config.load()
        serial = config.pick_serial(cfg)
        if not serial:
            self.q.put(("err", "No phone",
                        "Connect the phone first (step 1)."))
            return
        self._log("reading the shows cached on the phone "
                  "(this can take a minute) ...")
        out = os.path.join(CACHE_DIR, "shows.json")
        os.makedirs(CACHE_DIR, exist_ok=True)
        shows = cache_shows(serial, out)
        if shows is None:
            self.q.put(("warn", "Cache not readable",
                        "Could not read the phone's PocketFM cache.\n\n"
                        "This needs a rooted phone, with 'Use root' "
                        "switched on under Options.\n\n"
                        "Alternative: use the series' Share → Copy link and "
                        "paste it into Series link."))
            return
        if not shows:
            self._log("no shows cached on the phone yet — open one in the "
                      "PocketFM app first, or use the link/hash field")
            return
        self.q.put(("shows", shows))

    def _fill_shows(self, shows):
        self.shows = shows
        self._refresh_show_list()
        self._log("phone list: %d show(s) — pick one and press 'Use selected'"
                  % len(shows))

    def _refresh_show_list(self):
        """The dropdown: series set up before, then the ones read from the
        phone. The series being farmed is the one selected."""
        cfg = config.load()
        titles = config.saved_shows(cfg)
        known = {h for h, _ in titles}
        on_phone = {}
        for e in self.shows:
            sid = e.get("show_id") or ""
            names = e.get("titles") or []
            extra = []
            if e.get("stories") is not None:
                extra.append("%s ep" % e["stories"])
            fr = (e.get("frontier") or {}).get("last_servable") or {}
            if fr.get("season") is not None:
                extra.append("to S%s E%s" % (fr.get("season"),
                                             fr.get("episode")))
            on_phone[sid] = "  (%s)" % ", ".join(extra) if extra else ""
            if sid and sid not in known:
                known.add(sid)
                titles.append((sid, names[0] if names else sid))
        self._show_map = {}
        current = cfg["series"]["show_hash"]
        selected = ""
        for sid, title in titles:
            label = title + on_phone.get(sid, "")
            if label in self._show_map:  # two series with the same title
                label += "  [%s]" % sid[:6]
            self._show_map[label] = sid
            if sid == current:
                selected = label
        labels = list(self._show_map)
        self.show_cb["values"] = labels
        self.show_cb.set(selected or (labels[0] if labels else ""))

    def _series_saved(self, changed):
        self._refresh_show_list()
        if changed:  # these belong to the previous series
            wall = config.series(config.load())["wall"]
            self.var_wall.set("wall: " + (config.ep_label(*wall) if wall
                                          else "?"))
            self.var_chains.set("chains: 0")
            self.var_unlocked.set("unlocked: 0")
            self.var_unlock.set("last unlock: —")

    def _btn_use_show(self):
        label = self.show_cb.get()
        sid = self._show_map.get(label)
        if not sid:
            self.q.put(("err", "Nothing selected",
                        "Pick a series from the list first. If it is empty, "
                        "paste a series link below it."))
            return
        self._use_show(sid, from_list=True)

    def _btn_use_url(self):
        raw = self.url_entry.get().strip()
        sid = config.hash_from_url(raw)
        if not sid:
            self.q.put(("err", "Bad link / hash",
                        "Paste the series' link: in the PocketFM app, series "
                        "page → Share → Copy link, or its address on "
                        "pocketfm.com."))
            return
        self._use_show(sid)

    def _use_show(self, show_hash, from_list=False):
        if self.sup_thread and self.sup_thread.is_alive():
            # the running farmer would go on with the previous series
            messagebox.showwarning("Farming is running",
                                   "Press Stop first, then switch series.",
                                   parent=self.root)
            return
        self._thread(lambda: self._open_and_confirm(show_hash, from_list))

    def _open_and_confirm(self, show_hash, from_list=False):
        cfg = config.load()
        serial = config.pick_serial(cfg)
        if not serial:
            self.q.put(("err", "No phone",
                        "Connect the phone first (step 1)."))
            return
        if from_list:  # set up before: nothing to ask or look up
            title = dict(config.saved_shows(cfg)).get(show_hash)
            if title:
                self._save_series(serial, show_hash, title)
                return
        self._log("opening the series page on the phone to read its "
                  "title ...")
        open_deeplink(serial, config.deeplink_for(show_hash))
        # a series set up before keeps its title
        titles = dict(config.saved_shows(cfg))
        guess = titles.get(show_hash) or ""
        others = {t for h, t in titles.items() if h != show_hash}
        for attempt in range(4):
            if guess:
                break
            if attempt:
                time.sleep(2)
            guess = guess_title(_dump(serial, "series-title"))
            if guess in others:  # still showing the previous series
                guess = ""
        self.q.put(("confirm_series", serial, show_hash, guess))

    def _ask_confirm_series(self, serial, show_hash, guess):
        if guess:
            prompt = ("The series is:\n\n   %s\n\nIs this the series to "
                      "farm? Correct it if needed." % guess)
        else:
            prompt = ("The title could not be read from the phone.\n\nIf an "
                      "ad is open there, close it, press Cancel and try "
                      "again.\nOr type the title exactly as PocketFM shows it.")
        title = simpledialog.askstring("Confirm series", prompt,
                                       initialvalue=guess or "",
                                       parent=self.root)
        if title is None:
            self._event("series choice cancelled")
            return
        title = title.strip() or guess
        if not title:
            self.q.put(("err", "No title",
                        "Could not determine the series title — type it "
                        "exactly as the PocketFM app shows it."))
            return
        self._thread(lambda: self._save_series(serial, show_hash, title))

    def _save_series(self, serial, show_hash, title):
        cfg = config.load()
        rooted = config.option(cfg, "root")
        if rooted:
            self._log("reading where your unlocked episodes end from the "
                      "phone's saved lists (root; this can take a minute) ...")
        wall = set_wall(serial, show_hash)
        cfg = config.load()
        old = cfg["series"].get("show_hash") or ""
        # before the change, so the previous series stays in the list too
        config.remember_show(cfg, show_hash, title)
        cfg["series"]["title"] = title
        cfg["series"]["show_hash"] = show_hash
        cfg["series"]["deeplink"] = ""  # derived from show_hash by config.py
        cfg["series"]["wall_season"] = wall[0] if wall else None
        cfg["series"]["wall_ep"] = wall[1] if wall else None
        back = config.switch_progress(old, show_hash, wall)
        config.save(cfg)
        if not wall and back.get("wall_ep") is not None:
            wall = back.get("wall_season") or 0, back["wall_ep"]
        self._show_title(title)
        self.q.put(("series_saved", old != show_hash))
        self._event("series saved: %r (show %s)" % (title, show_hash))
        if wall:
            self._event("wall (last unlocked): " + (
                config.wall_label(back) if back else config.ep_label(*wall)))
        elif rooted:
            self._event("wall: not in the phone's saved lists yet — the "
                        "farmer finds it on screen during the first unlock "
                        "(or open the series' episode list in the PocketFM "
                        "app, scroll to your last unlocked episode, and "
                        "choose the series again)")
        else:
            self._event("wall: unknown yet — the farmer finds your last "
                        "unlocked episode on screen during the first unlock")
        self._event("ready — press 'Start farming'")

    # ---- farming controls

    def _btn_start(self):
        cfg = config.load()
        s = config.series(cfg)
        if not s["title"] or not s["show_hash"]:
            self.q.put(("err", "No series configured",
                        "Choose the series to farm first (step 2)."))
            return
        if not config.pick_serial(cfg):
            self.q.put(("err", "No phone",
                        "Connect the phone first (step 1)."))
            return
        if self.sup_thread and self.sup_thread.is_alive():
            self._event("already running")
            return
        if self._u2_busy:
            self._event("still installing the uiautomator2 script — press "
                        "Start again when it is done")
            return
        self.stop.clear()
        self.sup_thread = threading.Thread(target=self._supervise, daemon=True)
        self.sup_thread.start()

    def _btn_stop(self):
        self._event("stopping ...")
        self.stop.set()
        with self.proc_lock:
            p = self.proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass

    def _supervise(self):
        self.q.put(("state", "FARMING"))
        while not self.stop.is_set():
            proc = _spawn(worker_cmd("adwatch"))
            with self.proc_lock:
                self.proc = proc
            try:
                rc = proc.wait()
            except Exception:
                rc = -1
            with self.proc_lock:
                self.proc = None
            if self.stop.is_set():
                break
            if rc == 1:
                self._log("another farmer instance holds the lock — not "
                          "starting (is the CLI running too?)")
                break
            if rc == 0:
                self._log("no ads available — farming resumes in %d min"
                          % round(KEEPER_WINDOW / 60))
                playing = None
                deadline = time.time() + KEEPER_WINDOW
                kproc = _spawn(worker_cmd("keeper"))
                with self.proc_lock:
                    self.proc = kproc
                while time.time() < deadline and not self.stop.is_set() \
                        and kproc.poll() is None:
                    # the keeper follows the option too, within seconds
                    want = config.keep_playing()
                    if want != playing:
                        playing = want
                        self.q.put(("state", "PLAYING (keeper)" if playing
                                    else "WAITING"))
                    time.sleep(1)
                with self.proc_lock:
                    self.proc = None
                if kproc.poll() is None:
                    try:
                        kproc.terminate()
                        kproc.wait(timeout=10)
                    except Exception:
                        try:
                            kproc.kill()
                        except Exception:
                            pass
                self.q.put(("state", "FARMING"))
            else:
                self._log("farmer exited (rc=%s); restarting in 10 s" % rc)
                for _ in range(10):
                    if self.stop.is_set():
                        break
                    time.sleep(1)
        with self.proc_lock:
            p = self.proc
            self.proc = None
        if p and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass
        self.q.put(("state", "STOPPED"))

    # ---- misc buttons

    def _btn_doctor(self):
        self._thread(self._doctor_flow)

    def _doctor_flow(self):
        self._event("health check (PocketFM Farmer %s) ..." % VERSION)
        adb_ok = bool(shutil.which("adb")) or (
            config.FROZEN and os.path.exists(
                os.path.join(getattr(sys, "_MEIPASS", ""), "adb", "adb.exe")))
        self._event("[ok  ] adb available" if adb_ok
                    else "[FAIL] adb not found (%s)" % (
                        "reinstall the app" if os.name == "nt" or config.FROZEN else
                        "close this and start PocketFMFarmer.command again"
                        if sys.platform == "darwin" else
                        "on Ubuntu: sudo apt install adb"))
        devs = config.adb_devices()
        usable = [s for s, st in devs.items() if st == "device"]
        self._event("[ok  ] phone reachable: %s" % ", ".join(usable)
                    if usable else "[FAIL] no usable phone attached")
        cfg = config.load()
        serial = config.pick_serial(cfg)
        if serial and usable:
            self._event("[ok  ] PocketFM installed"
                        if pocketfm_installed(serial)
                        else "[FAIL] PocketFM NOT installed on the phone")
            try:
                r = _adb(serial, "shell", "settings", "get", "system",
                         "screen_off_timeout", timeout=15)
                val = int((r.stdout or "0").strip() or 0)
                self._event("[ok  ] screen_off_timeout=%d ms" % val
                            if val >= 600000 else
                            "[WARN] screen may sleep (run Connect again)")
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
            if not config.option(cfg, "root"):
                self._event("[ok  ] root: off")
            elif root_granted(serial):
                self._event("[ok  ] root: on and working")
            else:
                self._event("[WARN] root: on, but the phone did not allow it "
                            "(farming still works)")
        if not config.option(cfg, "uiautomator2"):
            self._event("[ok  ] faster control (uiautomator2): off")
        elif not config.uiautomator2_available():
            self._event("[WARN] faster control (uiautomator2): on, but this "
                        "computer does not have it — using the slower normal "
                        "control")
        elif serial and config.u2_phone_state(serial) == "installed":
            self._event("[ok  ] faster control (uiautomator2): on")
        else:
            self._event("[WARN] faster control (uiautomator2): on, but not "
                        "installed on the phone — using the slower normal "
                        "control")
        self._event("[ok  ] keep playing when the ads run out: "
                    + ("on" if config.option(cfg, "keep_playing") else "off"))
        s = config.series(cfg)
        self._event("[ok  ] series configured: %s" % s["title"]
                    if s["title"] and s["show_hash"] else
                    "[FAIL] series NOT configured (step 2)")
        self._event("health check done")

    def _btn_reset(self):
        if self.sup_thread and self.sup_thread.is_alive():
            messagebox.showwarning("Farming is running",
                                   "Press Stop first, then reset.",
                                   parent=self.root)
            return
        if not messagebox.askyesno(
                "Start over?",
                "This clears, in this program:\n"
                "  •  the list of series\n"
                "  •  the progress of every series (wall, chains, "
                "unlocked, last unlock)\n"
                "  •  the wait for PocketFM's daily ad limit\n\n"
                "Your phone connection, options and logs stay, and nothing "
                "changes in your PocketFM account.\n\n"
                "This cannot be undone. Start over?",
                icon="warning", default="no", parent=self.root):
            return
        try:
            config.reset_series()
        except OSError as e:
            messagebox.showerror("Could not reset",
                                 "Some files could not be cleared:\n%s" % e,
                                 parent=self.root)
            return
        self.shows = []
        self.url_entry.delete(0, "end")
        self.var_series.set("series: not set")
        self._series_saved(True)
        self._event("reset done — signed in to the right account in the "
                    "PocketFM app? Then add a series in step 2")

    def _btn_open_logs(self):
        try:
            os.makedirs(LOGS_DIR, exist_ok=True)
            if os.name == "nt":
                os.startfile(LOGS_DIR)  # noqa: S606 — user's own log folder
            elif sys.platform == "darwin":
                subprocess.Popen(["open", LOGS_DIR])
            else:
                # The built program points this at its own libraries, which
                # the file manager must not use.
                env = dict(os.environ)
                own = env.pop("LD_LIBRARY_PATH_ORIG", None)
                if config.FROZEN:
                    env.pop("LD_LIBRARY_PATH", None)
                    if own:
                        env["LD_LIBRARY_PATH"] = own
                subprocess.Popen(["xdg-open", LOGS_DIR], env=env)
        except OSError as e:
            self._event("could not open the logs folder: %r (%s)"
                        % (e, LOGS_DIR))

    def _on_close(self):
        if self.sup_thread and self.sup_thread.is_alive():
            if not messagebox.askyesno(
                    "Stop and exit?",
                    "Farming is running.\n\nStop the farmer and close the "
                    "window?", parent=self.root):
                return
            self.stop.set()
            with self.proc_lock:
                p = self.proc
            if p and p.poll() is None:
                try:
                    p.terminate()
                except OSError:
                    pass
            for _ in range(20):
                if not (self.sup_thread and self.sup_thread.is_alive()):
                    break
                time.sleep(0.1)
        self.root.destroy()


def _add_menu_icon():
    """Linux app: put it in the applications menu, and correct the entry when
    the program was moved. TryExec hides it once the program is deleted."""
    base = (os.environ.get("XDG_DATA_HOME")
            or os.path.join(os.path.expanduser("~"), ".local", "share"))
    path = os.path.join(base, "applications", "pocketfm-farmer.desktop")
    program = os.path.abspath(sys.executable)
    entry = ("[Desktop Entry]\n"
             "Type=Application\n"
             "Name=PocketFM Farmer\n"
             "Comment=Unlock PocketFM episodes by watching the ads on your "
             "phone\n"
             'Exec="%s"\n'
             "TryExec=%s\n"
             "Icon=phone\n"
             "Terminal=false\n"
             "Categories=Utility;\n" % (program, program))
    try:
        try:
            with open(path, encoding="utf-8") as f:
                if f.read() == entry:
                    return
        except (OSError, ValueError):
            pass
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(entry)
    except OSError:
        pass  # the program works without it


def main():
    try:
        root = tk.Tk()
    except tk.TclError as e:
        sys.stderr.write("could not open a window: %s\n" % e)
        return 1
    App(root)
    if sys.platform.startswith("linux") and config.FROZEN:
        _add_menu_icon()
    if sys.platform == "darwin" and config.FROZEN:
        # An idle Mac would go to sleep and stop farming. Ends with this
        # program. (PocketFMFarmer.command does the same.)
        try:
            subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
        except OSError:
            pass
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())