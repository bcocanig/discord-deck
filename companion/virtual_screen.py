"""Virtual Discord Deck screen.

Shows the exact 320x240 image the real panel will get, scaled up, and turns
mouse clicks into touches.

Keys:  Tab = switch screen   R = random   D = demo (real server)   B = busy
       E = empty data        S = save screenshot       +/- = zoom
       K = calibrate touch   F = flip the real panel 180 degrees
       L = live Discord data (the default when config/members.json has a guild_id)

If the deck is plugged in, every frame is mirrored to it and its touches work
like clicks here. The first connection asks for a 5-tap touch calibration.

  py virtual_screen.py                 open the window
  py virtual_screen.py --snapshot DIR  render PNGs of every screen and exit
  py virtual_screen.py --no-device     don't look for the real deck
  py virtual_screen.py --mock          start with fake data instead of live
"""

import argparse
import math
import queue
import json
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
sys.path.insert(0, HERE)

from PIL import Image, ImageDraw  # noqa: E402

from deck import actions, calib, mock  # noqa: E402
from deck.ui import PAGES, DeckUI, H, W  # noqa: E402

SHOTS = os.path.join(HERE, "screenshots")
CALIB_FILE = os.path.join(HERE, "config", "touch.json")
DECK_SETTINGS = os.path.join(HERE, "config", "deck.json")
TRAY_ICON = os.path.join(HERE, "state", "tray.ico")
BRIGHTNESS_STEPS = [100, 75, 50, 25]
# Landscape, RGB order (this panel is RGB: the BGR bit swapped red and blue, 2026-12-13).
MADCTL_NORMAL, MADCTL_FLIPPED = 0x60, 0xA0   # flipped = rotated 180


def load_buttons():
    with open(os.path.join(HERE, "config", "buttons.json"), encoding="utf-8") as f:
        return json.load(f)


