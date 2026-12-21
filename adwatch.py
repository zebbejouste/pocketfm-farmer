#!/usr/bin/env python3
"""PocketFM ad-unlock farmer — state-machine driver.

Single process, explicit states, screen fingerprinting, checkpointing, and
fused device signals (top activity, media position advance, process alive).

States:
  NAVIGATING — on the series page, hunting toward the CTA ("unlock with ads")
               button at the unlock edge
  CHAIN      — CTA tapped; overlay(s) cycling; closing end-cards
  PLAYING    — media playing, nothing actionable; wait
  RECOVER    — screen unknown / other app / ANR: back, then deep-link relaunch

The target series and the device come from config.json (see farmer.py).
Checkpoint: state.json (state, counters, wall position) reloaded on restart.
"""
import re, subprocess, time, os, json, datetime
try:
    import fcntl  # POSIX advisory locks
except ImportError:  # Windows: msvcrt byte locks instead
    fcntl = None
    import msvcrt
sys_path = os.path.dirname(os.path.abspath(__file__))
if sys_path not in os.sys.path:
    os.sys.path.insert(0, sys_path)
import config
import devui

CFG = config.load()
SER = config.require_series(CFG)
U2 = devui.U2()  # fast-path driver; .ok False → adb fallback

SCR = os.path.join(config.DATA_DIR, ".cache")
os.makedirs(SCR, exist_ok=True)  # u.xml staging; must exist for adb pull
HERE = os.path.dirname(os.path.abspath(__file__))
os.makedirs(os.path.join(config.DATA_DIR, "logs"), exist_ok=True)
LOG = os.environ.get("ADB_LOG", os.path.join(config.DATA_DIR, "logs", "adwatch.log"))
STATE_PATH = os.path.join(config.DATA_DIR, "state.json")

# Single-instance guard: only one watcher may drive the phone. A second
# instance (manual run alongside the systemd service, or a racing relaunch)
# exits with rc=1 — never rc=0, so it cannot trigger a keeper playback window.
_WATCHER_LOCK = open(os.path.join(config.DATA_DIR, ".watcher.lock"), "w+")
try:
    if fcntl:
        fcntl.flock(_WATCHER_LOCK, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:  # Windows: lock one byte of the file
        _WATCHER_LOCK.write("0")
        _WATCHER_LOCK.flush()
        _WATCHER_LOCK.seek(0)
        msvcrt.locking(_WATCHER_LOCK.fileno(), msvcrt.LK_NBLCK, 1)
except OSError:
    print(f"{time.strftime('%H:%M:%S')} another adwatch.py holds the lock; exiting",
          flush=True)
    raise SystemExit(1)
PLOG = os.path.join(config.DATA_DIR, "logs", "progress.log")
PKG = config.PKG
ROUTING_ACT = config.ROUTING_ACT
# Device: configured USB serial / wifi address (env ADB_SERIAL / ADB_WIFI win).
# Empty string = not configured; the adb() helper below then falls back to the
# single attached device, and never touches an unconfigured multi-device host.
DEV = config.device(CFG)
USB_SERIAL = DEV["serial"]
WIFI_ADDR = DEV["wifi"]
# Target series: title + deep link from config.json (farmer.py series writes it).
SERIES_TITLE = SER["title"]
SERIES_TITLE_RE = re.compile(re.escape(SERIES_TITLE), re.I)
SERIES_DEEPLINK = SER["deeplink"]
SHOW_HASH = SER["show_hash"]

# Overlay (interstitial) activity markers, one per SDK seen in the wild
OVERLAY_MARKERS = (
    "applovin.adview.AppLovinFullscreenActivity",
    "google.android.gms.ads.AdActivity",
    "bidmachine", "inmobi.ads", "vungle.ads", "ogury.ad",
    "pubmatic.sdk", "unity3d.ads", "facebook.ads.AudienceNetwork",
    "chartboost.sdk", "InneractiveFullscreenAdActivity",
    "moloco", "LandingStyleable", "mbridge", "mintegral", "pubnative",
    "sg.bigo.ads",
)

# Two live CTA variants: "Unlock N free episodes with M more ads" and
# "Unlock N Episodes with M more ad" (no "free", capital E). Requiring "free"
# made the hunter blind to the second variant — it scrolled past a visible
# banner for hours (wedge oscillation). Optional "free" + case-insensitive.
CTA_RE = r'(?i)text="[^"]*Unlock \d+ (?:free )?(?:episode|item)[^"]*"'

def adb(*args, timeout=30):
    serial = None
    try:
        out = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=10).stdout
        if USB_SERIAL and f"{USB_SERIAL}\tdevice" in out:
            serial = USB_SERIAL
        elif WIFI_ADDR and f"{WIFI_ADDR}\tdevice" in out:
            serial = WIFI_ADDR
        elif DEV["auto"]:
            attached = [l.split("\t")[0] for l in out.splitlines()[1:]
                        if l.strip().endswith("\tdevice")]
            serial = attached[0] if len(attached) == 1 else "DISCONNECTED"
        else:
            serial = "DISCONNECTED"  # fail safely; never touch another device
    except Exception:
        pass
    cmd = ["adb", "-s", serial, *args] if serial else ["adb", *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)

def log(msg):
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")

def tap(x, y):
    if U2.ok and U2.click(x, y):
        log(f"tap {x},{y} (u2)")
        return
    adb("shell", "input", "tap", str(int(x)), str(int(y)))
    log(f"tap {x},{y}")

def dump(retries=3):
    # Fast path: u2 dump is ~0.2 s vs ~12 s over adb
    if U2.ok:
        try:
            xml = U2.dump()
            # Ad screens are often tiny. Don't second-guess them with adb:
            # its dump cannot run while the u2 helper does.
            if "<node" in xml:
                return xml
        except Exception:
            U2.ok = False
    for i in range(retries):
        adb("shell", "uiautomator", "dump", "/sdcard/u.xml", timeout=45)
        adb("pull", "/sdcard/u.xml", f"{SCR}/u.xml")
        try:
            with open(f"{SCR}/u.xml", encoding="utf-8", errors="ignore") as f:
                xml = f.read()
            if len(xml) > 5000:
                return xml
        except FileNotFoundError:
            pass
        time.sleep(3)
    return ""

def node_bounds(xml, pattern):
    """Return (cx, cy) of first node whose attributes match regex pattern, else None."""
    for m in re.finditer(r"<node[^>]*>", xml):
        tag = m.group(0)
        if re.search(pattern, tag):
            b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', tag)
            if b:
                x1, y1, x2, y2 = map(int, b.groups())
                if x2 > x1 and y2 > y1:
                    return (x1 + x2) // 2, (y1 + y2) // 2
    return None

