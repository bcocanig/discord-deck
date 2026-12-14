"""Spotify Web API: your playlists (tap to play) and the up-next queue.

Login is PKCE, the flow Spotify recommends for desktop apps: only the app's Client ID is
needed (no secret). The first login opens your browser once; the token is then refreshed
on its own and kept outside OneDrive in ~/.discorddeck/spotify_token.json.

All network calls run on one worker thread; the UI only reads cached results.
"""

import base64
import hashlib
import json
import os
import queue
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = 47614
REDIRECT = f"http://127.0.0.1:{PORT}/callback"
SCOPES = "playlist-read-private playlist-read-collaborative user-read-playback-state " \
         "user-modify-playback-state user-read-currently-playing"
TOKEN_FILE = os.path.join(os.path.expanduser("~"), ".discorddeck", "spotify_token.json")
API = "https://api.spotify.com/v1"


class SpotifyWeb:
    def __init__(self, client_id, on_status=None):
        self.client_id = client_id
        self.on_status = on_status or (lambda m: None)
        self.token = self._load_token()
        self.playlists = []          # [{"name", "uri", "tracks"}], your library order
        self.playlists_at = 0.0
        self.queue = []              # [{"title", "artist"}] next up
        self.queue_at = 0.0
        self.queue_key = None
        self.error = None
        self.logging_in = False
        self.jobs = queue.Queue()
        self.updated = 0.0
        self.want_queue = False      # only poll the queue while it's on screen
        self.devices = []            # [{"id", "name", "type", "active", "restricted", "volume"}]
        self.devices_at = 0.0
        self.want_devices = False    # poll quickly while the device list is open

    def start(self):
        threading.Thread(target=self._worker, name="spotify-web", daemon=True).start()
        return self

    @property
    def connected(self):
        return bool(self.token and self.token.get("refresh_token"))

    # ----- public (UI thread) -----

    def login(self):
        if self.logging_in:
            return "Spotify login already open in your browser"
        self.jobs.put(("login", None))
        return "Opening Spotify login in your browser..."

    def refresh(self, track_key=None):
        """Ask for fresh playlists/queue when stale or the song changed."""
        if not self.connected:
            return
        now = time.time()
        if now - self.playlists_at > 300:
            self.playlists_at = now
            self.jobs.put(("playlists", None))
        if now - self.devices_at > (5 if self.want_devices else 20):
            self.devices_at = now
            self.jobs.put(("devices", None))
        if self.want_queue and (track_key != self.queue_key or now - self.queue_at > 15):
            self.queue_key, self.queue_at = track_key, now
            self.jobs.put(("queue", None))

    def transfer(self, device_id, name=""):
        self.jobs.put(("transfer", device_id))
        return f"Spotify: moving playback to {name}"

    @property
    def active_device(self):
        return next((d for d in self.devices if d["active"]), None)

    def play(self, uri, name=""):
        self.jobs.put(("play", uri))
        return f"Spotify: playing {name or uri}"

    # ----- worker -----

    def _worker(self):
        while True:
            job, arg = self.jobs.get()
            try:
                if job == "login":
                    self._login()
                elif job == "playlists":
                    self._fetch_playlists()
                elif job == "queue":
                    self._fetch_queue()
                elif job == "play":
                    self._play(arg)
                elif job == "devices":
                    self._fetch_devices()
                elif job == "transfer":
                    self._transfer(arg)
                self.error = None
            except Exception as e:
                self.error = str(e)
                self.on_status(f"Spotify: {e}")
            self.updated = time.time()

    def _fetch_playlists(self):
        items, url = [], f"{API}/me/playlists?limit=50"
        while url and len(items) < 200:
            page = self._api("GET", url)
            for p in page.get("items", []):
                if p:
                    items.append({"name": p.get("name") or "?", "uri": p["uri"],
                                  "tracks": (p.get("tracks") or p.get("items") or {}).get("total")})
            url = page.get("next")
        me = self._api("GET", f"{API}/me")
        items.insert(0, {"name": "Liked Songs", "uri": f"spotify:user:{me['id']}:collection", "tracks": None})
        self.playlists = items

    def _fetch_queue(self):
        q = self._api("GET", f"{API}/me/player/queue")
        out = []
        for t in (q.get("queue") or [])[:20]:
            artists = ", ".join(a["name"] for a in t.get("artists", [])) or \
                (t.get("show") or {}).get("name", "")
            out.append({"title": t.get("name", "?"), "artist": artists})
        self.queue = out

    def _fetch_devices(self):
        out = []
        for d in self._api("GET", f"{API}/me/player/devices").get("devices", []):
            out.append({"id": d.get("id"), "name": d.get("name") or "?", "type": d.get("type", ""),
                        "active": bool(d.get("is_active")), "restricted": bool(d.get("is_restricted")),
                        "volume": d.get("volume_percent")})
        self.devices = out

    def _transfer(self, device_id):
        # Keep playing on the new device (Spotify's "play": true), like picking it in the app.
        self._api("PUT", f"{API}/me/player", {"device_ids": [device_id], "play": True})
        name = next((d["name"] for d in self.devices if d["id"] == device_id), "device")
        self.on_status(f"Spotify: now playing on {name}")
        time.sleep(1.0)              # Spotify takes a moment to switch
        self._fetch_devices()
        self.queue_at = 0

    def _play(self, uri):
        body = {"context_uri": uri}
        try:
            self._api("PUT", f"{API}/me/player/play", body)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            # No active device: wake up the Spotify app on this PC.
            devices = self._api("GET", f"{API}/me/player/devices").get("devices", [])
            pc = next((d for d in devices if d.get("type") == "Computer"), devices[0] if devices else None)
            if not pc:
                raise RuntimeError("no Spotify device found (is Spotify open?)")
            self._api("PUT", f"{API}/me/player/play?device_id={pc['id']}", body)
        self.queue_at = 0           # queue changed: refetch soon

    # ----- HTTP + tokens -----

    def _api(self, method, url, body=None, retry=True):
        tok = self._access_token()
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            if e.code == 401 and retry:
                self.token["expires_at"] = 0
                return self._api(method, url, body, retry=False)
            if e.code == 429:
                wait = int(e.headers.get("Retry-After", "5"))
                raise RuntimeError(f"rate limited, wait {wait}s")
            raise

    def _access_token(self):
        if not self.connected:
            raise RuntimeError("not logged in")
        if time.time() > self.token.get("expires_at", 0) - 60:
            self._token_request({"grant_type": "refresh_token",
                                 "refresh_token": self.token["refresh_token"],
                                 "client_id": self.client_id})
        return self.token["access_token"]

    def _token_request(self, form):
        req = urllib.request.Request("https://accounts.spotify.com/api/token",
                                     data=urllib.parse.urlencode(form).encode(),
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                t = json.loads(r.read())
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:200]
            if "invalid_grant" in detail:
                self.token = None
                self._save_token()
                raise RuntimeError("login expired, connect Spotify again")
            raise RuntimeError(f"token error {e.code}: {detail}")
        old = self.token or {}
        self.token = {"access_token": t["access_token"],
                      "refresh_token": t.get("refresh_token") or old.get("refresh_token"),
                      "expires_at": time.time() + t.get("expires_in", 3600)}
        self._save_token()

    def _login(self):
        self.logging_in = True
        try:
            verifier = secrets.token_urlsafe(64)[:96]
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            state = secrets.token_urlsafe(16)
            result = {}

            class Handler(BaseHTTPRequestHandler):
                def do_GET(h):
                    q = urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query)
                    if urllib.parse.urlparse(h.path).path != "/callback":
                        h.send_response(404); h.end_headers(); return
                    result.update({k: v[0] for k, v in q.items()})
                    ok = "code" in result and result.get("state") == state
                    h.send_response(200)
                    h.send_header("Content-Type", "text/html; charset=utf-8")
                    h.end_headers()
                    msg = "Discord Deck is connected to Spotify. You can close this tab." if ok else \
                        f"Spotify login failed: {result.get('error', 'unknown')}"
                    h.wfile.write(f"<html><body style='font-family:sans-serif;background:#111;color:#eee;"
                                  f"padding:40px'><h2>{msg}</h2></body></html>".encode())

                def log_message(h, *a):
                    pass

            srv = HTTPServer(("127.0.0.1", PORT), Handler)
            srv.timeout = 1
            url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
                "client_id": self.client_id, "response_type": "code", "redirect_uri": REDIRECT,
                "scope": SCOPES, "state": state, "code_challenge_method": "S256",
                "code_challenge": challenge})
            webbrowser.open(url)
            self.on_status("Spotify: login page opened in your browser; click Agree there (waits 5 min)")
            deadline = time.time() + 300
            while "code" not in result and "error" not in result and time.time() < deadline:
                srv.handle_request()
            srv.server_close()
            if result.get("state") != state or "code" not in result:
                raise RuntimeError(f"login not completed ({result.get('error', 'timed out')})")
            self._token_request({"grant_type": "authorization_code", "code": result["code"],
                                 "redirect_uri": REDIRECT, "client_id": self.client_id,
                                 "code_verifier": verifier})
            self.on_status("Spotify: connected")
            self.playlists_at = 0
            self._fetch_playlists()
            self.playlists_at = time.time()
        finally:
            self.logging_in = False

    def _load_token(self):
        try:
            return json.load(open(TOKEN_FILE, encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _save_token(self):
        os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
        with open(TOKEN_FILE, "w", encoding="utf-8") as f:
            json.dump(self.token, f)