def snapshot(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    ui, state, discord = DeckUI(load_buttons()), actions.State(), mock.MockDiscord()
    shots = {}
    ui.page = "discord"
    shots["discord_demo"] = ui.render(discord.snapshot(), state.as_dict())
    discord.busy()
    shots["discord_busy"] = ui.render(discord.snapshot(), state.as_dict())
    discord.empty()
    shots["discord_empty"] = ui.render(discord.snapshot(), state.as_dict())
    status = {"widget": {"age": 12, "every": 20}, "pc": {"state": "on", "detail": "You, in General (live)"},
              "deck": {"state": "on", "detail": "COM3, touch calibrated"}}
    ui.page = "panel"
    shots["panel_default"] = ui.render(discord.snapshot(), state.as_dict(), status=status)
    state.values.update(output="headset", muted=True, deafened=False, voicefx=True, volume=65)
    ui.render(discord.snapshot(), state.as_dict(), status=status)
    ui.press(250 - 190, 180)  # hold Previous down to show the pressed look
    shots["panel_active_pressed"] = ui.render(discord.snapshot(), state.as_dict(), status=status)
    ui.release(0, 0)
    ui.page = "sound"
    shots["sound"] = ui.render(discord.snapshot(), state.as_dict(), status=status)
    ui.page = "settings"
    shots["settings"] = ui.render(discord.snapshot(), state.as_dict(), status=status)
    shots["settings_trouble"] = ui.render(discord.snapshot(), state.as_dict(), status={
        "widget": {"error": "server widget is switched off (Server Settings -> Widget)"},
        "pc": {"state": "off", "detail": "not running (your call will show from the widget only)"},
        "deck": {"state": "off", "detail": "not found (is the deck plugged in?)"}})
    for name, img in shots.items():
        path = os.path.join(out_dir, f"{name}.png")
        img.resize((W * 2, H * 2), Image.NEAREST).save(path)
        print(path)


WIFI_FILE = os.path.join(os.path.expanduser("~"), ".discorddeck", "wifi.json")
MEMBERS_JSON = os.path.join(HERE, "config", "members.json")
# Windows time zone -> POSIX rule the board understands (it keeps time over Wi-Fi by itself).
POSIX_TZ = {
    "Eastern Standard Time": "EST5EDT,M3.2.0,M11.1.0",
    "Central Standard Time": "CST6CDT,M3.2.0,M11.1.0",
    "Mountain Standard Time": "MST7MDT,M3.2.0,M11.1.0",
    "US Mountain Standard Time": "MST7",
    "Pacific Standard Time": "PST8PDT,M3.2.0,M11.1.0",
    "Alaskan Standard Time": "AKST9AKDT,M3.2.0,M11.1.0",
    "Hawaiian Standard Time": "HST10",
}

_tz_cache = {}


def lan_ip():
    """This PC's address on the home network (no traffic is sent: UDP connect only picks a route)."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None


def wired_mac():
    """MAC of the PC's connected wired adapter, for the board's "Turn PC on" button.
    Wake-on-LAN only works reliably over a cable, so Wi-Fi/Bluetooth/virtual adapters don't count."""
    import csv
    import subprocess
    try:
        out = subprocess.run(["getmac", "/fo", "csv", "/v", "/nh"], capture_output=True, text=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except OSError:
        return None
    for row in csv.reader(out.splitlines()):
        if len(row) < 4 or "disconnected" in row[3].lower() or not row[3].startswith("\\Device"):
            continue
        if any(w in (row[0] + row[1]).lower() for w in ("wi-fi", "wireless", "bluetooth", "virtual", "vpn")):
            continue
        mac = row[2].replace("-", ":").upper()
        if len(mac) == 17:
            return mac
    return None


def board_config():
    """Settings the board keeps for when the PC is off: Wi-Fi, server, time zone."""
    cfg = {}
    try:
        wifi = json.load(open(WIFI_FILE, encoding="utf-8"))
        if wifi.get("ssid"):
            cfg["ssid"], cfg["pass"] = wifi["ssid"], wifi.get("password", "")
    except (OSError, ValueError):
        pass
    try:
        mcfg = json.load(open(MEMBERS_JSON, encoding="utf-8"))
        cfg["guild"] = mcfg.get("guild_id")
        cfg["members"] = "\x1f".join(n.replace("\n", " ") for n in mcfg.get("members", []))
        cfg["owner"] = mcfg.get("owner") or ""
    except (OSError, ValueError):
        pass
    if "tz" not in _tz_cache:
        try:
            import subprocess
            name = subprocess.run(["tzutil", "/g"], capture_output=True, text=True,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
            _tz_cache["tz"] = POSIX_TZ.get(name)
        except OSError:
            _tz_cache["tz"] = None
    if _tz_cache["tz"]:
        cfg["tz"] = _tz_cache["tz"]
    # Touch calibration, so the board can tell where a tap landed on its own screen.
    cal = calib.load(CALIB_FILE)
    if cal:
        cfg["touch"] = ",".join(f"{v:.9g}" for v in cal)
    # "Turn PC on" button: deck.json "wake_mac" = "auto" (default), a MAC, or "off".
    try:
        want = json.load(open(DECK_SETTINGS, encoding="utf-8")).get("wake_mac", "auto")
    except (OSError, ValueError):
        want = "auto"
    if want == "auto":
        if "mac" not in _tz_cache:
            _tz_cache["mac"] = wired_mac()
        want = _tz_cache["mac"]
    cfg["wol"] = want.replace("-", ":").upper() if want and want != "off" else ""
    if cfg["wol"]:
        cfg["pcip"] = lan_ip() or ""
    return cfg


class VirtualScreen:
    def __init__(self, root, scale, use_device=True, live=True, use_tray=True):
        import tkinter as tk
        from PIL import ImageTk
        self.tk, self.ImageTk = tk, ImageTk
        self.root, self.scale = root, scale
        self.ui = DeckUI(load_buttons())
        mic = self.ui.button_by_id("mic")
        actions.mic_inputs = (mic or {}).get("action", {}).get("inputs", [])
        self.swipe_from = None
        self.swiping = False
        self.state = actions.State()
        self.mock = mock.MockDiscord()
        self.live = None
        import queue
        self.msgs = queue.Queue()
        cfg_path = os.path.join(HERE, "config", "members.json")
        cfg = json.load(open(cfg_path, encoding="utf-8")) if os.path.exists(cfg_path) else {}
        self.local = None
        if cfg.get("guild_id"):
            from deck.widget import WidgetDiscord
            from deck.live import LiveDiscord
            if cfg.get("client_id"):
                from deck.rpc import LocalDiscord
                self.local = LocalDiscord(cfg["client_id"], on_status=self.msgs.put).start()
                actions.discord = self.local
            self.live = LiveDiscord(WidgetDiscord(cfg["guild_id"], on_status=self.msgs.put).start(), self.local)
        self.discord = self.live if (live and self.live) else self.mock
        # Spotify: now playing + controls from Windows' media feed; playlists/queue from
        # the Web API once config/spotify.json has a client_id and you've logged in once.
        self.np = self.spweb = None
        try:
            from deck.spotify import NowPlaying
            self.np = NowPlaying(on_status=self.msgs.put).start()
        except Exception as e:
            print("Spotify feed unavailable:", e, flush=True)
        try:
            sp_cfg = json.load(open(os.path.join(HERE, "config", "spotify.json"), encoding="utf-8"))
        except (OSError, ValueError):
            sp_cfg = {}
        if sp_cfg.get("client_id"):
            from deck.spotify_web import SpotifyWeb
            self.spweb = SpotifyWeb(sp_cfg["client_id"], on_status=self.msgs.put).start()
        self._sp_seen = (0, 0)
        self.frame = None
        self.cal = calib.load(CALIB_FILE)
        self.calibrating = None      # list of raw points while calibrating
        self.cal_samples = []
        self.madctl = MADCTL_NORMAL
        try:
            import json as _j
            self.madctl = _j.load(open(CALIB_FILE, encoding="utf-8")).get("madctl", MADCTL_NORMAL) & ~0x08
        except (OSError, ValueError):
            pass
        self.device = None
        if use_device:
            from deck.device import Device
            self.device = Device(madctl=self.madctl, board_config=board_config).start()

        # Screen sleep: off while the PC is locked, or after a while with no input (never
        # during your own call). Someone joining voice, or a tap on the deck, wakes it.
        try:
            self.settings = json.load(open(DECK_SETTINGS, encoding="utf-8"))
        except (OSError, ValueError):
            self.settings = {}
        self.settings.setdefault("brightness", 100)
        self.settings.setdefault("sleep_after_minutes", 10)
        self.settings.setdefault("wake_on_voice_join_seconds", 120)
        self.settings.setdefault("voice_alerts", True)
        self.settings.setdefault("alert_seconds", 5)
        from deck.alerts import VoiceWatcher
        self.watcher = VoiceWatcher()
        self.alert_queue = []
        self.dismissing = False
        self._alert_anim = False
        self.asleep = False
        self.sleep_reason = ""
        self.sleep_now = False       # "Sleep screen now" from the tray, until the next wake
        self.wake_until = 0.0
        self.last_touch = time.time()
        self.swallow_touch = False
        self.voice_count = None
        self.cmds = queue.Queue()     # work handed over from the tray thread
        if self.device:
            self.device.set_brightness(self.settings["brightness"] * 255 // 100)

        root.title("Discord Deck - virtual screen")
        root.configure(bg="#111214")
        root.resizable(False, False)
        self.canvas = tk.Canvas(root, highlightthickness=0, bg="#000000", cursor="hand2")
        self.canvas.pack(padx=18, pady=(18, 8))
        self.image_id = self.canvas.create_image(0, 0, anchor="nw")
        self.status = tk.Label(root, text="Click to touch.  Tab switch · R random · D demo · B busy · E empty · S screenshot · +/- zoom",
                               bg="#111214", fg="#949ba4", font=("Segoe UI", 9))
        self.status.pack(pady=(0, 10))

        self.canvas.bind("<ButtonPress-1>", self.on_down)
        self.canvas.bind("<ButtonRelease-1>", self.on_up)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        root.bind("<Tab>", lambda e: self.switch())
        root.bind("<Key-r>", lambda e: self.data(self.mock.randomize, "Random data"))
        root.bind("<Key-d>", lambda e: self.data(self.mock.demo, "Demo data"))
        root.bind("<Key-e>", lambda e: self.data(self.mock.empty, "Empty data"))
        root.bind("<Key-b>", lambda e: self.data(self.mock.busy, "Busy server data"))
        root.bind("<Key-s>", lambda e: self.save())
        root.bind("<Key-plus>", lambda e: self.zoom(1))
        root.bind("<Key-equal>", lambda e: self.zoom(1))
        root.bind("<Key-minus>", lambda e: self.zoom(-1))
        root.bind("<Key-k>", lambda e: self.start_calibration())
        root.bind("<Key-l>", lambda e: self.go_live())
        root.bind("<Key-f>", lambda e: self.flip())
        self.tray = None
        if use_tray:
            self.start_tray()
            root.protocol("WM_DELETE_WINDOW", self.hide_window)   # X hides to the tray
        self.poll_cmds()
        self.zoom(0)
        self.tick()
        if self.device:
            self.poll_device()
        if self.local:
            self.poll_local()
        self.poll_spotify()

    def to_panel(self, e):
        return int(e.x / self.scale), int(e.y / self.scale)

    def redraw(self):
        if self.calibrating is not None:
            self.frame = self.calibration_frame()
        elif getattr(self, "colour_testing", False):
            self.frame = self.ui.colour_test()
        else:
            snap = self.discord.snapshot()
            self.check_alerts(snap)
            self.feed_spotify()
            self.frame = self.ui.render(snap, self.state.as_dict(), status=self.source_status())
            self.last_snapshot = snap
        if self.device:
            self.device.show(self.frame)
        big = self.frame.resize((W * self.scale, H * self.scale), Image.NEAREST)
        self.photo = self.ImageTk.PhotoImage(big)
        self.canvas.itemconfigure(self.image_id, image=self.photo)

    def source_status(self):
        """What the rail's W / PC dots and the Settings screen show."""
        st = {"mock": self.discord is self.mock, "brightness": self.settings["brightness"]}
        if self.live:
            w = self.live.widget
            st["widget"] = {"age": time.time() - w.updated if w.updated else None,
                            "error": w.error, "every": 20}
        if self.local:
            if self.local.connected:
                u = self.local.user or {}
                ch = self.local.channel
                where = f"in {ch['name']} (live)" if ch else "not in a call"
                st["pc"] = {"state": "on", "detail": f"{u.get('global_name') or u.get('username', '?')}, {where}"}
            else:
                last = (self.local._last_status or "connecting...").replace("Discord app: ", "")
                st["pc"] = {"state": "off", "detail": last}
        else:
            st["pc"] = {"state": "off", "detail": "Not set up (no client_id in config/members.json)"}
        if self.device:
            if self.device.connected:
                cal = "touch calibrated" if self.cal else "touch NOT calibrated"
                st["deck"] = {"state": "on", "detail": f"{self.device.port}, {cal}"}
            else:
                st["deck"] = {"state": "off", "detail": "Not connected (plugged in?)"}
        else:
            st["deck"] = {"state": "off", "detail": "Disabled (--no-device)"}
        return st

    def tick(self):
        while not self.msgs.empty():
            self.set_status(self.msgs.get())
        # Pick up output/volume changes made outside the deck (taskbar, Sound settings).
        # Not while a finger is on the volume slider, or it would fight the drag.
        if int(time.time()) % 2 == 0 and not self.ui.pressed:
            actions.sync_from_windows(self.ui.outputs, self.state)
        self.redraw()
        self.power_check()
        self.root.after(1000 - int(time.time() * 1000) % 1000 + 5, self.tick)

    def on_down(self, e):
        if self.calibrating is None:
            self.touch_down(*self.to_panel(e))

    def on_drag(self, e):
        if self.calibrating is None:
            self.touch_move(*self.to_panel(e))

    def on_up(self, e):
        if self.calibrating is None:
            self.touch_up(*self.to_panel(e))

    def mark_touch(self, x, y):
        if self.settings.get("show_touches", True):
            self.ui.touch_mark = (x, y, time.time())
            self.schedule_anim()

    # Touch gestures. Every touch is first undecided; it becomes exactly one of:
    #   tap    - finger stayed within TAP_SLOP px: the button/tab under it fires on release
    #   swipe  - mostly sideways, > 20 px: changes screen on release, presses nothing
    #   slider - started on the volume slider and moved mostly vertically
    #   cancel - wandered off but isn't a swipe: does nothing
    TAP_SLOP = 14

    def touch_down(self, x, y):
        self.mark_touch(x, y)
        if self.ui.alert and time.time() < self.ui.alert["until"] and y < self.ui.BANNER_H + 4:
            self.ui.alert = None          # a tap on the banner closes it
            self.dismissing = True
            self.redraw()
            return
        r = self.ui.press(x, y)
        self.gesture = {"start": (x, y), "mode": None, "moved": 0.0,
                        "slider": r if r and r[0] == "slider" else None}
        self.redraw()                     # pressed look only; nothing fires yet

    def touch_move(self, x, y):
        self.mark_touch(x, y)
        g = getattr(self, "gesture", None)
        if self.dismissing or not g:
            return
        dx, dy = x - g["start"][0], y - g["start"][1]
        g["moved"] = max(g["moved"], math.hypot(dx, dy))
        sideways = abs(dx) > 20 and abs(dx) > abs(dy)
        if g["mode"] in (None, "cancel"):
            if g["slider"] and g["mode"] is None and abs(dy) > 8 and abs(dy) >= abs(dx):
                g["mode"] = "slider"
            elif sideways:
                g["mode"] = "swipe"
                self.ui.pressed = None
                self.redraw()
            elif g["mode"] is None and g["moved"] > self.TAP_SLOP:
                g["mode"] = "cancel"      # wandered: no longer a tap
                self.ui.pressed = None
                self.redraw()
        if g["mode"] == "slider" and self.slide(self.ui.drag(x, y)):
            self.redraw()

    def slide(self, result):
        if result and result[0] == "slider":
            self.set_status(actions.set_slider(result[1], result[2], self.state))
            return True
        return False

    def touch_up(self, x, y):
        if self.dismissing:
            self.dismissing = False
            return
        g, self.gesture = getattr(self, "gesture", None), None
        mode = g["mode"] if g else "cancel"
        if mode == "swipe":
            dx, dy = x - g["start"][0], y - g["start"][1]
            if abs(dx) > 50 and abs(dx) > abs(dy):
                order = [p for p, _ in PAGES]
                cur = order.index(self.ui.page) if self.ui.page in order else -1
                self.ui.page = order[(cur + (1 if dx < 0 else -1)) % len(order)]
                self.set_status(f"Swipe -> {self.ui.page} screen")
        if mode == "cancel" and self.ui.page == "spotify" and self.ui.sp_view != "now":
            dy = y - g["start"][1]
            if abs(dy) > 25:        # drag the list: content follows the finger
                self.ui.sp_scroll = max(0, self.ui.sp_scroll - round(dy / ((H - 24) / self.ui.SP_ROWS)))
        if mode in ("swipe", "cancel"):
            self.ui.release(-1, -1)
            self.redraw()
            return
        if mode == "slider":
            self.slide(self.ui.release(x, y))
            self.redraw()
            return
        if getattr(self, "colour_testing", False):
            self.colour_testing = False
            self.ui.release(x, y)
            self.redraw()
            return
        result = self.ui.release(x, y)
        if result and result[0] == "slider":
            self.slide(result)
        else:
            msg = f"Touch ({x}, {y})"
            if result:
                kind, payload = result[0], result[1]
                if kind == "page":
                    msg += f" -> {payload} screen"
                elif kind == "output":
                    msg += f" -> {actions.toggle_output(self.ui.outputs, self.state)}"
                elif kind == "button":
                    button = self.ui.button_by_id(payload)
                    msg += f" -> {button['label']}: {actions.perform(button, self.state)}"
                elif kind in ("sp", "sp_seek", "sp_play", "sp_dev"):
                    msg += f" -> {self.spotify_tap(kind, payload, x)}"
                elif kind == "setting":
                    if payload == "calibrate":
                        self.start_calibration()
                        return
                    if payload == "flip":
                        self.flip()
                        return
                    if payload == "brightness":
                        cur = self.settings["brightness"]
                        nxt = BRIGHTNESS_STEPS[(BRIGHTNESS_STEPS.index(cur) + 1) % len(BRIGHTNESS_STEPS)] \
                            if cur in BRIGHTNESS_STEPS else 100
                        self.settings["brightness"] = nxt
                        self.save_settings()
                        self.power_check(force=True)
                        msg += f" -> brightness {nxt}%"
                    if payload == "colours":
                        self.colour_testing = True
                        self.set_status("Colour test on the deck: tap it to go back")
                        self.redraw()
                        return
            self.set_status(msg)
        self.redraw()

    def switch(self):
        order = [p for p, _ in PAGES] + ["settings"]
        self.ui.page = order[(order.index(self.ui.page) + 1) % len(order)] if self.ui.page in order else "discord"
        self.set_status(f"Switched to {self.ui.page}")
        self.redraw()
        return "break"

    def data(self, fn, label):
        self.discord = self.mock
        fn()
        self.set_status(label + " (fake; L = back to live)")
        self.redraw()

    def go_live(self):
        if not self.live:
            self.set_status("No live source: add guild_id to config/members.json")
            return
        self.discord = self.live
        age = time.time() - self.live.updated
        self.set_status("Live Discord data" + (f" (last update {age:.0f}s ago)" if self.live.updated else " (loading...)"))
        self.redraw()

    def save(self):
        os.makedirs(SHOTS, exist_ok=True)
        path = os.path.join(SHOTS, time.strftime("deck_%Y%m%d_%H%M%S.png"))
        self.frame.resize((W * 2, H * 2), Image.NEAREST).save(path)
        self.set_status(f"Saved {path}")

    def zoom(self, step):
        self.scale = max(1, min(4, self.scale + step))
        self.canvas.configure(width=W * self.scale, height=H * self.scale)
        self.redraw()

    # ----- Spotify

    def feed_spotify(self):
        m = self.np.snapshot() if self.np else {}
        self.ui.music = m
        w = self.spweb
        if w:
            w.want_queue = self.ui.page == "spotify" and self.ui.sp_view in ("now", "queue")
            w.want_devices = self.ui.page == "spotify" and self.ui.sp_view == "devices"
            w.refresh((m.get("title"), m.get("artist")))
            self.ui.spweb = {"setup": True, "connected": w.connected, "logging_in": w.logging_in,
                             "playlists": w.playlists, "queue": w.queue, "error": w.error,
                             "devices": w.devices, "active_device": w.active_device}
        else:
            self.ui.spweb = {"setup": False}

    def poll_spotify(self):
        seen = (self.np.updated if self.np else 0, self.spweb.updated if self.spweb else 0)
        if seen != self._sp_seen:
            self._sp_seen = seen
            if self.ui.page == "spotify" and not self.ui.pressed:
                self.redraw()
        self.root.after(250, self.poll_spotify)

    def spotify_tap(self, kind, payload, x):
        ui, np_, web = self.ui, self.np, self.spweb
        if kind == "sp_seek":
            m = ui.music
            x0, _, x1, _ = ui.seek_box
            target = max(0.0, min(1.0, (x - x0) / (x1 - x0))) * (m.get("dur") or 0)
            return self.spotify_cmd("seek", target)
        if kind == "sp_dev":
            devs = web.devices if web else []
            ui.sp_view = "now"
            if 0 <= payload < len(devs):
                if devs[payload]["active"]:
                    return f"Spotify: already playing on {devs[payload]['name']}"
                return web.transfer(devs[payload]["id"], devs[payload]["name"])
            return "Device gone"
        if kind == "sp_play":
            items = web.playlists if web else []
            if 0 <= payload < len(items):
                ui.sp_view = "now"
                return web.play(items[payload]["uri"], items[payload]["name"])
            return "Playlist gone"
        if payload == "back":
            ui.sp_view = "now"
            return "Spotify"
        if payload == "devices":
            if not (web and web.connected):
                return "Connect Spotify first"
            ui.sp_view, ui.sp_scroll = "devices", 0
            web.want_devices, web.devices_at = True, 0
            web.refresh((ui.music.get("title"), ui.music.get("artist")))
            return "Spotify: devices"
        if payload in ("playlists", "queue"):
            ui.sp_view, ui.sp_scroll = payload, 0
            if web and payload == "queue":
                web.want_queue, web.queue_at = True, 0
                web.refresh((ui.music.get("title"), ui.music.get("artist")))
            return f"Spotify {payload}"
        if payload in ("up", "down"):
            step = ui.SP_ROWS - 1
            ui.sp_scroll = max(0, ui.sp_scroll + (step if payload == "down" else -step))
            return "Scroll"
        if payload == "launch":
            return np_.launch() if np_ else "Spotify feed unavailable"
        if payload == "login":
            return web.login() if web else "Add client_id to config/spotify.json"
        return self.spotify_cmd(payload)

    def spotify_cmd(self, name, arg=None):
        """Run a playback command off the UI thread; the feed redraws when Spotify reacts."""
        if not self.np:
            return "Spotify feed unavailable"
        def run():
            result = self.np.command(name, arg)
            if result:                      # only problems are worth a log line
                self.msgs.put(result)
        threading.Thread(target=run, daemon=True).start()
        if name == "seek":
            from deck.ui import fmt_elapsed
            return f"Spotify: jump to {fmt_elapsed(arg)}"
        return "Spotify: " + {"play_pause": "play/pause", "next": "next song", "prev": "previous song",
                              "shuffle": "shuffle on/off", "repeat": "repeat mode"}.get(name, name)

    # ----- Discord app: redraw promptly on mute changes, joins, leaves and speaking

    def poll_local(self):
        snap = (self.local.snapshot(), self.local.self_mute, self.local.self_deaf)
        changed = actions.sync_from_discord(self.state)
        if changed or snap != getattr(self, "_local_last", None):
            self._local_last = snap
            self.redraw()
        self.root.after(100, self.poll_local)

    # ----- voice join / leave popup

    def check_alerts(self, snap):
        now = time.time()
        local_ch = (self.local.channel or {}).get("id") if self.local else None
        key = (self.discord is self.mock, bool(self.local and self.local.connected), local_ch)
        events = self.watcher.update(snap, key)
        if events and self.settings["voice_alerts"]:
            self.alert_queue.extend(events)
            for e in events:
                verb = {"join": "joined", "leave": "left", "move": "moved to", "live": "went live in"}[e["kind"]]
                print(f"Voice: {', '.join(e['names'])} {verb} {e['channel']}", flush=True)
            # Show it even if the screen was asleep.
            self.wake_until = max(self.wake_until, now + self.settings["wake_on_voice_join_seconds"])
            self.sleep_now = False
            if self.asleep:
                self.root.after(10, lambda: self.power_check(force=True))
        if (not self.ui.alert or now >= self.ui.alert["until"]) and self.alert_queue:
            e = self.alert_queue.pop(0)
            self.ui.alert = dict(e, start=now, until=now + self.settings["alert_seconds"])
        if self.ui.alert and now >= self.ui.alert["until"]:
            self.ui.alert = None
        self.schedule_anim()

    def schedule_anim(self):
        """Redraw soon while the banner or touch marker is moving: ~14 fps for the
        slide/fanfare/ring, 4 fps for the countdown bar."""
        if self._alert_anim:
            return
        now = time.time()
        if self.ui.alert_animating(now) or self.ui.touch_animating(now):
            delay = 70
        elif self.ui.alert:
            delay = 250
        else:
            return
        self._alert_anim = True
        self.root.after(delay, self._alert_step)

    def _alert_step(self):
        self._alert_anim = False
        self.redraw()

    # ----- screen sleep

    def save_settings(self):
        with open(DECK_SETTINGS, "w", encoding="utf-8") as fh:
            json.dump(self.settings, fh, indent=2)

    def power_check(self, force=False):
        if not self.device:
            return
        from deck import power
        now = time.time()
        snap = getattr(self, "last_snapshot", None) or {}
        count = sum(len(ch["members"]) for ch in snap.get("voice", []))
        if self.voice_count is not None and count > self.voice_count and self.discord is not self.mock:
            self.wake_until = now + self.settings["wake_on_voice_join_seconds"]   # someone joined voice
            self.sleep_now = False
        self.voice_count = count

        locked = power.is_locked()
        idle = min(power.idle_seconds(), now - self.last_touch)
        in_call = bool(self.local and self.local.channel)
        limit = self.settings["sleep_after_minutes"] * 60
        reason = ""
        if self.sleep_now:
            reason = "put to sleep from the tray"
        elif locked:
            reason = "PC locked"
        elif limit and idle > limit and not in_call:
            reason = f"no input for {self.settings['sleep_after_minutes']} min"
        if reason and now < self.wake_until:
            reason = ""
        asleep = bool(reason)
        if asleep != self.asleep or force:
            self.asleep, self.sleep_reason = asleep, reason
            self.device.set_brightness(0 if asleep else self.settings["brightness"] * 255 // 100)
            if not force:
                self.set_status(f"Deck screen asleep ({reason})" if asleep else "Deck screen awake")
        if self.tray:
            self.tray.set_tip("Discord Deck: " + (f"screen asleep, {reason}" if asleep else "running")[:100])

    # ----- tray

    def make_tray_icon(self):
        os.makedirs(os.path.dirname(TRAY_ICON), exist_ok=True)
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([2, 2, 61, 61], radius=12, fill=(255, 176, 0, 255))
        from PIL import ImageFont
        font = ImageFont.truetype(os.path.join(HERE, "assets", "icons", "tabler-icons.ttf"), 46)
        d.text((32, 33), self.ui.codes["brand-discord"], font=font, fill=(10, 9, 7, 255), anchor="mm")
        img.save(TRAY_ICON, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64)])

    def start_tray(self):
        from deck.tray import Tray
        if not os.path.exists(TRAY_ICON):
            self.make_tray_icon()
        put = self.cmds.put
        self.tray = Tray("Discord Deck", TRAY_ICON, [
            ("Show window", lambda: put(self.show_window)),
            ("Calibrate touch", lambda: put(self.start_calibration)),
            ("Sleep screen now", lambda: put(self.sleep_screen)),
            ("Wake screen", lambda: put(self.wake_screen)),
            None,
            ("Quit Discord Deck", lambda: put(self.quit)),
        ], on_click=lambda: put(self.show_window)).start()

    def poll_cmds(self):
        while not self.cmds.empty():
            try:
                self.cmds.get_nowait()()
            except Exception as e:   # a bad menu action must not kill the app
                self.set_status(f"Tray action failed: {e}")
        self.root.after(100, self.poll_cmds)

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def hide_window(self):
        self.root.withdraw()

    def sleep_screen(self):
        self.sleep_now = True
        self.wake_until = 0
        self.power_check()

    def wake_screen(self):
        self.sleep_now = False
        self.last_touch = time.time()
        self.wake_until = time.time() + 60
        self.power_check()

    def quit(self):
        if self.tray:
            self.tray.stop()
        if self.device:
            self.device.set_brightness(0)
            time.sleep(0.3)        # let the backlight command go out
        self.root.destroy()

    # ----- real deck

    def poll_device(self):
        import queue
        try:
            while True:
                ev = self.device.events.get_nowait()
                if ev[0] == "status":
                    self.set_status(ev[1])
                    if self.device.connected and self.cal is None and self.calibrating is None:
                        self.start_calibration()
                    self.redraw()
                elif ev[0] == "touch":
                    self.device_touch(*ev[1:])
        except queue.Empty:
            pass
        self.root.after(10, self.poll_device)

    def device_touch(self, state, rx, ry, z):
        self.last_touch = time.time()
        if self.asleep or self.swallow_touch:
            # A tap on a sleeping screen only wakes it; it doesn't press whatever is underneath.
            self.swallow_touch = state != 0
            self.sleep_now = False
            self.wake_until = max(self.wake_until, time.time() + 60)
            self.power_check(force=True)
            return
        if self.calibrating is not None:
            if state in (1, 2):
                self.cal_samples.append((rx, ry))
            elif state == 0 and self.cal_samples:
                # Ignore the first readings of a press: the resistive panel settles as you push.
                samples = self.cal_samples[len(self.cal_samples) // 3:] or self.cal_samples
                self.cal_samples = []
                self.calibrating.append((sum(s[0] for s in samples) / len(samples),
                                         sum(s[1] for s in samples) / len(samples)))
                if len(self.calibrating) == len(calib.TARGETS):
                    self.finish_calibration()
                self.redraw()
            return
        if self.cal is None:
            return
        x, y = (int(round(v)) for v in calib.apply(self.cal, rx, ry))
        # A resistive panel briefly loses contact while a finger slides. Hold each "up" for
        # 110 ms: if the finger is back down nearby by then, it's the same touch continuing.
        if state == 0:
            if getattr(self, "pending_up", None):
                self.root.after_cancel(self.pending_up[2])
            self.pending_up = (x, y, self.root.after(110, self._flush_up))
            return
        pending = getattr(self, "pending_up", None)
        if pending:
            self.root.after_cancel(pending[2])
            self.pending_up = None
            if state == 1 and math.hypot(x - pending[0], y - pending[1]) < 60:
                self.touch_move(x, y)
                return
            if state == 1:
                self.touch_up(pending[0], pending[1])
        if state == 1:
            self.touch_down(x, y)
        else:
            self.touch_move(x, y)

    def _flush_up(self):
        pending, self.pending_up = self.pending_up, None
        if pending:
            self.touch_up(pending[0], pending[1])

    def start_calibration(self):
        if not (self.device and self.device.connected):
            self.set_status("Calibration needs the deck plugged in")
            return
        self.calibrating, self.cal_samples = [], []
        self.set_status("Calibrating: tap each crosshair on the deck (use a fingernail or stylus)")
        self.redraw()

    def finish_calibration(self):
        raws = self.calibrating
        self.calibrating = None
        try:
            cal = calib.fit(raws, calib.TARGETS)
            err = calib.residual(cal, raws, calib.TARGETS)
        except ValueError:
            cal, err = None, 999
        if cal is None or err > 12:
            self.set_status(f"Calibration was off by {err:.0f}px; let's try again")
            self.root.after(800, self.start_calibration)
            return
        self.cal = cal
        calib.save(CALIB_FILE, cal, self.madctl)
        self.set_status(f"Touch calibrated (worst error {err:.1f}px), saved to config/touch.json")

    def calibration_frame(self):
        img = Image.new("RGB", (W, H), (10, 9, 7))
        d = ImageDraw.Draw(img)
        i = len(self.calibrating)
        amber, dim = (255, 176, 0), (110, 81, 18)
        for j, (tx, ty) in enumerate(calib.TARGETS):
            if j < i:
                d.ellipse([tx - 3, ty - 3, tx + 3, ty + 3], fill=dim)
        tx, ty = calib.TARGETS[i]
        d.line([tx - 12, ty, tx + 12, ty], fill=amber, width=1)
        d.line([tx, ty - 12, tx, ty + 12], fill=amber, width=1)
        d.ellipse([tx - 6, ty - 6, tx + 6, ty + 6], outline=amber, width=1)
        msg_y = 150 if ty < 120 else 80
        if i == 4:
            msg_y = 170
        d.text((W // 2, msg_y), "TOUCH CALIBRATION", font=self.ui.f_band, fill=amber, anchor="mm")
        d.text((W // 2, msg_y + 16), f"Tap the crosshair  {i + 1}/{len(calib.TARGETS)}",
               font=self.ui.f_sub, fill=(201, 146, 24), anchor="mm")
        return img

    def flip(self):
        if not self.device:
            return
        self.madctl = MADCTL_FLIPPED if self.madctl == MADCTL_NORMAL else MADCTL_NORMAL
        self.device.set_madctl(self.madctl)
        self.cal = None
        self.set_status("Panel flipped 180 degrees; recalibrating touch")
        self.start_calibration()

    def set_status(self, text):
        print(time.strftime("[%H:%M:%S] ") + text, flush=True)
        self.status.configure(text=text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", metavar="DIR")
    ap.add_argument("--scale", type=int, default=2)
    ap.add_argument("--no-device", action="store_true")
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--minimized", action="store_true", help="start with the window minimized (used at login)")
    args = ap.parse_args()
    if args.snapshot:
        snapshot(args.snapshot)
        return

    # Started windowless (pythonw, e.g. at login): keep a log instead of a console.
    if sys.stdout is None or sys.stderr is None:
        os.makedirs(os.path.join(HERE, "state"), exist_ok=True)
        log = open(os.path.join(HERE, "state", "deck.log"), "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
        print(time.strftime("\n=== started %Y-%m-%d %H:%M:%S ==="))

    # One copy only: two would fight over the deck's USB port and the Discord connection.
    import socket
    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock.bind(("127.0.0.1", 47613))
    except OSError:
        print("Discord Deck is already running")
        return

    import tkinter as tk
    root = tk.Tk()
    if args.minimized:
        root.withdraw()        # tray only; "Show window" in the tray menu brings it back
    VirtualScreen(root, args.scale, use_device=not args.no_device, live=not args.mock)
    root.mainloop()


if __name__ == "__main__":
    main()
