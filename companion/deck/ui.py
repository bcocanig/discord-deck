"""Deck UI renderer: amber HUD style, rail layout.

Draws the whole 320x240 screen as a Pillow image. The same image is shown in
the virtual screen window and, later, streamed to the ESP32, so what you see
on the PC is exactly what the real panel shows.

Layout: a 26 px rail on the left switches screens (no top bar), so the rest of
the panel is content. Below the tabs, a status block shows where the data comes
from (W = server widget, PC = Discord app on this PC) and how old it is; tapping
it opens Settings.
  Discord:    voice channels (left) | member list (right)
  Controls:   2x3 big buttons (left) | output toggle + volume slider (right)
  Soundboard: 4x3 grid of sound hotkeys
  Settings:   source/link details, Calibrate touch, Flip screen

Style source: Gemini mockups in docs/style. Fonts: Iosevka (OFL).
Icons: Tabler icon font (MIT). Both bundled in assets/.
"""

import math
import os
import random
import re
import time

from PIL import Image, ImageDraw, ImageFont

W, H = 320, 240
RAIL_W = 26
PAGES = [("discord", "brand-discord"), ("panel", "layout-grid"), ("sound", "music"),
         ("spotify", "brand-spotify")]

ASSETS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")


class C:
    bg = (10, 9, 7)
    amber = (255, 176, 0)
    amber_soft = (201, 146, 24)     # secondary text: games, labels
    amber_dim = (110, 81, 18)       # idle borders, unlit segments
    amber_line = (190, 132, 10)     # dividers
    band = (46, 35, 9)              # header bands, rail
    active_fill = (34, 26, 6)
    red = (255, 52, 46)
    white = (255, 250, 240)
    black = (10, 9, 7)
    green = (52, 199, 89)
    yellow = (255, 230, 40)         # idle: clearly yellower than the amber theme
    hidden = (178, 122, 255)        # appearing offline but in a voice call
    spotify = (30, 215, 96)         # Spotify page: playing, progress, toggles that are on


STATUS_COLOR = {"online": C.green, "idle": C.yellow, "dnd": C.red}
ACTIVITY_PREFIX = re.compile(r"^(Playing|Listening to|Watching|Streaming|Competing in)\s+")


def _mono(weight, size):
    # Iosevka: a narrow monospace (about 0.5 em per character against JetBrains Mono's 0.6),
    # so long Discord names fit on a 320 px screen.
    return ImageFont.truetype(os.path.join(ASSETS, "fonts", f"Iosevka-{weight}.ttf"), size)


def _load_icon_codes():
    with open(os.path.join(ASSETS, "icons", "tabler-icons.css"), encoding="utf-8") as f:
        css = f.read()
    return {name: chr(int(code, 16)) for name, code in
            re.findall(r"\.ti-([a-z0-9-]+):before\s*\{\s*content:\s*\"\\([0-9a-f]+)\"", css)}


def fmt_age(seconds):
    """Compact age for the rail: 12s, 4m, 2h."""
    if seconds is None:
        return "--"
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h"


