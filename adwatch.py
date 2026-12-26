#!/usr/bin/env python3
"""PocketFM ad-unlock farmer — state-machine driver.

Single process, explicit states, screen fingerprinting, checkpointing, and
fused device signals (top activity, media position advance, process alive).

States:
  NAVIGATING — on the series page, hunting toward the CTA ("unlock with ads")
               button at the unlock edge
  CHAIN      — CTA tapped; overlay(s) cycling; closing end-cards
  PLAYING    — media playing, nothing actionable; wait
  WAITING    — daily ad limit reached, or everything unlocked, and the
               keep_playing option is off
  RECOVER    — screen unknown / other app / ANR: back, then deep-link relaunch

The target series and the device come from config.json (see farmer.py).
Checkpoint: state.json (state, counters, wall position) reloaded on restart.
"""
import re, subprocess, time, os, json, datetime, html
try:
    import fcntl  # POSIX advisory locks
except ImportError:  # Windows: msvcrt byte locks instead
    fcntl = None
    import msvcrt
sys_path = os.path.dirname(os.path.abspath(__file__))
if sys_path not in os.sys.path:
    os.sys.path.insert(0, sys_path)
import config
from version import VERSION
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

# Header of the episode list in app versions without seasons
SERIES_PAGE_RE = r'text="ALL [\d,.]+ EPISODES"|content-desc="Select episode range"'
# Row label: "S3 E49 – Title" or, without seasons, "E1165. Title"
EP_LABEL_RE = r'text="(?:S(\d+) )?E(\d+)\b'

# PocketFM's own video ads play inside its normal window, with no ad activity
# to recognize: a spinner (~8 s), the video, then a "Close ad" X.
INAPP_AD_RE = r'resource-id="[^"]*:id/exo_ad_overlay"'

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
    # The phone answers in UTF-8. With the Windows default encoding one curly
    # quote in a title could lose the whole answer.
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")

# How the season-less app marks rows: price under a locked episode, download
# button beside an unlocked one.
LOCKED_RE = r'show_detail_episode_lock_message|text="\d+ coins to unlock now"'
UNLOCKED_RE = r'content-desc="Download Episode"'
LOAD_MORE_RE = r'text="LOAD MORE[^"]*"'
# Title of the sheet after a round of ads
UNLOCKED_SHEET_RE = r'text="Episodes? [^"]*\d Unlocked"'
# Row of the next episode, which is not out yet: the end of the list
COMING_SOON_RE = r'(?i)text="COMING SOON"'

def adb_sh(*args):
    return adb("shell", *args).stdout or ""

def swipe(x1, y1, x2, y2, ms):
    """Swipe given in 1080x2340 coordinates, scaled to this phone."""
    adb("shell", "input", "swipe",
        *config.scaled(adb_sh, x1, y1, x2, y2), str(ms))

def px(n):
    """A distance measured on a 1080-wide screen, on this phone."""
    return round(n * config.screen_size(adb_sh)[0] / 1080)

LOG_MAX_BYTES = 5_000_000
LOG_KEEP = 3

def rotate_log():
    """Past LOG_MAX_BYTES the log becomes LOG.1, LOG.1 becomes LOG.2 and so on;
    LOG_KEEP old ones stay."""
    try:
        if os.path.getsize(LOG) < LOG_MAX_BYTES:
            return
        # First, so nothing else moves when Windows has the log open elsewhere
        os.replace(LOG, LOG + ".0")
        for i in range(LOG_KEEP - 1, -1, -1):
            if os.path.exists(f"{LOG}.{i}"):
                os.replace(f"{LOG}.{i}", f"{LOG}.{i + 1}")
    except OSError:
        pass  # the next line tries again

def log(msg):
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    rotate_log()
    with open(LOG, "a", encoding="utf-8") as f:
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
            U2.retry = True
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

def screen_text(xml, limit=300):
    """The words on screen, for the log: each element's text or description
    in screen order, without repeats. A sheet the farmer does not know (for
    example a new wording of a limit) can then be read in the log."""
    seen, words = set(), []
    for m in re.finditer(r"<node[^>]*>", xml):
        for attr in ("text", "content-desc"):
            v = re.search(r'\s' + attr + r'="([^"]*)"', m.group(0))
            w = " ".join(html.unescape(v.group(1)).split()) if v else ""
            if w and w not in seen:
                seen.add(w)
                words.append(w)
    said = " | ".join(words) or "(no text)"
    return said if len(said) <= limit else said[:limit - 1] + "\u2026"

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

def xml_size(xml):
    """(width, height) of the screen as this dump sees it, sideways included."""
    w, h = config.screen_size(adb_sh)
    sideways = re.search(r'<hierarchy[^>]*rotation="[13]"', xml)
    return (max(w, h), min(w, h)) if sideways else (w, h)

# Close buttons that opened another app during the current ad (see other_app)
BANNED_CLOSE = set()
FOUND_CLOSE = ""          # what find_close_button() last returned
LAST_CLOSE = ("", 0.0)    # the last close button tapped, and when

