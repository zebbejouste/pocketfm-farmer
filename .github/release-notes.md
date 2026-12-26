**What's new in 1.13**

- **It tells you when you've caught up.** Once every episode that's out is unlocked, the top of the window shows **ALL UNLOCKED**. Before, the farmer got stuck on PocketFM's last "Episodes Unlocked" message and kept reopening the app.
- **It finds new episodes by itself.** Leave it running, and it looks for new episodes every 30 minutes, and right away when you press **Start**. When there are some, it watches the ads and unlocks them. With **Keep playing** on, your series plays meanwhile.
- **Start looks for the ad button right away,** even if your series is already playing.

**What was new in 1.12**

- **It opens the lock screen by itself.** When the phone was on but locked, for example after a restart, the farmer took the lock screen for another app and got stuck. Now it opens a lock screen without a PIN, and **Keep playing** does too.
- **It tells you when the phone wants its PIN.** The top of the window shows **LOCKED** and the log asks you to unlock the phone. Farming then goes on by itself.

**What was new in 1.11**

- **It tells you when the phone is disconnected.** The top of the window shows **NO PHONE** and the log says what to check. Before, it only repeated "other app on top". Once the phone is back, farming goes on by itself, over Wi-Fi too. If you restarted a Wi-Fi phone, set up Wi-Fi again first.
- **The bottom buttons stay in view on small screens.** The window no longer opens taller than the screen, and in a low window the activity log gets smaller instead of hiding **Check health**, **Open logs folder** and **Reset ...**.

**What was new in 1.10**

- **Read phone list shows that it needs root.** The button is greyed out until you tick **Use root** under **Options**, and a line below it says so. On a phone without root, paste the series' link instead.
- **"Added before" is now called "Your series".** It's the same list of every series you've added.

**What was new in 1.9**

- **Wi-Fi setup you can follow:** step 1 now has a **Set up USB cable ...** and a **Set up Wi-Fi ...** button. Each one shows the steps for that way, one after the other. The old Wi-Fi address box, which only worked once the phone was set up, is gone.
- **Connect remembers your Wi-Fi phone:** after restarting the computer, just press **Connect**. If the phone was restarted, it tells you to set up Wi-Fi again.

**What was new in 1.8**

- **See how many episodes you've unlocked.** The top of the window now shows **unlocked**: the number of episodes of this series unlocked while farming. It goes up after each round of ads, and every series has its own count. It starts counting with this version.
- **Your series keeps playing while the farmer checks for ads.** At the daily ad limit it checks every 15 minutes whether ads are back, and with **Keep playing** on, that paused your series for up to 4 minutes each time. Now it looks while your series plays, and pauses it only when there is an ad to watch.

**What was new in 1.7**

- **Keep playing now really plays your series at the daily ad limit.** If PocketFM's player was still holding another series, or an ad from one, nothing played until the limit was over, although the log said that playback continued. Now the farmer checks that something is playing and presses **Resume** on your series' page if not. This only matters if you turned on **Keep playing episodes when the ads run out**.
- **Checking for ads no longer stops your series for long.** The farmer checks every 15 minutes whether ads are back. When PocketFM showed no ad button, it kept searching instead of going back to your series. Now it gives up quickly and plays on until the next check.
- **The window shows PLAYING** while it plays your series at the limit.

**What was new in 1.6**

- **The last unlocked episode stays current.** In a series with seasons, **wall** at the top of the window could be hours out of date, although the episodes were being unlocked. It now changes after every round of ads and shows PocketFM's own episode number, such as **E678**, which counts through all seasons.
- **The time of the last unlock is right too,** for the same reason.
- **Less waiting between rounds.** In those series, the farmer sometimes waited up to 90 seconds before it started the next round. Now it starts as soon as PocketFM says the episodes are unlocked.

**What was new in 1.5**

- **Playing episodes when the ads run out is now your choice, and it's off by default.** Before, the farmer played your series by itself once you reached the daily ad limit. Now it waits, and starts farming again by itself when ads are back. **If you want it to play as before, turn it on again after updating:** tick **Keep playing episodes when the ads run out** under **Options**.
- **Why you might turn it on:** listening on while you wait unlocks the free chapters. Your place in the series moves on while it plays. You can tick or untick it at any time, also while farming.
- **The window shows WAITING** while no ads are available.
- **Screens the farmer doesn't recognise are written to the log,** so a new PocketFM message is easier to report and fix. Look through the log before you post it.

**Also since 1.2**

- **The close-button finder is now called close-X** in the Activity log.
- **Start faster at the blue banner.** Before you press Start, open your series in the PocketFM app and scroll to the blue **"Unlock … episodes"** banner below your last unlocked episode. The farmer taps it right away instead of scrolling to find it, which could take a long time when many episodes are unlocked. The window shows this tip above **Start farming**.
- **An ad that's already playing is left to finish.** Before, the farmer could cancel an ad you had started yourself. A stuck ad is still given up on after 4 minutes.

| Your computer | Download |
|---|---|
| **Windows 10 or 11** | `PocketFMFarmer.exe` |
| **Mac with an Apple chip** (M1 or newer) | `PocketFMFarmer-arm64.dmg` |
| **Mac with an Intel chip** | `PocketFMFarmer-x86_64.dmg` |
| **Ubuntu 22.04, Debian 12 or newer** | `PocketFMFarmer-ubuntu.tar.gz` |

You don't need to install anything else.

Not sure which Mac you have? Open the Apple menu → **About This Mac**.

**The first start**

- **Windows:** double-click the file. If you see "Windows protected your PC", click **More info → Run anyway**.
- **Mac:** open the `.dmg`, drag the **PocketFM Farmer** folder onto Applications, and open the app in it. macOS blocks it the first time: open **System Settings → Privacy & Security** and press **Open Anyway**.
- **Ubuntu:** unpack the file, put the `PocketFMFarmer` folder where you want to keep it, and double-click `PocketFMFarmer` in it. If nothing happens, open a terminal in that folder and run `./PocketFMFarmer`. After that, it's in your applications menu.

The warnings on Windows and Mac appear because the program isn't signed with a paid certificate.

**Updating:** quit the program first, then replace only the program. Keep the folder `PocketFMFarmer-data` beside it, which holds your settings and progress. On Ubuntu, unpack the new version over the old folder.

This is an unofficial project with no connection to PocketFM. Automating ad views may break PocketFM's terms of service, and your account could be limited or banned. Use it at your own risk.
