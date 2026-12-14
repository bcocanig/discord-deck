"""Live Discord data from the server's public widget feed (no bot, no login).

    https://discord.com/api/guilds/<server id>/widget.json

Server Settings -> Widget -> "Enable Server Widget" must be on. The feed lists online
members (status, game, voice channel, mute/deafen) but not offline people, invisible
people, or join times, so this module adds:
  - join times: when a member is first seen in a voice channel (kept across restarts in
    state/voice_seen.json, so a restart mid-call keeps the timer),
  - an offline list: everyone in config/members.json, plus anyone ever seen online,
    who isn't online now.

snapshot() returns the same shape as mock.MockDiscord.snapshot().
"""

import json
import os
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MEMBERS_FILE = os.path.join(HERE, "config", "members.json")
SEEN_FILE = os.path.join(HERE, "state", "voice_seen.json")
URL = "https://discord.com/api/guilds/{}/widget.json"
POLL_SECONDS = 20


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


class WidgetDiscord:
    def __init__(self, guild_id, on_status=print):
        self.guild_id = str(guild_id)
        self.on_status = on_status
        self.error = None            # text of the last failure, None when healthy
        self.updated = 0.0           # time of the last good fetch
        self._lock = threading.Lock()
        self._snap = {"voice": [], "online": [], "offline": []}
        cfg = _read_json(MEMBERS_FILE, {})
        self.owner = cfg.get("owner")
        self.known = list(cfg.get("members", []))
        # name -> {"channel": channel id, "joined": epoch}
        self.seen = _read_json(SEEN_FILE, {})
        self._first = True           # people already in voice on the first fetch: join time unknown

    def start(self):
        threading.Thread(target=self._run, name="discord-widget", daemon=True).start()
        return self

    def snapshot(self):
        with self._lock:
            return self._snap

    # ----- internals

    def _run(self):
        delay = POLL_SECONDS
        while True:
            try:
                data = self._fetch()
                self._apply(data)
                if self.error:
                    self.on_status("Discord: live again")
                self.error, delay = None, POLL_SECONDS
            except Exception as e:  # network down, widget switched off, rate limited...
                msg = self._describe(e)
                if msg != self.error:
                    self.on_status(f"Discord: {msg}")
                self.error = msg
                delay = min(120, delay * 2)
            time.sleep(delay)

    def _fetch(self):
        req = urllib.request.Request(URL.format(self.guild_id), headers={"User-Agent": "DiscordDeck/0.1"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    @staticmethod
    def _describe(e):
        if isinstance(e, urllib.error.HTTPError):
            if e.code == 403:
                return "server widget is switched off (Server Settings -> Widget)"
            if e.code == 429:
                return "rate limited, backing off"
            return f"HTTP {e.code}"
        if isinstance(e, urllib.error.URLError):
            return "no internet connection"
        return str(e) or type(e).__name__

    def _apply(self, data):
        now = time.time()
        channels = {c["id"]: c for c in data.get("channels", [])}
        members = data.get("members", [])

        # Voice: group members by channel, in Discord's channel order.
        voice, new_seen = {}, {}
        for m in members:
            cid = m.get("channel_id")
            if not cid or cid not in channels:
                continue
            name = m["username"]
            prev = self.seen.get(name)
            if prev and prev.get("channel") == cid:
                joined = prev["joined"]
            else:
                joined = None if self._first else now
            new_seen[name] = {"channel": cid, "joined": joined}
            voice.setdefault(cid, []).append({
                "name": name,
                "muted": bool(m.get("self_mute") or m.get("mute") or m.get("suppress")),
                "deaf": bool(m.get("self_deaf") or m.get("deaf")),
                "server_muted": bool(m.get("mute")),
                "status": m.get("status", "online"),
                "game": (m.get("game") or {}).get("name"),
                "joined": joined,
            })
        voice_list = []
        for cid in sorted(voice, key=lambda c: channels[c].get("position", 0)):
            ms = sorted(voice[cid], key=lambda x: x["joined"] or 0)
            # The channel timer is only honest if we saw its first member join.
            since = None if any(x["joined"] is None for x in ms) else ms[0]["joined"]
            voice_list.append({"channel": channels[cid]["name"], "since": since, "members": ms})

        online = [{
            "name": m["username"],
            "status": m.get("status", "online"),
            "activity": (m.get("game") or {}).get("name"),
            "owner": m["username"] == self.owner,
        } for m in members]
        online_names = {p["name"] for p in online}

        added = [n for n in online_names if n not in self.known]
        if added:
            self.known += sorted(added, key=str.lower)
            cfg = _read_json(MEMBERS_FILE, {})
            cfg["members"] = self.known
            _write_json(MEMBERS_FILE, cfg)
        offline = sorted((n for n in self.known if n not in online_names), key=str.lower)

        if new_seen != self.seen:
            self.seen = new_seen
            _write_json(SEEN_FILE, new_seen)

        self._first = False
        with self._lock:
            self._snap = {"voice": voice_list, "online": online, "offline": offline}
            self.updated = now
