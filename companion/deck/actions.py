"""Button actions, done for real:

  output switch  -> Windows default playback device (deck.winaudio), all roles
  volume slider  -> master volume of the current default device
  mute / deafen  -> the Discord app over its local connection (deck.rpc), when connected
  media          -> Windows media keys (play/pause, next)
  hotkey         -> a key combination sent to whatever listens for it (your soundboard app)
  launch         -> starts each program in the list (skips ones already running)

The state is also refreshed from Windows and Discord (sync_*), so changes made elsewhere
(taskbar volume, Discord's own mute button) show on the deck.
"""

import ctypes
import os
import subprocess
import time

try:
    from . import winaudio
except Exception:          # not on Windows / audio stack unavailable: fall back to simulation
    winaudio = None

# Set by the app to a deck.rpc.LocalDiscord. When it's connected, Mute and Deafen go to the
# real Discord app, and Discord's reply (VOICE_SETTINGS_UPDATE) becomes the shown state.
discord = None


class State:
    def __init__(self):
        self.values = {"output": "headset", "muted": False, "deafened": False,
                       "voicefx": False, "volume": 50}

    def as_dict(self):
        return dict(self.values)


# ----------------------------------------------------------------- syncing real state

def sync_from_discord(state):
    """Copy Discord's real mute/deafen into the state. Returns True if anything changed."""
    if not (discord and discord.connected):
        return False
    v = state.values
    muted = bool(discord.self_mute or discord.self_deaf)
    deaf = bool(discord.self_deaf)
    changed = (v["muted"], v["deafened"]) != (muted, deaf)
    v["muted"], v["deafened"] = muted, deaf
    # Current Discord mic, as one of the mic button's inputs (by name match).
    if mic_inputs:
        name = next((d["name"] for d in discord.input_devices if d["id"] == discord.input_device), "")
        hit = next((i for i in mic_inputs if i["match"].lower() in name.lower()), None)
        label, icon = (hit["label"], hit.get("icon", "microphone-2")) if hit else ("Other mic", "microphone-2")
        if (v.get("mic_label"), v.get("mic_icon")) != (label, icon):
            v["mic_label"], v["mic_icon"] = label, icon
            changed = True
    return changed


mic_inputs = []   # set by the app from the mic button's config


def cycle_mic(inputs):
    """Switch Discord's input to the next configured mic that Discord can see."""
    if not (discord and discord.connected):
        return "Mic switch needs the Discord app connection"
    devs = discord.input_devices
    found = []
    for i in inputs:
        d = next((d for d in devs if d["id"] != "default" and i["match"].lower() in d["name"].lower()), None)
        if d:
            found.append((i, d))
    if not found:
        return "Mic switch: none of the configured mics are available"
    cur = next((k for k, (_, d) in enumerate(found) if d["id"] == discord.input_device), -1)
    i, d = found[(cur + 1) % len(found)]
    discord.set_input(d["id"])
    missing = [x["label"] for x in inputs if x not in [f[0] for f in found]]
    extra = f" ({', '.join(missing)} not installed/connected)" if missing else ""
    return f"Discord mic -> {d['name']}{extra}"


def sync_from_windows(devices, state):
    """Copy the real default output and volume into the state. Returns True if changed."""
    if not winaudio:
        return False
    try:
        default = winaudio.default_output()
        volume = winaudio.get_volume()
    except OSError:
        return False
    v = state.values
    out = v["output"]
    if default:
        for d in devices:
            if d.get("match", "").lower() in default["name"].lower() and d.get("match"):
                out = d["id"]
                break
        else:
            out = "other"
    changed = (v["output"], v["volume"]) != (out, volume)
    v["output"], v["volume"] = out, volume
    return changed


# ----------------------------------------------------------------- output and volume

def toggle_output(devices, state):
    ids = [d["id"] for d in devices]
    cur = state.values.get("output")
    nxt = devices[(ids.index(cur) + 1) % len(ids)] if cur in ids else devices[0]
    if not winaudio:
        state.values["output"] = nxt["id"]
        return f"Output -> {nxt['label']} (simulated)"
    try:
        target = winaudio.find_output(nxt.get("match", nxt["label"]))
        if not target:
            return f"Output: no active device matching {nxt.get('match')!r} (unplugged?)"
        winaudio.set_default_output(target["id"])
        state.values["output"] = nxt["id"]
        state.values["volume"] = winaudio.get_volume()
        return f"Output -> {target['name']}"
    except OSError as e:
        return f"Output switch failed: {e}"


def set_slider(slider_id, value, state):
    state.values[slider_id] = value
    if slider_id == "volume" and winaudio:
        try:
            winaudio.set_volume(value)
        except OSError as e:
            return f"Volume failed: {e}"
    return f"{slider_id.capitalize()} -> {value}%"