def find_close_button(xml, corner_allowed=False):
    """Most likely close (X) button on screen, or None.
    1. resource-id / content-desc / text saying close/dismiss/X (any position)
    2. a small square-ish clickable unlabeled node near any screen edge
       (orientation-aware: dims read from the dump's root node) — only when
       corner_allowed: on the app's own pages this heuristic otherwise taps
       innocent edge icons like the mute toggle (observed)."""
    SW, SH = xml_size(xml)

    def ok(attrs):
        return not AVOID_RE.search(attrs.get("text", "") + " " + attrs.get("content-desc", ""))

    def key(attrs, center):
        return attrs.get("resource-id") or attrs.get("content-desc") or \
            attrs.get("text") or "corner %d,%d" % (center[0] // 50, center[1] // 50)
    global FOUND_CLOSE
    # Fyber end cards contain a web page with its own fake "ad-close-btn" that
    # slides around and opens the advertised app. The real X, which comes
    # later, is the app's own view ("com...:id/ia_..."); web ids have no ":id/".
    fyber = ":id/ia_ad_content" in xml and OVERLAY_CYCLES <= 120
    explicit, corner = [], []
    for attrs, center in parse_nodes_lite(xml):
        if not ok(attrs) or center[0] >= SW or center[1] >= SH:
            continue
        if fyber and ":id/" not in attrs.get("resource-id", ""):
            continue
        if key(attrs, center) in BANNED_CLOSE:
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
        # Never the bottom: small icons there are mute/info buttons or part of
        # the advert (340 such taps in the field: none closed an ad, several
        # opened the advertised app).
        edge = y < SH * 0.15 or (y <= SH * 0.85 and
                                 (x < SW * 0.15 or x > SW * 0.85))
        if px(30) <= w <= px(200) and px(30) <= h <= px(200) and 0.6 <= w / h <= 1.6 and edge:
            corner.append((attrs, center))
    explicit.sort(key=lambda t: (t[0].get("clickable") != "true", t[1][1]))
    corner.sort(key=lambda t: t[1][1])
    best = (explicit or corner or [None])[0]
    FOUND_CLOSE = key(*best) if best else ""
    return best[1] if best else None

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
    # Only PocketFM's own session: the list holds every app's (YouTube, ...)
    chunks = [c for c in re.split(r"(?=^\s*package=)", out, flags=re.M)
              if re.match(r"\s*package=" + re.escape(PKG) + r"\s", c)]
    chunks.sort(key=lambda c: "active=true" in c)
    out = chunks[-1] if chunks else ""
    st = re.search(r"state=PlaybackState \{[^}]*?state=(?:[A-Z_]+\()?(\d+)", out)
    pos = re.findall(r"(?<!buffered )position=(\d+)", out)
    # full description line: "S8 E104 – Nitro, <Series Title>, null" —
    # the show title after the comma is needed for has_target_session
    # (newer app versions: "E1165. The Final Hunt, <Series Title>, null")
    d = re.findall(r"description=((?:S\d+ )?E\d+[^\n]*)", out)
    desc = re.sub(r",\s*null\s*$", "", d[-1].strip()) if d else ""
    return {
        "state": int(st.group(1)) if st else 0,
        "position": int(pos[-1]) if pos else None,
        "desc": desc,
    }

def resume_playback(xml):
    """Press play in PocketFM's own mini-player. The media key is only the
    fallback: Android may hand it to another app (YouTube, ...)."""
    n = node_bounds(xml, r'content-desc="Play button[^>]*player_mini_play_pause_btn'
                         r'|player_mini_play_pause_btn[^>]*content-desc="Play button')
    if n:
        tap(*n)
    else:
        adb("shell", "input", "keyevent", "126")

def pause_playback(xml):
    """Pause PocketFM: while an episode plays, listening ads interrupt and
    the user's place in the series moves on."""
    n = node_bounds(xml, r'content-desc="Pause button[^>]*player_mini_play_pause_btn'
                         r'|player_mini_play_pause_btn[^>]*content-desc="Pause button')
    if n:
        tap(*n)
    else:
        adb("shell", "input", "keyevent", "127")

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
    "last_unlock": 0,   # epoch: last tap on the ad button (starts the cooldown)
    "unlocked_at": 0,   # epoch: when episodes were last seen to unlock
    "unlocked": 0,      # episodes unlocked while farming this series
    "unlocked_to": 0,   # running number of the last episode counted there
    # Wall = last unlocked (season, episode). Seeded from config (the series
    # selector sets it from the app's cached episode list when it can read
    # it); None until known — the watcher then relies on the app's own
    # season-lock text and learns the wall from the UI on the first CTA.
    "wall_season": SER["wall"][0] if SER["wall"] else None,
    "wall_ep": SER["wall"][1] if SER["wall"] else None,
    # The same episode as the unlock sheet counts it, straight through all
    # seasons. Only shown: finding the ad button needs the season above.
    "wall_total": None,
    "quota_hits": 0,    # "Unable to Load Video" sheets since an ad last played
    "quota_resume_at": 0,  # epoch: when the daily ad limit resets (0 = farming allowed)
    "quota_set_at": 0,     # when the limit sheet was last parsed (gate lapses at the next midnight)
    "quota_probe_at": 0,   # epoch: next periodic probe of a parked gate (0 = probe now)
    "quiet_until": 0,      # epoch: a probe cleared the gate, but no ad has loaded yet
    "caught_up": 0,     # epoch: since when every episode that is out is unlocked (0 = not)
    "caught_up_to": 0,  # how many episodes were out then
    "new_check_at": 0,  # epoch: next look for new episodes
}

LIMIT_IDLE = False  # waiting out the daily limit without playing

# While a daily-limit gate is parked, re-test it this often: the sheet can lie
# (observed: a round "18 hours (64800s)" gate parked 13h while banner ads
# still unlocked). One probe per interval costs at most a single ad cycle —
# a real cap re-parks itself via the daily_limit sheet handler.
QUOTA_PROBE_INTERVAL = 900
QUOTA_PROBE_LIMIT = 480  # s one such test may look for the ad button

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
    # Between the ads of one offer: "Playing next ad in 2 / Unlock 3 Episodes
    # with 9 more ads / 3/12 / Cancel". Nothing to tap: the text looks like the
    # CTA, and Back would cancel the offer.
    if node_bounds(xml, r'text="Playing next ad[^"]*"'):
        return "next_ad"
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
    # "Episodes 1392–1393 Unlocked / Resume Episode 1197" without a next offer:
    # that was the last episode that is out. Back does not close this sheet.
    if node_bounds(xml, UNLOCKED_SHEET_RE) and not node_bounds(xml, CTA_RE) \
            and node_bounds(xml, r'text="Resume Episode \d[\d,]*"'):
        return "unlocked_sheet"
    if node_bounds(xml, r'text="Continue [Pp]laying"'):
        return "home"
    if node_bounds(xml, CTA_RE) or node_bounds(xml, r'text="Season \d+"') or \
       node_bounds(xml, r'text="Resume"') or re.search(r"S\d+ E\d+", xml) or \
       node_bounds(xml, SERIES_PAGE_RE):
        return "series"
    if node_bounds(xml, r'text="' + re.escape(SERIES_TITLE) + r'[^"]*"'):
        return "series"  # partial render of the series page
    # Splash / interstitial with a "Close ad" X (skippable cold-start ad)
    if node_bounds(xml, r'content-desc="Close ad"'):
        return "overlay"
    return "unknown"

# ---------------------------------------------------------------- recovery

def recover_to_app(awake=False):
    """Bring the series page back. awake: another app was in front, so the
    screen is on and unlocked. Returns "ad" if an ad is still running."""
    log(f"recover: deep-link relaunch to {SERIES_TITLE} page")
    adb("shell", "am", "force-stop", "com.android.vending")  # kill CTA Play pages
    adb("shell", "am", "force-stop", "org.lineageos.jelly")  # kill ad CTA browser pages
    if not awake:
        config.unlock(adb_sh)
    # Deep link straight to the series page; explicit component so the https
    # URL cannot open in a browser (no app-link verification on this build).
    adb("shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
        "-d", SERIES_DEEPLINK, ROUTING_ACT)
    # The shows page can take >15 s to render; poll several dumps before
    # falling back (one early dump → unknown → Back exits the app → relaunch
    # race).
    for _ in range(4):
        xml = dump()
        # An ad is still running and swallowed the link: leave it to the main
        # loop, a blind tap below would click through the ad.
        screen = classify(focus(), top_activity(), xml)
        if screen in ("overlay", "next_ad") or node_bounds(xml, INAPP_AD_RE):
            log("recover: an ad is still on screen; back to the main loop")
            return "ad"
        if screen == "unlocked_sheet":  # it stays on top of the page
            close_unlocked_sheet(xml)
            time.sleep(3)
            continue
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
    if node_bounds(xml, SERIES_PAGE_RE):
        return True  # already there; tapping its title would open the player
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
    tap(*map(int, config.scaled(adb_sh, 270, 1100)))
    time.sleep(10)
    return False

# ---------------------------------------------------------------- progress

def track_progress(xml):
    ms = media_snapshot()
    playing = ms["desc"] or "?"
    highest = highest_ep(xml)
    hi = config.ep_label(*highest) if highest else "?"
    line = (f"{time.strftime('%m-%d %H:%M')} playing=[{playing}] "
            f"highest_ep_visible=[{hi}] chains={CKPT['chains']} "
            f"wall={config.wall_label(CKPT)}")
    with open(PLOG, "a", encoding="utf-8") as fh:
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
        if os.path.exists(EDGE_JSON):
            os.remove(EDGE_JSON)  # never read an older scan's answer
        subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                       encoding="utf-8", errors="replace")
        if not os.path.exists(EDGE_JSON):
            log("edge scan: no result" if config.option(CFG, "root") else
                "edge scan: skipped (reading PocketFM's cache needs root); "
                "looking for the edge on screen instead")
            return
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
    s, e = config.edge_episode(serv) or (None, None)
    if CKPT.get("wall_total") and (serv.get("natural") or 0) > CKPT["wall_total"]:
        CKPT["wall_total"] = serv["natural"]  # e.g. unlocked on another phone
    # The wall (last unlocked episode) only moves forward. The app's cached
    # episode-list API lags behind live unlocks, so a stale scan must never
    # drag the wall backward — that once sent the watcher hunting in the
    # wrong season for ~30 min.
    if s is not None and e is not None and \
       (old[0] is None or old[1] is None or bool(old[0]) != bool(s)
        or (s, e) > old):
        CKPT["wall_season"], CKPT["wall_ep"] = s, e
        log(f"edge scan: last servable app EP {serv.get('natural')} = {config.ep_label(s, e)} "
            f"(was {config.ep_label(*old) if old[1] is not None else '?'})")
    elif s is not None:
        log(f"edge scan: last servable app EP {serv.get('natural')} = {config.ep_label(s, e)} "
            f"(stale; wall held at {config.ep_label(*old)})")
    if gated.get("season") is not None and gated.get("episode") is not None:
        log(f"edge scan: first gated app EP {gated.get('natural')} = "
            f"S{gated['season']} E{gated['episode']} (banner target)")
    if data.get("stale"):
        log("edge scan: boundary may be stale; scroll the frontier in-app to refresh")

