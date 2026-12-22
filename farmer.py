#!/usr/bin/env python3
"""farmer.py — PocketFM ad farmer: one CLI for the whole tool.

Typical flow on a fresh machine:
    python3 farmer.py connect          # pair with the phone (USB or Wi-Fi)
    python3 farmer.py series           # pick the series to farm
    python3 farmer.py run              # farm in this terminal (Ctrl-C stops)

Other commands: options, status, stop, doctor, install-service,
uninstall-service.

No credentials are needed or stored: the tool drives the phone's own,
already signed-in PocketFM app over ADB. The phone must have USB debugging
enabled (and PocketFM installed + signed in).
"""
import argparse
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in os.sys.path:
    os.sys.path.insert(0, HERE)
import config
from version import VERSION

SERVICE_NAME = "pocketfm-farmer"
CACHE = os.path.join(HERE, ".cache")
LOGS = os.path.join(HERE, "logs")
PIDFILE = os.path.join(HERE, ".supervisor.pid")
UNIT_PATH = os.path.expanduser(f"~/.config/systemd/user/{SERVICE_NAME}.service")


def sh(*args, timeout=30):
    return subprocess.run(list(args), capture_output=True, text=True, timeout=timeout)


def say(msg=""):
    print(msg, flush=True)


# ------------------------------------------------------------------ adb helpers

def _adb(serial, *args, timeout=30):
    cmd = ["adb"] + (["-s", serial] if serial else []) + list(args)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")


