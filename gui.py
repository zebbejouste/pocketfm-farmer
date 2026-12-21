#!/usr/bin/env python3
"""gui.py — tkinter frontend for PocketFMFarmer (the Windows exe uses this).

The GUI *is* the supervisor: Start spawns the adwatch worker; when it exits
cleanly (offers dry) a keeper playback window runs, then farming resumes —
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
from tkinter import messagebox, simpledialog, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import config

PKG = config.PKG
ROUTING_ACT = config.ROUTING_ACT
KEEPER_WINDOW = int(os.environ.get("KEEPER_WINDOW", "2700"))

CACHE_DIR = os.path.join(config.DATA_DIR, ".cache")
LOGS_DIR = os.path.join(config.DATA_DIR, "logs")
STATE_PATH = os.path.join(config.DATA_DIR, "state.json")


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
    # The page's own header first: the title sits beside its Back button
    # (further down there can be the author, reviews, ...)
    back = re.search(r'content-desc="Back"[^>]*bounds="\[\d+,(\d+)\]\[\d+,(\d+)\]"', xml)
    if back:
        y1, y2 = map(int, back.groups())
        for text, _cx, cy in _ui_texts(xml):
            if y1 <= cy <= y2 and _title_ok(text):
                return text.strip()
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
    button = "<Button-2>" if sys.platform == "darwin" else "<Button-3>"
    for cls in ("TEntry", "Entry", "Text"):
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


# ------------------------------------------------------------------ the app

class App:
    def __init__(self, root):
        self.root = root
        root.title("PocketFM Farmer")
        root.geometry("880x760")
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
        enable_edit_menu(root)
        self._load_config_into_ui()
        root.after(150, self._drain)
        root.after(2000, self._poll_state)
        root.after(2500, self._tail_logs)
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
        self.var_unlock = tk.StringVar(value="last unlock: —")
        lb = ttk.Label(bar, textvariable=self.var_state,
                       font=("TkDefaultFont", 12, "bold"))
        lb.pack(side="left")
        Tooltip(lb, "What the farmer is doing.\n\n"
                "STOPPED: not farming.\n"
                "NAVIGATING: looking for the ad button.\n"
                "CHAIN: watching a round of ads.\n"
                "PLAYING: playing the series between rounds.")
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
                 "below it. '?' means the farmer has not found it yet."),
                (self.var_chains, "ad rounds started",
                 "How many rounds of ads the farmer has started for this "
                 "series. PocketFM asks for several ads in a row (12, for "
                 "example) before it unlocks the next episodes. A round that "
                 "was interrupted and started again counts twice."),
                (self.var_unlock, "newest unlock",
                 "When the farmer last saw new episodes unlock. '—' means it "
                 "has not seen an unlock for this series yet.")):
            cell = ttk.Frame(bar)
            cell.pack(side="left", padx=10)
            for lb in (ttk.Label(cell, textvariable=var),
                       ttk.Label(cell, text=caption, foreground="#777",
                                 font=("TkDefaultFont", 8))):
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
        ttk.Label(row2, text="Wi-Fi adb:").pack(side="left")
        self.wifi_entry = ttk.Entry(row2, width=22)
        self.wifi_entry.pack(side="left", padx=6)
        self.wifi_entry.insert(0, "192.168.1.50:5555")
        ttk.Button(row2, text="Connect Wi-Fi",
                   command=self._btn_connect_wifi).pack(side="left", padx=2)

        # 2 — series
        f_series = ttk.LabelFrame(self.root, text="2 · Series to farm")
        f_series.pack(fill="x", **pad)
        row3 = ttk.Frame(f_series)
        row3.pack(fill="x", padx=6, pady=4)
        self.show_cb = ttk.Combobox(row3, width=44, state="readonly")
        self.show_cb.pack(side="left")
        Tooltip(self.show_cb, "Every series you have added, newest first. To "
                "switch, pick one and press 'Use selected'.")
        ttk.Button(row3, text="Read phone list",
                   command=self._btn_read_shows).pack(side="left", padx=6)
        ttk.Button(row3, text="Use selected",
                   command=self._btn_use_show).pack(side="left", padx=2)
        row4 = ttk.Frame(f_series)
        row4.pack(fill="x", padx=6, pady=(0, 6))
        ttk.Label(row4, text="or paste link:").pack(side="left")
        self.url_entry = ttk.Entry(row4, width=44)
        self.url_entry.pack(side="left", padx=6)
        ttk.Button(row4, text="Use link / hash",
                   command=self._btn_use_url).pack(side="left", padx=2)
        ttk.Label(f_series,
                  text=("In the PocketFM app: series page → Share → Copy link "
                        "→ paste above. Series you add stay in the list.\n"
                        "'Read phone list' adds the series you have opened "
                        "in the app (needs root).")
                  ).pack(anchor="w", padx=8, pady=(0, 6))

        # 3 — farm
        f_run = ttk.LabelFrame(self.root, text="3 · Farm")
        f_run.pack(fill="x", **pad)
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

        # optional features, both off by default
        f_opt = ttk.LabelFrame(self.root, text="Options")
        f_opt.pack(fill="x", **pad)
        self.var_u2 = tk.BooleanVar(value=False)
        self.var_root = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            f_opt, variable=self.var_u2, command=self._toggle_u2,
            text="Faster control — uses the uiautomator2 script on the phone; "
                 "without it, farming uses the slower normal control"
            ).pack(anchor="w", padx=8, pady=(4, 0))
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
        ttk.Checkbutton(
            f_opt, variable=self.var_root, command=self._toggle_root,
            text="Use root — rooted phones only; reads PocketFM's saved "
                 "episode list").pack(anchor="w", padx=8, pady=(0, 6))

        # log + buttons
        f_log = ttk.LabelFrame(self.root, text="Activity")
        f_log.pack(fill="both", expand=True, **pad)
        self.txt = tk.Text(f_log, height=14, state="disabled", wrap="none")
        sb = ttk.Scrollbar(f_log, command=self.txt.yview)
        self.txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.txt.pack(side="left", fill="both", expand=True, padx=(6, 0),
                      pady=6)
        row6 = ttk.Frame(self.root)
        row6.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(row6, text="Check health",
                   command=self._btn_doctor).pack(side="left", padx=2)
        ttk.Button(row6, text="Open logs folder",
                   command=self._btn_open_logs).pack(side="left", padx=6)

    def _load_config_into_ui(self):
        cfg = config.load()
        d = config.device(cfg)
        if d["wifi"]:
            self.wifi_entry.delete(0, "end")
            self.wifi_entry.insert(0, d["wifi"])
        self.var_u2.set(config.option(cfg, "uiautomator2"))
        self.var_root.set(config.option(cfg, "root"))
        s = config.series(cfg)
        if s["title"]:
            self.var_series.set("series: " + s["title"])
        self._refresh_show_list()
        serial = config.pick_serial(cfg)
        if serial:
            self.var_phone.set("phone: " + serial)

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

    # ---- status polling

    def _poll_state(self):
        try:
            with open(STATE_PATH, encoding="utf-8") as f:
                d = json.load(f)
            ws, we = d.get("wall_season"), d.get("wall_ep")
            self.var_wall.set("wall: %s" % (
                config.ep_label(ws, we) if ws is not None and we is not None
                else "?"))
            self.var_chains.set("chains: %s" % d.get("chains", 0))
            at = time.localtime(d.get("unlocked_at") or 0)
            if d.get("unlocked_at"):
                today = at[:3] == time.localtime()[:3]
                self.var_unlock.set("last unlock: " + time.strftime(
                    "%H:%M:%S" if today else "%b %d %H:%M", at))
            inner = d.get("state")
            cur = self.var_state.get()
            if inner and cur.startswith("FARMING"):
                self.var_state.set("FARMING · " + inner)
        except (OSError, ValueError):
            pass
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
            first = next((s for s, st in devs.items() if st == "device"),
                         next(iter(devs)))
            self.dev_cb.set(first)
            self.var_phone.set("phone: " + first)
        else:
            self.dev_cb.set("")
            self.q.put(("log",
                        "no adb devices visible — plug the phone in, accept "
                        "the USB debugging prompt, then Refresh"))

    def _selected_device(self):
        val = self.dev_cb.get()
        return val.split("  [")[0] if val else None

    def _btn_connect(self):
        self._thread(self._connect_flow)

    def _connect_flow(self):
        devs = config.adb_devices()
        if not devs:
            self.q.put(("warn", "No phone visible",
                        "No adb devices found.\n\n"
                        "· Plug the phone in with a data USB cable\n"
                        "· Enable Developer options → USB debugging\n"
                        "· Accept the 'Allow USB debugging?' prompt on the "
                        "phone\n\nThen press Refresh."))
            return
        usable = [s for s, st in devs.items() if st == "device"]
        sel = self._selected_device()
        serial = sel if sel in usable else (usable[0] if usable else None)
        if not serial:
            states = ", ".join("%s [%s]" % (s, st) for s, st in devs.items())
            self.q.put(("err", "Phone not usable",
                        "Attached but not usable: " + states +
                        "\n\nAccept the 'Allow USB debugging?' prompt on "
                        "the phone, then Refresh."))
            return
        cfg = config.load()
        cfg["device"]["serial"] = serial
        config.save(cfg)
        self._log("device saved: " + serial)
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
        self.var_phone.set("phone: " + serial)
        self.q.put(("devices", devs))

    def _btn_connect_wifi(self):
        self._thread(self._wifi_flow)

    def _wifi_flow(self):
        target = self.wifi_entry.get().strip()
        if not re.fullmatch(r"[^:\s]+:\d+", target):
            self.q.put(("err", "Bad address",
                        "Enter the phone's Wi-Fi adb address as ip:port, "
                        "e.g. 192.168.1.50:5555"))
            return
        self._log("adb connect %s ..." % target)
        try:
            r = _adb(None, "connect", target, timeout=20)
        except (OSError, subprocess.SubprocessError):
            r = None
        out = ((r.stdout or "") + (r.stderr or "")).strip() if r else ""
        self._log(out or "connect failed")
        if r and ("connected" in out.lower()):
            cfg = config.load()
            cfg["device"]["wifi"] = target
            cfg["device"]["serial"] = ""
            cfg["device"]["auto"] = False
            config.save(cfg)
            self._log("Wi-Fi device saved: " + target)
            self.var_phone.set("phone: " + target)
        else:
            self.q.put(("warn", "Wi-Fi connect failed",
                        "Could not connect over Wi-Fi.\n\n"
                        "· On Android 11+: Developer options → Wireless "
                        "debugging (pair first)\n"
                        "· Older phones: plug in USB once and run "
                        "'adb tcpip 5555'\n"
                        "· Or just use USB — it works the same"))

    # ---- options panel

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

    def _toggle_root(self):
        on = self.var_root.get()
        config.set_option("root", on)
        self._event("root: %s" % ("on" if on else "off"))
        if on:
            self._thread(self._check_root)

    def _restart_hint(self):
        running = self.sup_thread and self.sup_thread.is_alive()
        return " — press Stop, then Start to apply it" if running else ""

    def _check_root(self):
        serial = config.pick_serial(config.load())
        if not serial:
            self._log("root will be checked once a phone is connected "
                      "(Check health)")
            return
        self._log("asking the phone for root — if it shows a prompt, "
                  "allow it ...")
        if root_granted(serial):
            self._log("root works")
        else:
            self.q.put(("warn", "No root access",
                        "The phone did not give root access.\n\n"
                        "· The phone must be rooted (e.g. with Magisk)\n"
                        "· In its root app, allow 'Shell' (com.android.shell)"
                        "\n\nFarming still works without root."))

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
                        "paste it below."))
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
            self.var_unlock.set("last unlock: —")

    def _btn_use_show(self):
        label = self.show_cb.get()
        sid = self._show_map.get(label)
        if not sid:
            self.q.put(("err", "Nothing selected",
                        "Pick a series from the list first. If it is empty, "
                        "paste a series link below it."))
            return
        self._use_show(sid)

    def _btn_use_url(self):
        raw = self.url_entry.get().strip()
        sid = config.hash_from_url(raw)
        if not sid:
            self.q.put(("err", "Bad link / hash",
                        "Paste the link from PocketFM (series page → Share "
                        "→ Copy link) or the show hash itself."))
            return
        self._use_show(sid)

    def _use_show(self, show_hash):
        self._thread(lambda: self._open_and_confirm(show_hash))

    def _open_and_confirm(self, show_hash):
        cfg = config.load()
        serial = config.pick_serial(cfg)
        if not serial:
            self.q.put(("err", "No phone",
                        "Connect the phone first (step 1)."))
            return
        self._log("opening the series page on the phone to read its "
                  "title ...")
        open_deeplink(serial, config.deeplink_for(show_hash))
        xml = _dump(serial, "series-title")
        guess = guess_title(xml)
        # a series set up before keeps its title; e.g. an ad hides the page
        guess = dict(config.saved_shows(cfg)).get(show_hash) or guess
        self.q.put(("confirm_series", serial, show_hash, guess))

    def _ask_confirm_series(self, serial, show_hash, guess):
        prompt = ("The phone shows this title:\n\n   %s\n\nIs this the "
                  "series to farm? Correct it if needed."
                  % (guess or "(could not read a title)"))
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
        self._log("reading the unlock frontier from the phone's cache "
                  "(this can take a minute) ...")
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
        if old and old != show_hash and os.path.exists(STATE_PATH):
            os.remove(STATE_PATH)  # stale checkpoint of the previous series
        config.save(cfg)
        self.var_series.set("series: " + title)
        self.q.put(("series_saved", old != show_hash))
        self._event("series saved: %r (show %s)" % (title, show_hash))
        if wall:
            self._event("wall (last unlocked): " + config.ep_label(*wall))
        else:
            self._event("wall: unknown yet — the watcher learns it from the "
                        "app on the first unlock")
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
                self.q.put(("state", "PLAYING (keeper)"))
                self._log("offers dry — playback window for %d s, then "
                          "farming resumes" % KEEPER_WINDOW)
                deadline = time.time() + KEEPER_WINDOW
                kproc = _spawn(worker_cmd("keeper"))
                with self.proc_lock:
                    self.proc = kproc
                while time.time() < deadline and not self.stop.is_set() \
                        and kproc.poll() is None:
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
        self._event("health check ...")
        adb_ok = bool(shutil.which("adb")) or (
            config.FROZEN and os.path.exists(
                os.path.join(getattr(sys, "_MEIPASS", ""), "adb", "adb.exe")))
        self._event("[ok  ] adb available" if adb_ok
                    else "[FAIL] adb not found (reinstall the app)")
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
        s = config.series(cfg)
        self._event("[ok  ] series configured: %s" % s["title"]
                    if s["title"] and s["show_hash"] else
                    "[FAIL] series NOT configured (step 2)")
        self._event("health check done")

    def _btn_open_logs(self):
        try:
            os.makedirs(LOGS_DIR, exist_ok=True)
            if os.name == "nt":
                os.startfile(LOGS_DIR)  # noqa: S606 — user's own log folder
            elif sys.platform == "darwin":
                subprocess.Popen(["open", LOGS_DIR])
            else:
                subprocess.Popen(["xdg-open", LOGS_DIR])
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


def main():
    try:
        root = tk.Tk()
    except tk.TclError as e:
        sys.stderr.write("could not open a window: %s\n" % e)
        return 1
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())