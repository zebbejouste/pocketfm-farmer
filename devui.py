#!/usr/bin/env python3
"""devui.py — fast device UI primitives shared by adwatch.py / keeper.py.

1. U2 fast path (uiautomator2/openatx): ~0.2 s dumps, precise taps, SET_TEXT
   input that cannot garble. Used only when options.uiautomator2 is on in
   config.json and its script was installed on the phone (never copied from
   here); otherwise falls back to the slower plain adb.

2. CDP bridge into the app's webviews (works on devices that expose
   webview_devtools_remote_<pid> sockets for the app). Lets us see and click
   INSIDE interstitial webviews (ad SDK surveys, offer sheets) where
   uiautomator sees nothing.

The device comes from config.json (see farmer.py connect); env ADB_SERIAL /
ADB_WIFI override. Everything degrades gracefully to plain adb when u2 or the
webview sockets are unavailable.
"""
import json
import os
import re
import subprocess
import threading
import time
import sys

sys_path = os.path.dirname(os.path.abspath(__file__))
if sys_path not in os.sys.path:
    os.sys.path.insert(0, sys_path)
import config

try:
    import websocket  # websocket-client
except ImportError:
    websocket = None

PKG = config.PKG
ROUTING_ACT = config.ROUTING_ACT
_CFG = config.load()
_DEV = config.device(_CFG)


def resolve_serial():
    """Configured serial/wifi, else the single attached device, else None
    (plain adb — safe only when exactly one device is attached)."""
    if _DEV["serial"]:
        return _DEV["serial"]
    if _DEV["wifi"]:
        return _DEV["wifi"]
    if _DEV["auto"]:
        try:
            out = subprocess.run(["adb", "devices"], capture_output=True,
                                 text=True, timeout=10).stdout
            attached = [l.split("\t")[0] for l in out.splitlines()[1:]
                        if l.strip().endswith("\tdevice")]
            if len(attached) == 1:
                return attached[0]
        except Exception:
            pass
    return None


def _sh(*args, timeout=30, serial=None):
    s = serial or resolve_serial()
    cmd = ["adb", "-s", s, *args] if s else ["adb", *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")


SLOWER = ", using the slower normal control"


class U2:
    """uiautomator2 wrapper; .ok False → caller falls back to adb path.
    .status says why, for the log; retry_if_due() reconnects after a failure."""

    RETRY_SECONDS = 600
    CONNECT_TIMEOUT = 60  # on a stale Wi-Fi link connect() can hang for minutes

    def __init__(self, serial=None):
        self.wanted_serial = serial
        self.serial = None
        self.d = None
        self.ok = False
        self.retry = False  # worth trying again later?
        self.tried = 0.0
        self.connect()

    def connect(self):
        self.tried = time.monotonic()
        self.ok = False
        self.retry = False
        if not config.option(_CFG, "uiautomator2"):
            self.status = "off"
            return
        self.serial = self.wanted_serial or resolve_serial()
        if not self.serial:
            self.retry = True
            self.status = "unavailable (no phone)"
            return
        # connect() would copy the script; that is for the user to decide
        state = config.u2_phone_state(self.serial)
        if state is None:
            state = config.u2_phone_state(self.serial)
        if state != "installed":
            self.retry = state is None
            self.status = ("could not check the phone" if state is None else
                           "not installed on the phone") + SLOWER
            return
        try:
            import uiautomator2
        except ImportError as e:
            self.status = f"unavailable (not installed: {e})" + SLOWER
            return
        box = {}
        lock = threading.Lock()

        def work():
            try:
                d = uiautomator2.connect(self.serial)
                box["started"] = d
                d.info  # probe
                with lock:
                    if not box.get("late"):
                        box["d"] = d
                        return
            except Exception as e:
                box["error"] = e
            self._stop_helper(box.get("started"))

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(self.CONNECT_TIMEOUT)
        with lock:
            box["late"] = "d" not in box
        if box["late"]:
            self.retry = True
            why = repr(box.get("error", "no answer from the phone"))[:200]
            self.status = f"unavailable ({why})" + SLOWER
        else:
            self.d = box["d"]
            self.ok = True
            self.status = "on"

    def retry_if_due(self):
        """Call now and then: tries again some time after a failure."""
        if self.retry and not self.ok and \
                time.monotonic() - self.tried > self.RETRY_SECONDS:
            self.connect()

    @staticmethod
    def _stop_helper(d):
        """While the phone helper runs, the plain `uiautomator dump` fallback
        cannot."""
        try:
            d.stop_uiautomator()
        except Exception:
            pass

    def _fail(self, e):
        """Fall back to adb; retry_if_due() tries u2 again later."""
        self.ok = False
        self.retry = True
        self.tried = time.monotonic()
        self.status = f"stopped after an error ({repr(e)[:200]})" + SLOWER
        self._stop_helper(self.d)

    def dump(self):
        if not self.ok:
            return ""
        try:
            return self.d.dump_hierarchy()
        except Exception as e:
            self._fail(e)
            return ""

    def click(self, x, y):
        if not self.ok:
            return False
        try:
            self.d.click(x, y)
            return True
        except Exception as e:
            self._fail(e)
            return False

    def set_text(self, selector, text, timeout=8):
        """SET_TEXT into a node matched by dict-selector, e.g. {"text": ...}.
        Keyboard-independent; cannot garble. Returns True on success."""
        if not self.ok:
            return False
        try:
            el = self.d(**selector)
            if el.wait(timeout=timeout):
                el.click()
                el.clear_text()
                el.send_keys(text)
                return True
        except Exception as e:
            self._fail(e)
        return False

    def exists(self, selector, timeout=3):
        if not self.ok:
            return False
        try:
            return self.d(**selector).exists(timeout=timeout)
        except Exception as e:
            self._fail(e)
            return False


class CDP:
    """Bridge into webview_devtools_remote_<pid> of the app process."""

    HOST_PORT = 9222

    def __init__(self, serial=None):
        self.serial = serial or resolve_serial()
        self.pid = None

    def _resolve_pid(self):
        out = _sh("shell", "pidof", PKG, serial=self.serial).stdout or ""
        pids = out.split()
        self.pid = int(pids[0]) if pids else None
        return self.pid

    def _forward(self):
        pid = self._resolve_pid()
        if not pid:
            return False
        r = _sh("forward", f"tcp:{self.HOST_PORT}",
                f"localabstract:webview_devtools_remote_{pid}", serial=self.serial)
        return r.returncode == 0

    def pages(self):
        """List webview pages: [{'title','url','id'}, ...] (empty on failure)."""
        import urllib.request
        if not self._forward():
            return []
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.HOST_PORT}/json", timeout=5) as r:
                return json.load(r)
        except Exception:
            return []

    def eval_js(self, page_id, expression, timeout=4):
        """Run JS in a webview page via CDP, return the result value or None."""
        if websocket is None:
            return None
        ws_url = f"ws://127.0.0.1:{self.HOST_PORT}/devtools/page/{page_id}"
        try:
            ws = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)
            ws.send(json.dumps({
                "id": 1, "method": "Runtime.evaluate",
                "params": {"expression": expression, "returnByValue": True},
            }))
            deadline = time.time() + timeout
            while time.time() < deadline:
                msg = json.loads(ws.recv())
                if msg.get("id") == 1:
                    ws.close()
                    return msg.get("result", {}).get("result", {}).get("value")
            ws.close()
        except Exception:
            return None
        return None

    def find_in_webviews(self, js_predicate, max_pages=6):
        """Return (page_id, value) for the first webview whose DOM matches.
        Skips blank pages and caps the number of pages probed (CDP evals can
        block on dead webviews)."""
        n = 0
        for p in self.pages():
            url = p.get("url", "")
            if not url.startswith("http"):
                continue
            n += 1
            if n > max_pages:
                break
            v = self.eval_js(p["id"], js_predicate)
            if v:
                return p["id"], v
        return None, None