# ----------------------------------------------------------------- keys

user32 = ctypes.windll.user32 if os.name == "nt" else None
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x1, 0x2
MEDIA_KEYS = {"play_pause": 0xB3, "next_track": 0xB0, "prev_track": 0xB1, "stop": 0xB2}
NAMED_KEYS = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B,
              "space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B,
              "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
              "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
              "num0": 0x60, "num1": 0x61, "num2": 0x62, "num3": 0x63, "num4": 0x64,
              "num5": 0x65, "num6": 0x66, "num7": 0x67, "num8": 0x68, "num9": 0x69}
NAMED_KEYS.update({f"f{i}": 0x6F + i for i in range(1, 25)})
EXTENDED = {0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x26, 0x28, 0x25, 0x27, 0x5B}


def _vk(name):
    name = name.strip().lower()
    if name in NAMED_KEYS:
        return NAMED_KEYS[name]
    if len(name) == 1 and name.isalnum():
        return ord(name.upper())
    raise ValueError(f"unknown key {name!r}")


def _key(vk, up=False):
    flags = (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED or vk in MEDIA_KEYS.values() else 0) | (KEYEVENTF_KEYUP if up else 0)
    user32.keybd_event(vk, 0, flags, 0)


def send_hotkey(combo):
    vks = [_vk(k) for k in combo.split("+")]
    for vk in vks:
        _key(vk)
        time.sleep(0.01)
    time.sleep(0.03)            # some apps poll their hotkeys: hold the combo briefly
    for vk in reversed(vks):
        _key(vk, up=True)
        time.sleep(0.01)


# ----------------------------------------------------------------- launch

def _running_exes():
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True,
                             creationflags=0x08000000, timeout=5).stdout
        return {line.split(",")[0].strip('"').lower() for line in out.splitlines() if line}
    except (OSError, subprocess.SubprocessError):
        return set()


def launch(programs):
    running = _running_exes()
    started, skipped, missing = [], [], []
    for prog in programs:
        path = os.path.expandvars(prog["path"] if isinstance(prog, dict) else prog)
        args = prog.get("args", []) if isinstance(prog, dict) else []
        exe = os.path.basename(path).lower()
        if exe in running:
            skipped.append(exe)
            continue
        if not os.path.exists(path):
            missing.append(exe)
            continue
        subprocess.Popen([path, *args], cwd=os.path.dirname(path) or None,
                         creationflags=0x00000008 | 0x00000200)   # detached, own process group
        started.append(exe)
    parts = []
    if started:
        parts.append("started " + ", ".join(started))
    if skipped:
        parts.append("already running: " + ", ".join(skipped))
    if missing:
        parts.append("not found: " + ", ".join(missing))
    return "; ".join(parts) or "nothing to launch"


# ----------------------------------------------------------------- dispatch

def perform(button, state):
    a = button.get("action", {})
    v = state.values
    kind = a.get("type")
    if kind == "discord":
        if a["do"] == "toggle_mute":
            v["muted"] = not v["muted"]
            if not v["muted"]:
                v["deafened"] = False   # Discord un-deafens when you unmute
            if discord and discord.connected:
                if not v["muted"]:
                    discord.set_deaf(False)
                discord.set_mute(v["muted"])
                return f"Discord mute {'on' if v['muted'] else 'off'}"
            return f"Discord mute {'on' if v['muted'] else 'off'} (simulated: Discord app not connected)"
        if a["do"] == "toggle_deafen":
            v["deafened"] = not v["deafened"]
            v["muted"] = v["deafened"] or v["muted"]
            if discord and discord.connected:
                discord.set_deaf(v["deafened"])
                return f"Discord deafen {'on' if v['deafened'] else 'off'}"
            return f"Discord deafen {'on' if v['deafened'] else 'off'} (simulated: Discord app not connected)"
        if a["do"] == "cycle_mic":
            msg = cycle_mic(a.get("inputs", []))
            sync_from_discord(state)
            return msg
    if kind == "media":
        vk = MEDIA_KEYS.get(a["key"])
        if not vk:
            return f"Unknown media key {a['key']!r}"
        if user32:
            _key(vk)
            _key(vk, up=True)
        return f"Media: {a['key'].replace('_', ' ')}"
    if kind == "hotkey":
        if a.get("toggles"):
            v[a["toggles"]] = not v.get(a["toggles"], False)
        if user32:
            try:
                send_hotkey(a["keys"])
            except ValueError as e:
                return f"Hotkey {a['keys']!r}: {e}"
        return f"Hotkey {a['keys']} sent"
    if kind == "launch":
        progs = a.get("programs") or []
        return launch(progs) if progs else "Audio Setup: no programs configured yet (config/buttons.json)"
    return f"Unknown action {kind!r}"