def _dump(serial, tag="farmer-ui"):
    """uiautomator dump -> XML string ('' on failure)."""
    os.makedirs(CACHE, exist_ok=True)
    remote = f"/sdcard/{tag}.xml"
    local = os.path.join(CACHE, f"{tag}.xml")
    # a dump that fails must not leave the previous screen to be read
    _adb(serial, "shell", "rm", "-f", remote, timeout=15)
    if os.path.exists(local):
        os.remove(local)
    _adb(serial, "shell", "uiautomator", "dump", remote, timeout=45)
    _adb(serial, "pull", remote, local, timeout=30)
    try:
        with open(local, encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError:
        return ""


def _open_deeplink(serial, url):
    _adb(serial, "shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
         "-d", url, config.ROUTING_ACT, timeout=40)
    time.sleep(8)


def pocketfm_installed(serial):
    r = _adb(serial, "shell", "pm", "list", "packages", config.PKG, timeout=20)
    return f"package:{config.PKG}" in (r.stdout or "")


def device_tuning(serial):
    """Keep the screen awake while charging and raise the sleep timeout.
    Best effort: some ROMs hide these settings."""
    for args in (["settings", "put", "global", "stay_on_while_plugged_in", "3"],
                 ["settings", "put", "system", "screen_off_timeout", "1800000"]):
        try:
            _adb(serial, "shell", *args, timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass


def other_instances():
    """Human-readable list of farmer processes already running here."""
    msgs = []
    lock = os.path.join(HERE, ".watcher.lock")
    try:
        fd = os.open(lock, os.O_RDWR | os.O_CREAT)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    except OSError:
        msgs.append("adwatch.py is running (watcher lock held)")
    pid = _supervisor_pid()
    if pid:
        msgs.append(f"supervisor.sh is running (pid {pid})")
    return msgs


def _supervisor_pid():
    try:
        with open(PIDFILE) as f:
            pid = int(f.read().strip())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ series selector

_NODE_RE = re.compile(r"<node[^>]*>")
_BOUNDS_RE = re.compile(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"')
_TITLE_SKIP_RE = re.compile(
    r"^(?:resume|continue|episode|season|listen|follow|download|review|watch|"
    r"unlock|play|pause|home|search|library|profile|more|see all|chapter|"
    r"sign ?in|log ?in|upgrade|subscribe|install|open|free|premium|ad-?free|"
    r"novel|audiobook|podcast|stor(?:y|ies)|complete|previous|all)\b", re.I)


def _ui_texts(xml):
    """[(text, cx, cy), ...] for every node that carries visible text."""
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


def _guess_title(xml):
    """Most likely series title on a show page: topmost plain-text node in
    the upper 60% of the screen that is not a known UI label. The caller
    shows it to the user for confirmation, so a wrong guess is recoverable."""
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


def _cache_shows(serial, out_path, timeout=300):
    """Run the edge scanner's show list; -> list of show entries or None."""
    cmd = [sys.executable or "python3", os.path.join(HERE, "edge_scan.py"),
           "--list-json", out_path]
    if serial:
        cmd += ["--serial", serial]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            return None
        with open(out_path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _set_wall(serial, show_hash):
    """(season, episode) of the last servable episode per the phone's cache,
    or None when the boundary is not (yet) visible."""
    out = os.path.join(CACHE, "wall.json")
    os.makedirs(CACHE, exist_ok=True)
    cmd = [sys.executable or "python3", os.path.join(HERE, "edge_scan.py"),
           "--show", show_hash, "--json", out]
    if serial:
        cmd += ["--serial", serial]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        with open(out, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if d.get("boundary_found"):
        return config.edge_episode(d.get("last_servable"))
    return None


def _confirm_title(serial, show_hash):
    """Open the show page on the phone, suggest a title, let the user accept
    or type the real one. -> title or None (cancelled)."""
    say("opening the series page on the phone to read its title ...")
    _open_deeplink(serial, config.deeplink_for(show_hash))
    titles = dict(config.saved_shows(config.load()))
    guess = titles.get(show_hash) or \
        _guess_title(_dump(serial, "series-title"))
    if guess in {t for h, t in titles.items() if h != show_hash}:
        guess = ""  # still showing the previous series
    say(f"  title on the phone looks like: {guess!r}" if guess
        else "  could not read a title off the screen")
    try:
        t = input(f"series title to farm [{guess}]: ").strip() or guess
    except EOFError:
        t = guess
    if not t:
        say("no title given; series not saved")
        return None
    return t


def _save_series(cfg, serial, show_hash, title):
    old = cfg["series"].get("show_hash") or ""
    config.remember_show(cfg, show_hash, title)  # keeps the previous one too
    cfg["series"]["title"] = title
    cfg["series"]["show_hash"] = show_hash
    cfg["series"]["deeplink"] = ""  # derived from show_hash by config.py
    rooted = config.option(cfg, "root")
    if rooted:
        say("reading where your unlocked episodes end from the phone's saved "
            "lists (root; this can take a minute) ...")
    wall = _set_wall(serial, show_hash)
    cfg["series"]["wall_season"] = wall[0] if wall else None
    cfg["series"]["wall_ep"] = wall[1] if wall else None
    back = config.switch_progress(old, show_hash, wall)
    config.save(cfg)
    if not wall and back.get("wall_ep") is not None:
        wall = back.get("wall_season") or 0, back["wall_ep"]
    say()
    say(f"series saved: {title!r}  (show {show_hash})")
    if wall:
        say("wall (last unlocked): " + (
            config.wall_label(back) if back else config.ep_label(*wall)))
    elif rooted:
        say("wall: not in the phone's saved lists yet — the farmer finds it "
            "on screen during the first unlock (or open the series' episode "
            "list in the PocketFM app, scroll to your last unlocked episode, "
            "and choose the series again)")
    else:
        say("wall: unknown yet — the farmer finds your last unlocked episode "
            "on screen during the first unlock")
    say()
    say("start farming:  python3 farmer.py run")


def _choose_from_cache(cfg, serial):
    out = os.path.join(CACHE, "shows.json")
    os.makedirs(CACHE, exist_ok=True)
    say("reading the shows cached on the phone (needs root) ...")
    shows = _cache_shows(serial, out)
    if shows is None:
        say("could not read the phone's PocketFM cache. This needs a rooted "
            "phone and:  python3 farmer.py options --root on")
        return False
    if not shows:
        say("no shows cached on the phone yet — open one in the PocketFM app "
            "first, or pick a series by URL/hash.")
        return False
    say()
    for i, e in enumerate(shows):
        f = e.get("frontier") or {}
        ls = f.get("last_servable")
        pos = (f"S{ls['season']} E{ls['episode']}"
               if ls and ls.get("season") is not None else "?")
        title = e["titles"][0] if e.get("titles") else ""
        say(f"  [{i + 1}] {e['show_id']}  {e.get('stories', '?')} episodes  "
            f"frontier {pos}  {title}")
    say()
    try:
        raw = input("which number? ").strip()
    except EOFError:
        return False
    if not raw.isdigit() or not (1 <= int(raw) <= len(shows)):
        say("not a valid choice")
        return False
    e = shows[int(raw) - 1]
    title = _confirm_title(serial, e["show_id"])
    if title is None:
        return False
    _save_series(cfg, serial, e["show_id"], title)
    return True


def _choose_by_url(cfg, serial):
    try:
        raw = input("series link (the app's Share → Copy link, or its "
                    "address on pocketfm.com): ").strip()
    except EOFError:
        return False
    h = config.hash_from_url(raw)
    if not h:
        say("that does not look like a PocketFM show URL or hash")
        return False
    title = _confirm_title(serial, h)
    if title is None:
        return False
    _save_series(cfg, serial, h, title)
    return True


def _open_app_search(serial, name):
    """Best effort: launch PocketFM, tap its search icon, type the query."""
    _adb(serial, "shell", "monkey", "-p", config.PKG,
         "-c", "android.intent.category.LAUNCHER", "1", timeout=20)
    time.sleep(6)
    xml = _dump(serial, "app-search")
    target = None
    for m in _NODE_RE.finditer(xml):
        tag = m.group(0)
        if not re.search(r"search", tag, re.I):
            continue
        b = _BOUNDS_RE.search(tag)
        if b:
            x1, y1, x2, y2 = map(int, b.groups())
            target = ((x1 + x2) // 2, (y1 + y2) // 2)
            break
    if target:
        _adb(serial, "shell", "input", "tap", str(target[0]), str(target[1]))
        time.sleep(2)
    else:
        say("  (could not find the search icon — tap it on the phone yourself)")
    safe = re.sub(r"([\\'\"`$&|;<>()])", r"\\\1", name.replace(" ", "%s"))
    _adb(serial, "shell", "input", "text", safe, timeout=20)


def _choose_by_search(cfg, serial):
    try:
        name = input("series name to search: ").strip()
    except EOFError:
        return False
    if not name:
        return False
    os.makedirs(CACHE, exist_ok=True)
    before = {e["show_id"] for e in
              (_cache_shows(serial, os.path.join(CACHE, "shows-before.json")) or [])}
    say("opening PocketFM search on the phone ...")
    _open_app_search(serial, name)
    say("on the phone: tap your series, then open its episode list "
        "(Episodes tab / scroll the list once).")
    try:
        input("press Enter when the series page is open ...")
    except EOFError:
        return False
    after = _cache_shows(serial, os.path.join(CACHE, "shows-after.json")) or []
    new = [e for e in after if e["show_id"] not in before]
    if len(new) == 1:
        e = new[0]
        say(f"found it: {e['show_id']}")
        title = _confirm_title(serial, e["show_id"])
        if title is None:
            return False
        _save_series(cfg, serial, e["show_id"], title)
        return True
    if len(new) > 1:
        say("more than one new show appeared in the cache:")
        for i, e in enumerate(new):
            say(f"  [{i + 1}] {e['show_id']}  {e['titles'][0] if e.get('titles') else ''}")
        try:
            raw = input("which number? ").strip()
        except EOFError:
            return False
        if raw.isdigit() and 1 <= int(raw) <= len(new):
            e = new[int(raw) - 1]
            title = _confirm_title(serial, e["show_id"])
            if title is None:
                return False
            _save_series(cfg, serial, e["show_id"], title)
            return True
        say("not a valid choice")
        return False
    say("could not identify the show from the phone's cache — let's use the "
        "show URL/hash instead.")
    return _choose_by_url(cfg, serial)


def cmd_series(a):
    cfg = config.load()
    busy = other_instances()
    if busy:
        say("warning: something is already driving the phone:")
        for m in busy:
            say(f"  - {m}")
        say("the selector navigates the app UI and would fight it for the "
            "screen. Stop it first (python3 farmer.py stop) or continue at "
            "your own risk.")
        try:
            ans = input("continue anyway? [y/N] ").strip().lower()
        except EOFError:
            ans = ""
        if ans != "y":
            return
    serial = config.pick_serial(cfg)
    if not serial:
        sys.exit("no phone connected — run:  python3 farmer.py connect [ip:port]")
    say(f"phone: {serial}")
    say()
    say("pick the PocketFM series to farm:")
    say("  [1] paste the series' link (PocketFM app → Share → Copy link, or "
        "its address on pocketfm.com)")
    say("  [2] list the shows cached on the phone (rooted phones only)")
    say("  [3] search a series by name on the phone (rooted phones only)")
    try:
        choice = input("choice [1-3, default 1]: ").strip() or "1"
    except EOFError:
        choice = "1"
    ok = {"1": _choose_by_url, "2": _choose_from_cache,
          "3": _choose_by_search}.get(choice)
    if not ok:
        say("not a valid choice")
        return
    ok(cfg, serial)


# ------------------------------------------------------------------ connect / run / status / stop

def cmd_connect(a):
    cfg = config.load()
    target = (a.target or "").strip()
    if target:
        if re.fullmatch(r"[^:\s]+:\d+", target):
            say(f"adb connect {target} ...")
            r = sh("adb", "connect", target, timeout=20)
            say((r.stdout or r.stderr).strip())
            cfg["device"]["wifi"] = target
            cfg["device"]["serial"] = ""
            cfg["device"]["auto"] = False
        else:
            cfg["device"]["serial"] = target
            cfg["device"]["wifi"] = ""
            cfg["device"]["auto"] = False
    devs = config.adb_devices()
    if not devs:
        say("no adb devices visible.")
        say("  USB:  enable Developer options → USB debugging on the phone,")
        say("        plug it in, accept the RSA fingerprint prompt, retry.")
        say("  Wi-Fi: enable Wireless debugging (or run `adb tcpip 5555` once")
        say("        over USB), then:  python3 farmer.py connect <phone-ip>:5555")
        if target:
            config.save(cfg)
            say(f"(saved {target!r} as the device anyway)")
        sys.exit(1)
    for s, st in devs.items():
        say(f"  {s}  [{st}]")
    serial = target if target in devs else config.pick_serial(cfg)
    if not serial:
        say("several devices attached — re-run with the one you mean:")
        say(f"  python3 farmer.py connect <serial or ip:port>")
        if target:
            config.save(cfg)
        sys.exit(1)
    if devs.get(serial) != "device":
        say(f"device {serial} is attached but not usable (state: "
            f"{devs.get(serial)} — unauthorized? accept the prompt on the phone)")
        sys.exit(1)
    config.save(cfg)
    say(f"device saved: {serial}")
    if not pocketfm_installed(serial):
        say("warning: PocketFM is not installed on this phone. Install it and "
            "sign in before farming.")
    else:
        say("PocketFM: installed")
    device_tuning(serial)
    say("screen kept awake while charging; sleep timeout raised (best effort)")
    say()
    say("next:  python3 farmer.py series")


def cmd_run(a):
    cfg = config.load()
    config.require_series(cfg)  # friendly error when nothing is configured
    sup = os.path.join(HERE, "supervisor.sh")
    if not os.path.exists(sup):
        sys.exit(f"missing {sup}")
    proc = subprocess.Popen(["bash", sup], start_new_session=True)
    say("supervisor running in this terminal — Ctrl-C stops it "
        "(or use: python3 farmer.py status / stop, and install-service for 24/7)")
    try:
        proc.wait()
    except KeyboardInterrupt:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            proc.terminate()
        proc.wait()


def _procs_for_here(*patterns):
    """PIDs of processes whose cmdline mentions one of the patterns AND this
    checkout's path (so other checkouts are not touched)."""
    pids = []
    try:
        out = sh("pgrep", "-af", "|".join(patterns), timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return pids
    me = os.getpid()
    for line in out.splitlines():
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        pid, cmd = int(parts[0]), parts[1]
        if pid == me or HERE in cmd:
            pids.append((pid, cmd))
    return pids


def cmd_status(a):
    cfg = config.load()
    d, s = config.device(cfg), config.series(cfg)
    say("config")
    say(f"  device : serial={d['serial'] or '-'} wifi={d['wifi'] or '-'} "
        f"auto={d['auto']}")
    if s["title"]:
        wall = (config.ep_label(*s["wall"]) if s["wall"] else "unknown")
        say(f"  series : {s['title']!r}  show={s['show_hash']}  wall={wall}")
    else:
        say("  series : not configured (run: python3 farmer.py series)")
    serial = config.pick_serial(cfg)
    say(f"  phone  : {serial}" if serial else "  phone  : NOT reachable")
    say()
    say("processes")
    procs = _procs_for_here("supervisor.sh", "adwatch.py", "keeper.py")
    if procs:
        for pid, cmd in procs:
            say(f"  pid {pid}: {cmd[:90]}")
    else:
        say("  nothing running")
    if os.path.exists(UNIT_PATH):
        try:
            active = sh("systemctl", "--user", "is-active", SERVICE_NAME,
                        timeout=10).stdout.strip()
            say(f"  systemd service: installed ({active})")
        except (OSError, subprocess.SubprocessError):
            say("  systemd service: unit file present")
    say()
    for name in ("adwatch.log", "keeper.log", "supervisor.log"):
        p = os.path.join(LOGS, name)
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()[-5:]
                if lines:
                    say(f"last {name}:")
                    for ln in lines:
                        say("  " + ln.rstrip()[:150])
            except OSError:
                pass
    ks = os.path.join(LOGS, "keeper-status.json")
    if os.path.exists(ks):
        try:
            with open(ks, encoding="utf-8") as f:
                st = json.load(f)
            say(f"keeper: {st.get('status')} | {st.get('playing')} | "
                f"failures={st.get('consecutive_failures')}")
        except (OSError, ValueError):
            pass


def cmd_stop(a):
    stopped = []
    if os.path.exists(UNIT_PATH):
        try:
            r = sh("systemctl", "--user", "stop", SERVICE_NAME, timeout=15)
            if r.returncode == 0:
                stopped.append(f"systemd service {SERVICE_NAME}")
            else:
                say(f"(systemctl --user stop failed: {(r.stderr or '').strip()})")
        except (OSError, subprocess.SubprocessError):
            pass
    pid = _supervisor_pid()
    if pid:
        os.kill(pid, signal.SIGTERM)
        deadline = time.time() + 15
        while time.time() < deadline and _supervisor_pid():
            time.sleep(0.5)
        stopped.append(f"supervisor pid {pid}")
    for p_pid, cmd in _procs_for_here("adwatch.py", "keeper.py"):
        try:
            os.kill(p_pid, signal.SIGTERM)
            stopped.append(f"{cmd.split()[0].split('/')[-1]} pid {p_pid}")
        except OSError:
            pass
    if stopped:
        say("stopped: " + ", ".join(stopped))
    else:
        say("nothing was running")


def cmd_doctor(a):
    cfg = config.load()
    d, s = config.device(cfg), config.series(cfg)

    def line(ok, msg):
        say(f"[{'ok  ' if ok else 'WARN' if ok is None else 'FAIL'}] {msg}")

    adb = shutil.which("adb")
    line(bool(adb), f"adb: {adb or 'NOT FOUND — install Android platform-tools'}")
    devs = config.adb_devices()
    serial = config.pick_serial(cfg)
    line(bool(serial), f"phone reachable: {serial or 'no'}"
         + (f" (attached: {', '.join(devs) or 'none'})" if not serial else ""))
    if serial:
        line(pocketfm_installed(serial), "PocketFM installed on the phone")
        try:
            r = _adb(serial, "shell", "settings", "get", "global",
                     "stay_on_while_plugged_in", timeout=15)
            v = (r.stdout or "").strip()
            line(v == "3", f"stay_on_while_plugged_in={v or '?'} (want 3; "
                           "farmer.py connect sets it)")
            r = _adb(serial, "shell", "settings", "get", "system",
                     "screen_off_timeout", timeout=15)
            v = (r.stdout or "").strip()
            line(v.isdigit() and int(v) >= 600000,
                 f"screen_off_timeout={v or '?'} ms (want >= 600000)")
        except (OSError, subprocess.SubprocessError):
            line(None, "could not read screen settings")
        if not config.option(cfg, "root"):
            line(True, "root option: off")
        else:
            ok = _root_granted(serial)
            line(ok or None, "root option: on and working" if ok else
                 "root option: on, but the phone did not allow su (the "
                 "watcher still works, it learns the wall from the UI)")
    if not config.option(cfg, "uiautomator2"):
        line(True, "uiautomator2 option: off")
    else:
        ok = config.uiautomator2_available()
        on_phone = ok and serial and config.u2_phone_state(serial) == "installed"
        line(bool(on_phone) or None,
             "uiautomator2 option: on" if on_phone else
             "uiautomator2 option: on, but not installed; using the slower "
             "normal control (" + (
                 "python3 farmer.py options --install-uiautomator2" if ok else
                 "pip install uiautomator2") + ")")
    line(True, "keep-playing option: "
         + ("on" if config.option(cfg, "keep_playing") else "off"))
    line(bool(s["title"] and s["show_hash"]),
         f"series configured: {s['title']!r}" if s["title"] else
         "series NOT configured (run: python3 farmer.py series)")
    busy = other_instances()
    line(not busy, "; ".join(busy) if busy else "no other farmer instance running")
    say()
    say("doctor done")


def _root_granted(serial):
    try:
        # the first time, the phone's root app shows a prompt
        r = _adb(serial, "shell", "su", "-c", "id", timeout=40)
        return "uid=0" in (r.stdout or "")
    except (OSError, subprocess.SubprocessError):
        return False


def cmd_options(a):
    for name in ("uiautomator2", "root", "keep_playing"):
        want = getattr(a, name)
        if want:
            config.set_option(name, want == "on")
    if a.remove_uiautomator2:
        if other_instances():
            sys.exit("the farmer is running; stop it first: "
                     "python3 farmer.py stop")
        config.set_option("uiautomator2", False)
        serial = config.pick_serial(config.load())
        if not serial:
            sys.exit("no phone reachable; connect it first")
        if not config.remove_u2_helper(serial):
            sys.exit("could not remove uiautomator2 from the phone")
        say("uiautomator2 removed from the phone")
    if a.install_uiautomator2:
        if other_instances():
            sys.exit("the farmer is running; stop it first: "
                     "python3 farmer.py stop")
        if not config.uiautomator2_available():
            sys.exit("this computer does not have it yet: "
                     "pip install uiautomator2")
        serial = config.pick_serial(config.load())
        if not serial:
            sys.exit("no phone reachable; connect it first")
        say(config.U2_ABOUT)
        say()
        say("installing it on the phone ...")
        error = config.install_u2_helper(serial)
        if error:
            sys.exit(f"could not install it: {error}\n"
                     "farming still works, with the slower normal control")
        config.set_option("uiautomator2", True)
        say("installed and working")
    cfg = config.load()
    for name in ("uiautomator2", "root", "keep_playing"):
        say(f"{name.replace('_', '-'):13}: {'on' if config.option(cfg, name) else 'off'}")
    if a.uiautomator2 == "on" and not config.uiautomator2_available():
        say("note: uiautomator2 is not installed yet (pip install uiautomator2)")
    elif a.uiautomator2 == "on":
        say("it is used only if its script is on the phone "
            "(--install-uiautomator2 puts it there)")
    if a.uiautomator2 or a.root:
        say("a running farmer picks this up after a restart")
    if a.keep_playing == "on":
        say("when no ads are available, the farmer plays your series.")
        say(config.KEEP_PLAYING_WHY)
    elif a.keep_playing == "off":
        say("when no ads are available, the farmer waits without playing")
    if a.keep_playing:
        say("a running farmer picks this up by itself")


def cmd_install_service(a):
    cfg = config.load()
    d = config.device(cfg)
    script = os.path.join(HERE, "supervisor.sh")
    lines = [
        "[Unit]",
        f"Description=PocketFM ad farmer ({SERVICE_NAME})",
        "",
        "[Service]",
        "Type=simple",
        f"WorkingDirectory={HERE}",
    ]
    if d["wifi"]:
        adb = shutil.which("adb")
        if adb:
            lines.append(f"ExecStartPre=-{adb} connect {d['wifi']}")
    lines += [
        f'ExecStart=/usr/bin/env bash "{script}"',
        "Restart=on-failure",
        "RestartSec=15",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    os.makedirs(os.path.dirname(UNIT_PATH), exist_ok=True)
    with open(UNIT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    say(f"wrote {UNIT_PATH}")
    try:
        sh("systemctl", "--user", "daemon-reload", timeout=15)
        r = sh("systemctl", "--user", "enable", SERVICE_NAME, timeout=15)
        if r.returncode != 0:
            say(f"enable failed: {(r.stderr or '').strip()}")
            sys.exit(1)
        say(f"service {SERVICE_NAME} enabled (starts at login)")
        if a.start:
            r = sh("systemctl", "--user", "start", SERVICE_NAME, timeout=15)
            if r.returncode != 0:
                say(f"start failed: {(r.stderr or '').strip()}")
                sys.exit(1)
            say("service started")
    except (OSError, subprocess.SubprocessError) as e:
        say(f"could not talk to systemd --user ({e}). The unit file is written; "
            f"on your desktop run:")
        say(f"  systemctl --user daemon-reload && "
            f"systemctl --user enable --now {SERVICE_NAME}")
        say("to also start it before login (without opening a session):")
        say("  loginctl enable-linger $USER")
        sys.exit(1)
    say()
    say(f"logs: {os.path.join(LOGS, 'supervisor.log')} and "
        f"{os.path.join(LOGS, 'adwatch.log')}")
    say(f"stop:  python3 farmer.py stop   (or systemctl --user stop {SERVICE_NAME})")


def cmd_uninstall_service(a):
    if not os.path.exists(UNIT_PATH):
        say(f"no service installed ({UNIT_PATH} not found)")
        return
    try:
        sh("systemctl", "--user", "disable", "--now", SERVICE_NAME, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass
    os.remove(UNIT_PATH)
    try:
        sh("systemctl", "--user", "daemon-reload", timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass
    say(f"removed {UNIT_PATH}")


# ------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser(
        description="PocketFM ad farmer — drive a signed-in phone over ADB.",
        epilog="flow: connect → series → run (or install-service for 24/7)")
    ap.add_argument("--version", action="version", version="PocketFM Farmer " + VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("connect", help="pair with the phone and save the device")
    p.add_argument("target", nargs="?",
                   help="USB serial, or ip:port for Wi-Fi adb")
    p.set_defaults(func=cmd_connect)

    p = sub.add_parser("series", help="pick the series to farm (interactive)")
    p.set_defaults(func=cmd_series)

    p = sub.add_parser("options", help="show or switch the optional features")
    p.add_argument("--uiautomator2", choices=("on", "off"),
                   help="faster taps and screen reads")
    p.add_argument("--root", choices=("on", "off"),
                   help="read PocketFM's cached episode list with su")
    p.add_argument("--keep-playing", choices=("on", "off"),
                   help="play the series while no ads are available, to "
                        "unlock the free chapters")
    p.add_argument("--install-uiautomator2", action="store_true",
                   help="copy its script to the phone and switch it on")
    p.add_argument("--remove-uiautomator2", action="store_true",
                   help="switch it off and delete its helper from the phone")
    p.set_defaults(func=cmd_options)

    p = sub.add_parser("run", help="farm in this terminal (Ctrl-C to stop)")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("status", help="show config, processes and recent logs")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("stop", help="stop farming (supervisor + children)")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("doctor", help="check adb, phone, app and settings")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("install-service", help="install the systemd user service")
    p.add_argument("--start", action="store_true", help="also start it now")
    p.set_defaults(func=cmd_install_service)

    p = sub.add_parser("uninstall-service", help="remove the systemd user service")
    p.set_defaults(func=cmd_uninstall_service)

    a = ap.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()