def close_text_x(self):
    """Click any visible webview element whose text is a bare ×/✕ or an
    '× Close' pill. Works for InMobi/Unity end-cards where the X is
    webview-rendered but invisible to uiautomator. Returns hit description."""
    js = """
    (function(){
      var els = document.querySelectorAll('button, div, span, a, p, img');
      for (var i = 0; i < els.length; i++) {
        var el = els[i];
        var r = el.getBoundingClientRect();
        if (r.width < 10 || r.height < 10 || r.width > 400) continue;
        var t = (el.textContent || '').trim();
        if (!t || t.length > 12) continue;
        if (/^[\\u00d7\\u2715xX]$/.test(t) || /^[\\u00d7\\u2715xX]\\s*Close$/i.test(t)) {
          if (el.offsetParent === null && el.tagName !== 'IMG') continue;
          var tag = el.tagName + (el.className ? '.' + el.className : '');
          el.click();
          return t + ' @' + Math.round(r.x) + ',' + Math.round(r.y) + ' <' + tag + '>';
        }
      }
      return null;
    })()
    """
    page_id, v = self.find_in_webviews(js)
    return v

def close_class_based(self):
    """Click class-based close/skip elements (CTA-safe)."""
    js = """
    (function(){
      var sels = ['[class*="close"]', '[id*="close"]', '.skip', '[class*="skip"]',
                  'button[aria-label="Close"]', '[aria-label*="lose"]'];
      for (var i = 0; i < sels.length; i++) {
        var el = document.querySelector(sels[i]);
        if (el && el.offsetParent !== null) {
          var t = (el.textContent || '').toLowerCase();
          if (/shop|buy|install|download|get |open|play now|learn more|try/.test(t)) continue;
          el.click(); return sels[i];
        }
      }
      return null;
    })()
    """
    page_id, v = self.find_in_webviews(js)
    return v

def close_webview_overlays(self):
    """Best-effort: close overlay webviews. Text-X first (precise), then
    class-based (CTA-safe). Returns clicks performed."""
    cdp = self
    n = 0
    for _ in range(3):
        v = close_text_x(cdp)
        if not v:
            break
        n += 1
        time.sleep(1)
    for _ in range(2):
        v = close_class_based(cdp)
        if not v:
            break
        n += 1
        time.sleep(1)
    return n


def open_series(series_url):
    """Deep-link straight to a series page via the app's RoutingActivity."""
    _sh("am", "start", "-W", "-a", "android.intent.action.VIEW",
        "-d", series_url, ROUTING_ACT)
    time.sleep(10)


if __name__ == "__main__":
    u = U2()
    print("u2:", u.status)
    x = u.dump()
    print("dump bytes:", len(x), "| CTA in dump:", "Unlock" in x)
    print("webview pages:", len(CDP().pages()))