# ---- the close-button detector (ported from press_close.py) ----
CLOSE_ID_RE = re.compile(r"(^|[/_:.\-])(close|dismiss)([_.\-]|$)", re.I)
CLOSE_LABEL_RE = re.compile(r"^\s*(close( button| ad)?|dismiss|[x×✕✖╳›»→‹«]|(?:[×✕✖╳x]|›|»)\s*close)\s*$", re.I)
AVOID_RE = re.compile(r"\b(install|download|open|learn more|visit|get|sign up|buy)\b", re.I)

def parse_nodes_lite(xml):
    """Yield (attrs_dict, center_xy) for every sizeable node in a uiautomator dump."""
    for m in re.finditer(r"<node[^>]*>", xml):
        tag = m.group(0)
        attrs = dict(re.findall(r'(\w[\w-]*)="([^"]*)"', tag))
        b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', tag)
        if not b:
            continue
        x1, y1, x2, y2 = map(int, b.groups())
        if x2 <= x1 or y2 <= y1:
            continue
        yield attrs, ((x1 + x2) // 2, (y1 + y2) // 2)

def find_close_button(xml, corner_allowed=False):
    """Most likely close (X) button on screen, or None.
    1. resource-id / content-desc / text saying close/dismiss/X (any position)
    2. a small square-ish clickable unlabeled node near any screen edge
       (orientation-aware: dims read from the dump's root node) — only when
       corner_allowed: on the app's own pages this heuristic otherwise taps
       innocent edge icons like the mute toggle (observed)."""
    dims = re.search(r'bounds="\[0,0\]\[(\d+),(\d+)\]"', xml)
    SW = int(dims.group(1)) if dims else 1080
    SH = int(dims.group(2)) if dims else 2340

    def ok(attrs):
        return not AVOID_RE.search(attrs.get("text", "") + " " + attrs.get("content-desc", ""))
    explicit, corner = [], []
    for attrs, center in parse_nodes_lite(xml):
        if not ok(attrs):
            continue
        rid = attrs.get("resource-id", "")
        desc = attrs.get("content-desc", "")
        text = attrs.get("text", "")
        if CLOSE_ID_RE.search(rid) or CLOSE_LABEL_RE.match(desc) or CLOSE_LABEL_RE.match(text):
            explicit.append((attrs, center))
            continue
        if not corner_allowed:
            continue
        if attrs.get("clickable") != "true" or text or desc:
            continue
        b = attrs.get("bounds", "")
        bm = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", b)
        if not bm:
            continue
        w, h = int(bm.group(3)) - int(bm.group(1)), int(bm.group(4)) - int(bm.group(2))
        x, y = center
        edge = (y < SH * 0.15 or y > SH * 0.85 or
                x < SW * 0.15 or x > SW * 0.85)
        if 30 <= w <= 200 and 30 <= h <= 200 and 0.6 <= w / h <= 1.6 and edge:
            corner.append((attrs, center))
    if explicit:
        explicit.sort(key=lambda t: (t[0].get("clickable") != "true", t[1][1]))
        return explicit[0][1]
    corner.sort(key=lambda t: t[1][1])
    return corner[0][1] if corner else None

# ---------------------------------------------------------------- fused signals

def focus():
    out = adb("shell", "dumpsys", "window").stdout or ""
    lines = re.findall(r"mCurrentFocus=Window\{[^}]*\}", out)
    if lines and "Application Not Responding" in lines[-1]:
        return "anr"
    m = re.search(r"mCurrentFocus=Window\{[^}]* (\S+)\}", lines[-1]) if lines else None
    return m.group(1) if m else "?"

def top_activity():
    out = adb("shell", "dumpsys", "activity", "activities").stdout or ""
    m = re.search(r"topResumedActivity=ActivityRecord\{([^}]*)\}", out)
    if not m:
        m = re.search(r"mResumedActivity:ActivityRecord\{([^}]*)\}", out)
    if not m:
        return "?"
    # The record body is "hash u0 pkg/.Activity t1076": the package token is
    # the one containing "/". The old greedy regex backtracked onto the
    # trailing task id ("t1076"), so classify()'s marker-in-top and top_pkg
    # checks were blind — focus() transients then misfired other_app and ad
    # screens fell through to unknown (recovery spiral).
    for tok in m.group(1).split():
        if "/" in tok:
            return tok
    return "?"

def media_snapshot():
    out = adb("shell", "dumpsys", "media_session").stdout or ""
    st = re.search(r"state=PlaybackState \{[^}]*?state=(\d)", out)
    pos = re.findall(r"position=(\d+)", out)
    # full description line: "S8 E104 – Nitro, <Series Title>, null" —
    # the show title after the comma is needed for has_target_session
    d = re.findall(r"description=(S\d+ E\d+[^\n]*)", out)
    desc = re.sub(r",\s*null\s*$", "", d[-1].strip()) if d else ""
    return {
        "state": int(st.group(1)) if st else 0,
        "position": int(pos[-1]) if pos else None,
        "desc": desc,
    }

def app_alive():
    out = adb("shell", "pidof", PKG).stdout or ""
    return bool(out.strip())

# ---------------------------------------------------------------- checkpoint

CKPT_DEFAULT = {
    "state": "NAVIGATING",
    "season_jumps": 0,
    "hunt_swipes": 0,
    "chains": 0,
    "wedged_streak": 0,
    "last_unlock": 0,
    # Wall = last unlocked (season, episode). Seeded from config (the series
    # selector sets it from the app's cached episode list when it can read
    # it); None until known — the watcher then relies on the app's own
    # season-lock text and learns the wall from the UI on the first CTA.
    "wall_season": SER["wall"][0] if SER["wall"] else None,
    "wall_ep": SER["wall"][1] if SER["wall"] else None,
    "quota_hits": 0,    # consecutive "Unable to Load Video" sheets (reward quota dry)
    "quota_resume_at": 0,  # epoch: when the daily ad limit resets (0 = farming allowed)
    "quota_set_at": 0,     # when the limit sheet was last parsed (gate lapses at the next midnight)
    "quota_probe_at": 0,   # epoch: next periodic probe of a parked gate (0 = probe now)
}

# While a daily-limit gate is parked, re-test it this often: the sheet can lie
# (observed: a round "18 hours (64800s)" gate parked 13h while banner ads
# still unlocked). One probe per interval costs at most a single ad cycle —
# a real cap re-parks itself via the daily_limit sheet handler.
QUOTA_PROBE_INTERVAL = 900

def save_ckpt(st):
    try:
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump({**st, "ts": time.strftime("%m-%d %H:%M:%S")}, f)
        os.replace(tmp, STATE_PATH)  # atomic: a hard kill never leaves a
    except OSError:                  # half-written checkpoint behind
        pass

def load_ckpt():
    try:
        with open(STATE_PATH) as f:
            d = json.load(f)
        ck = dict(CKPT_DEFAULT)
        for k in ck:
            if k in d:
                ck[k] = d[k]
        return ck
    except Exception:
        return dict(CKPT_DEFAULT)

# ---------------------------------------------------------------- classifier

def classify(f, top, xml):
    """Return one of: anr, permission, other_app, overlay, player, rewards,
    home, series, unknown. Never raises."""
    if f == "anr" or "anr" in top:
        return "anr"
    top_pkg = top.split("/")[0] if top else ""
    if PKG not in f and "pocketfm" not in f and top_pkg != PKG:
        if "permissioncontroller" in f:
            return "permission"
        return "other_app"
    if "permissioncontroller" in f:
        return "permission"
    if any(marker in f or marker in top for marker in OVERLAY_MARKERS):
        return "overlay"
    if not xml:
        return "unknown"
    if node_bounds(xml, r'content-desc="Collapse Player"'):
        return "player"
    if node_bounds(xml, r'text="FREQUENTLY ASKED QUESTIONS"') or \
       node_bounds(xml, r'text="Know more"'):
        return "rewards"
    # Reward-ack sheet: "Unable to Load Video / Couldn't load the video.
    # Please try again." with Try again / Try Later — the ad (quota) failure
    # sheet. Must be checked before the series branch: the episode labels
    # behind the sheet match the S#E# fallback and misroute to hunt_series.
    if node_bounds(xml, r'text="Unable to Load Video"'):
        return "quota_sheet"
    # Daily-limit sheet: "Episodes N–M Unlocked" + "Daily ad limit exhausted /
    # Come back in Xh Ym Zs" + "Resume Episode N". Also behind a series page,
    # so it must be matched before the S#E# fallback.
    # coin-cap variant "Maximum Coins limit Reached / Come back
    # in 3 hours / Okay" — same come-back semantics as the ad-limit sheet, so
    # it reuses the daily_limit machinery. Unrecognized, it fell into unknown
    # and the watcher churned Back/recover every ~90s instead of idling.
    if node_bounds(xml, r'text="Daily ad limit exhausted"') or \
       node_bounds(xml, r'text="Maximum [Cc]oins [Ll]imit[^"]*"'):
        return "daily_limit"
    if node_bounds(xml, r'text="Continue watching ads"') or \
       node_bounds(xml, r'text="Ad-watching progress saved"'):
        return "progress_sheet"
    if node_bounds(xml, r'text="Continue [Pp]laying"'):
        return "home"
    if node_bounds(xml, CTA_RE) or node_bounds(xml, r'text="Season \d+"') or \
       node_bounds(xml, r'text="Resume"') or re.search(r"S\d+ E\d+", xml):
        return "series"
    if node_bounds(xml, r'text="' + re.escape(SERIES_TITLE) + r'[^"]*"'):
        return "series"  # partial render of the series page
    # Splash / interstitial with a "Close ad" X (skippable cold-start ad)
    if node_bounds(xml, r'content-desc="Close ad"'):
        return "overlay"
    return "unknown"

# ---------------------------------------------------------------- recovery

def recover_to_app():
    log(f"recover: deep-link relaunch to {SERIES_TITLE} page")
    adb("shell", "am", "force-stop", "com.android.vending")  # kill CTA Play pages
    adb("shell", "am", "force-stop", "org.lineageos.jelly")  # kill ad CTA browser pages
    adb("shell", "input", "keyevent", "224")  # wake
    time.sleep(2)
    adb("shell", "input", "swipe", "540", "2000", "540", "600", "250")  # past lock screen
    time.sleep(2)
    # Deep link straight to the series page; explicit component so the https
    # URL cannot open in a browser (no app-link verification on this build).
    adb("shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
        "-d", SERIES_DEEPLINK, ROUTING_ACT)
    # The shows page can take >15 s to render; poll several dumps before
    # falling back (one early dump → unknown → Back exits the app → relaunch
    # race).
    for _ in range(4):
        xml = dump()
        # Require real series-page markers: the bare series title /
        # "Continue Playing" text also appears on the HOME screen, and that
        # false positive once parked the watcher on home for hours.
        if node_bounds(xml, CTA_RE) or re.search(r"S\d+ E\d+", xml) or \
           node_bounds(xml, r'text="Episodes"') or \
           node_bounds(xml, r'text="Season \d+"'):
            # give the mini-player/media session a moment to establish, else
            # the over-jump guard samples "no session" and loops
            time.sleep(10)
            return True
        time.sleep(6)
    # Fallback: launcher + card tap (original only, never the decoy series)
    adb("shell", "monkey", "-p", PKG, "-c", "android.intent.category.LAUNCHER", "1")
    time.sleep(15)
    xml = dump()
    n = node_bounds(xml, r'text="' + re.escape(SERIES_TITLE) + r'[^"]*"')
    if n and node_bounds(xml, r'text="Continue [Pp]laying"'):
        tap(*n)
        time.sleep(10)
        return True
    if n:
        tap(*n)
        time.sleep(10)
        return True
    if node_bounds(xml, r'text="Episodes"'):
        return True
    tap(270, 1100)
    time.sleep(10)
    return False

# ---------------------------------------------------------------- progress

def track_progress(xml):
    eps = re.findall(r"S(\d+)\s*E(\d+)", xml)
    ms = media_snapshot()
    playing = ms["desc"] or "?"
    highest = max(((int(s), int(e)) for s, e in eps), default=None)
    hi = f"S{highest[0]} E{highest[1]}" if highest else "?"
    line = (f"{time.strftime('%m-%d %H:%M')} playing=[{playing}] "
            f"highest_ep_visible=[{hi}] chains={CKPT['chains']} "
            f"wall=S{CKPT.get('wall_season')}E{CKPT.get('wall_ep')}")
    with open(PLOG, "a") as fh:
        fh.write(line + "\n")
    log("progress: " + line.split(" ", 1)[1])

EDGE_JSON = os.path.join(SCR, "edge.json")

def refresh_edge():
    """Run the phone-edge scanner (reads the app's cached episode-list API
    responses) and update the checkpoint wall to the true unlock edge.
    The CTA banner sits right below the last servable episode."""
    cmd = config.python_cmd("edge_scan",
                            "--show", SHOW_HASH, "--json", EDGE_JSON)
    serial = WIFI_ADDR or USB_SERIAL
    if serial:
        cmd += ["--serial", serial]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        with open(EDGE_JSON, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        log(f"edge scan: failed ({e!r})")
        return
    if not data.get("boundary_found"):
        log("edge scan: no boundary visible for the target show; open its "
            "episode list in the app, scroll near the frontier once, then retry")
        return
    serv = data.get("last_servable") or {}
    gated = data.get("first_gated") or {}
    old = (CKPT.get("wall_season"), CKPT.get("wall_ep"))
    s, e = serv.get("season"), serv.get("episode")
    # The wall (last unlocked episode) only moves forward. The app's cached
    # episode-list API lags behind live unlocks, so a stale scan must never
    # drag the wall backward — that once sent the watcher hunting in the
    # wrong season for ~30 min.
    if s is not None and e is not None and \
       (old[0] is None or old[1] is None or (s, e) > old):
        CKPT["wall_season"], CKPT["wall_ep"] = s, e
        log(f"edge scan: last servable app EP {serv.get('natural')} = S{s} E{e} "
            f"(was S{old[0]} E{old[1]})")
    elif s is not None:
        log(f"edge scan: last servable app EP {serv.get('natural')} = S{s} E{e} "
            f"(stale; wall held at S{old[0]} E{old[1]})")
    if gated.get("season") is not None and gated.get("episode") is not None:
        log(f"edge scan: first gated app EP {gated.get('natural')} = "
            f"S{gated['season']} E{gated['episode']} (banner target)")
    if data.get("stale"):
        log("edge scan: boundary may be stale; scroll the frontier in-app to refresh")

# ---------------------------------------------------------------- state handlers

CKPT = load_ckpt()
LAST_UNLOCK_TAP = CKPT.get("last_unlock", 0.0)
LAST_PROGRESS = 0.0
LAST_MEDIA = {"position": None}
STALL_TICKS = 0
OVERLAY_CYCLES = 0
UNKNOWN_STREAK = 0
HOME_TAPS = 0

def on_chain_tap():
    global LAST_UNLOCK_TAP
    CKPT["last_unlock"] = time.time()
    CKPT["chains"] = CKPT.get("chains", 0) + 1
    CKPT["hunt_swipes"] = 0
    CKPT["season_jumps"] = 0
    CKPT["wedged_streak"] = 0
    CKPT["quota_hits"] = 0  # a successful unlock means quota/ad load works again
    LAST_UNLOCK_TAP = CKPT["last_unlock"]
    set_state("CHAIN")

def set_state(s):
    CKPT["state"] = s
    save_ckpt(CKPT)

def handle_overlay(xml, f):
    """CHAIN state (or a stray overlay): close end-cards / landing pages."""
    global OVERLAY_CYCLES
    OVERLAY_CYCLES += 1
    # 0) the close-button detector (resource-id/label X + corner-square X).
    #    Corner heuristic only on real ad activities — on the app's own pages
    #    it taps innocent edge icons (mute toggle).
    n = find_close_button(xml, corner_allowed=any(mk in f for mk in OVERLAY_MARKERS))
    if n:
        log(f"close-X found; tapping {n}")
        tap(*n)
        time.sleep(5)
        return
    # 1) classic close X by resource-id: fully covered by close-X's explicit
    #    CLOSE_ID_RE pass above (legacy branch removed — zero v2-era
    #    fires; see log receipts)
    # 2) "Reward granted"-style end-cards: the X is a sibling near the text
    r = node_bounds(xml, r'(text|content-desc)="[^"]*[Rr]eward granted[^"]*"')
    if r:
        c = node_bounds(xml, r'content-desc="Close ad"')
        if c:
            log(f"reward-granted card; tapping Close ad at {c}")
            tap(*c)
        elif OVERLAY_CYCLES % 2 == 1:
            # the end-card's X is often outside the accessibility tree; every
            # other cycle use AdMob's fixed corner spot (observed: the
            # near-text tap looped ~15 cycles on "Ad 2 of 2 / Reward granted")
            dims = re.search(r'bounds="\[0,0\]\[(\d+),(\d+)\]"', xml)
            W = int(dims.group(1)) if dims else 1080
            H = int(dims.group(2)) if dims else 2340
            log(f"reward-granted card; corner-X tap ({W - 42}, {min(140, H // 8)})")
            tap(W - 42, min(140, H // 8))
        else:
            log(f"reward-granted card; tapping near text at {r}")
            tap(r[0] + 120, r[1] - 40)  # the X usually sits above-right of the text
        time.sleep(5)
        # still there? try the neighbour search via a fresh dump next cycle
        return
    # 2b) Ogury playable/interstitial: the creative finishes ("Your content
    #     will resume in N") but the ad often never auto-closes; its continue
    #     button sits at the BOTTOM centre (rid continue_button / text
    #     ogury_close_button, ~561,2185 on 1080x2340). close-X matches
    #     neither id nor label and the corner heuristic rejects the 1038px
    #     width, so the watcher once tapped corner X's for 6+ min
    #     while the ad waited. Gate on the countdown reaching <=2 so the
    #     rewarded view completes, then tap; a click-through leak to
    #     Jelly/Play is cleaned by the other_app recovery.
    if "ogury" in xml.lower():
        cd = re.search(r'<node[^>]*text="Your content will resume in[^"]*"[^>]*>', xml)
        digit = None
        if cd:
            cm = re.search(r'bounds="\[(\d+),(\d+)\]', cd.group(0))
            if cm:
                for m2 in re.finditer(r'<node[^>]*text="(\d{1,3})"[^>]*>', xml):
                    bm = re.search(r'bounds="\[(\d+),(\d+)\]', m2.group(0))
                    if bm and abs(int(bm.group(2)) - int(cm.group(2))) < 60:
                        digit = int(m2.group(1))
                        break
        n = node_bounds(xml, r'resource-id="[^"]*continue_button[^"]*"') or \
            node_bounds(xml, r'text="ogury_close_button"')
        if n and digit is not None and digit > 2:
            log(f"ogury ad: countdown {digit}s; waiting")
            time.sleep(0.5)
            return
        if n and OVERLAY_CYCLES >= 3:
            log(f"ogury ad: countdown done; tapping continue {n}")
            tap(*n)
            time.sleep(4)
            return
    # (legacy 'close by content-desc' branch removed: its regex could
    # never match — the [Cc]lose sat outside the quoted attribute value — and
    # the log shows zero fires; close-X covers labelled close nodes anyway)
    # 3) Nothing closeable in the UI tree — try inside the overlay's webviews,
    #    but only every 4th cycle (CDP evals are slow); tree-X checks stay fast
    if U2.ok and OVERLAY_CYCLES % 4 == 0:
        try:
            clicked = devui.close_webview_overlays(devui.CDP())
            if clicked:
                log(f"closed {clicked} webview overlay element(s) via CDP")
                time.sleep(2)
                return
        except Exception as e:
            log(f"cdp close error: {e}")
    if "LandingStyleable" in f:
        log("landing page; pressing Back")
        adb("shell", "input", "keyevent", "4")
        time.sleep(3)
        return
    # 4) Mintegral rewarded playable (mbridge_reward_root_container +
    #    Cocos2d canvas): the close X is canvas-rendered and invisible to
    #    uiautomator, and it is countdown-gated (observed: 00:48 timer, X
    #    dim until 00:00, then bright/tappable at ~(946,394) on 1080x2340).
    #    Wait ~20 cycles (~55 s) for the countdown, then rotate: canvas X,
    #    skip chevron (m-playable-skip). Closing at/after 00:00 granted the
    #    reward and the chain continued (verified in the field); the X tap can leak
    #    to a Play Store page, which the other_app recovery already handles.
    if "mbridge" in xml or "Cocos2dGameContainer" in xml:
        dims = re.search(r'bounds="\[0,0\]\[(\d+),(\d+)\]"', xml)
        W = int(dims.group(1)) if dims else 1080
        H = int(dims.group(2)) if dims else 2340
        if OVERLAY_CYCLES < 20:
            log(f"mintegral playable: countdown wait ({OVERLAY_CYCLES})")
            time.sleep(0.5)
            return
        if OVERLAY_CYCLES % 4 == 1:
            x, y = int(W * 0.876), int(H * 0.168)
            log(f"mintegral playable: tapping canvas X ({x},{y}) cycle {OVERLAY_CYCLES}")
            tap(x, y)
            time.sleep(4)
            return
        skip = node_bounds(xml, r'resource-id="[^"]*m-playable-skip[^"]*"')
        if skip and OVERLAY_CYCLES % 4 == 3:
            log(f"mintegral playable: tapping skip chevron {skip} cycle {OVERLAY_CYCLES}")
            tap(*skip)
            time.sleep(4)
            return
        log(f"mintegral playable cycling ({OVERLAY_CYCLES})")
        time.sleep(0.5)
        return
    log(f"overlay cycling ({OVERLAY_CYCLES})")
    # Known-position fallback: AdMob/gms HTML end-cards render their X outside
    # the accessibility tree and CDP. Fire early (cycle 2, then every 3rd) —
    # the X should be pressed within ~2 s of it rendering.
    if OVERLAY_CYCLES >= 2 and OVERLAY_CYCLES % 3 == 1 and "google.android.gms.ads" in f:
        dims = re.search(r'bounds="\[0,0\]\[(\d+),(\d+)\]"', xml)
        W = int(dims.group(1)) if dims else 1080
        H = int(dims.group(2)) if dims else 2340
        log(f"gms end-card corner-X fallback; tapping ({W - 42}, {min(140, H // 8)})")
        tap(W - 42, min(140, H // 8))
        time.sleep(3)
        return
    time.sleep(0.5)  # tight loop: X pressed within ~2 s of appearing
    if OVERLAY_CYCLES > 240:
        log("overlay stuck; forcing app restart")
        OVERLAY_CYCLES = 0
        adb("shell", "am", "force-stop", PKG)
        time.sleep(3)
        recover_to_app()
        set_state("NAVIGATING")

def current_season(xml):
    m = re.search(r'text="Season (\d+)"', xml)
    return int(m.group(1)) if m else None

def parse_eps(xml):
    """All episode labels on screen with their y-centres: [(s, e, y), ...]."""
    out = []
    for m in re.finditer(r"<node[^>]*>", xml):
        tag = m.group(0)
        em = re.search(r'text="S(\d+) E(\d+)', tag)
        if em:
            b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', tag)
            if b:
                x1, y1, x2, y2 = map(int, b.groups())
                if x2 > x1 and y2 > y1:
                    out.append((int(em.group(1)), int(em.group(2)), (y1 + y2) // 2))
    return out

def learn_wall_episode(xml, cta_node):
    """Record the episode label directly above the CTA banner = last unlocked.
    Only the EDGE banner (multi-ad offers at the unlock edge) updates the
    wall — the pointer's 1-ad re-watch banner is a separate track and would
    corrupt the edge (observed: wall 58 → corrupted to 20)."""
    if not cta_node:
        return
    # find the CTA node's own text near cta_node
    cta_text = ""
    for m in re.finditer(r"<node[^>]*>", xml):
        tag = m.group(0)
        if not re.search(CTA_RE, tag):
            continue
        b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', tag)
        if not b:
            continue
        x1, y1, x2, y2 = map(int, b.groups())
        if abs((x1 + x2) // 2 - cta_node[0]) < 60 and abs((y1 + y2) // 2 - cta_node[1]) < 60:
            tm = re.search(r'text="([^"]+)"', tag)
            cta_text = tm.group(1) if tm else ""
            break
    if re.search(r"with 1 ad", cta_text, re.I):
        log("re-watch banner (1 ad); wall unchanged")
        return
    eps = [e for e in parse_eps(xml) if e[2] < cta_node[1]]
    if eps:
        s, e, _ = max(eps, key=lambda t: t[2])  # closest above the banner
        CKPT["wall_season"], CKPT["wall_ep"] = s, e
        log(f"wall episode now S{s} E{e} (edge banner: {cta_text[:40]})")

def parse_comeback(s):
    """'Come back in 12h 24m 32s' → seconds. Tolerates any d/h/m/s mix."""
    total = 0
    for val, unit in re.findall(r"(\d+)\s*([dhms])", s):
        total += int(val) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit]
    return total

def midnight_after(ts):
    """Epoch of 00:00 local on the day after ts. The quota resets at local
    midnight; the sheet's figure pads ~3h past it (observed: a manual
    CTA tap worked while the sheet still claimed 3h50m to go)."""
    d = datetime.datetime.fromtimestamp(ts).date() + datetime.timedelta(days=1)
    return datetime.datetime.combine(d, datetime.time.min).timestamp()

def hunt_series(xml):
    """NAVIGATING: find the CTA on the series page (scroll / season jumps).
    Returns False to signal 'mini-player blocking, retry shortly'."""
    # Over-jump guard: two signals that we're past the wall —
    #  a) the app's own "unlocks when you complete season XX" text, or
    #  b) every visible episode label beyond the recorded wall episode
    #     AND no target-series media session exists (a paused/playing
    #     session among these rows means we're re-watching unlocked
    #     episodes — the normal state; resume and wait for the banner).
    past_text = re.search(r'text="[^"]*(?:complete [Ss]eason|watch previous [Ss]eason|previous [Ss]eason first)[^"]*"', xml)
    vis = parse_eps(xml)
    wall = (CKPT.get("wall_season"), CKPT.get("wall_ep"))
    # CTA escape: the unlock banner visible in this dump means we ARE at the
    # frontier — exactly where the guard wants us — so never treat the rows
    # around it as an illegal jump. Keeps first runs (wall still unknown) and
    # stale walls safe.
    cta_here = node_bounds(xml, CTA_RE)
    past_rows = bool(vis) and wall[0] is not None and wall[1] is not None \
        and min((s, e) for s, e, _ in vis) > wall
    ms = media_snapshot()
    has_target_session = bool(SERIES_TITLE_RE.search(ms["desc"] or ""))
    if (past_text or (past_rows and not has_target_session)) and not cta_here:
        cur = current_season(xml)
        oj = CKPT.get("overjump_streak", 0) + 1
        CKPT["overjump_streak"] = oj
        wall_str = f"S{wall[0]} E{wall[1]}" if wall[0] is not None else "?"
        log(f"over-jump detected #{oj} (past_text={bool(past_text)} past_rows={past_rows} "
            f"has_session={has_target_session} cur={cur} wall={wall_str}); deep-link reopen")
        # The deep link lands on the series page at the Continue-Playing
        # pointer's season (which is the wall season) — no dropdown needed.
        recover_to_app()
        set_state("NAVIGATING")
        # Escape hatch: 3+ consecutive over-jump recovers = something is
        # structurally wrong (e.g. session never establishes). Cold-reset
        # the app via launcher instead of deep-linking forever.
        if oj >= 3:
            CKPT["overjump_streak"] = 0
            log("over-jump loop; forcing full app cold-start via launcher")
            adb("shell", "am", "force-stop", PKG)
            time.sleep(3)
            adb("shell", "monkey", "-p", PKG, "-c", "android.intent.category.LAUNCHER", "1")
            time.sleep(15)
        return None
    CKPT["overjump_streak"] = 0
    # Daily ad limit: CTA taps are futile until the reset time parsed off the
    # sheet. Keep the re-watch running (episodes auto-advance); when the
    # pointer reaches the wall the banner appears but we don't tap it until
    # quota_resume_at passes — then hunting/chains resume on their own.
    qr = CKPT.get("quota_resume_at", 0)
    qset = CKPT.get("quota_set_at", 0)
    if time.time() < qr and time.time() < (midnight_after(qset) + 600 if qset else qr):
        left = int(qr - time.time())
        now = time.time()
        if now >= CKPT.get("quota_probe_at", 0):
            # Probe the gate: clear it and fall through to the normal CTA
            # logic for one attempt. A real cap re-parks itself via the
            # daily_limit sheet handler; a phantom one starts farming.
            CKPT["quota_probe_at"] = now + QUOTA_PROBE_INTERVAL
            log(f"daily limit nominal ({left}s); probing real cap — gate cleared for one attempt")
            CKPT["quota_resume_at"] = 0
            CKPT["quota_set_at"] = 0
        else:
            if ms["state"] == 2 and has_target_session:
                log(f"daily limit active ({left}s left); resuming playback")
                adb("shell", "input", "keyevent", "126")
                time.sleep(8)
                set_state("PLAYING")
                return None
            log(f"daily limit active ({left}s left); playback continues")
            time.sleep(30)
            return None
    # Not over-jumped: if the pointer is paused, resume playback — episodes
    # auto-advance and the banner appears when the pointer hits the wall.
    if ms["state"] == 2 and has_target_session:
        log("re-watch paused; resuming playback")
        adb("shell", "input", "keyevent", "126")
        time.sleep(8)
        set_state("PLAYING")
        return None
    if ms["state"] == 3 and has_target_session:
        # media playing — but check the CTA FIRST (the banner appears when
        # the pointer reaches the wall; don't sleep past it)
        n = node_bounds(xml, CTA_RE)
        if n:
            if time.time() - LAST_UNLOCK_TAP < 90:
                log("cta present but cooling down; waiting")
                time.sleep(15)
                return None
            log("cta found (while playing)")
            on_chain_tap()
            learn_wall_episode(xml, n)
            tap(*n)
            time.sleep(12)
            return None
        log("re-watch playing; waiting for pointer to reach the wall")
        set_state("PLAYING")
        time.sleep(30)
        return None
    # CTA visible right now (page idle, no media session)
    n = node_bounds(xml, CTA_RE)
    if n:
        if time.time() - LAST_UNLOCK_TAP < 90:
            log("cta present but cooling down; waiting")
            time.sleep(15)
            return None
        log("cta found")
        on_chain_tap()
        learn_wall_episode(xml, n)
        tap(*n)
        time.sleep(12)
        return None
    # Fast path to the unlock edge. While the episode list is scrolling the
    # series page floats a transient button ("Last unlocked", or "Last played"
    # when scrolled above the last played chapter) that jumps straight to the
    # unlock edge — exactly where the CTA banner lives. It only exists ~1-2s
    # after a fling, so the swipe+tap must run back-to-back in one adb shell
    # command at the button's fixed spot. The destination is context-dependent,
    # so verify the CTA actually appeared; on a miss, hand the fresher dump to
    # the scroll hunt below instead of assuming success.
    adb("shell", "input swipe 540 1700 540 500 400; input tap 540 1841")
    time.sleep(2)
    xml_fp = dump()
    n = node_bounds(xml_fp, CTA_RE)
    if n:
        if time.time() - LAST_UNLOCK_TAP < 90:
            log("cta (fast-path) cooling down; waiting")
            time.sleep(15)
            return None
        log("cta found via last-unlocked fast-path")
        on_chain_tap()
        learn_wall_episode(xml_fp, n)
        tap(*n)
        time.sleep(12)
        return None
    xml = xml_fp  # list may have moved (e.g. to "last played"); keep hunt fresh
    # Hunt: cumulative forward swipes (wall can be many rows down)
    sx, sy = ("540", "1700")
    xml_last = xml  # freshest dump after the last swipe (for LOAD MORE check)
    short_streak = 0
    for i in range(8):
        log(f"hunting; scrolling list ({i})")
        # When the wall episode row is visible, the banner is right below it:
        # use a short swipe so we don't blow past it. But if the banner is NOT
        # there (stale wall / dry quota), the label stays in the dump and the
        # short swipe repeats forever (observed 6x in a row) — cap it
        # at 2 and escalate to a full swipe past the row.
        ws, we = CKPT.get("wall_season"), CKPT.get("wall_ep")
        wall_label = re.search(r'text="S%d E%d\b' % (ws, we), xml_last) \
            if ws is not None and we is not None else None
        if wall_label and short_streak < 2:
            log("wall episode row visible; short swipe to reveal banner")
            adb("shell", "input", "swipe", sx, "1700", sx, "1100", "500")
            short_streak += 1
            time.sleep(2)
        else:
            if wall_label:
                log("wall row still visible after short swipes; full swipe past it")
            adb("shell", "input", "swipe", sx, sy, sx, "500", "400")
            short_streak = 0
        time.sleep(2)
        xml_last = dump()
        n2 = node_bounds(xml_last, CTA_RE)
        if n2:
            if time.time() - LAST_UNLOCK_TAP < 90:
                log("cta (scroll) cooling down; waiting")
                time.sleep(15)
                return None
            log(f"cta found after scroll {i}")
            on_chain_tap()
            learn_wall_episode(xml_last, n2)
            tap(*n2)
            time.sleep(12)
            return None
    CKPT["hunt_swipes"] = CKPT.get("hunt_swipes", 0) + 8
    # Drift recovery: the CTA banner sits near the TOP of the list (next to
    # the Resume pointer) — scroll back UP in checked steps until found.
    if CKPT["hunt_swipes"] > 30:
        log("hunt drifted; climbing back up toward the banner")
        for i in range(12):
            adb("shell", "input", "swipe", sx, "600", sx, sy, "400")
            time.sleep(2)
            xml2 = dump()
            n2 = node_bounds(xml2, CTA_RE)
            if n2:
                if time.time() - LAST_UNLOCK_TAP < 90:
                    log("cta (climb) cooling down; waiting")
                    time.sleep(15)
                    return None
                log(f"cta found while climbing ({i})")
                on_chain_tap()
                tap(*n2)
                time.sleep(12)
                return None
            # reached the top of the list (no more scroll movement)?
            if i >= 4 and node_bounds(xml2, r'text="Resume"'):
                log("reached list top; banner should be here — checking next cycle")
                CKPT["hunt_swipes"] = 0
                CKPT["season_jumps"] = 0
                return None
        CKPT["hunt_swipes"] = 0
        CKPT["season_jumps"] = 0
        return None
    # Season jumps (wall lives in a later season; cap prevents wandering)
    if CKPT.get("season_jumps", 0) >= 15:
        log("too many season jumps without a chain; re-anchoring")
        CKPT["season_jumps"] = 0
        CKPT["hunt_swipes"] = 25
        return None
    n = node_bounds(xml_last, r'text="Next Sea[^"]*"') or node_bounds(xml_last, r'text="LOAD MORE[^"]*"')
    if n:
        log("jumping to next season / load more")
        CKPT["season_jumps"] = CKPT.get("season_jumps", 0) + 1
        tap(*n)
        time.sleep(8)
        xml_last = dump()
        n2 = node_bounds(xml_last, CTA_RE)
        if n2:
            log("cta found after season jump")
            on_chain_tap()
            learn_wall_episode(xml_last, n2)
            tap(*n2)
            time.sleep(12)
        return None
    # Mini-player blocks the list: retry shortly
    if node_bounds(xml_last, r'content-desc="Mini player[^"]*"'):
        log("mini-player present; scrolling further")
        return False
    # Wedged: nothing actionable at all — cold restart, deep-link back
    CKPT["wedged_streak"] = CKPT.get("wedged_streak", 0) + 1
    log("wedged; cold-restarting app")
    adb("shell", "am", "force-stop", PKG)
    time.sleep(3)
    recover_to_app()
    set_state("NAVIGATING")
    # Quota dry: hand off to the playback keeper
    if CKPT["wedged_streak"] >= 6 and time.time() - LAST_UNLOCK_TAP > 1800:
        log("repeated wedged restarts without offers; exiting for playback keeper")
        raise SystemExit(0)
    return None

# ---------------------------------------------------------------- main loop

log("=== watcher started (state machine v2) ===")
log(f"faster control (uiautomator2): {U2.status}; "
    f"root: {'on' if config.option(CFG, 'root') else 'off'}")
log(f"resumed checkpoint: {CKPT}")
set_state(CKPT["state"])
LAST_PROGRESS = 0.0
LAST_MEDIA = {"position": None}
STALL_TICKS = 0

while True:
    try:
        f = focus()
        top = top_activity()
        xml = dump()
        screen = classify(f, top, xml)
        log(f"state={CKPT['state']} screen={screen} top={top}")

        # periodic progress snapshot + edge refresh
        if time.time() - LAST_PROGRESS > 900:
            LAST_PROGRESS = time.time()
            try:
                track_progress(xml)
            except Exception as e:
                log(f"progress tracking error: {e}")
            try:
                refresh_edge()
            except Exception as e:
                log(f"edge refresh error: {e}")
        save_ckpt(CKPT)

        # ---- global overrides (any state) ----
        if screen == "anr":
            log("ANR detected; closing")
            n = node_bounds(xml, r'resource-id="android:id/aerr_close"') or (400, 621)
            tap(*n)
            time.sleep(5)
            recover_to_app()
            set_state("NAVIGATING")
            continue
        if screen == "permission":
            log("permission dialog; tapping Allow")
            n = node_bounds(xml, r'text="Allow[^"]*"')
            if n:
                tap(*n)
            else:
                adb("shell", "input", "tap", "400", "900")
            time.sleep(5)
            continue
        if screen == "other_app":
            log(f"other app on top (top={top}); recovering")
            recover_to_app()
            set_state("NAVIGATING")
            continue
        if screen == "overlay":
            handle_overlay(xml, f)
            # Mintegral/Cocos playables need ~20 cycles before their X-tap
            # rotation; resetting the counter here livelocked the countdown
            # (observed: zero ads served). Let playables run.
            mintegral_playable = "mbridge" in xml or "Cocos2dGameContainer" in xml
            if CKPT["state"] != "CHAIN" and OVERLAY_CYCLES > 8 and not mintegral_playable:
                OVERLAY_CYCLES = 0
                set_state("NAVIGATING")
            continue
        if screen == "unknown":
            UNKNOWN_STREAK += 1
            if UNKNOWN_STREAK == 1:
                # most unknowns are a page caught mid-render; re-dump next
                # cycle instead of Back-ing the app off the screen
                log("unknown screen (1); re-dumping (render race)")
                time.sleep(6)
                continue
            if CKPT["state"] == "CHAIN" and UNKNOWN_STREAK < 8:
                # mid-chain the ad itself dumps as "unknown" while it renders
                # or rotates; Back aborts the ad and the deep-link relaunch
                # re-arms it (recovery spiral). Re-dump instead.
                log(f"unknown screen ({UNKNOWN_STREAK}) in CHAIN; re-dumping (ad in flight)")
                time.sleep(6)
                continue
            log(f"unknown screen ({UNKNOWN_STREAK}); Back, then recover")
            adb("shell", "input", "keyevent", "4")
            time.sleep(4)
            if UNKNOWN_STREAK >= 3:
                recover_to_app()
                set_state("NAVIGATING")
                UNKNOWN_STREAK = 0
            continue
        UNKNOWN_STREAK = 0

        # ---- state dispatch ----
        if screen == "player":
            log("fullscreen player; Back to series page")
            adb("shell", "input", "keyevent", "4")
            time.sleep(6)
            xml2 = dump()
            n2 = node_bounds(xml2, CTA_RE)
            if n2 and time.time() - LAST_UNLOCK_TAP >= 90:
                log("cta after leaving player")
                on_chain_tap()
                tap(*n2)
                time.sleep(12)
            continue
        if screen == "rewards":
            log("rewards dead end; Back")
            adb("shell", "input", "keyevent", "4")
            time.sleep(5)
            continue
        if screen == "progress_sheet":
            # "Ad-watching progress saved, N/M — Continue watching ads":
            # mid-chain checkpoint. Continue the chain when offers remain.
            log("progress sheet detected; continuing chain")
            n = node_bounds(xml, r'text="Continue watching ads"')
            if n:
                on_chain_tap()
                tap(*n)
                time.sleep(12)
            else:
                log("no continue button; dismissing sheet")
                adb("shell", "input", "keyevent", "4")
                time.sleep(5)
                set_state("NAVIGATING")
            continue
        if screen == "quota_sheet":
            # Reward video failed to load ("Unable to Load Video"). First hit:
            # one genuine retry — transient ad-load failures do recover.
            # Repeats: quota dry. Dismiss with Try Later and back off with
            # exponential waits; 4 consecutive hits hand off to the keeper.
            hits = CKPT.get("quota_hits", 0) + 1
            CKPT["quota_hits"] = hits
            if hits == 1:
                log("quota_sheet #1: retrying once (transient ad-load failure?)")
                n = node_bounds(xml, r'text="Try again"')
                if n:
                    tap(*n)
                    time.sleep(12)
                else:
                    adb("shell", "input", "keyevent", "4")
                    time.sleep(5)
                continue
            backoff = min(600 * 2 ** (hits - 2), 3600)
            log(f"quota_sheet #{hits}: quota dry; Try Later + back off {backoff}s")
            set_state("NAVIGATING")
            n = node_bounds(xml, r'text="Try Later"')
            if n:
                tap(*n)
            else:
                adb("shell", "input", "keyevent", "4")
            if hits >= 4:
                log("quota dry: repeated failures; exiting for playback keeper")
                raise SystemExit(0)
            # Live backoff: PocketFM can launch an ad during the wait (observed:
            # a GMS ad played unattended for minutes while this slept),
            # and a silent sleep reads as a stall. Stay alert, hand any
            # actionable screen back to the main loop, and heartbeat the wait.
            deadline = time.time() + backoff
            last_beat = time.time()
            while time.time() < deadline:
                time.sleep(15)
                top2 = top_activity()
                screen2 = classify(focus(), top2, dump())
                if screen2 in ("overlay", "unknown", "quota_sheet", "daily_limit",
                               "anr", "other_app", "progress_sheet", "rewards",
                               "permission"):
                    log(f"backoff interrupted: {screen2} on top (top={top2}); "
                        f"handing to main loop")
                    break
                if time.time() - last_beat >= 60:
                    last_beat = time.time()
                    log(f"quota dry; backing off ({int(deadline - time.time())}s left)")
            continue
        if screen == "daily_limit":
            # Chain finished on the daily streak (e.g. 8/8) and the app says
            # when ads return. Resume playback NOW; store the reset time and
            # let hunt_series sit on playback until then.
            # Keep the FIRST estimate: the coin sheet's "3 hours" is static
            # text, so re-parsing every cycle would push quota_resume_at past
            # the real reset and idle hours after it.
            mm = re.search(r'text="Come back in ([^"]+)"', xml)
            wait_s = parse_comeback(mm.group(1)) if mm else 3600
            now = time.time()
            qset = CKPT.get("quota_set_at", 0)
            if not qset or now >= midnight_after(qset):
                # first sheet, or a day boundary rolled since the last one:
                # start a fresh quota episode; clamp to the real midnight reset
                CKPT["quota_set_at"] = now
                CKPT["quota_resume_at"] = min(now + wait_s, midnight_after(now) + 600)
            CKPT["quota_probe_at"] = time.time() + QUOTA_PROBE_INTERVAL
            log(f"daily limit sheet: {mm.group(1).strip() if mm else '?'} "
                f"({wait_s}s); resuming playback, farming resumes after")
            n = node_bounds(xml, r'text="Resume Episode \d+"')
            if n:
                tap(*n)
                time.sleep(8)
                set_state("PLAYING")
            else:
                n = node_bounds(xml, r'text="Okay"')
                if n:
                    tap(*n)  # the coin-limit sheet dismisses via Okay
                else:
                    adb("shell", "input", "keyevent", "4")
                time.sleep(5)
                set_state("NAVIGATING")
            continue
        if screen == "home":
            HOME_TAPS += 1
            if HOME_TAPS >= 3:
                # The first title-matching node on home can be a dead label;
                # tapping it forever changes nothing. Escalate to a cold
                # restart instead.
                log(f"home: {HOME_TAPS} card taps without landing; cold-restarting app")
                HOME_TAPS = 0
                adb("shell", "am", "force-stop", PKG)
                time.sleep(3)
                recover_to_app()
                set_state("NAVIGATING")
                continue
            n = node_bounds(xml, r'text="' + re.escape(SERIES_TITLE) + r'[^"]*"')
            if n:
                log(f"home: opening {SERIES_TITLE} card")
                tap(*n)
                time.sleep(10)
                set_state("NAVIGATING")
            else:
                log("home without target card; recovering")
                recover_to_app()
                set_state("NAVIGATING")
            continue
        if screen == "series":
            HOME_TAPS = 0
            OVERLAY_CYCLES = 0
            if CKPT["state"] == "CHAIN":
                set_state("NAVIGATING")  # chain ended, back on the page
            result = hunt_series(xml)
            if result is False:
                time.sleep(15)  # mini-player blocking; retry shortly
            continue
        time.sleep(10)
    except SystemExit:
        raise
    except Exception as e:
        log(f"ERROR {e!r}")
        time.sleep(10)
