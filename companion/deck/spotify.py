"""Spotify now-playing and controls through Windows' media sessions (the same feed the
volume flyout uses). No Spotify login needed: song, artist, album, art, position, shuffle,
repeat, and play/pause/next/previous/seek/shuffle/repeat commands.

Runs its own asyncio loop on a background thread; the UI reads snapshot() and sends
command(...). Only Spotify's session is followed, never browsers or other players.
"""

import asyncio
import io
import os
import threading
import time
from datetime import datetime, timezone

from PIL import Image

ART_SIZE = 104
SPOTIFY_EXE = os.path.join(os.environ.get("APPDATA", ""), "Spotify", "Spotify.exe")
REPEAT_NAMES = {0: "off", 1: "track", 2: "list"}


class NowPlaying:
    def __init__(self, on_status=None):
        self.on_status = on_status or (lambda m: None)
        self.lock = threading.Lock()
        self.state = {"running": False}
        self.art = None              # PIL image, ART_SIZE square
        self.art_key = None
        self.loop = None
        self.session = None
        self.error = None
        self.updated = 0.0           # bumped whenever something the screen shows changes

    def start(self):
        threading.Thread(target=self._thread, name="spotify-smtc", daemon=True).start()
        return self

    # ----- public -----

    def snapshot(self):
        with self.lock:
            s = dict(self.state)
            s["art"] = self.art
        if s.get("running") and s.get("playing") and s.get("pos_at"):
            s["pos"] = min(s.get("dur") or 0, s["pos"] + (time.time() - s["pos_at"]))
        return s

    def command(self, name, arg=None):
        """play_pause, next, prev, shuffle, repeat, seek(seconds). Returns a status text."""
        if not (self.loop and self.session):
            return "Spotify isn't running"
        fut = asyncio.run_coroutine_threadsafe(self._do(name, arg), self.loop)
        try:
            ok = fut.result(timeout=2)
        except Exception as e:
            return f"Spotify {name} failed: {e}"
        self.wake()
        return "" if ok else f"Spotify: {name} was refused by Spotify"

    def wake(self):
        if self.loop:
            self.loop.call_soon_threadsafe(lambda: None)

    @staticmethod
    def launch():
        if os.path.exists(SPOTIFY_EXE):
            os.startfile(SPOTIFY_EXE)
            return "Starting Spotify..."
        return "Spotify.exe not found"

    # ----- worker -----

    def _thread(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        while True:
            try:
                self.loop.run_until_complete(self._main())
            except Exception as e:     # keep going: the media service can hiccup
                self.error = str(e)
                self.on_status(f"Spotify feed error: {e}")
                time.sleep(5)

    async def _main(self):
        from winrt.windows.media.control import \
            GlobalSystemMediaTransportControlsSessionManager as Manager
        mgr = await Manager.request_async()
        while True:
            sess = next((s for s in mgr.get_sessions()
                         if "spotify" in (s.source_app_user_model_id or "").lower()), None)
            self.session = sess
            if sess is None:
                if self.state.get("running"):
                    self.on_status("Spotify: closed")
                    self.art_key = None
                self._set({"running": False})
            else:
                await self._read(sess)
            await asyncio.sleep(0.5)

    async def _read(self, sess):
        props = await sess.try_get_media_properties_async()
        info = sess.get_playback_info()
        tl = sess.get_timeline_properties()
        key = (props.title, props.artist, props.album_title)
        if key != self.art_key:
            self.art_key = key
            art = None
            if props.thumbnail is not None:
                try:
                    art = await self._load_art(props.thumbnail)
                except Exception as e:
                    self.on_status(f"Spotify art failed: {e}")
            with self.lock:
                self.art = art
            self.updated = time.time()
            if props.title:
                self.on_status(f"Spotify: now {props.title} - {props.artist}")
        pos = tl.position.total_seconds()
        dur = tl.end_time.total_seconds()
        try:   # Spotify only refreshes the position now and then: carry it forward from then
            age = (datetime.now(timezone.utc) - tl.last_updated_time).total_seconds()
        except Exception:
            age = 0.0
        playing = int(info.playback_status) == 4
        if self.state.get("running") and self.state.get("playing") != playing:
            self.on_status("Spotify: playing" if playing else "Spotify: paused")
        if playing and 0 < age < 3600:
            pos += age
        c = info.controls
        self._set({
            "running": True,
            "title": props.title or "", "artist": props.artist or "", "album": props.album_title or "",
            "playing": playing,
            "pos": max(0.0, min(dur, pos)) if dur else 0.0, "pos_at": time.time(), "dur": dur,
            "shuffle": bool(info.is_shuffle_active),
            "repeat": REPEAT_NAMES.get(int(info.auto_repeat_mode) if info.auto_repeat_mode is not None else 0, "off"),
            "can_seek": bool(c.is_playback_position_enabled),
            "can_shuffle": bool(c.is_shuffle_enabled), "can_repeat": bool(c.is_repeat_enabled),
        })

    def _set(self, new):
        with self.lock:
            old = self.state
            self.state = new
        visible = lambda s: {k: v for k, v in s.items() if k not in ("pos", "pos_at")}
        if visible(old) != visible(new):
            self.updated = time.time()

    async def _load_art(self, ref):
        from winrt.windows.storage.streams import DataReader
        stream = await ref.open_read_async()
        size = int(stream.size)
        reader = DataReader(stream.get_input_stream_at(0))
        await reader.load_async(size)
        buf = bytearray(size)
        reader.read_bytes(buf)
        img = Image.open(io.BytesIO(bytes(buf))).convert("RGB")
        # Spotify's thumbnail has the cover in a square; crop centre-square to be safe.
        w, h = img.size
        side = min(w, h)
        img = img.crop(((w - side) // 2, (h - side) // 2, (w + side) // 2, (h + side) // 2))
        return img.resize((ART_SIZE, ART_SIZE), Image.LANCZOS)

    async def _do(self, name, arg):
        s = self.session
        if name == "play_pause":
            return await s.try_toggle_play_pause_async()
        if name == "next":
            return await s.try_skip_next_async()
        if name == "prev":
            return await s.try_skip_previous_async()
        if name == "shuffle":
            return await s.try_change_shuffle_active_async(not self.state.get("shuffle"))
        if name == "repeat":
            from winrt.windows.media import MediaPlaybackAutoRepeatMode as R
            nxt = {"off": R.LIST, "list": R.TRACK, "track": R.NONE}[self.state.get("repeat", "off")]
            return await s.try_change_auto_repeat_mode_async(nxt)
        if name == "seek":
            return await s.try_change_playback_position_async(int(float(arg) * 10_000_000))
        raise ValueError(name)
