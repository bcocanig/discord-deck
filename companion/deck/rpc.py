"""Local connection to the Discord desktop app (Discord RPC over its named pipe).

Gives what the server widget can't:
  - everyone in YOUR current voice call, including people set to invisible,
  - instant join/leave updates (so exact join times) and who is speaking,
  - your real mute/deafen state, and the ability to set it.

One-time setup: a Developer Portal application (its ID in config/members.json as
"client_id", redirect URL http://localhost) and its client secret in
%USERPROFILE%\\.discorddeck\\secrets.env. The first run shows an "Authorize" popup in
Discord; after that a saved token (same folder) is refreshed silently.

Runs one background thread that reconnects whenever Discord restarts.
"""

import json
import os
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

SECRETS_DIR = os.path.join(os.path.expanduser("~"), ".discorddeck")
SECRETS_FILE = os.path.join(SECRETS_DIR, "secrets.env")
TOKEN_FILE = os.path.join(SECRETS_DIR, "token.json")
REDIRECT = "http://localhost"
SCOPES = ["rpc", "rpc.voice.read", "rpc.voice.write", "identify"]
OP_HANDSHAKE, OP_FRAME, OP_CLOSE = 0, 1, 2


class RpcError(Exception):
    pass


def read_secret(name):
    try:
        with open(SECRETS_FILE, encoding="utf-8") as fh:
            for line in fh:
                k, _, v = line.strip().partition("=")
                if k == name and v:
                    return v.strip()
    except OSError:
        pass
    return None


def _display_name(vs):
    u = vs.get("user", {})
    return vs.get("nick") or u.get("global_name") or u.get("username") or "?"