# ---------------------------------------------------------------- state handlers

CKPT = load_ckpt()
# Search counters of the previous run say nothing about this one
CKPT["season_jumps"] = CKPT["hunt_swipes"] = 0
LAST_UNLOCK_TAP = CKPT.get("last_unlock", 0.0)
LAST_PROGRESS = 0.0
LAST_MEDIA = {"position": None}
STALL_TICKS = 0
OVERLAY_CYCLES = 0
UNKNOWN_STREAK = 0
UNKNOWN_SINCE = 0.0  # when the current run of unknown screens began
UNKNOWN_SAID = ""    # the words of the last unknown screen logged
HOME_TAPS = 0
AD_COUNT = ""        # "3/12" on the last between-ads sheet
LOAD_FAIL_WAITS = (60, 120, 300, 600)  # s between tries when no ad loads
UNKNOWN_LIMIT = 60       # s a mid-chain screen may stay unreadable
INAPP_AD_LIMIT = 240     # s one in-app video ad may run before its X shows

def on_chain_tap():
    global LAST_UNLOCK_TAP
    if probing_while_playing():
        log("ad button found; pausing the episode")
        pause_playback(dump())
        time.sleep(1)
    CKPT["last_unlock"] = time.time()
    CKPT["chains"] = CKPT.get("chains", 0) + 1
    CKPT["hunt_swipes"] = 0
    CKPT["season_jumps"] = 0
    CKPT["wedged_streak"] = 0
    LAST_UNLOCK_TAP = CKPT["last_unlock"]
    BANNED_CLOSE.clear()
    set_state("CHAIN")

def set_state(s):
    CKPT["state"] = s
    save_ckpt(CKPT)

def google_corner_button(xml):
    """("skip" | "countdown", centre) for the button in the top right corner of
    a Google ad, or (None, None) when it shows neither."""
    W, H = xml_size(xml)
    for attrs, (x, y) in parse_nodes_lite(xml):
        if x < W * 0.8 or y > H * 0.15:
            continue
        label = (attrs.get("text") or attrs.get("content-desc") or "").strip()
        if label == "Skip" and attrs.get("clickable") == "true":
            return "skip", (x, y)
        if re.fullmatch(r"\d{1,2}", label):
            return "countdown", (x, y)
    return None, None