def fmt_elapsed(seconds):
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class DeckUI:
    def __init__(self, config):
        self.grid = (config.get("controls") or config["grid"])[:6]
        self.sounds = config.get("soundboard", [])[:12]
        self.status = {}
        self.alert = None            # join/leave banner: {"kind", "channel", "from", "names", "start", "until"}
        self.touch_mark = None       # (x, y, time) of the last touch, drawn as a fading ring
        self.outputs = config["output"]["devices"]
        self.page = "discord"
        self.music = {}              # Spotify now playing (deck/spotify.py snapshot)
        self.spweb = {}              # Spotify Web API: setup/connected/playlists/queue
        self.sp_view = "now"         # now | playlists | queue
        self.sp_scroll = 0
        self.pressed = None          # hit target currently held down
        self.hits = []               # (x0, y0, x1, y1, kind, payload), rebuilt each render
        self.slider_box = None
        self.codes = _load_icon_codes()
        self.f_band = _mono("Bold", 11)
        self.f_name = _mono("Bold", 13)
        self.f_name_s = _mono("Bold", 12)
        self.f_sub = _mono("Medium", 11)
        self.f_tag = _mono("Bold", 9)
        self.f_clock = _mono("Bold", 10)
        self.f_big = _mono("ExtraBold", 15)
        self.f_huge = _mono("ExtraBold", 22)
        self.f_label = {s: _mono("Bold", s) for s in (12, 11, 10)}
        icon_path = os.path.join(ASSETS, "icons", "tabler-icons.ttf")
        self.i_size = {s: ImageFont.truetype(icon_path, s) for s in (11, 13, 16, 18, 26, 28)}

    # ---------- helpers ----------

    def _fit(self, d, text, font, maxw):
        if d.textlength(text, font=font) <= maxw:
            return text
        while text and d.textlength(text + "…", font=font) > maxw:
            text = text[:-1]
        return text.rstrip() + "…" if text else ""

    def _icon(self, d, names, cx, cy, size, fill):
        """Draw one Tabler icon, or several side by side (e.g. ["player-play", "player-pause"])."""
        if isinstance(names, str):
            names = [names]
        font = self.i_size[size]
        step = size * 0.68
        x = cx - step * (len(names) - 1) / 2
        for n in names:
            d.text((x, cy), self.codes.get(n, "?"), font=font, fill=fill, anchor="mm")
            x += step

    def _band(self, d, x0, x1, y, left, right=None):
        d.rectangle([x0, y, x1, y + 15], fill=C.band)
        d.line([(x0, y + 15), (x1, y + 15)], fill=C.amber_line)
        d.text((x0 + 6, y + 8), left, font=self.f_band, fill=C.amber, anchor="lm")
        if right:
            d.text((x1 - 5, y + 8), right, font=self.f_band, fill=C.amber, anchor="rm")

    def button_by_id(self, bid):
        return next((b for b in self.grid + self.sounds if b["id"] == bid), None)

    def _dot(self, d, cx, cy, color, hollow=False):
        box = [cx - 3, cy - 3, cx + 3, cy + 3]
        if hollow:
            d.ellipse(box, outline=color)
        else:
            d.ellipse(box, fill=color)

    def _widget_look(self):
        """(colour, hollow, rail text, detail line) for the server widget source."""
        w = self.status.get("widget")
        if self.status.get("mock"):
            return C.amber_dim, True, "FAKE", "Showing fake test data (press L on the PC for live)"
        if not w:
            return C.amber_dim, True, "--", "Not set up (no guild_id in config/members.json)"
        if w.get("error"):
            return C.red, False, "ERR", w["error"]
        age = w.get("age")
        if age is None:
            return C.amber_dim, True, "--", "Loading..."
        color = C.green if age < 45 else (C.amber if age < 180 else C.red)
        return color, False, fmt_age(age), f"Updated {fmt_age(age)} ago, refreshes every {w.get('every', 20)}s"

    def _source_look(self, key):
        """(colour, hollow, detail) for the PC app or the deck link."""
        st = self.status.get(key) or {}
        state = st.get("state")
        if state == "on":
            return C.green, False, st.get("detail", "")
        if state == "error":
            return C.red, False, st.get("detail", "")
        return C.amber_dim, True, st.get("detail", "Off")

    def _hit(self, box, kind, payload=None):
        self.hits.append((*box, kind, payload))

    def _is_pressed(self, kind, payload=None):
        return self.pressed is not None and self.pressed[4] == kind and self.pressed[5] == payload

    # ---------- touch ----------

    def target_at(self, x, y):
        for hit in reversed(self.hits):
            x0, y0, x1, y1 = hit[:4]
            if x0 <= x < x1 and y0 <= y < y1:
                return hit
        return None

    def _slider_value(self, y):
        x0, y0, x1, y1 = self.slider_box
        return max(0, min(100, round((y1 - y) / (y1 - y0) * 100)))

    def press(self, x, y):
        """Finger down. Returns ("slider", id, value) when it lands on a slider, else None."""
        self.pressed = self.target_at(x, y)
        if self.pressed and self.pressed[4] == "slider":
            return "slider", self.pressed[5], self._slider_value(y)
        return None

    def drag(self, x, y):
        if self.pressed and self.pressed[4] == "slider":
            return "slider", self.pressed[5], self._slider_value(y)
        return None

    def release(self, x, y):
        """Finger up. Returns (kind, payload) for a completed tap, ("slider", id, value), or None."""
        start, self.pressed = self.pressed, None
        if start is None:
            return None
        if start[4] == "slider":
            return "slider", start[5], self._slider_value(y)
        end = self.target_at(x, y)
        if end is None or start[4:] != end[4:]:
            return None
        kind, payload = start[4], start[5]
        if kind == "page":
            self.page = payload
        return kind, payload

    # ---------- render ----------

    def render(self, discord, state, now=None, status=None):
        now = time.time() if now is None else now
        self.status = status or {}
        img = Image.new("RGB", (W, H), C.bg)
        d = ImageDraw.Draw(img)
        self._img = img
        self.hits = []
        self._rail(d, now)
        if self.page == "discord":
            self._discord_page(d, discord, now)
        elif self.page == "sound":
            self._sound_page(d, state)
        elif self.page == "settings":
            self._settings_page(d)
        elif self.page == "spotify":
            self._spotify_page(d, now)
        else:
            self._panel_page(d, state)
        if self.alert and now < self.alert["until"]:
            self._alert(d, self.alert, now)
        if self.touch_mark and now - self.touch_mark[2] < self.TOUCH_MARK_S:
            self._touch_mark(d, now)
        return img

    TOUCH_MARK_S = 1.0

    def touch_animating(self, now):
        return bool(self.touch_mark) and now - self.touch_mark[2] < self.TOUCH_MARK_S

    def _touch_mark(self, d, now):
        """Where the deck thought you touched: a ring that grows and fades, plus a crosshair."""
        x, y, t0 = self.touch_mark
        k = (now - t0) / self.TOUCH_MARK_S
        col = C.white if k < 0.35 else (C.amber_soft if k < 0.7 else C.amber_dim)
        r = 4 + 12 * k
        d.ellipse([x - r, y - r, x + r, y + r], outline=col, width=2)
        d.line([(x - 4, y), (x + 4, y)], fill=col)
        d.line([(x, y - 4), (x, y + 4)], fill=col)

    def _rail(self, d, now):
        d.rectangle([0, 0, RAIL_W - 1, H], fill=C.band)
        d.line([(RAIL_W - 1, 0), (RAIL_W - 1, H)], fill=C.amber_line)
        clock_h, status_h = 28, 42
        tabs_bottom = H - clock_h - status_h
        tab_h = tabs_bottom / len(PAGES)
        for i, (page, icon) in enumerate(PAGES):
            y0, y1 = round(i * tab_h), round((i + 1) * tab_h)
            if self.page == page or self._is_pressed("page", page):
                d.rectangle([0, y0 + 2, RAIL_W - 4, y1 - 2], fill=C.amber)
                ink = C.black
            else:
                ink = C.amber_dim
            self._icon(d, icon, (RAIL_W - 3) / 2, (y0 + y1) / 2, 18, ink)
            self._hit((0, y0, RAIL_W + 6, y1), "page", page)
        # Status block: W = server widget, PC = Discord app on this PC, then the widget's age.
        y0 = round(tabs_bottom)
        selected = self.page == "settings" or self._is_pressed("page", "settings")
        if selected:
            d.rectangle([0, y0 + 2, RAIL_W - 4, y0 + status_h - 2], fill=C.amber)
        else:
            d.line([(3, y0), (RAIL_W - 5, y0)], fill=C.amber_dim)
        ink = C.black if selected else C.amber_soft
        wcol, whollow, wtext, _ = self._widget_look()
        pcol, phollow, _ = self._source_look("pc")
        self._dot(d, 6, y0 + 10, wcol, whollow)
        d.text((12, y0 + 10), "W", font=self.f_tag, fill=ink, anchor="lm")
        self._dot(d, 6, y0 + 21, pcol, phollow)
        d.text((12, y0 + 21), "PC", font=self.f_tag, fill=ink, anchor="lm")
        d.text(((RAIL_W - 3) / 2, y0 + 33), wtext, font=self.f_tag, fill=ink, anchor="mm")
        self._hit((0, y0, RAIL_W + 6, y0 + status_h), "page", "settings")

        t = time.localtime(now)
        cx = (RAIL_W - 1) / 2
        d.text((cx, H - clock_h + 9), time.strftime("%H", t), font=self.f_clock, fill=C.amber_soft, anchor="mm")
        d.text((cx, H - clock_h + 21), time.strftime("%M", t), font=self.f_clock, fill=C.amber_soft, anchor="mm")

    # ----- Discord screen -----
    #
    # Left: voice channels, two-line rows (name + status icons / game + time in call).
    # Right: the member list, like Discord's: ONLINE (everyone, including people in
    # voice, who show "In voice" or their game), then OFFLINE names filling the rest.

    SPLIT = 190

    def _discord_page(self, d, discord, now):
        channels = discord.get("voice", [])
        # Voice members take their status (online/idle/dnd) from the online list when the
        # source didn't give one, so the same person has the same colour on both sides.
        status_of = {p["name"]: p.get("status") for p in discord.get("online", [])}
        for ch in channels:
            for m in ch["members"]:
                if not m.get("status") or m.get("status") == "online":
                    m["status"] = status_of.get(m["name"]) or m.get("status") or "online"
        d.line([(self.SPLIT, 0), (self.SPLIT, H)], fill=C.amber_line)
        self._voice_column(d, channels, RAIL_W, self.SPLIT - 1, H, now)
        in_voice = {m["name"] for ch in channels for m in ch["members"]}
        self.speaking = {m["name"] for ch in channels for m in ch["members"] if m.get("speaking")}
        self._member_column(d, discord.get("online", []), discord.get("offline", []), in_voice,
                            self.SPLIT + 1, W - 1)

    def _voice_column(self, d, channels, x0, x1, bottom, now):
        tx0, tx1 = x0 + 5, x1 - 4
        if not channels:
            self._band(d, x0, x1, 0, "VOICE")
            d.text(((x0 + x1) / 2, bottom / 2 + 8), "NOBODY IN VOICE", font=self.f_band,
                   fill=C.amber_soft, anchor="mm")
            return
        row_height = lambda m: 27 if (m.get("game") or m.get("joined")) else 17
        total = sum(len(ch["members"]) for ch in channels)
        needed = sum(18 + (14 if ch.get("status") else 0) + sum(map(row_height, ch["members"]))
                     for ch in channels)
        pad = max(0, min(6, (bottom - needed) // max(1, total)))
        y = 0
        shown = 0
        for ch in channels:
            if y + 16 + 17 > bottom:
                break
            timer = fmt_elapsed(now - ch["since"]) if ch.get("since") else ""
            label = f"{ch['channel'].upper()}  {len(ch['members'])}"
            tw = d.textlength(timer, font=self.f_band)
            # Source tag: PC = live from your Discord app, W = from the server widget (up to ~20 s old).
            tag = "PC" if ch.get("yours") else "W"
            tagw = d.textlength(tag, font=self.f_tag) + 6
            self._band(d, x0, x1, y, self._fit(d, label, self.f_band, x1 - x0 - tw - tagw - 22), timer)
            tx = x1 - 5 - tw - (6 if timer else 0) - tagw
            if ch.get("yours"):
                d.rounded_rectangle([tx, y + 3, tx + tagw, y + 12], radius=2, fill=C.green)
                d.text((tx + tagw / 2, y + 8), tag, font=self.f_tag, fill=C.black, anchor="mm")
            else:
                d.rounded_rectangle([tx, y + 3, tx + tagw, y + 12], radius=2, outline=C.amber_dim)
                d.text((tx + tagw / 2, y + 8), tag, font=self.f_tag, fill=C.amber_soft, anchor="mm")
            y += 18
            if ch.get("status"):
                d.text((tx0, y + 6), self._fit(d, ch["status"], self.f_sub, tx1 - tx0), font=self.f_sub,
                       fill=C.amber_soft, anchor="lm")
                y += 14
            for m in ch["members"]:
                row_h = row_height(m) + pad
                if y + row_h > bottom - (12 if shown + 1 < total else 0):
                    break
                self._voice_member(d, m, tx0, tx1, y + pad // 2, now)
                y += row_h
                shown += 1
        if total > shown:
            d.text((tx0, min(y + 5, bottom - 6)), f"+{total - shown} more", font=self.f_sub,
                   fill=C.amber_soft, anchor="lm")

    def _voice_member(self, d, m, x0, x1, y, now):
        """Line 1: status dot + name (LIVE tag on the right).
        Line 2: game on the left; mute/deafen/platform icons and time in call on the right.
        A one-line row (no game, no time) puts the icons on line 1."""
        two_lines = bool(m.get("game") or m.get("joined"))
        ix1 = x1                      # right edge still free on line 1

        iy = y + 21 if two_lines else y + 8
        ix = x1 if two_lines else ix1
        if two_lines and m.get("joined"):
            stay = fmt_elapsed(now - m["joined"])
            d.text((ix, iy), stay, font=self.f_sub, fill=C.amber_soft, anchor="rm")
            ix -= d.textlength(stay, font=self.f_sub) + 4
        platform_icon = {"playstation": "device-gamepad-2", "xbox": "brand-xbox",
                         "mobile": "device-mobile"}.get(m.get("platform"))
        if platform_icon:
            self._icon(d, platform_icon, ix - 7, iy, 13, C.amber_soft)
            ix -= 15
        if m.get("streaming"):            # Go Live stream
            self._icon(d, "broadcast", ix - 7, iy, 13, C.red)
            ix -= 15
        if m.get("video"):                # camera on
            self._icon(d, "video", ix - 7, iy, 13, C.amber_soft)
            ix -= 15
        if m.get("deaf"):
            self._icon(d, "headphones-off", ix - 7, iy, 13, C.red if m.get("server_deaf") else C.amber_soft)
            ix -= 15
        if m.get("muted"):
            self._icon(d, "microphone-off", ix - 7, iy, 13, C.red if m.get("server_muted") else C.amber_soft)
            ix -= 15
        if not two_lines:
            ix1 = ix

        if m.get("invisible"):
            d.ellipse([x0, y + 5, x0 + 6, y + 11], outline=C.hidden, width=2)
        else:
            d.ellipse([x0, y + 5, x0 + 6, y + 11], fill=STATUS_COLOR.get(m.get("status", "online"), C.green))
        if m.get("speaking"):
            d.ellipse([x0 - 3, y + 2, x0 + 9, y + 14], outline=C.green, width=2)
        nx = x0 + 10
        name_fill = C.white if m.get("speaking") else (
            C.hidden if m.get("invisible") else STATUS_COLOR.get(m.get("status", "online"), C.amber))
        bubble = 16 if m.get("speaking") else 0
        shown_name = self._fit(d, m["name"], self.f_name, ix1 - nx - 3 - bubble)
        d.text((nx, y + 8), shown_name, font=self.f_name, fill=name_fill, anchor="lm")
        if bubble:                        # talk bubble while they speak
            self._icon(d, "message-dots", nx + d.textlength(shown_name, font=self.f_name) + 9, y + 7, 13, C.green)

        game = self._with_more(m.get("game"), m.get("more"))
        if game and two_lines:
            d.text((nx, iy), self._fit(d, game, self.f_sub, ix - nx - 3), font=self.f_sub,
                   fill=C.amber_soft, anchor="lm")

    def _member_column(self, d, online, offline, in_voice, x0, x1):
        tx0 = x0 + 5
        nx = tx0 + 10
        y = 0
        self._band(d, x0, x1, y, "ONLINE", str(len(online)))
        y += 17
        bottom = H
        reserve_offline = 16 + 14 if offline else 0   # keep room for the OFFLINE header + one name
        shown = 0
        for p in online:
            # People in voice get one line: a speaker icon (in their status colour) replaces the
            # dot, and their game is already shown in the voice column.
            voice = p["name"] in in_voice
            act = None if voice else self._activity(p)
            row_h = 25 if act else 16
            if y + row_h > bottom - reserve_offline - (12 if shown + 1 < len(online) else 0):
                break
            color = STATUS_COLOR.get(p["status"], C.amber_dim)
            if voice:
                talking = p["name"] in getattr(self, "speaking", ())
                self._icon(d, "message-dots" if talking else "volume", tx0 + 3, y + 8, 11,
                           C.green if talking else color)
            else:
                d.ellipse([tx0, y + 5, tx0 + 6, y + 11], fill=color)
            crown = 13 if p.get("owner") else 0
            name = self._fit(d, p["name"], self.f_name_s, x1 - nx - 3 - crown)
            d.text((nx, y + 8), name, font=self.f_name_s, fill=color, anchor="lm")
            if crown:
                self._icon(d, "crown", nx + d.textlength(name, font=self.f_name_s) + 7, y + 8, 11, C.amber_soft)
            if act:
                d.text((nx, y + 19), self._fit(d, act, self.f_sub, x1 - nx - 3), font=self.f_sub,
                       fill=C.amber_soft, anchor="lm")
            y += row_h
            shown += 1
        if len(online) > shown:
            d.text((tx0, y + 6), f"+{len(online) - shown} more", font=self.f_sub, fill=C.amber_soft, anchor="lm")
            y += 13

        if not offline:
            return
        y += 3
        d.rectangle([x0, y, x1, y + 15], fill=C.bg)
        d.line([(x0, y), (x1, y)], fill=C.amber_dim)
        d.text((tx0, y + 8), "OFFLINE", font=self.f_band, fill=C.amber_soft, anchor="lm")
        d.text((x1 - 5, y + 8), str(len(offline)), font=self.f_band, fill=C.amber_soft, anchor="rm")
        y += 17
        line_h = 14
        fit_rows = max(0, (bottom - y) // line_h)
        if fit_rows < 2 and len(offline) > fit_rows:
            return                    # no room for names; the header count is enough
        names = offline if len(offline) <= fit_rows else offline[:max(0, fit_rows - 1)]
        names = sorted(names, key=lambda n: n not in in_voice)   # hidden-in-voice first
        for n in names:
            if n in in_voice:
                self._icon(d, "volume", tx0 + 4, y + 7, 11, C.hidden)
                d.text((tx0 + 12, y + 7), self._fit(d, n, self.f_sub, x1 - tx0 - 15), font=self.f_sub,
                       fill=C.hidden, anchor="lm")
            else:
                d.text((tx0, y + 7), self._fit(d, n, self.f_sub, x1 - tx0 - 3), font=self.f_sub,
                       fill=C.amber_dim, anchor="lm")
            y += line_h
        if len(names) < len(offline):
            d.text((tx0, y + 7), f"+{len(offline) - len(names)} more", font=self.f_sub,
                   fill=C.amber_dim, anchor="lm")

    @staticmethod
    def _with_more(text, more):
        if not text:
            return text
        return f"{text} +{more}" if more else text

    def _activity(self, p):
        act = p.get("activity")
        if act:
            return self._with_more(ACTIVITY_PREFIX.sub("", act), p.get("more"))
        return {"idle": "Idle", "dnd": "Do not disturb"}.get(p["status"])

    # ----- Controls screen -----

    def _panel_page(self, d, state):
        gap = 4
        left, top, right, bottom = RAIL_W + 4, 4, 226, H - 4
        cols, rows = 3, 2
        bw = (right - left - gap * (cols - 1)) / cols
        bh = (bottom - top - gap * (rows - 1)) / rows
        for i, b in enumerate(self.grid):
            r, c = divmod(i, cols)
            x0 = left + c * (bw + gap)
            y0 = top + r * (bh + gap)
            box = (round(x0), round(y0), round(x0 + bw) - 1, round(y0 + bh) - 1)
            self._button(d, b, box, state)
            self._hit(box, "button", b["id"])

        sx0, sx1 = right + gap, W - 5
        out_box = (sx0, top, sx1, top + 58)
        self._output_toggle(d, out_box, state)
        self._hit(out_box, "output", None)

        vol_box = (sx0, out_box[3] + gap, sx1, bottom)
        self._volume(d, vol_box, state.get("volume", 50))

    def _button(self, d, b, box, state):
        cond = b.get("active")
        active = bool(cond) and all(state.get(k) == v for k, v in cond.items())
        pressed = self._is_pressed("button", b["id"])
        danger = active and b.get("danger")

        if pressed:
            fill, outline, width, ink = C.amber, C.amber, 1, C.black
        elif danger:
            fill, outline, width, ink = C.red, C.red, 1, C.white
        elif active:
            fill, outline, width, ink = C.active_fill, C.amber, 2, C.amber
        else:
            fill, outline, width, ink = C.bg, C.amber_dim, 1, C.amber
        d.rounded_rectangle(box, radius=4, fill=fill, outline=outline, width=width)

        if active and not pressed:
            d.text((box[2] - 5, box[1] + 8), b.get("active_tag", "ON"), font=self.f_tag,
                   fill=C.white if danger else C.amber_soft, anchor="rm")

        cx = (box[0] + box[2]) / 2
        if b.get("dynamic"):              # label and icon come from the state (e.g. current mic)
            b = dict(b, label=state.get(b["dynamic"] + "_label", b["label"]),
                     icon=state.get(b["dynamic"] + "_icon", b["icon"]))
        icon = b.get("icon_active", b["icon"]) if active else b["icon"]
        self._icon(d, icon, cx, box[1] + (box[3] - box[1]) * 0.42, 28, ink)

        maxw = box[2] - box[0] - 6
        font = next((self.f_label[s] for s in (12, 11, 10)
                     if d.textlength(b["label"], font=self.f_label[s]) <= maxw), self.f_label[10])
        d.text((cx, box[3] - 11), self._fit(d, b["label"], font, maxw), font=font, fill=ink, anchor="mm")

    # ----- Soundboard screen -----

    def _sound_page(self, d, state):
        gap = 4
        left, top, right, bottom = RAIL_W + 4, 4, W - 4, H - 4
        cols, rows = 4, 3
        bw = (right - left - gap * (cols - 1)) / cols
        bh = (bottom - top - gap * (rows - 1)) / rows
        for i in range(cols * rows):
            r, c = divmod(i, cols)
            x0 = left + c * (bw + gap)
            y0 = top + r * (bh + gap)
            box = (round(x0), round(y0), round(x0 + bw) - 1, round(y0 + bh) - 1)
            if i < len(self.sounds):
                b = self.sounds[i]
                self._button(d, b, box, state)
                self._hit(box, "button", b["id"])
            else:
                d.rounded_rectangle(box, radius=4, outline=C.band)   # free slot (add it in buttons.json)

    # ----- Spotify screen -----
    #
    # Now view: album art, song / artist / album, progress (tap to jump), controls, and
    # buttons into the Playlists and Up next lists. Lists scroll with the arrows on the right.

    SP_ROWS = 7

    def _wrap(self, d, text, font, maxw, lines):
        words, out, cur = text.split(), [], ""
        for w in words:
            trial = f"{cur} {w}".strip()
            if d.textlength(trial, font=font) <= maxw or not cur:
                cur = trial
            else:
                out.append(cur)
                cur = w
        if cur:
            out.append(cur)
        if len(out) > lines:
            out = out[:lines - 1] + [" ".join(out[lines - 1:])]
        return [self._fit(d, l, font, maxw) for l in out]

    def _sp_button(self, d, box, icon, payload, on=False, primary=False, size=18, kind="sp", label=None):
        pressed = self._is_pressed(kind, payload)
        if primary:
            fill = C.white if pressed else C.spotify
            d.rounded_rectangle(box, radius=6, fill=fill)
            ink = C.black
        else:
            d.rounded_rectangle(box, radius=6, fill=C.active_fill if (on or pressed) else C.bg,
                                outline=C.spotify if on else (C.amber if pressed else C.amber_dim))
            ink = C.spotify if on else (C.white if pressed else C.amber)
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if label:
            iw = size + 4 + d.textlength(label, font=self.f_band)
            self._icon(d, icon, cx - iw / 2 + size / 2, cy, size, ink)
            d.text((cx - iw / 2 + size + 4, cy), label, font=self.f_band, fill=ink, anchor="lm")
        else:
            self._icon(d, icon, cx, cy, size, ink)
        self._hit(box, kind, payload)

    def _spotify_page(self, d, now):
        m, web = self.music or {}, self.spweb or {}
        x0, x1 = RAIL_W + 6, W - 6
        if self.sp_view in ("playlists", "queue", "devices"):
            return self._sp_list(d, web)
        if not m.get("running"):
            self._icon(d, "brand-spotify", (x0 + x1) / 2, 70, 28, C.amber_dim)
            d.text(((x0 + x1) / 2, 104), "SPOTIFY IS CLOSED", font=self.f_big, fill=C.amber_soft, anchor="mm")
            self._sp_button(d, (x0 + 50, 130, x1 - 50, 170), "player-play", "launch", label="OPEN SPOTIFY")
            return
        # --- Art + song (top)
        A, ay = 72, 4
        art = m.get("art")
        if art is not None:
            if getattr(self, "_art_src", None) is not art:
                self._art_src, self._art_small = art, art.resize((A, A), Image.LANCZOS)
            self._img.paste(self._art_small, (x0, ay))
        else:
            d.rectangle([x0, ay, x0 + A - 1, ay + A - 1], outline=C.amber_dim)
            self._icon(d, "disc", x0 + A / 2, ay + A / 2, 26, C.amber_dim)
        tx = x0 + A + 8
        tw = x1 - tx
        state_col = C.spotify if m.get("playing") else C.amber_soft
        self._icon(d, "brand-spotify", tx + 6, ay + 6, 13, state_col)
        state_txt = "PLAYING" if m.get("playing") else "PAUSED"
        d.text((tx + 16, ay + 6), state_txt, font=self.f_tag, fill=state_col, anchor="lm")
        if web.get("connected"):
            # Device chip: where Spotify is playing; tap for the Connect device list.
            dev = web.get("active_device")
            name = dev["name"] if dev else "Devices"
            cx0 = tx + 22 + d.textlength(state_txt, font=self.f_tag)
            pressed = self._is_pressed("sp", "devices")
            avail = x1 - cx0 - 22
            label = self._fit(d, name, self.f_tag, avail)
            cw = d.textlength(label, font=self.f_tag) + 22
            box = (x1 - cw, ay - 2, x1, ay + 13)
            d.rounded_rectangle(box, radius=3, fill=C.amber if pressed else C.active_fill,
                                outline=C.spotify if dev else C.amber_dim)
            ink = C.black if pressed else (C.spotify if dev else C.amber_soft)
            self._icon(d, self.DEVICE_ICON.get(dev["type"] if dev else "", "devices"), box[0] + 8, ay + 6, 11, ink)
            d.text((box[0] + 16, ay + 6), label, font=self.f_tag, fill=ink, anchor="lm")
            self._hit((box[0] - 4, 0, W, ay + 16), "sp", "devices")
        y = ay + 22
        lines = self._wrap(d, m.get("title") or "-", self.f_big, tw, 2)
        for line in lines:
            d.text((tx, y), line, font=self.f_big, fill=C.white, anchor="lm")
            y += 16
        d.text((tx, y + 1), self._fit(d, m.get("artist", ""), self.f_name, tw), font=self.f_name,
               fill=C.amber, anchor="lm")
        if m.get("album") and len(lines) == 1:
            d.text((tx, y + 17), self._fit(d, m["album"], self.f_sub, tw), font=self.f_sub,
                   fill=C.amber_soft, anchor="lm")
        # --- Progress
        py = 84
        dur, pos = m.get("dur") or 0, m.get("pos") or 0
        frac = pos / dur if dur else 0
        tl = 30                                   # room for the times either side
        bx0, bx1 = x0 + tl, x1 - tl
        d.rounded_rectangle([bx0, py, bx1, py + 4], radius=2, fill=C.band)
        if frac > 0:
            d.rounded_rectangle([bx0, py, bx0 + (bx1 - bx0) * frac, py + 4], radius=2, fill=C.spotify)
        kx = bx0 + (bx1 - bx0) * frac
        d.ellipse([kx - 4, py - 2, kx + 4, py + 6], fill=C.white)
        d.text((x0, py + 2), fmt_elapsed(pos), font=self.f_sub, fill=C.amber_soft, anchor="lm")
        d.text((x1, py + 2), fmt_elapsed(dur) if dur else "--:--", font=self.f_sub, fill=C.amber_soft, anchor="rm")
        if m.get("can_seek") and dur:
            self.seek_box = (bx0, py - 8, bx1, py + 12)
            self._hit((bx0 - 4, py - 9, bx1 + 5, py + 13), "sp_seek", None)
        # --- Controls (+ playlists)
        cy0, cy1 = 98, 136
        gap = 5
        rep_icon = {"off": "repeat", "list": "repeat", "track": "repeat-once"}[m.get("repeat", "off")]
        specs = [(38, "arrows-shuffle", "shuffle", m.get("shuffle"), False),
                 (42, "player-track-prev", "prev", False, False),
                 (54, "player-pause" if m.get("playing") else "player-play", "play_pause", False, True),
                 (42, "player-track-next", "next", False, False),
                 (38, rep_icon, "repeat", m.get("repeat", "off") != "off", False)]
        if web.get("connected"):
            specs.append((38, "playlist", "playlists", False, False))
        total = sum(sp[0] for sp in specs) + gap * (len(specs) - 1)
        bx = x0 + ((x1 - x0) - total) / 2
        for wdt, icon, cmd, on, primary in specs:
            self._sp_button(d, (round(bx), cy0, round(bx + wdt), cy1), icon, cmd, on=on, primary=primary,
                            size=26 if primary else 18)
            bx += wdt + gap
        # --- Up next (bottom)
        qy = 143
        if not web.get("connected"):
            if web.get("setup"):
                label = "LOGIN OPEN ON PC..." if web.get("logging_in") else "CONNECT SPOTIFY FOR UP NEXT"
                self._sp_button(d, (x0, qy + 20, x1, qy + 60), "login", "login", label=label, size=16)
            return
        queue = web.get("queue") or []
        pressed = self._is_pressed("sp", "queue")
        hx0 = RAIL_W
        d.rectangle([hx0, qy, W - 1, qy + 15], fill=C.amber if pressed else C.band)
        ink = C.black if pressed else C.amber
        self._icon(d, "list-numbers", x0 + 6, qy + 8, 13, ink)
        d.text((x0 + 16, qy + 8), "UP NEXT", font=self.f_band, fill=ink, anchor="lm")
        if len(queue) > 4:
            d.text((x1, qy + 8), f"ALL {len(queue)} >", font=self.f_band, fill=ink, anchor="rm")
        rows, row_h = 4, 19
        if not queue:
            d.text(((x0 + x1) / 2, qy + 16 + rows * row_h / 2), web.get("error") or "Loading...",
                   font=self.f_sub, fill=C.amber_soft, anchor="mm")
        for i, it in enumerate(queue[:rows]):
            y0 = qy + 17 + i * row_h
            cy = y0 + row_h / 2
            d.text((x0 + 2, cy), str(i + 1), font=self.f_tag, fill=C.amber_dim, anchor="lm")
            title = self._fit(d, it["title"], self.f_name_s, (x1 - x0 - 16) * 0.62)
            d.text((x0 + 14, cy), title, font=self.f_name_s, fill=C.amber, anchor="lm")
            ax = x0 + 14 + d.textlength(title, font=self.f_name_s) + 8
            if ax < x1 - 20:
                d.text((ax, cy), self._fit(d, it["artist"], self.f_sub, x1 - ax), font=self.f_sub,
                       fill=C.amber_soft, anchor="lm")
            if i:
                d.line([(x0 + 12, y0), (x1, y0)], fill=C.band)
        self._hit((hx0, qy, W, H), "sp", "queue")

    DEVICE_ICON = {"Computer": "device-desktop", "Smartphone": "device-mobile", "Speaker": "device-speaker",
                   "TV": "device-tv", "CastVideo": "cast", "CastAudio": "cast", "Tablet": "device-tablet",
                   "Automobile": "car", "GameConsole": "device-gamepad", "AVR": "device-speaker",
                   "STB": "device-tv", "AudioDongle": "cast"}

    def _sp_list(self, d, web):
        playlists = self.sp_view == "playlists"
        devices = self.sp_view == "devices"
        items = web.get("playlists" if playlists else ("devices" if devices else "queue")) or []
        x0, x1 = RAIL_W, W - 1
        title = "PLAYLISTS" if playlists else ("PLAY ON" if devices else "UP NEXT")
        # header with back button
        d.rectangle([x0, 0, x1, 22], fill=C.band)
        d.line([(x0, 22), (x1, 22)], fill=C.amber_line)
        back = (x0 + 2, 1, x0 + 60, 21)
        pressed = self._is_pressed("sp", "back")
        if pressed:
            d.rectangle(back, fill=C.amber)
        self._icon(d, "arrow-left", x0 + 13, 11, 16, C.black if pressed else C.amber)
        d.text((x0 + 24, 11), "BACK", font=self.f_band, fill=C.black if pressed else C.amber, anchor="lm")
        self._hit(back, "sp", "back")
        d.text((x1 - 6, 11), f"{title}  {len(items)}", font=self.f_band, fill=C.spotify, anchor="rm")
        if not items:
            msg = "Loading..." if web.get("connected") else "Not connected"
            if devices and web.get("connected"):
                msg = "No devices online (open Spotify on one)"
            if web.get("error"):
                msg = web["error"]
            d.text(((x0 + x1) / 2, 120), self._fit(d, msg, self.f_name, x1 - x0 - 20), font=self.f_name,
                   fill=C.amber_soft, anchor="mm")
            return
        rows = self.SP_ROWS
        self.sp_scroll = max(0, min(self.sp_scroll, max(0, len(items) - rows)))
        lx1 = x1 - 38
        row_h = (H - 24) / rows
        for i in range(rows):
            k = self.sp_scroll + i
            if k >= len(items):
                break
            it = items[k]
            y0 = 24 + i * row_h
            y1 = y0 + row_h
            pressed = playlists and self._is_pressed("sp_play", k)
            if pressed:
                d.rectangle([x0 + 1, y0, lx1, y1 - 1], fill=C.active_fill)
            if i:
                d.line([(x0 + 6, y0), (lx1 - 4, y0)], fill=C.band)
            if devices:
                on = it["active"]
                pressed = self._is_pressed("sp_dev", k)
                if pressed:
                    d.rectangle([x0 + 1, y0, lx1, y1 - 1], fill=C.active_fill)
                col = C.spotify if on else (C.amber_dim if it["restricted"] else C.amber)
                cy = (y0 + y1) / 2
                self._icon(d, self.DEVICE_ICON.get(it["type"], "devices"), x0 + 14, cy, 16, col)
                right = "PLAYING HERE" if on else (f"{it['volume']}%" if it.get("volume") is not None else "")
                rw = d.textlength(right, font=self.f_tag) + 6
                d.text((x0 + 28, cy), self._fit(d, it["name"], self.f_name, lx1 - x0 - 34 - rw),
                       font=self.f_name, fill=C.white if pressed else col, anchor="lm")
                if right:
                    d.text((lx1 - 4, cy), right, font=self.f_tag, fill=C.spotify if on else C.amber_dim, anchor="rm")
                if not it["restricted"]:
                    self._hit((x0, y0, lx1, y1), "sp_dev", k)
            elif playlists:
                self._icon(d, "playlist", x0 + 14, (y0 + y1) / 2, 16, C.spotify if pressed else C.amber_dim)
                n = it.get("tracks")
                right = f"{n}" if n is not None else ""
                rw = d.textlength(right, font=self.f_sub) + 6
                d.text((x0 + 28, (y0 + y1) / 2), self._fit(d, it["name"], self.f_name, lx1 - x0 - 34 - rw),
                       font=self.f_name, fill=C.white if pressed else C.amber, anchor="lm")
                if right:
                    d.text((lx1 - 4, (y0 + y1) / 2), right, font=self.f_sub, fill=C.amber_dim, anchor="rm")
                self._hit((x0, y0, lx1, y1), "sp_play", k)
            else:
                d.text((x0 + 8, (y0 + y1) / 2), f"{k + 1}", font=self.f_tag, fill=C.amber_dim, anchor="lm")
                d.text((x0 + 24, y0 + 9), self._fit(d, it["title"], self.f_name_s, lx1 - x0 - 28),
                       font=self.f_name_s, fill=C.amber, anchor="lm")
                d.text((x0 + 24, y0 + 22), self._fit(d, it["artist"], self.f_sub, lx1 - x0 - 28),
                       font=self.f_sub, fill=C.amber_soft, anchor="lm")
        # scroll arrows + position
        d.line([(lx1 + 2, 23), (lx1 + 2, H)], fill=C.amber_line)
        can_up = self.sp_scroll > 0
        can_dn = self.sp_scroll + rows < len(items)
        for (yy0, yy1), icon, cmd, ok in (((24, 128), "chevron-up", "up", can_up),
                                          ((136, H - 1), "chevron-down", "down", can_dn)):
            pressed = self._is_pressed("sp", cmd)
            if pressed and ok:
                d.rectangle([lx1 + 4, yy0, x1 - 1, yy1], fill=C.amber)
            self._icon(d, icon, (lx1 + 3 + x1) / 2, (yy0 + yy1) / 2, 26,
                       C.black if (pressed and ok) else (C.amber if ok else C.band))
            self._hit((lx1 + 3, yy0, x1 + 1, yy1), "sp", cmd)
        if len(items) > rows:
            d.text(((lx1 + 3 + x1) / 2, 132), f"{self.sp_scroll + 1}", font=self.f_tag,
                   fill=C.amber_dim, anchor="mm")

    # ----- Join / leave / go-live banner (slides in over the top of any screen) -----

    BANNER_H = 44
    ALERT_LOOK = {"join": (C.green, "joined", "user-plus"),
                  "leave": (C.red, "left", "user-minus"),
                  "move": (C.amber, "moved to", "arrows-right-left"),
                  "live": (C.red, "went LIVE in", "broadcast")}

    def alert_animating(self, now):
        """True while the banner is moving (slide in/out, fanfare): redraw quickly then."""
        a = self.alert
        if not a or now >= a["until"]:
            return False
        return now - a["start"] < 1.3 or a["until"] - now < 0.3

    def _alert(self, d, a, now):
        kind = a["kind"]
        color, verb, icon = self.ALERT_LOOK[kind]
        t, left = now - a["start"], a["until"] - now
        slide = 0.22
        if t < slide:
            off = (1 - t / slide) ** 2 * (self.BANNER_H + 4)
        elif left < slide:
            off = (1 - max(0.0, left) / slide) ** 2 * (self.BANNER_H + 4)
        else:
            off = 0
        x0, x1 = RAIL_W + 2, W - 3
        y0 = 2 - off
        y1 = y0 + self.BANNER_H
        # Fanfare: a burst of confetti from the icon for the first second.
        if t < 1.2 and left > slide:
            self._confetti(d, a, x0 + 22, y1 - 8, t, color)
        flash = t < 0.5 and int(t * 10) % 2 == 0
        d.rounded_rectangle([x0, y0, x1, y1], radius=6, fill=C.bg, outline=C.white if flash else color, width=2)
        d.rounded_rectangle([x0 + 2, y0 + 2, x0 + 42, y1 - 2], radius=4, fill=color)
        bounce = -abs(math.sin(t * 9)) * 5 * max(0.0, 1 - t / 0.9)
        self._icon(d, icon, x0 + 22, (y0 + y1) / 2 + bounce, 26, C.black)

        names, tx = a["names"], x0 + 50
        maxw = x1 - tx - 8
        text = ", ".join(names)
        if d.textlength(text, font=self.f_big) > maxw and len(names) > 1:
            text = f"{names[0]} +{len(names) - 1} more"
        d.text((tx, y0 + 15), self._fit(d, text, self.f_big, maxw), font=self.f_big, fill=C.white, anchor="lm")
        where = f"{a['from']} > {a['channel']}" if kind == "move" else a["channel"]
        d.text((tx, y0 + 31), self._fit(d, f"{verb} {where}", self.f_sub, maxw), font=self.f_sub,
               fill=color, anchor="lm")
        frac = max(0.0, min(1.0, left / max(0.1, a["until"] - a["start"])))
        d.rectangle([tx, y1 - 6, x1 - 8, y1 - 5], fill=C.band)
        d.rectangle([tx, y1 - 6, tx + (x1 - 8 - tx) * frac, y1 - 5], fill=color)
        self._hit((x0, 0, x1, self.BANNER_H + 4), "alert", None)

    def _confetti(self, d, a, ox, oy, t, color):
        rnd = random.Random(int(a["start"] * 1000))
        palette = [color, C.yellow, C.white, C.amber, color]
        for _ in range(22):
            ang = math.radians(rnd.uniform(-10, 190))       # mostly sideways and downward
            speed = rnd.uniform(70, 170)
            life = rnd.uniform(0.7, 1.2)
            size = rnd.choice((2, 2, 3))
            col = rnd.choice(palette)
            if t > life:
                continue
            x = ox + math.cos(ang) * speed * t * 1.6
            y = oy + math.sin(ang) * speed * t + 140 * t * t
            if 0 <= y < H and RAIL_W <= x < W:
                d.rectangle([x, y, x + size, y + size], fill=col)

    # ----- Colour test (from Settings) -----

    def colour_test(self):
        """Full-screen swatches to check the real panel: named bars, then a grey ramp."""
        img = Image.new("RGB", (W, H), (0, 0, 0))
        d = ImageDraw.Draw(img)
        bars = [("RED", (255, 0, 0)), ("GREEN", (0, 255, 0)), ("BLUE", (0, 0, 255)),
                ("AMBER", C.amber), ("WHITE", (255, 255, 255)), ("BG", C.band)]
        bw = W / len(bars)
        for i, (name, col) in enumerate(bars):
            x0, x1 = round(i * bw), round((i + 1) * bw) - 1
            d.rectangle([x0, 0, x1, 150], fill=col)
            d.text(((x0 + x1) / 2, 162), name, font=self.f_band, fill=(255, 255, 255), anchor="mm")
        steps = 8
        sw = W / steps
        for i in range(steps):
            v = round(i * 255 / (steps - 1))
            d.rectangle([round(i * sw), 176, round((i + 1) * sw) - 1, 214], fill=(v, v, v))
        d.text((W / 2, 228), "Tap anywhere to go back", font=self.f_sub, fill=(255, 255, 255), anchor="mm")
        return img

    # ----- Settings screen -----

    def _settings_page(self, d):
        x0, x1 = RAIL_W, W - 1
        self._band(d, x0, x1, 0, "STATUS")
        wcol, whollow, _, wdetail = self._widget_look()
        rows = [("SERVER WIDGET", wcol, whollow, wdetail)]
        for key, title in (("pc", "DISCORD APP ON PC"), ("deck", "DECK")):
            col, hollow, detail = self._source_look(key)
            rows.append((title, col, hollow, detail))
        y = 20
        for title, col, hollow, detail in rows:
            self._dot(d, x0 + 11, y + 8, col, hollow)
            d.text((x0 + 20, y + 8), title, font=self.f_name_s, fill=C.amber, anchor="lm")
            maxw = x1 - x0 - 26
            lines = [detail]
            if d.textlength(detail, font=self.f_sub) > maxw:   # wrap long explanations onto 2 lines
                words, first = detail.split(" "), ""
                while words and d.textlength((first + " " + words[0]).strip(), font=self.f_sub) <= maxw:
                    first = (first + " " + words.pop(0)).strip()
                lines = [first, " ".join(words)] if first else [detail]
            for i, line in enumerate(lines[:2]):
                d.text((x0 + 20, y + 22 + 13 * i), self._fit(d, line, self.f_sub, maxw), font=self.f_sub,
                       fill=C.amber_soft, anchor="lm")
            y += 34 + 13 * (min(len(lines), 2) - 1)
        gap = 4
        by0, by1 = H - 4 - 66, H - 4
        left, right = x0 + 4, x1 - 4
        items = (("calibrate", "Calibrate", "crosshair"), ("flip", "Flip", "rotate-clockwise-2"),
                 ("colours", "Colours", "palette"),
                 ("brightness", f"{self.status.get('brightness', 100)}%", "sun"))
        bw = (right - left - gap * (len(items) - 1)) / len(items)
        for i, (sid, label, icon) in enumerate(items):
            bx0 = left + i * (bw + gap)
            box = (round(bx0), by0, round(bx0 + bw) - 1, by1)
            pressed = self._is_pressed("setting", sid)
            fill, ink = (C.amber, C.black) if pressed else (C.bg, C.amber)
            d.rounded_rectangle(box, radius=4, fill=fill, outline=C.amber if pressed else C.amber_dim)
            cx = (box[0] + box[2]) / 2
            self._icon(d, icon, cx, by0 + 25, 26, ink)
            font = next((self.f_label[s] for s in (12, 11, 10)
                         if d.textlength(label, font=self.f_label[s]) <= box[2] - box[0] - 6), self.f_label[10])
            d.text((cx, by1 - 12), label, font=font, fill=ink, anchor="mm")
            self._hit(box, "setting", sid)

    def _output_toggle(self, d, box, state):
        # "other" = Windows is playing through a device that isn't one of ours (e.g. the monitor).
        cur = next((o for o in self.outputs if o["id"] == state.get("output")),
                   {"icon": "device-speaker", "label": "Other"})
        pressed = self._is_pressed("output")
        fill, ink = (C.amber, C.black) if pressed else (C.active_fill, C.amber)
        d.rounded_rectangle(box, radius=4, fill=fill, outline=C.amber, width=2)
        cx = (box[0] + box[2]) / 2
        self._icon(d, cur["icon"], cx, box[1] + 21, 26, ink)
        d.text((cx, box[3] - 11), cur["label"].upper(), font=self.f_label[11], fill=ink, anchor="mm")
        self._icon(d, "arrows-exchange", box[2] - 9, box[1] + 9, 13, C.black if pressed else C.amber_soft)

    def _volume(self, d, box, value):
        x0, y0, x1, y1 = box
        d.rounded_rectangle(box, radius=4, fill=C.bg, outline=C.amber_dim, width=1)
        cx = (x0 + x1) / 2
        d.text((cx, y0 + 11), "VOL", font=self.f_band, fill=C.amber_soft, anchor="mm")
        d.text((cx, y0 + 26), f"{value}%", font=self.f_big, fill=C.amber, anchor="mm")
        seg_top, seg_bot = y0 + 38, y1 - 6
        n, seg_gap = 12, 3
        seg_h = (seg_bot - seg_top - seg_gap * (n - 1)) / n
        lit = round(value / 100 * n)
        for i in range(n):
            sy1 = seg_bot - i * (seg_h + seg_gap)
            rect = [x0 + 8, round(sy1 - seg_h), x1 - 8, round(sy1)]
            if i < lit:
                d.rectangle(rect, fill=C.amber)
            else:
                d.rectangle(rect, outline=C.amber_dim)
        self.slider_box = (x0, seg_top, x1, seg_bot)
        self._hit((x0, y0, x1 + 5, y1 + 4), "slider", "volume")
