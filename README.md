# pocketfm-farmer

> **Not technical?** Mac/Linux: [START-HERE.md](START-HERE.md) — a
> plain-English setup guide. **Windows:** there's a no-install GUI version,
> `PocketFMFarmer.exe` — see [WINDOWS.md](WINDOWS.md) (user guide) and
> [BUILDING.md](BUILDING.md) (how the exe is built).

Farm PocketFM's "unlock episodes with ads" offers on your own Android phone,
unattended. The tool drives the phone's own PocketFM app over ADB — it never
touches your account, needs no credentials, and stores none.

One phone = one farmer. Run a separate copy of this folder (and a separate
`connect` + `series`) per phone/series pair.

## What it needs

- An Android phone with **PocketFM installed and signed in**
- **USB debugging** enabled (Developer options), or Wi-Fi adb
- **ADB platform-tools** on the computer (`adb` on PATH)
- Python 3.9+
- Optional but recommended:
  - **root** on the phone — the unlock-frontier scanner reads the app's cached
    episode list, which needs `su` (or adbd running as root). Off by default;
    turn it on with `python3 farmer.py options --root on`. Without root the
    farmer still works; it just learns the wall position from the UI instead.
  - `pip install uiautomator2 websocket-client` — much faster taps and screen
    dumps. Off by default; turn it on with
    `python3 farmer.py options --uiautomator2 on`. Falls back to plain adb.
    `options --remove-uiautomator2` deletes its helper from the phone.

## Setup

```bash
# 1. pair with the phone
python3 farmer.py connect                 # USB: plug in + accept the RSA prompt
python3 farmer.py connect 192.168.1.50:5555   # or Wi-Fi adb

# 2. pick the series to farm (interactive)
python3 farmer.py series

# 3. farm in this terminal
python3 farmer.py run
```

`connect` also keeps the screen awake while charging and raises the sleep
timeout — a sleeping screen stops the farming.

### Choosing the series

`farmer.py series` offers three ways:

1. **cached shows** — lists the shows your phone's PocketFM cache already
   knows (browse a show in the app first; root makes the read reliable),
2. **URL / hash** — paste the link from PocketFM's *Share → Copy link*
   (or any `pocketfm.com/show/<hash>` URL),
3. **search by name** — the tool opens the app's search on the phone, you tap
   your series, and it identifies the show from the freshly cached data.

In all cases the tool opens the series page, suggests the title it sees, and
you confirm or correct it. The suggested title must match what the app shows,
because the watcher uses it to recognize the series page.

## Running 24/7

```bash
python3 farmer.py install-service --start   # systemd user service
python3 farmer.py status                    # config, processes, recent logs
python3 farmer.py stop                      # stop everything
python3 farmer.py uninstall-service
```

The service runs `supervisor.sh`, which:

- runs `adwatch.py` (the farmer) in a loop;
- when the ad offers run dry (`adwatch.py` exits 0), plays the series through
  `keeper.py` for a 45-minute window (`KEEPER_WINDOW` env, in seconds), then
  resumes farming;
- PocketFM enforces a loose daily ad cap; the farmer notices the "daily limit"
  sheet, keeps playback running, and resumes when the cap lifts.

To have the service start before you log in: `loginctl enable-linger $USER`.

## Commands

| command | what it does |
|---|---|
| `connect [serial \| ip:port]` | pair with the phone, check PocketFM, tune screen settings, save device |
| `series` | interactive series selector (cache list / URL / search) |
| `options [--uiautomator2 on\|off] [--root on\|off]` | show or switch the optional features (both off by default) |
| `run` | farm in the foreground (supervisor loop, Ctrl-C stops) |
| `status` | config, running processes, recent log lines |
| `stop` | stop the supervisor, farmer and keeper |
| `doctor` | check adb, phone, PocketFM, screen settings, root, config |
| `install-service [--start]` | systemd user unit for 24/7 operation |
| `uninstall-service` | remove the unit |

Environment overrides: `ADB_SERIAL` / `ADB_WIFI` pin a device without editing
`config.json`; `KEEPER_WINDOW` sets the playback window; `ADB_LOG` moves the
farmer log.

## How it works

- `adwatch.py` — state machine (NAVIGATING → CHAIN → PLAYING, RECOVER on
  failures). It finds the "Unlock N episodes with N more ads" banner below the
  last unlocked episode, taps through the ad chains, closes end-cards, and
  checkpoints to `state.json`.
- `edge_scan.py` — finds the account's true unlock frontier ("book edge") by
  reading PocketFM's own cached episode-list API responses from the phone
  (`/data/data/com.radio.pocketfm/cache/HttpCache`). A row past the frontier
  has no `video_url_enc_fb`; the last row with one is the wall. The wall only
  ever moves forward.
- `keeper.py` — playback mode: keeps the series playing (and really progressing)
  when there are no offers to farm, e.g. during the daily ad-cap window.
- `devui.py` — optional fast path: uiautomator2 for taps/dumps and a CDP
  bridge for closing ad webviews that plain adb cannot see.
- `config.py` / `config.json` — device + series settings; created by
  `connect` and `series`. See `config.example.json`.
- `pocketfm_farmer.py` / `gui.py` — Windows exe entry point + tkinter GUI.
  The GUI supervises hidden `--worker` subprocesses (adwatch / keeper /
  edge_scan) — the in-process equivalent of `supervisor.sh`. See
  WINDOWS.md and BUILDING.md.

Logs live in `logs/` (`adwatch.log`, `keeper.log`, `supervisor.log`,
`progress.log`).

## Troubleshooting

- **"no adb devices visible"** — accept the RSA fingerprint prompt on the
  phone; for Wi-Fi run `adb tcpip 5555` once over USB, or enable Wireless
  debugging and use the port it shows (often not 5555).
- **"no series configured"** — run `python3 farmer.py series`.
- **farmer keeps recovering / nothing happens** — `python3 farmer.py doctor`,
  then check `logs/adwatch.log`. A sleeping or locked screen is the usual
  culprit; `connect` sets the keep-awake options, but some ROMs override them.
- **edge scan finds no boundary** — open the series' episode list in the app
  and scroll near your current position once (the cache only knows what the
  app fetched recently), then let the watcher refresh (every ~15 min).
- **"another instance holds the lock"** — only one farmer may drive a phone;
  `python3 farmer.py status` shows what is running, `stop` clears it.
- **daily limit sheet** — expected: PocketFM caps ads per day. The farmer
  switches to playback and resumes on its own; the cap resets at local
  midnight.

## Privacy

Everything personal (device serial/IP, series title, progress) lives in
`config.json`, `state.json` and `logs/` — all gitignored. The program itself
contains no account data and sends nothing anywhere: it only talks to your
phone through adb.