def handle_overlay(xml, f):
    """CHAIN state (or a stray overlay): close end-cards / landing pages."""
    global OVERLAY_CYCLES
    OVERLAY_CYCLES += 1
    # InMobi: the video is over and its end card offers "Skip All" ~25 s before
    # the real X. Only on the end card, so the video itself always plays out.
    skip = node_bounds(xml, r'content-desc="Skip All"')
    if skip and node_bounds(xml, r'content-desc="Endcard"') and OVERLAY_CYCLES % 3:
        log(f"end card; tapping Skip All {skip}")
        tap(*skip)
        time.sleep(1.5)
        return
    # Google ads come in parts. One corner button counts down ("5"), turns into
    # "Skip", and on the last part into "Close" (close-X taps that). Skipping
    # keeps the reward: every ad skipped this way counted in the field.
    # (The limit: a button that never changes must not hold up the rest.)
    if "google.android.gms.ads" in f and OVERLAY_CYCLES <= 90:
        kind, spot = google_corner_button(xml)
        if kind == "skip":
            log(f"Skip button; tapping {spot}")
            tap(*spot)
            time.sleep(0.5)
            return
        if kind == "countdown":
            time.sleep(0.3)
            return
    # 0) the close-button detector (resource-id/label X + corner-square X).
    #    Corner heuristic only on real ad activities — on the app's own pages
    #    it taps innocent edge icons (mute toggle).
    n = find_close_button(xml, corner_allowed=any(mk in f for mk in OVERLAY_MARKERS))
    if n:
        log(f"close-X found; tapping {n}")
        global LAST_CLOSE
        LAST_CLOSE = (FOUND_CLOSE, time.time())
        tap(*n)
        time.sleep(2)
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
            W, H = xml_size(xml)
            log(f"reward-granted card; corner-X tap ({W - px(42)}, {min(px(140), H // 8)})")
            tap(W - px(42), min(px(140), H // 8))
        else:
            log(f"reward-granted card; tapping near text at {r}")
            tap(r[0] + px(120), r[1] - px(40))  # the X usually sits above-right of the text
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
                    if bm and abs(int(bm.group(2)) - int(cm.group(2))) < px(60):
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
    if U2.ok and OVERLAY_CYCLES % 4 == 0 and ":id/ia_ad_content" not in xml:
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
        W, H = xml_size(xml)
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
        W, H = xml_size(xml)
        log(f"gms end-card corner-X fallback; tapping ({W - px(42)}, {min(px(140), H // 8)})")
        tap(W - px(42), min(px(140), H // 8))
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
    # The mini-player shows an episode label too, often of another series
    mini = re.search(r'<node[^>]*(?:player_mini_container|content-desc="Mini player)[^>]*>', xml)
    mb = mini and re.search(r'bounds="\[\d+,(\d+)\]\[\d+,(\d+)\]"', mini.group(0))
    my1, my2 = map(int, mb.groups()) if mb else (0, 0)
    for m in re.finditer(r"<node[^>]*>", xml):
        tag = m.group(0)
        em = re.search(EP_LABEL_RE, tag)
        if em:
            b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', tag)
            if b:
                x1, y1, x2, y2 = map(int, b.groups())
                if x2 > x1 and y2 > y1 and not (my1 <= y1 and y2 <= my2):
                    out.append((int(em.group(1) or 0), int(em.group(2)), (y1 + y2) // 2))
    return out

def highest_ep(xml):
    """Furthest (season, episode) row on screen, or None."""
    return max(((s, e) for s, e, _ in parse_eps(xml)), default=None)

def wall_label():
    """The place the farmer goes by (the window shows config.wall_label)."""
    s, e = CKPT.get("wall_season"), CKPT.get("wall_ep")
    return "?" if s is None or e is None else config.ep_label(s, e)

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
        below = [t for t in parse_eps(xml) if t[2] > cta_node[1]]
        if below and not s:
            # The row right above can be hidden behind the page's header;
            # the first locked one, right below, tells its number too.
            nxt = min(below, key=lambda t: t[2])[1] - 1
            if 0 <= nxt - e <= 3:
                e = nxt
        old = (CKPT.get("wall_season"), CKPT.get("wall_ep"))
        if None not in old and not old[0] and not s and 0 < old[1] - e < 10:
            # PocketFM's list is not refreshed right after an unlock; the
            # unlock sheet, which set the wall, knows better.
            log(f"wall held at {config.ep_label(*old)} (the list still ends "
                f"at {config.ep_label(s, e)})")
            return
        if None not in old and bool(old[0]) == bool(s) and (s, e) > old:
            CKPT["unlocked_at"] = time.time()
        CKPT["wall_season"], CKPT["wall_ep"] = s, e
        log(f"wall episode now {config.ep_label(s, e)} (edge banner: {cta_text[:40]})")

def learn_wall_from_sheet(xml):
    """The reward sheet names what was just unlocked ("Episode 199 Unlocked",
    "Episodes 199–201 Unlocked"), always in running numbers. In a series with
    seasons they can't be turned into a season and episode (that needs the
    length of every season), so there they are kept beside the wall."""
    m = re.search(r'text="Episodes? (?:([\d,]+)\D{1,3})?(\d[\d,]*) Unlocked"', xml)
    if not m:
        return
    global LAST_UNLOCK_TAP
    ep = int(m.group(2).replace(",", ""))
    first = int((m.group(1) or m.group(2)).replace(",", ""))
    seasons = bool(CKPT.get("wall_season"))
    before = CKPT.get("wall_total" if seasons else "wall_ep") or 0
    # Counted apart from the wall, which the root scan can move first. Only
    # what the sheet names: any episodes in between were unlocked elsewhere.
    counted = CKPT.get("unlocked_to") or before
    if ep > counted:
        CKPT["unlocked"] = CKPT.get("unlocked", 0) + \
            max(1, ep - max(first - 1, counted))
        CKPT["unlocked_to"] = ep
    if ep > before:
        CKPT["wall_total"] = ep
        if not seasons:
            CKPT["wall_season"], CKPT["wall_ep"] = 0, ep
        CKPT["unlocked_at"] = time.time()
        CKPT["caught_up"] = 0  # is there more? The page tells
        LAST_UNLOCK_TAP = 0.0  # that offer is done; the next needs no cooldown
        log(f"unlocked up to {config.ep_label(0, ep)}")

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

WRONG_SERIES = 0      # wrong series pages in a row
TITLE_ALIASES = set()  # other spellings the app uses for the series title

def _norm_title(t):
    return re.sub(r"[\W_]+", " ", html.unescape(t or "")).strip().casefold()

def limit_left():
    """Seconds the daily ad limit still has to run; 0 when farming is allowed."""
    now = time.time()
    qr, qset = CKPT.get("quota_resume_at", 0), CKPT.get("quota_set_at", 0)
    if now < qr and now < (midnight_after(qset) + 600 if qset else qr):
        return max(1, int(qr - now))
    return 0

def idle_at_limit(xml):
    """Daily limit reached and the keep_playing option is off: wait without
    playing. Returns False when hunt_series should carry on instead."""
    global LIMIT_IDLE
    left = limit_left()
    if not left:
        LIMIT_IDLE = False
        if CKPT["state"] == "WAITING":
            set_state("NAVIGATING")
        return False
    if config.keep_playing():
        stop_idling()
        return False
    if time.time() >= CKPT.get("quota_probe_at", 0):
        return False  # hunt_series tests whether ads are back
    idle(xml, f"daily limit active ({left}s left)")
    return True

def stop_idling():
    """The keep_playing option is on: was it off a moment ago?"""
    global LIMIT_IDLE
    if not LIMIT_IDLE:
        return
    LIMIT_IDLE = False
    log("keep playing was switched on")
    ms = media_snapshot()
    if not SERIES_TITLE_RE.search(ms["desc"] or ""):
        # nothing to resume: the keeper opens the series and plays it
        log("exiting for playback keeper")
        raise SystemExit(0)

def idle(xml, why):
    """Wait a while without playing; `why` is for the log."""
    global LIMIT_IDLE
    if not LIMIT_IDLE:
        LIMIT_IDLE = True
        # Only once, so the user can still press play themselves
        ms = media_snapshot()
        if ms["state"] == 3 and SERIES_TITLE_RE.search(ms["desc"] or ""):
            pause_playback(xml)
    set_state("WAITING")
    log(f"{why}; waiting without playing (keep playing is off)")
    time.sleep(30)

LIMIT_PLAY_TRIES = 0  # tries in a row to get the series playing at the limit

def keep_series_playing(xml, ms, has_target_session, why):
    """No ads to watch (`why`, for the log) and keep_playing on: make sure
    something really plays. The limit sheet's Resume button doesn't always start the series, and the
    player may still hold another series, or an ad that belongs to one."""
    global LIMIT_PLAY_TRIES
    if ms["state"] in (3, 6, 8):  # playing, buffering, connecting
        LIMIT_PLAY_TRIES = 0
        set_state("PLAYING")
        log(f"{why}; playback continues")
        time.sleep(30)
        return
    LIMIT_PLAY_TRIES += 1
    if LIMIT_PLAY_TRIES > 3:
        log("the series does not start playing; exiting for playback keeper")
        raise SystemExit(0)
    log(f"{why}; resuming playback")
    n = node_bounds(xml, r'text="Resume"')
    if has_target_session:
        resume_playback(xml)
    elif n:
        tap(*n)  # the series page's own button: never plays another series
    else:
        recover_to_app(awake=True)  # opens the page at that button
        return
    time.sleep(8)

# ---- every episode that is out is unlocked

NEW_EPISODES_CHECK = 1800  # s between looks for new episodes
SEARCH_LIMIT = 480         # s one search on a fresh page may take
SEARCHED_AT = 0.0          # last search on a fresh page (0: none since the start)
SEARCH_UNTIL = 0.0         # that search is still going on
SHEET_TRIES = 0            # tries in a row to close the unlocked sheet

def close_unlocked_sheet(xml):
    """Its X is a round button without a name, above the title. Failing that,
    tap beside the sheet, then its Resume button, then restart the app."""
    global SHEET_TRIES
    SHEET_TRIES += 1
    title = node_bounds(xml, UNLOCKED_SHEET_RE)
    top = re.search(r'content-desc="Close sheet"[^>]*?bounds="\[\d+,(\d+)\]', xml)
    top = int(top.group(1)) if top else 0
    if SHEET_TRIES == 1:
        for attrs, (x, y) in parse_nodes_lite(xml):
            x1, y1, x2, y2 = map(int, re.findall(r"\d+", attrs["bounds"]))
            if attrs.get("clickable") == "true" and top <= y < title[1] \
                    and not attrs.get("text") and not attrs.get("content-desc") \
                    and max(x2 - x1, y2 - y1) <= px(220):
                tap(x, y)
                return
    resume = node_bounds(xml, r'text="Resume Episode \d[\d,]*"')
    if SHEET_TRIES <= 2 and top:
        tap(px(540), top + px(40))
    elif SHEET_TRIES <= 4 and resume:
        tap(*resume)
    else:
        log("the sheet does not close; restarting the app")
        SHEET_TRIES = 0
        adb("shell", "am", "force-stop", PKG)
        time.sleep(3)
        recover_to_app()

def episode_count(xml):
    """The number beside the page's "Episodes" tab: how many episodes are out,
    locked ones included. None if it is not in sight."""
    nodes = list(parse_nodes_lite(xml))
    tab = next((c for a, c in nodes if a.get("text") == "Episodes"), None)
    if not tab:
        return None
    near = [(c[0], a["text"]) for a, c in nodes
            if re.fullmatch(r"\d[\d,]*", a.get("text", ""))
            and 0 < c[0] - tab[0] < px(300) and abs(c[1] - tab[1]) < px(60)]
    return int(min(near)[1].replace(",", "")) if near else None

def unlocked_total():
    """Running number of the last unlocked episode, as far as known."""
    return max(CKPT.get("unlocked_to") or 0, CKPT.get("wall_total") or 0,
               0 if CKPT.get("wall_season") else CKPT.get("wall_ep") or 0)

def all_unlocked(xml):
    """Does this page show that every episode that is out is unlocked? Either
    the count matches the last unlocked episode (a page opened earlier can be
    a few behind), or the row above the coming one can be downloaded."""
    if node_bounds(xml, CTA_RE) or node_bounds(xml, LOCKED_RE):
        return False
    count = episode_count(xml)
    if count and 0 <= unlocked_total() - count < 10:
        return True
    soon = node_bounds(xml, COMING_SOON_RE)
    rows = sorted(y for _, _, y in parse_eps(xml) if soon and y < soon[1])
    return len(rows) >= 2 and any(
        re.search(UNLOCKED_RE, 'content-desc="%s"' % a.get("content-desc", ""))
        and rows[-2] - px(60) <= c[1] < rows[-1]
        for a, c in parse_nodes_lite(xml))

def note_all_unlocked(xml):
    """Remember it, if this page shows that everything is unlocked."""
    if not all_unlocked(xml):
        return False
    CKPT["caught_up_to"] = max(episode_count(xml) or 0, unlocked_total())
    CKPT["new_check_at"] = time.time() + NEW_EPISODES_CHECK
    CKPT["quiet_until"] = CKPT["wedged_streak"] = 0
    CKPT["season_jumps"] = CKPT["hunt_swipes"] = 0
    CKPT["caught_up"] = time.time()
    log("ALL UNLOCKED: every episode that is out is unlocked. New ones are "
        f"looked for every {NEW_EPISODES_CHECK // 60} minutes")
    return True

def fresh_page(xml):
    """Open the series page anew. The link alone does nothing while the page
    is already open: it would go on showing the old list. Leaving it first
    makes PocketFM load the list again; what plays goes on playing."""
    global SEARCHED_AT
    SEARCHED_AT = time.time()
    if not node_bounds(xml, r'text="Continue [Pp]laying"'):  # not on home
        adb("shell", "input", "keyevent", "4")
        time.sleep(2)
    return recover_to_app()

def look_for_new_episodes(xml):
    """Everything was unlocked: have new episodes come out since?"""
    global SEARCH_UNTIL, LIMIT_IDLE
    CKPT["new_check_at"] = time.time() + NEW_EPISODES_CHECK
    if fresh_page(xml) == "ad":
        CKPT["new_check_at"] = time.time() + 120  # no page to look at yet
        return
    count = None
    for i in range(4):
        xml = dump()
        count = episode_count(xml)
        if count or node_bounds(xml, CTA_RE):
            break
        swipe(540, 1700, 540, 900, 400)
        time.sleep(1.5)
    if wrong_series(xml):
        return
    if not node_bounds(xml, CTA_RE) and count \
            and count <= CKPT.get("caught_up_to", 0):
        log(f"no new episodes yet ({count:,} are out)")
        return
    log(f"new episodes are out ({count:,} now); looking for the ad button"
        if count else "looking for new episodes")
    CKPT["caught_up"] = 0
    LIMIT_IDLE = False
    SEARCH_UNTIL = time.time() + SEARCH_LIMIT
    set_state("NAVIGATING")

def idle_all_unlocked(xml):
    """Everything unlocked: play or wait until new episodes come out. Returns
    False when hunt_series should carry on instead."""
    if not CKPT.get("caught_up"):
        if not note_all_unlocked(xml):
            return False
    elif node_bounds(xml, CTA_RE):
        CKPT["caught_up"] = 0
        return False
    elif time.time() >= CKPT.get("new_check_at", 0):
        look_for_new_episodes(xml)
        return True
    if config.keep_playing():
        stop_idling()
        ms = media_snapshot()
        keep_series_playing(xml, ms, bool(SERIES_TITLE_RE.search(
            ms["desc"] or "")), "everything is unlocked")
    else:
        idle(xml, "everything is unlocked")
    return True

def wrong_series(xml):
    """True if this is another series' page (e.g. the one farmed before was
    still open and the link did not get through); the right one is then
    being opened. A page without a readable title is not judged."""
    global WRONG_SERIES
    title = config.page_title(xml)
    if not title:
        return False
    if _norm_title(title) in TITLE_ALIASES | {_norm_title(SERIES_TITLE)}:
        WRONG_SERIES = 0
        return False
    if WRONG_SERIES >= 2:
        # The link opened this page in a freshly started app: it is the right
        # series, and only the saved title is spelled differently.
        log(f"the series link opens {title!r}; taking it as {SERIES_TITLE!r}")
        TITLE_ALIASES.add(_norm_title(title))
        WRONG_SERIES = 0
        return False
    WRONG_SERIES += 1
    log(f"wrong series on screen: {title!r}; opening {SERIES_TITLE!r}")
    if WRONG_SERIES == 2:
        adb("shell", "am", "force-stop", PKG)
        time.sleep(2)
    if recover_to_app(awake=True) == "ad":
        WRONG_SERIES -= 1  # an ad swallowed the link; that proves nothing
    set_state("NAVIGATING")
    return True

def probing():
    """Is the daily limit being tested (see QUOTA_PROBE_INTERVAL)?"""
    return time.time() < CKPT.get("quiet_until", 0) and not limit_left()

def probing_while_playing(ms=None):
    """The same, with keep_playing on and something playing: the search then
    leaves the player alone until there is an ad button to press."""
    return probing() and config.keep_playing() and \
        (ms or media_snapshot())["state"] in (3, 6, 8)

def end_probe():
    """Testing the daily limit found no ad button (PocketFM may not show one
    then): back to waiting or playing, until the next test, rather than
    searching on and on."""
    log("no ad button found; waiting for the daily limit again")
    CKPT["quota_resume_at"] = CKPT["quiet_until"]
    CKPT["quota_set_at"] = time.time()
    CKPT["quiet_until"] = CKPT["wedged_streak"] = 0
    CKPT["season_jumps"] = CKPT["hunt_swipes"] = 0

def restart_app():
    global SEARCH_UNTIL
    if probing_while_playing():  # a restart would stop the series
        end_probe()
        return
    if time.time() < SEARCH_UNTIL:
        log("no ad button found; waiting on")
        SEARCH_UNTIL = 0.0
        return
    CKPT["wedged_streak"] = CKPT.get("wedged_streak", 0) + 1
    log("wedged; cold-restarting app")
    adb("shell", "am", "force-stop", PKG)
    time.sleep(3)
    recover_to_app()
    set_state("NAVIGATING")
    if time.time() < CKPT.get("quiet_until", 0):
        end_probe()
        return
    # Quota dry: hand off to the playback keeper
    if CKPT["wedged_streak"] >= 6 and time.time() - LAST_UNLOCK_TAP > 1800:
        log("repeated wedged restarts without offers; exiting for playback keeper")
        raise SystemExit(0)

def back_to_edge(xml):
    """Locked episodes in sight but no ad button: it sits right above the
    first locked one. Wait for it if that spot is on screen (it can appear
    after the rows), then move there in slow drags: a flick keeps gliding and
    leaves the button hidden behind the page's header or out of sight.
    Returns False if this page shows no locked episodes, i.e. the edge is
    further down."""
    if not node_bounds(xml, LOCKED_RE) or node_bounds(xml, CTA_RE):
        return False
    for _ in range(2):
        if not node_bounds(xml, UNLOCKED_RE):
            break
        time.sleep(1)
        xml = dump()
        if node_bounds(xml, CTA_RE):
            return True
    log("past the last unlocked episode; scrolling back to the ad button")
    turns, last = 0, "up"
    for _ in range(30):
        locked = node_bounds(xml, LOCKED_RE)
        way = "up" if locked else "down"
        turns += way != last
        last = way
        if turns >= 4:  # went over the spot both ways: it is not there
            log("no ad button at the last unlocked episode")
            restart_app()
            return True
        if not locked:
            swipe(540, 1400, 540, 1100, 1200)
        elif node_bounds(xml, UNLOCKED_RE):
            swipe(540, 1000, 540, 1300, 1200)
        else:
            swipe(540, 750, 540, 1600, 1500)
        time.sleep(0.7)
        xml = dump()
        if node_bounds(xml, CTA_RE):
            return True
    log("too far down; reopening the series page")
    recover_to_app(awake=True)
    return True

def hunt_series(xml):
    """NAVIGATING: find the CTA on the series page (scroll / season jumps).
    Returns False to signal 'mini-player blocking, retry shortly'."""
    global SEARCH_UNTIL
    if wrong_series(xml):
        return None
    # Before the over-jump guard: which rows are in sight is of no interest
    # while waiting.
    if idle_all_unlocked(xml):
        return None
    if idle_at_limit(xml):
        return None
    if time.time() < CKPT.get("quiet_until", 0) and time.time() > \
            CKPT["quota_probe_at"] - QUOTA_PROBE_INTERVAL + QUOTA_PROBE_LIMIT:
        end_probe()
        return None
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
        and bool(wall[0]) == bool(vis[0][0]) \
        and min((s, e) for s, e, _ in vis) > wall
    ms = media_snapshot()
    has_target_session = bool(SERIES_TITLE_RE.search(ms["desc"] or ""))
    # (While a test runs beside the playing series, an ad between two episodes
    # hides the session for a moment; that is no over-jump.)
    if (past_text or (past_rows and not has_target_session)) and not cta_here \
            and not probing_while_playing(ms):
        cur = current_season(xml)
        oj = CKPT.get("overjump_streak", 0) + 1
        CKPT["overjump_streak"] = oj
        wall_str = wall_label()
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
            if wall[0] == 0:  # the place on record is out of date
                log(f"forgetting {wall_str}; looking for the ad button afresh")
                CKPT["wall_season"] = CKPT["wall_ep"] = None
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
    left = limit_left()
    if left:
        now = time.time()
        if now >= CKPT.get("quota_probe_at", 0):
            # Probe the gate: clear it and fall through to the normal CTA
            # logic for one attempt. A real cap re-parks itself via the
            # daily_limit sheet handler; a phantom one starts farming.
            CKPT["quota_probe_at"] = now + QUOTA_PROBE_INTERVAL
            log(f"daily limit nominal ({left}s); probing real cap — gate cleared for one attempt")
            CKPT["quiet_until"] = CKPT["quota_resume_at"]
            set_state("NAVIGATING")
            CKPT["quota_resume_at"] = 0
            CKPT["quota_set_at"] = 0
            if probing_while_playing(ms):
                log("looking for the ad button while the series plays")
                recover_to_app(awake=True)  # a fresh page; this one is old
                return None
        else:
            keep_series_playing(xml, ms, has_target_session,
                                f"daily limit active ({left}s left)")
            return None
    # Banner on screen, or an app version with one long list: go for the banner
    # directly. Waiting for playback to get there could take hours.
    # The same while testing a daily limit.
    direct = bool(cta_here or probing() or time.time() < SEARCH_UNTIL
                  or node_bounds(xml, SERIES_PAGE_RE))
    if direct and ms["state"] == 3 and has_target_session \
            and not probing_while_playing(ms):
        log("episode playing; pausing it to go to the ad button")
        pause_playback(xml)
        time.sleep(1)
    # Not over-jumped: if the pointer is paused, resume playback — episodes
    # auto-advance and the banner appears when the pointer hits the wall.
    if ms["state"] == 2 and has_target_session and not direct:
        log("re-watch paused; resuming playback")
        resume_playback(xml)
        time.sleep(8)
        set_state("PLAYING")
        return None
    if ms["state"] == 3 and has_target_session and not direct:
        # media playing — but check the CTA FIRST (the banner appears when
        # the pointer reaches the wall; don't sleep past it)
        n = node_bounds(xml, CTA_RE)
        if n:
            if wrong_series(xml):
                return None
            if time.time() - LAST_UNLOCK_TAP < 90:
                log("cta present but cooling down; waiting")
                time.sleep(15)
                return None
            log("cta found (while playing)")
            on_chain_tap()
            learn_wall_episode(xml, n)
            tap(*n)
            time.sleep(6)
            return None
        if time.time() - max(SEARCHED_AT, LAST_UNLOCK_TAP) > NEW_EPISODES_CHECK:
            log("looking for the ad button on a fresh page")
            fresh_page(xml)
            SEARCH_UNTIL = time.time() + SEARCH_LIMIT
            return None
        log("re-watch playing; waiting for pointer to reach the wall")
        set_state("PLAYING")
        time.sleep(30)
        return None
    # CTA visible right now (page idle, no media session)
    n = node_bounds(xml, CTA_RE)
    if n:
        if wrong_series(xml):
            return None
        if time.time() - LAST_UNLOCK_TAP < 90:
            log("cta present but cooling down; waiting")
            time.sleep(15)
            return None
        log("cta found")
        on_chain_tap()
        learn_wall_episode(xml, n)
        tap(*n)
        time.sleep(6)
        return None
    if back_to_edge(xml):
        return None
    # Fast path to the unlock edge. While the episode list is scrolling the
    # series page floats a transient button ("Last unlocked", or "Last played"
    # when scrolled above the last played chapter) that jumps straight to the
    # unlock edge — exactly where the CTA banner lives. It only exists ~1-2s
    # after a fling, so the swipe+tap must run back-to-back in one adb shell
    # command at the button's fixed spot. That spot is only known for a
    # 1080-wide screen; elsewhere it could hit an episode row, so there the
    # button must be seen first (needs the quick u2 dump). The destination is
    # context-dependent, so verify the CTA actually appeared; on a miss, hand
    # the fresher dump to the scroll hunt below instead of assuming success.
    if U2.ok:
        swipe(540, 1700, 540, 500, 400)
        jump = node_bounds(dump(), r'(?i)text="Last unlocked[^"]*"')
        if jump:
            tap(*jump)
    elif config.screen_size(adb_sh)[0] == 1080:
        adb("shell", "input swipe 540 1700 540 500 400; input tap 540 1841")
    else:
        swipe(540, 1700, 540, 500, 400)
    time.sleep(2)
    xml_fp = dump()
    n = node_bounds(xml_fp, CTA_RE)
    if n:
        if wrong_series(xml_fp):
            return None
        if time.time() - LAST_UNLOCK_TAP < 90:
            log("cta (fast-path) cooling down; waiting")
            time.sleep(15)
            return None
        log("cta found via last-unlocked fast-path")
        on_chain_tap()
        learn_wall_episode(xml_fp, n)
        tap(*n)
        time.sleep(6)
        return None
    if back_to_edge(xml_fp):
        return None
    xml = xml_fp  # list may have moved (e.g. to "last played"); keep hunt fresh
    # Hunt: cumulative forward swipes (wall can be many rows down)
    start_ep = highest_ep(xml)
    xml_last = xml  # freshest dump after the last swipe (for LOAD MORE check)
    short_streak = 0
    for i in range(8):
        log(f"hunting; scrolling list ({i})")
        # When the wall episode row is visible, the banner is right below it:
        # use a short swipe so we don't blow past it. But if the banner is NOT
        # there (stale wall / dry quota), the label stays in the dump and the
        # short swipe repeats forever (observed 6x in a row) — cap it
        # at 2 and escalate to a full swipe past the row.
        wall_row = wall[0] is not None and wall in [
            (s, e) for s, e, _ in parse_eps(xml_last)]
        if wall_row and short_streak < 2:
            log("wall episode row visible; short swipe to reveal banner")
            swipe(540, 1700, 540, 1100, 500)
            short_streak += 1
            time.sleep(2)
        else:
            if wall_row:
                log("wall row still visible after short swipes; full swipe past it")
            swipe(540, 1700, 540, 500, 400)
            short_streak = 0
        time.sleep(2)
        xml_last = dump()
        n2 = node_bounds(xml_last, CTA_RE)
        if n2:
            if wrong_series(xml_last):
                return None
            if time.time() - LAST_UNLOCK_TAP < 90:
                log("cta (scroll) cooling down; waiting")
                time.sleep(15)
                return None
            log(f"cta found after scroll {i}")
            on_chain_tap()
            learn_wall_episode(xml_last, n2)
            tap(*n2)
            time.sleep(6)
            return None
        if back_to_edge(xml_last):
            return None
        if note_all_unlocked(xml_last):
            return None
        if node_bounds(xml_last, LOAD_MORE_RE):
            break  # end of the loaded rows; more swipes change nothing
    # Still reaching new episodes? Then this is a long list, not a drift: the
    # edge can be hundreds of rows below the page's starting point.
    reached = highest_ep(xml_last)
    advancing = bool(reached and (start_ep is None or reached > start_ep))
    if reached:
        log(f"hunt reached {config.ep_label(*reached)}")
    CKPT["hunt_swipes"] = 0 if advancing else CKPT.get("hunt_swipes", 0) + 8
    # Drift recovery: the CTA banner sits near the TOP of the list (next to
    # the Resume pointer) — scroll back UP in checked steps until found.
    if CKPT["hunt_swipes"] > 30:
        log("hunt drifted; climbing back up toward the banner")
        for i in range(12):
            swipe(540, 600, 540, 1700, 400)
            time.sleep(2)
            xml2 = dump()
            n2 = node_bounds(xml2, CTA_RE)
            if n2:
                if wrong_series(xml2):
                    return None
                if time.time() - LAST_UNLOCK_TAP < 90:
                    log("cta (climb) cooling down; waiting")
                    time.sleep(15)
                    return None
                log(f"cta found while climbing ({i})")
                on_chain_tap()
                tap(*n2)
                time.sleep(6)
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
    if CKPT.get("season_jumps", 0) >= 15 and not advancing:
        log("too many season jumps without a chain; re-anchoring")
        CKPT["season_jumps"] = 0
        CKPT["hunt_swipes"] = 25
        return None
    n = node_bounds(xml_last, r'text="Next Sea[^"]*"') or node_bounds(xml_last, LOAD_MORE_RE)
    if n:
        log("jumping to next season / load more")
        CKPT["season_jumps"] = CKPT.get("season_jumps", 0) + 1
        before = highest_ep(xml_last)
        tap(*n)
        for _ in range(8):  # until the new rows are there
            time.sleep(1)
            xml_last = dump()
            if node_bounds(xml_last, CTA_RE) or highest_ep(xml_last) != before \
                    or not node_bounds(xml_last, LOAD_MORE_RE):
                break
        n2 = node_bounds(xml_last, CTA_RE)
        if n2:
            if wrong_series(xml_last):
                return None
            log("cta found after season jump")
            on_chain_tap()
            learn_wall_episode(xml_last, n2)
            tap(*n2)
            time.sleep(6)
        else:
            back_to_edge(xml_last)
        return None
    if advancing:
        return None
    # Mini-player blocks the list: retry shortly
    if node_bounds(xml_last, r'content-desc="Mini player[^"]*"'):
        log("mini-player present; scrolling further")
        return False
    # Wedged: nothing actionable at all — cold restart, deep-link back
    restart_app()
    return None

# ---------------------------------------------------------------- lost phone

PHONE_RETRY = 30  # s between attempts to reach a phone that is gone

def phone_answers():
    """Does the phone still answer? A phone that left the Wi-Fi can stay
    listed as connected for many minutes, so ask it something."""
    try:
        return "ok" in (adb("shell", "echo", "ok", timeout=10).stdout or "")
    except Exception:
        return False

def reconnect_wifi():
    """Connect the saved Wi-Fi phone again. A stale entry has to go first."""
    for verb in ("disconnect", "connect"):
        try:
            subprocess.run(["adb", verb, WIFI_ADDR], capture_output=True,
                           text=True, timeout=15)
        except Exception:
            pass

def wait_for_phone():
    """When the phone is gone, say so, wait until it is back, however long
    that takes, and open the series again. False if it wasn't gone."""
    if phone_answers():
        return False
    gone = time.time()
    log("PHONE DISCONNECTED: it doesn't answer. Check that it is on and "
        + ("on the Wi-Fi, or plug it in" if WIFI_ADDR else "plugged in")
        + ". Farming goes on by itself once it is back")
    # Only shown, not kept: the state to resume in stays as it was
    save_ckpt({**CKPT, "phone_lost": True})
    said = gone
    while True:
        if WIFI_ADDR:
            reconnect_wifi()
        if phone_answers():
            break
        if time.time() - said >= 1800:
            said = time.time()
            log(f"phone still disconnected ({(said - gone) / 60:.0f} min)")
        time.sleep(PHONE_RETRY)
    save_ckpt(CKPT)
    away = time.time() - gone
    log(f"phone is back after {away / 60:.0f} min; farming goes on")
    # After a short drop everything is still on screen; later it may be locked
    if away > 60 and recover_to_app() != "ad":
        set_state("NAVIGATING")
    return True

def open_lock_screen():
    """The lock screen hides the app and looks like another one. Open it, or
    ask for that and wait. False if the phone isn't locked."""
    if not config.screen_locked(adb_sh):
        return False
    if config.unlock(adb_sh):
        log("phone was locked; opened its lock screen")
        return True
    said = 0
    # Only shown, not kept, as in wait_for_phone
    save_ckpt({**CKPT, "phone_locked": True})
    while config.screen_locked(adb_sh):  # None: gone, the main loop sees to it
        if time.time() - said >= 1800:
            said = time.time()
            log("PHONE LOCKED: it wants its PIN, pattern or password. Unlock "
                "it, and farming goes on by itself")
        time.sleep(10)
    save_ckpt(CKPT)
    log("phone is unlocked; farming goes on")
    return True

# ---------------------------------------------------------------- main loop

log(f"=== watcher started (PocketFM Farmer {VERSION}) ===")
log(f"faster control (uiautomator2): {U2.status}; "
    f"root: {'on' if config.option(CFG, 'root') else 'off'}")
log(f"resumed checkpoint: {CKPT}")
set_state(CKPT["state"])
LIMIT_IDLE = CKPT["state"] == "WAITING"
STARTED_AT = time.time()
HAND_STARTED_WINDOW = 600  # s after start in which a running ad counts as an offer
LAST_PROGRESS = 0.0
LAST_MEDIA = {"position": None}
STALL_TICKS = 0
U2_STATUS = U2.status
SHEET_SINCE = 0.0  # when the unlocked sheet came up
CKPT["new_check_at"] = 0  # just started: look for new episodes right away

while True:
    try:
        U2.retry_if_due()
        if U2.status != U2_STATUS:
            U2_STATUS = U2.status
            log(f"faster control (uiautomator2): {U2_STATUS}")
        f = focus()
        top = top_activity()
        if f == "?" and top == "?" and wait_for_phone():
            continue  # no answer at all: it was gone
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
                if not CKPT.get("caught_up"):  # there is no edge then
                    refresh_edge()
            except Exception as e:
                log(f"edge refresh error: {e}")
        save_ckpt(CKPT)

        learn_wall_from_sheet(xml)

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
            if open_lock_screen():
                continue
            log(f"other app on top (top={top}); recovering")
            # (Play Store panels open by themselves; they prove nothing.)
            if LAST_CLOSE[0] and time.time() - LAST_CLOSE[1] < 8 and \
                    "com.android.vending" not in top:
                BANNED_CLOSE.add(LAST_CLOSE[0])
                log(f"that close button was fake ({LAST_CLOSE[0]}); "
                    "ignoring it for the rest of this ad")
            if recover_to_app(awake=True) != "ad":
                set_state("NAVIGATING")
            continue
        if screen == "overlay":
            UNKNOWN_STREAK = 0  # each ad gets its own waiting time
            CKPT["quota_hits"] = 0  # an ad did load (tapping the CTA proves nothing)
            # An ad between two episodes of the playing series says nothing
            # about the limit; one after the ad button does.
            if CKPT.get("last_unlock", 0) > \
                    CKPT.get("quota_probe_at", 0) - QUOTA_PROBE_INTERVAL:
                CKPT["quiet_until"] = 0
            handle_overlay(xml, f)
            # Mintegral/Cocos playables need ~20 cycles before their X-tap
            # rotation; resetting the counter here livelocked the countdown
            # (observed: zero ads served). Let playables run.
            mintegral_playable = "mbridge" in xml or "Cocos2dGameContainer" in xml
            if CKPT["state"] != "CHAIN" and OVERLAY_CYCLES > 8 and not mintegral_playable:
                OVERLAY_CYCLES = 0
                set_state("NAVIGATING")
            continue
        if screen == "next_ad":
            UNKNOWN_STREAK = 0
            OVERLAY_CYCLES = 0
            CKPT["quiet_until"] = 0  # an offer is running, perhaps by hand
            BANNED_CLOSE.clear()
            n = re.search(r'text="(\d+/\d+)"', xml)
            if CKPT["state"] != "CHAIN" or (n and n.group(1) != AD_COUNT):
                AD_COUNT = n.group(1) if n else ""
                log(f"ads watched: {AD_COUNT or '?'}")
            set_state("CHAIN")
            time.sleep(2)
            continue
        if screen == "unknown":
            UNKNOWN_STREAK += 1
            if UNKNOWN_STREAK == 1:
                UNKNOWN_SINCE = time.time()
            waited = time.time() - UNKNOWN_SINCE
            in_ad = bool(node_bounds(xml, INAPP_AD_RE))
            if in_ad and (time.time() - LAST_UNLOCK_TAP < 1800 or
                          time.time() - STARTED_AT < HAND_STARTED_WINDOW):
                # e.g. a restart in the middle of an offer, or an ad the user
                # started by hand just before pressing Start: let it finish
                if CKPT["state"] != "CHAIN":
                    log("an ad is already playing; letting it finish")
                set_state("CHAIN")
            if CKPT["state"] == "CHAIN" and \
                    waited < (INAPP_AD_LIMIT if in_ad else UNKNOWN_LIMIT):
                # mid-chain the ad itself dumps as "unknown" while it loads,
                # plays or rotates; Back aborts the ad and the deep-link
                # relaunch re-arms it (recovery spiral). Re-dump instead.
                if UNKNOWN_STREAK % 5 == 1:
                    log(f"ad {'playing' if in_ad else 'loading'} "
                        f"({int(waited)}s); waiting for its X")
                time.sleep(2)
                continue
            if UNKNOWN_STREAK == 1:
                # most unknowns are a page caught mid-render; re-dump next
                # cycle instead of Back-ing the app off the screen
                log("unknown screen (1); re-dumping (render race)")
                time.sleep(6)
                continue
            said = screen_text(xml)
            if said != UNKNOWN_SAID:
                UNKNOWN_SAID = said  # once per screen, not on every retry
                log(f"unknown screen says: {said}")
            log(f"unknown screen ({UNKNOWN_STREAK}); Back, then recover")
            adb("shell", "input", "keyevent", "4")
            time.sleep(4)
            if UNKNOWN_STREAK >= 3:
                if recover_to_app() != "ad":
                    set_state("NAVIGATING")
                UNKNOWN_STREAK = 0
            continue
        UNKNOWN_STREAK = 0

        # ---- state dispatch ----
        if screen == "unlocked_sheet":
            # Right after the last ad the next offer may still be loading
            SHEET_SINCE = SHEET_SINCE or time.time()
            if time.time() - SHEET_SINCE < 6:
                time.sleep(2)
                continue
            log("no further offer on this sheet; closing it")
            close_unlocked_sheet(xml)
            time.sleep(3)
            set_state("NAVIGATING")
            continue
        SHEET_SINCE, SHEET_TRIES = 0.0, 0
        if screen == "player":
            log("fullscreen player; Back to series page")
            adb("shell", "input", "keyevent", "4")
            time.sleep(2)
            xml2 = dump()
            n2 = node_bounds(xml2, CTA_RE)
            if n2 and time.time() - LAST_UNLOCK_TAP >= 90 \
                    and not wrong_series(xml2):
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
            # Repeats: dismiss with Try Later and wait, briefly at first. This
            # sheet does not mean the daily limit is reached (that one has its
            # own sheet), only that no ad came back this time.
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
            backoff = LOAD_FAIL_WAITS[min(hits - 2, len(LOAD_FAIL_WAITS) - 1)]
            log(f"quota_sheet #{hits}: PocketFM could not load an ad; "
                f"trying again in {backoff}s")
            set_state("NAVIGATING")
            n = node_bounds(xml, r'text="Try Later"')
            if n:
                tap(*n)
            else:
                adb("shell", "input", "keyevent", "4")
            if hits >= 2 + len(LOAD_FAIL_WAITS):
                CKPT["quota_hits"] = 0
                save_ckpt(CKPT)
                log("no ad loaded after many tries; exiting for playback keeper")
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
                if screen2 in ("overlay", "unknown", "next_ad", "quota_sheet", "daily_limit",
                               "anr", "other_app", "progress_sheet", "rewards",
                               "unlocked_sheet",
                               "permission"):
                    log(f"backoff interrupted: {screen2} on top (top={top2}); "
                        f"handing to main loop")
                    if screen2 in ("overlay", "unknown", "next_ad"):
                        set_state("CHAIN")  # an ad is loading, e.g. tapped by hand
                    break
                if time.time() - last_beat >= 60:
                    last_beat = time.time()
                    log(f"no ad available yet; trying again in {max(0, int(deadline - time.time()))}s")
            continue
        if screen == "daily_limit":
            # Chain finished on the daily streak (e.g. 8/8) and the app says
            # when ads return. Store the reset time and let hunt_series wait
            # until then; with keep_playing on, resume playback NOW.
            # Keep the FIRST estimate: the coin sheet's "3 hours" is static
            # text, so re-parsing every cycle would push quota_resume_at past
            # the real reset and idle hours after it.
            mm = re.search(r'text="Come back in ([^"]+)"', xml)
            wait_s = parse_comeback(mm.group(1)) if mm else 3600
            play = config.keep_playing()
            now = time.time()
            qset = CKPT.get("quota_set_at", 0)
            if not qset or now >= midnight_after(qset):
                # first sheet, or a day boundary rolled since the last one:
                # start a fresh quota episode; clamp to the real midnight reset
                CKPT["quota_set_at"] = now
                CKPT["quota_resume_at"] = min(now + wait_s, midnight_after(now) + 600)
            CKPT["quota_probe_at"] = time.time() + QUOTA_PROBE_INTERVAL
            LIMIT_IDLE = False  # the app may be playing again: pause it once
            log(f"daily limit sheet: {mm.group(1).strip() if mm else '?'} "
                f"({wait_s}s); {'resuming playback' if play else 'waiting'}, "
                "farming resumes after")
            n = play and node_bounds(xml, r'text="Resume Episode \d+"')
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
    except subprocess.TimeoutExpired as e:
        try:
            if not wait_for_phone():
                log(f"ERROR {e!r}")
                time.sleep(10)
        except Exception as e2:
            log(f"ERROR {e2!r}")
            time.sleep(10)
    except Exception as e:
        log(f"ERROR {e!r}")
        time.sleep(10)
