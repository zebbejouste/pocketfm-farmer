# PocketFM Farmer

**Unlocks PocketFM episodes for you by watching the "unlock with ads" offers on your own Android phone.**

Plug in your phone, pick a series and press Start. The program taps through the ads, closes them when they finish, and carries on to the next offer. When the daily ad limit is reached, it waits for the limit to reset. If you like, it can keep playing your series meanwhile, to unlock the free chapters.

![The PocketFM Farmer window](docs/screenshot.png)

**[⬇ Download for Windows, Mac or Ubuntu](../../releases/latest)** · [Windows guide](WINDOWS.md) · [Ubuntu guide](#ubuntu-get-started) · [Mac guide](#mac-get-started) · [Linux and Mac without the window](START-HERE.md) · [Build it yourself](BUILDING.md)

> [!WARNING]
> This is an unofficial project with no connection to PocketFM. Automating ad views may break PocketFM's terms of service, and your account could be limited or banned. Use it at your own risk, and only on your own phone and account.

## Contents

- [What you need](#what-you-need)
- [Set up your phone](#set-up-your-phone)
- [Windows: get started](#windows-get-started)
- [Ubuntu: get started](#ubuntu-get-started)
- [Mac: get started](#mac-get-started)
- [Linux and Mac without the window](#linux-and-mac-without-the-window)
- [Start faster](#start-faster)
- [While it's running](#while-its-running)
- [Optional features](#optional-features)
- [Troubleshooting](#troubleshooting)
- [Questions](#questions)
- [Remove everything](#remove-everything)
- [Command reference](#command-reference)
- [How it works](#how-it-works)
- [License](#license)

## What you need

| | |
|---|---|
| **Phone** | Android, with PocketFM installed and signed in. Root is **not** required. |
| **Cable** | A USB cable that carries data. Some cheap cables only charge. Wi-Fi works too. |
| **Computer** | Windows 10 or 11 (64-bit), Linux, or a Mac. |

The phone is busy while the program runs, so a spare phone is ideal.

## Set up your phone

You only do this once.

1. Open **Settings → About phone** and tap **Build number** seven times. On Samsung phones it's under **About phone → Software information**.
2. Go back, open **Developer options** (often under **System**) and turn on **USB debugging**.
3. If your phone has a PIN or pattern, consider turning it off while farming. The program opens a lock screen without one by itself, but it can't enter your PIN.

## Windows: get started

You don't need to install Python or anything else.

1. **Download** `PocketFMFarmer.exe` from the [latest release](../../releases/latest) and double-click it. If Windows says "Windows protected your PC", click **More info → Run anyway**. The warning appears because the program isn't signed.
2. **Connect the phone.** Plug it in, tap **Allow** on the phone when it asks about USB debugging, then press **Connect** in the program.
3. **Choose a series.** Copy its link: in the PocketFM app, open the series and tap **Share → Copy link**, or open the series on [pocketfm.com](https://pocketfm.com) and copy the address from your browser. Paste it into **Series link**, press **Use link**, and check that the title it shows is right.
4. **Press Start farming.** To start faster, first scroll to the blue banner in the PocketFM app: see [Start faster](#start-faster).

There's a more detailed walkthrough in the [Windows guide](WINDOWS.md).

## Ubuntu: get started

You get the same window as on Windows, and you don't need to install Python or anything else. It runs on Ubuntu 22.04, Debian 12 and newer.

1. **Download** `PocketFMFarmer-ubuntu.tar.gz` from the [latest release](../../releases/latest) and unpack it (right-click → **Extract**).
2. Put the `PocketFMFarmer` folder where you want to keep it, such as your home folder.
3. Open the folder and double-click `PocketFMFarmer`. If nothing happens, right-click in the folder, choose **Open in Terminal** and run `./PocketFMFarmer`.

The first start adds **PocketFM Farmer** to your applications menu. After that, open it from there.

From here on it works like the Windows version: see step 1 and steps 3 to 5 of the [Windows guide](WINDOWS.md). Settings, progress and logs stay in the same folder, in `PocketFMFarmer-data`. If you move the folder, start the program from there once to update the menu icon.

**To update,** close the program and unpack the new version over the old folder. That also works over version 1.0, and keeps your settings.

**If a phone on a USB cable shows "no permissions",** run `sudo apt install android-sdk-platform-tools-common`, then plug the phone in again.

If you've set up the background service below, stop it before you use the window: only one of them can control the phone.

**Rather run it from the source,** or have a computer with an ARM chip? Download this project, open a terminal in its folder and run `bash PocketFMFarmer.sh`. The first start installs what's missing (`python3-tk`, `python3-venv` and `adb`; it may ask for your password). `build-linux.sh` makes the self-contained version.

## Mac: get started

You get the same window here too.

1. **Download** the `.dmg` for your Mac from the [latest release](../../releases/latest): `arm64` for an Apple chip (M1 or newer), `x86_64` for Intel. The Apple menu → **About This Mac** tells you which one you have.
2. Open it and drag the **PocketFM Farmer** folder onto **Applications**.
3. Open the app in that folder. macOS blocks it the first time, because it isn't signed: open **System Settings → Privacy & Security**, scroll down and press **Open Anyway**.

You don't need Python or anything else. Settings, progress and logs stay in the same folder, in `PocketFMFarmer-data`.

**To update,** quit the app and replace only the app inside the folder. Replacing the whole folder would delete your settings and progress.

After that it works like the Windows version: see step 1 and steps 3 to 5 of the [Windows guide](WINDOWS.md). While the window is open, the Mac doesn't go to sleep by itself. Closing the lid still puts it to sleep.

**Rather run it from the source?** Download this project, put its folder in your home folder, open **Terminal**, and run `bash ` followed by the path of `PocketFMFarmer.command` (you can drag the file into the window). It sets up what's missing inside that folder and makes an app there. `build-mac.command` makes a `.dmg` the same way.

## Linux and Mac without the window

You need Python 3.9 or newer and `adb`:

```bash
sudo apt install adb              # Ubuntu, Debian
sudo dnf install android-tools    # Fedora
```

Download this project, open a terminal in its folder, and run:

```bash
python3 farmer.py connect    # pair with the phone (tap Allow on it)
python3 farmer.py series     # press Enter, then paste the series' link
python3 farmer.py run        # start farming; Ctrl+C stops it
```

Before `run`, see [Start faster](#start-faster). New to the terminal? The [step-by-step guide](START-HERE.md) explains every step.

**On a Mac,** also run `brew install android-platform-tools flock coreutils`.

### Run it all day (Linux)

```bash
python3 farmer.py install-service --start    # start now and at every login
loginctl enable-linger $USER                 # optional: keep running when logged out
```

Check on it with `python3 farmer.py status`, and stop it with `python3 farmer.py stop`.

## Start faster

The farmer starts from whatever the phone is showing. To save it the search, do this before you start farming:

1. In the PocketFM app, open your series.
2. Scroll to the blue **"Unlock … episodes"** banner just below your last unlocked episode.
3. Leave it on screen, and start farming.

The farmer taps the banner right away, and works out your last unlocked episode from the rows above it. Otherwise it scrolls to find the banner, which can take a long time when many episodes are unlocked.

If an ad is already playing when you start, the farmer lets it finish instead of cancelling it.

## While it's running

- **Keep the phone plugged in, and don't use it.** The program is controlling the screen.
- **Keep the computer awake.** On Windows, leave the program window open too.
- **The daily limit is normal.** PocketFM caps ads per day. The program notices, waits, and starts again after the limit resets. To have it play your series meanwhile, turn on [Keep playing](#keep-playing).
- **When you've caught up, leave it open.** Once every episode that's out is unlocked, the top shows **ALL UNLOCKED**. The program looks for new episodes every 30 minutes and unlocks them by itself.

The top of the window shows what's going on:

| It says | It means |
|---|---|
| **STOPPED** | Nothing is running. |
| **FARMING** | Looking for offers or watching ads. |
| **WAITING** | No ads right now. At the daily limit it waits for the reset, shortly after midnight, and checks every 15 minutes in case ads come back sooner. When ads just won't load, it tries again within 45 minutes. |
| **PLAYING** | The same, but playing your series meanwhile, because [Keep playing](#keep-playing) is on. It can also read **PLAYING (keeper)**. |
| **ALL UNLOCKED** | You've caught up: every episode that's out is unlocked. It looks for new ones every 30 minutes, and right away when you press **Start**. |
| **wall** | The last episode you've unlocked. It updates after every round of ads. In a series with seasons it then shows PocketFM's own number, such as **E678**, which counts through all seasons. |
| **chains** | How many unlock offers it has started. |
| **unlocked** | How many episodes of this series have been unlocked while farming, usually 3 per round of ads. |

While farming, the top can show what the farmer is doing after **FARMING ·**, such as **FARMING · WAITING**.

## Optional features

All three are **off** until you turn them on.

### Keep playing

PocketFM only gives out a limited number of ads a day. With **Keep playing** on, the farmer plays your series once the ads run out, until it can watch ads again. **The reason to do this is to unlock the free chapters:** listening on while you wait unlocks them.

Your place in the series moves on while it plays. With it off, the farmer waits without playing. If your series is playing when the ads run out, it pauses it.

Farming starts again by itself either way: at the daily reset, shortly after midnight, or sooner if ads come back (it checks every 15 minutes). Your series keeps playing during those checks. It only pauses when there is an ad to watch.

- **In the app window** (Windows, Mac and Ubuntu): tick **Keep playing episodes when the ads run out** under **Options**.
- **Command line:** `python3 farmer.py options --keep-playing on` (or `off`).

You can switch it at any time, also while farming. A running farmer follows within about 30 seconds.

### Faster control (uiautomator2)

Works on every phone, and doesn't need root. uiautomator2 is a free, open-source tool for controlling an Android phone from a computer. With its script on the phone, the program reads and taps the screen much faster. The script is one file of about 4 MB, not an app, so no icon appears. It is copied to the phone only when you install it.

**What it turns on**

| Feature | With Faster control | Without it |
|---|---|---|
| **Reading the screen and tapping** | A screen read takes a fraction of a second, and taps go straight to the phone. | Each screen read takes several seconds. |
| **Closing ads** | Also looks for close buttons inside an ad's web page. | Only finds the close buttons the phone itself can see. |
| **The "Last unlocked" shortcut** | Used on phones of every screen size. | Used only on phones with a 1080-pixel-wide screen. On others, the farmer scrolls instead. |

If the script stops working while farming, the program switches to the slower normal control and tries the script again every 10 minutes.

**Turn it on**

- **In the app window** (Windows, Mac and Ubuntu): press **Install uiautomator2 script ...** under **Options**, or tick **Faster control**. A message explains what gets installed. Press **Yes** to copy the script to the phone, and **Faster control** is ticked once it works. The note beside the buttons says what's on the phone, and a button is gray when there is nothing for it to do.
- **Command line:**

  ```bash
  pip install uiautomator2 websocket-client
  python3 farmer.py options --install-uiautomator2   # copies the script, switches it on
  ```

  The app downloads already include uiautomator2. Only the command-line version needs the `pip install`.

To check it later, press **Check health**, or run `python3 farmer.py doctor`. It shows **faster control (uiautomator2): on**, or a warning that the script isn't on the phone and the slower normal control is being used.

**If something goes wrong**

- **"Farming is running":** install or remove the script only while farming is stopped. Press **Stop** first.
- **The install fails:** check that the phone is connected and unlocked, then try again. Farming still works with the slower normal control.
- **The note says "installed, but Faster control is off":** the script is on the phone but not used. Tick **Faster control** to use it, or remove it.

**Turn it off**

- **Stop using it:** untick **Faster control**, or run `python3 farmer.py options --uiautomator2 off`. The script stays on the phone, unused.
- **Remove it from the phone:** press **Remove uiautomator2 from phone**, or run `python3 farmer.py options --remove-uiautomator2`. This stops the script, deletes it, and also removes uiautomator2's keyboard app if another tool installed it. Faster control is switched off too.

### Use root

For **rooted phones only**, for example phones rooted with Magisk. Most people don't need it: farming works without root, and pasting a series' link works on every phone.

PocketFM keeps the episode lists it has loaded in its own private folder on the phone, and only root can open that folder. With **Use root** on, the program reads those lists. It copies them to the computer's memory, keeps only the episode lists, and saves just what it worked out. It only reads, and never changes anything in PocketFM.

**What it turns on**

| Feature | With root | Without root |
|---|---|---|
| **Read phone list** | Adds every series you have opened in the PocketFM app to the list, so you can pick one instead of pasting its link. | Greyed out. Paste the series' link instead. |
| **Choosing a series** | Finds right away where your unlocked episodes end. | The farmer finds it on screen during the first unlock. |
| **While farming** | Checks again every 15 minutes where your unlocked episodes end, so it looks for the next episode in the right place. | The farmer keeps track on screen. |
| **Command line** | `farmer.py series` choices **2** (list the shows on the phone) and **3** (search by name) work. | Only choice **1**, pasting a link. |

**Turn it on**

- **In the app window** (Windows, Mac and Ubuntu): tick **Use root** under **Options**. The program asks the phone for root. When the phone's root app (such as Magisk) asks, allow **Shell**. A message then says whether root works and lists what it turns on.
- **Command line:** `python3 farmer.py options --root on`. The first time it's used, allow **Shell** on the phone.

To check it later, press **Check health**, or run `python3 farmer.py doctor`. It shows **root: on and working**, or a warning if the phone refused.

**If something goes wrong**

- **"No root access":** the phone didn't allow it. Make sure the phone is rooted, then in its root app allow **Shell** (`com.android.shell`) and tick **Use root** again. Until then, the farmer works without root.
- **Read phone list finds nothing:** PocketFM only saves a series' list once you open it. Open the series in the PocketFM app, then press **Read phone list** again.
- **The last unlocked episode looks wrong or out of date:** the saved list only knows what the app last loaded, and the log warns when it's more than a day old. Open the series' episode list in the PocketFM app and scroll to your last unlocked episode once. An out-of-date list never moves the farmer's record of your last unlocked episode backwards.

**Turn it off**

Untick **Use root**, or run `python3 farmer.py options --root off`. Nothing in PocketFM needs undoing. If you like, you can also take root away from **Shell** in your root app.

If farming is already running, press **Stop**, then **Start**, after changing **Faster control** or **Use root**.

## Troubleshooting

Start with **Check health** on Windows, or `python3 farmer.py doctor`. It checks the phone, PocketFM and your settings, and marks each one `[ok]`, `[WARN]` or `[FAIL]`.

| Problem | Try this |
|---|---|
| The phone isn't found | Tap **Allow** on the phone, try another cable or USB port, then press **Refresh**. |
| **NO PHONE** at the top, or "PHONE DISCONNECTED" in the log | The phone went off or left the Wi-Fi, or the cable came out. Bring it back and leave the program open: it reconnects and goes on by itself. If you restarted a Wi-Fi phone, set up Wi-Fi again. |
| **LOCKED** at the top, or "PHONE LOCKED" in the log | The phone wants its PIN, pattern or password. Unlock it, and farming goes on by itself. |
| Wi-Fi won't connect | Press **Set up Wi-Fi ...** in step 1 and follow the steps. It has to be done again after the phone restarts. Without the window: connect by USB once and run `adb tcpip 5555`, or on Android 11 and newer turn on **Wireless debugging** and pair with `adb pair`. Then run `python3 farmer.py connect <phone-ip>:<port>`. |
| **Read phone list** is greyed out | It needs a rooted phone with **Use root** ticked under **Options**. Paste the series' link instead. |
| Nothing happens after Start | Wake and unlock the phone, then press **Connect** again. |
| It scrolls for a long time looking for the banner | Stop, scroll to the blue banner in the PocketFM app yourself, then start again. See [Start faster](#start-faster). |
| It opens the wrong page or keeps restarting | Choose the series again. The title must match the PocketFM app exactly. |
| "Another instance holds the lock" | The program is already running. Close the other copy, or run `python3 farmer.py stop`. |

Still stuck? Open an issue and include the end of `adwatch.log`. On Windows, **Open logs folder** takes you to it. Logs can include your phone's network address and the series you listen to, so look through them before you post.

## Questions

**Do I need to give it my PocketFM password?**
No. It uses the PocketFM app you're already signed in to, and never asks for or stores a login.

**Does it send my data anywhere?**
No. The program only talks to your phone. Your settings and logs stay on your computer. The PocketFM app and its ads still use the internet as they normally do.

**Can I farm more than one series or phone?**
One series and one phone at a time. On Linux, you can use a separate copy of this folder for each phone.

**Does it get around the daily ad limit?**
No. It waits for the limit to reset.

## Remove everything

1. Press **Stop**. If you used Faster control, press **Remove uiautomator2 from phone**.
2. **Windows:** delete `PocketFMFarmer.exe` and the folder `PocketFMFarmer-data` next to it.
   **Ubuntu app:** delete the `PocketFMFarmer` folder. The menu icon goes away with it.
   **Linux, from the source:** run `bash PocketFMFarmer.sh --remove`, and `python3 farmer.py uninstall-service` if you set up the service. Then delete the project folder.
   **Mac:** delete the **PocketFM Farmer** folder from Applications, or the project folder if you ran it from the source.
3. On the phone, undo what **Connect** changed: turn off **Stay awake** in Developer options, and set your usual **Screen timeout** in Display settings.
4. Turn off **USB debugging**, and turn your screen lock back on.

## Command reference

For Linux and Mac. Run each one as `python3 farmer.py <command>`.

| Command | What it does |
|---|---|
| `connect [serial or ip:port]` | Pairs with the phone and keeps its screen awake while charging |
| `series` | Chooses the series to farm |
| `options` | Shows the optional features, or switches them with `--keep-playing on/off`, `--uiautomator2 on/off` and `--root on/off` |
| `run` | Farms in this terminal until you press Ctrl+C |
| `status` | Shows settings, what's running and recent log lines |
| `stop` | Stops everything |
| `doctor` | Checks for problems |
| `install-service [--start]` | Runs it in the background at login (Linux) |
| `uninstall-service` | Removes the background service |

<details>
<summary>Environment variables</summary>

| Variable | Purpose |
|---|---|
| `ADB_SERIAL`, `ADB_WIFI` | Use a specific phone without editing `config.json` |
| `KEEPER_WINDOW` | How long to wait, or play the series, when offers run out, in seconds (default 2700) |
| `ADB_LOG` | Where to write the main log |

</details>

## How it works

The program controls the phone with `adb`, Google's standard Android tool. It reads what's on the screen, decides what to do, and sends taps, much as a person would.

| File | Role |
|---|---|
| `pocketfm_farmer.py`, `gui.py` | The app with the window |
| `farmer.py`, `supervisor.sh` | The command-line version and its background loop |
| `adwatch.py` | Finds offers, works through the ads and recovers when something goes wrong |
| `keeper.py` | Waits when there are no offers, and plays the series if Keep playing is on |
| `edge_scan.py` | Finds your last unlocked episode from PocketFM's saved list (needs root) |
| `devui.py` | Faster control through uiautomator2 |
| `config.py` | Settings; see `config.example.json` |
| `version.py` | The version number |

To build the Windows app yourself, see [BUILDING.md](BUILDING.md).

## License

Free to use, change and share under the MIT License: see [LICENSE](LICENSE).