class LocalDiscord:
    def __init__(self, client_id, on_status=print):
        self.client_id = str(client_id)
        self.on_status = on_status
        self.connected = False       # pipe open and authenticated
        self.user = None             # {"id", "username", ...} of you
        self.self_mute = False
        self.self_deaf = False
        self.input_device = None     # Discord's current input (mic) device id
        self.input_devices = []      # [{"id", "name"}] as Discord lists them
        self._logged_keys = False
        self.channel = None          # {"id", "name", "guild_id", "since"}
        self.members = {}            # user id -> {"name", "muted", "deaf", "server_muted", "joined", "speaking"}
        self._lock = threading.Lock()
        self._pipe = None
        self._wlock = threading.Lock()
        self._waiting = {}           # nonce -> [event, response]
        self._last_status = None

    def start(self):
        threading.Thread(target=self._run, name="discord-rpc", daemon=True).start()
        return self

    # ----- public, thread-safe

    def snapshot(self):
        with self._lock:
            if not (self.connected and self.channel):
                return None
            return {"channel": dict(self.channel),
                    "members": [dict(m, id=uid) for uid, m in self.members.items()]}

    def set_mute(self, value):
        self._send_async("SET_VOICE_SETTINGS", {"mute": bool(value)})

    def set_deaf(self, value):
        self._send_async("SET_VOICE_SETTINGS", {"deaf": bool(value)})

    def set_input(self, device_id):
        """Switch Discord's microphone (input device) without touching Windows."""
        self._send_async("SET_VOICE_SETTINGS", {"input": {"device_id": device_id}})
        self.input_device = device_id

    def _take_voice_settings(self, vs):
        self.self_mute = vs.get("mute", self.self_mute)
        self.self_deaf = vs.get("deaf", self.self_deaf)
        inp = vs.get("input") or {}
        if inp.get("device_id"):
            self.input_device = inp["device_id"]
        if inp.get("available_devices"):
            self.input_devices = [{"id": d["id"], "name": d["name"]} for d in inp["available_devices"]]

    # ----- connection loop

    def _status(self, text):
        if text != self._last_status:
            self._last_status = text
            self.on_status(text)

    def _run(self):
        while True:
            try:
                self._session()
            except FileNotFoundError:
                self._status("Discord app: not running (your call will show from the widget only)")
            except RpcError as e:
                self._status(f"Discord app: {e}")
                if "secret" in str(e) or "authorize" in str(e).lower():
                    time.sleep(25)   # waiting on the user: don't spam popups
            except (OSError, ValueError) as e:
                self._status(f"Discord app: connection lost ({e})")
            finally:
                self.connected = False
                with self._lock:
                    self.channel, self.members = None, {}
                if self._pipe:
                    try:
                        self._pipe.close()
                    except OSError:
                        pass
                    self._pipe = None
                for slot in list(self._waiting.values()):
                    slot[0].set()
            time.sleep(5)

    def _open_pipe(self):
        for i in range(10):
            try:
                return open(rf"\\?\pipe\discord-ipc-{i}", "r+b", buffering=0)
            except FileNotFoundError:
                continue
        raise FileNotFoundError

    def _write(self, op, payload):
        data = json.dumps(payload).encode()
        with self._wlock:
            self._pipe.write(struct.pack("<II", op, len(data)) + data)

    def _available(self):
        """Bytes waiting in the pipe. Windows serialises I/O on a synchronous pipe handle, so a
        blocking read would stop every write (our commands) until Discord sent something. The
        reader therefore only reads once data is waiting."""
        import ctypes
        import msvcrt
        avail = ctypes.c_ulong(0)
        ok = ctypes.windll.kernel32.PeekNamedPipe(
            ctypes.c_void_p(msvcrt.get_osfhandle(self._pipe.fileno())), None, 0, None, ctypes.byref(avail), None)
        if not ok:
            raise OSError("pipe closed")
        return avail.value

    def _read(self):
        while self._available() < 8:
            time.sleep(0.01)
        head = self._read_exact(8)
        op, n = struct.unpack("<II", head)
        return op, json.loads(self._read_exact(n))

    def _read_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self._pipe.read(n - len(buf))
            if not chunk:
                raise OSError("pipe closed")
            buf += chunk
        return buf

    def _session(self):
        self._pipe = self._open_pipe()
        self._write(OP_HANDSHAKE, {"v": 1, "client_id": self.client_id})
        op, msg = self._read()
        if op == OP_CLOSE or msg.get("evt") != "READY":
            raise RpcError(f"handshake refused: {msg.get('message', msg)}")
        # From here a reader thread owns the pipe's read side; this thread sends commands.
        self._reader_dead = False
        threading.Thread(target=self._reader, daemon=True).start()

        token = self._get_token()
        auth = self._call("AUTHENTICATE", {"access_token": token["access_token"]})
        self.user = auth["user"]
        self.connected = True
        self._status(f"Discord app: connected as {self.user.get('global_name') or self.user['username']}")

        self._take_voice_settings(self._call("GET_VOICE_SETTINGS", {}))
        self._call("SUBSCRIBE", {}, evt="VOICE_SETTINGS_UPDATE")
        self._call("SUBSCRIBE", {}, evt="VOICE_CHANNEL_SELECT")
        self._load_channel(self._call("GET_SELECTED_VOICE_CHANNEL", {}), fresh_join=False)
        while self._pipe and not self._reader_dead:
            time.sleep(0.5)
        raise OSError("pipe closed")

    # ----- auth

    def _get_token(self):
        tok = None
        try:
            with open(TOKEN_FILE, encoding="utf-8") as fh:
                tok = json.load(fh)
        except (OSError, ValueError):
            pass
        if tok and tok.get("expires_at", 0) > time.time() + 3600:
            return tok
        secret = read_secret("DISCORD_CLIENT_SECRET")
        if not secret:
            raise RpcError(f"add the client secret to {SECRETS_FILE}")
        if tok and tok.get("refresh_token"):
            try:
                return self._token_request(secret, grant_type="refresh_token", refresh_token=tok["refresh_token"])
            except RpcError:
                pass   # refresh rejected: ask again
        self._status("Discord app: click Authorize in the Discord popup")
        try:
            code = self._call("AUTHORIZE", {"client_id": self.client_id, "scopes": SCOPES}, timeout=120)["code"]
        except RpcError as e:
            raise RpcError(f"authorize was not accepted ({e})")
        return self._token_request(secret, grant_type="authorization_code", code=code, redirect_uri=REDIRECT)

    def _token_request(self, secret, **fields):
        body = urllib.parse.urlencode(dict(client_id=self.client_id, client_secret=secret, **fields)).encode()
        req = urllib.request.Request("https://discord.com/api/oauth2/token", data=body, headers={
            "Content-Type": "application/x-www-form-urlencoded", "User-Agent": "DiscordDeck/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                tok = json.load(r)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:200]
            raise RpcError(f"token exchange failed: HTTP {e.code} {detail} (check the client secret "
                           f"and that {REDIRECT} is in OAuth2 -> Redirects)")
        tok["expires_at"] = time.time() + tok.get("expires_in", 0)
        os.makedirs(SECRETS_DIR, exist_ok=True)
        with open(TOKEN_FILE, "w", encoding="utf-8") as fh:
            json.dump(tok, fh)
        return tok

    # ----- commands

    def _call(self, cmd, args, evt=None, timeout=10):
        nonce = str(uuid.uuid4())
        slot = [threading.Event(), None]
        self._waiting[nonce] = slot
        msg = {"cmd": cmd, "args": args, "nonce": nonce}
        if evt:
            msg["evt"] = evt
        self._write(OP_FRAME, msg)
        if not slot[0].wait(timeout):
            self._waiting.pop(nonce, None)
            raise RpcError(f"{cmd} timed out")
        self._waiting.pop(nonce, None)
        resp = slot[1]
        if resp is None:
            raise OSError("pipe closed")
        if resp.get("evt") == "ERROR":
            raise RpcError(resp.get("data", {}).get("message", "error"))
        return resp.get("data") or {}

    def _send_async(self, cmd, args):
        if not (self.connected and self._pipe):
            return False
        try:
            self._write(OP_FRAME, {"cmd": cmd, "args": args, "nonce": str(uuid.uuid4())})
            return True
        except OSError:
            return False

    def _reader(self):
        try:
            while True:
                op, msg = self._read()
                if op == OP_CLOSE:
                    break
                nonce = msg.get("nonce")
                if nonce and nonce in self._waiting:
                    slot = self._waiting[nonce]
                    slot[1] = msg
                    slot[0].set()
                elif msg.get("cmd") == "DISPATCH":
                    try:
                        self._event(msg.get("evt"), msg.get("data") or {})
                    except Exception as e:   # never let one odd event kill the connection
                        self.on_status(f"Discord app: ignored {msg.get('evt')} ({e})")
        except (OSError, ValueError):
            pass
        finally:
            self._reader_dead = True
            for slot in list(self._waiting.values()):
                slot[0].set()

    # ----- voice state

    def _member(self, vs, joined):
        v = vs.get("voice_state", {})
        if not self._logged_keys:
            # Which flags does this Discord version send? (Go Live / camera support check)
            self._logged_keys = True
            print("Discord voice_state fields:", sorted(v.keys()), flush=True)
        return {"name": _display_name(vs),
                "muted": bool(v.get("self_mute") or v.get("mute") or v.get("suppress")),
                "deaf": bool(v.get("self_deaf") or v.get("deaf")),
                "server_muted": bool(v.get("mute")),
                "streaming": bool(v.get("self_stream")),
                "video": bool(v.get("self_video")),
                "joined": joined, "speaking": False}

    def _load_channel(self, ch, fresh_join):
        """ch = GET_SELECTED_VOICE_CHANNEL / GET_CHANNEL data, or None when not in a call."""
        old = self.channel["id"] if self.channel else None
        if old:
            for evt in ("VOICE_STATE_CREATE", "VOICE_STATE_UPDATE", "VOICE_STATE_DELETE",
                        "SPEAKING_START", "SPEAKING_STOP"):
                self._write(OP_FRAME, {"cmd": "UNSUBSCRIBE", "evt": evt, "args": {"channel_id": old},
                                       "nonce": str(uuid.uuid4())})
        if not ch or not ch.get("id"):
            with self._lock:
                self.channel, self.members = None, {}
            return
        now = time.time()
        me = self.user["id"] if self.user else None
        members = {}
        for vs in ch.get("voice_states", []):
            uid = vs["user"]["id"]
            # When we just joined, only our own join time is known; the others were already there.
            members[uid] = self._member(vs, now if (fresh_join and uid == me) else None)
        with self._lock:
            self.channel = {"id": ch["id"], "name": ch.get("name", "Voice"), "guild_id": ch.get("guild_id"),
                            "since": None}
            self.members = members
        for evt in ("VOICE_STATE_CREATE", "VOICE_STATE_UPDATE", "VOICE_STATE_DELETE",
                    "SPEAKING_START", "SPEAKING_STOP"):
            self._write(OP_FRAME, {"cmd": "SUBSCRIBE", "evt": evt, "args": {"channel_id": ch["id"]},
                                   "nonce": str(uuid.uuid4())})

    def _event(self, evt, data):
        if evt == "VOICE_SETTINGS_UPDATE":
            self._take_voice_settings(data)
        elif evt == "VOICE_CHANNEL_SELECT":
            cid = data.get("channel_id")
            if not cid:
                self._load_channel(None, False)
            else:
                # Fetch the channel from another thread: _call needs this reader thread free.
                threading.Thread(target=lambda: self._load_channel(
                    self._call("GET_CHANNEL", {"channel_id": cid}), fresh_join=True), daemon=True).start()
        elif evt in ("VOICE_STATE_CREATE", "VOICE_STATE_UPDATE"):
            uid = data["user"]["id"]
            with self._lock:
                prev = self.members.get(uid)
                joined = prev["joined"] if prev else (time.time() if evt == "VOICE_STATE_CREATE" else None)
                m = self._member(data, joined)
                if prev:
                    m["speaking"] = prev["speaking"]
                self.members[uid] = m
        elif evt == "VOICE_STATE_DELETE":
            with self._lock:
                self.members.pop(data["user"]["id"], None)
        elif evt in ("SPEAKING_START", "SPEAKING_STOP"):
            with self._lock:
                m = self.members.get(data.get("user_id"))
                if m:
                    m["speaking"] = evt == "SPEAKING_START"
