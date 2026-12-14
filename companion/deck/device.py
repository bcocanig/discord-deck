"""USB serial link to the Discord Deck ESP32 (see firmware/deck/deck.ino for the wire format).

Device runs one background thread that:
  - finds the board (CH340 / CP210x USB-serial chips), confirms it with a hello,
  - sends only the parts of each new frame that changed, RLE-compressed when smaller,
  - forwards raw touch events to `events`,
  - sends a heartbeat every 2 s and reconnects if the board goes quiet or is unplugged.
"""

import json
import os
import queue
import struct
import subprocess
import threading
import time
from pathlib import Path

import serial
from PIL import Image, ImageChops
from serial.tools import list_ports

MAGIC = 0xA5
W, H = 320, 240
KNOWN_USB = {(0x1A86, 0x7523), (0x1A86, 0x55D4), (0x1A86, 0x7522), (0x10C4, 0xEA60)}


FW_DIR = Path(__file__).resolve().parent.parent / "firmware"
ESPTOOL = Path(__file__).resolve().parent.parent / "tools" / "esptool.exe"
FLASH_RETRY_S = 600      # after a failed update, wait this long before trying again


def bundled_firmware():
    """(version, bin path, offset) of the firmware shipped with the app, or None."""
    try:
        info = json.loads((FW_DIR / "deck.json").read_text("utf-8"))
        path = FW_DIR / info.get("bin", "deck.bin")
        if path.exists() and ESPTOOL.exists():
            return int(info["version"]), path, info.get("offset", "0x10000")
    except (OSError, ValueError, KeyError):
        pass
    return None


# ---------------------------------------------------------------- encoding

def to_rgb565_be(img):
    """RGB image -> RGB565 big-endian bytes, using Pillow LUTs (no per-pixel Python)."""
    r, g, b = img.convert("RGB").split()
    hi = ImageChops.add(r.point(lambda v: v & 0xF8), g.point(lambda v: v >> 5))
    lo = ImageChops.add(g.point(lambda v: (v << 3) & 0xE0), b.point(lambda v: v >> 3))
    return Image.merge("LA", (hi, lo)).tobytes()


def rle_encode(data):
    """PackBits over 16-bit pixels. data = big-endian RGB565 bytes."""
    px = memoryview(data).cast("H")   # values are byte-swapped, which is fine for equality
    n = len(px)
    out = bytearray()
    i = 0
    while i < n:
        j = i + 1
        while j < n and j - i < 128 and px[j] == px[i]:
            j += 1
        if j - i >= 2:
            out.append(0x80 | (j - i - 1))
            out += data[2 * i:2 * i + 2]
            i = j
            continue
        j = i + 1
        while j < n and j - i < 128 and not (j + 1 < n and px[j] == px[j + 1]):
            j += 1
        out.append(j - i - 1)
        out += data[2 * i:2 * j]
        i = j
    return bytes(out)


def dirty_rects(prev, cur, band=16):
    """Rectangles (x, y, w, h) covering every pixel that differs, one per 16-row band, merged
    with the band above when that doesn't add much empty area."""
    if prev is None:
        return [(0, 0, W, H)]
    diff = ImageChops.difference(prev, cur)
    rects = []
    for y0 in range(0, H, band):
        box = diff.crop((0, y0, W, min(H, y0 + band))).getbbox()
        if not box:
            continue
        r = (box[0], y0 + box[1], box[2] - box[0], box[3] - box[1])
        if rects:
            px, py, pw, ph = rects[-1]
            if py + ph >= r[1] - 1:
                ux0, uy0 = min(px, r[0]), py
                ux1, uy1 = max(px + pw, r[0] + r[2]), r[1] + r[3]
                union = (ux1 - ux0) * (uy1 - uy0)
                if union <= 1.4 * (pw * ph + r[2] * r[3]):
                    rects[-1] = (ux0, uy0, ux1 - ux0, uy1 - uy0)
                    continue
        rects.append(r)
    return rects


def packet(kind, payload=b""):
    return struct.pack("<BBI", MAGIC, ord(kind), len(payload)) + payload + bytes([sum(payload) & 0xFF])


class Parser:
    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(MAGIC)
            if i < 0:
                self.buf.clear()
                break
            del self.buf[:i]
            if len(self.buf) < 6:
                break
            kind, n = self.buf[1], struct.unpack_from("<I", self.buf, 2)[0]
            if n > (12000 if kind == ord("P") else 256):   # 'P' = screenshot strip
                del self.buf[0]       # not a real header (boot noise): resync
                continue
            if len(self.buf) < 7 + n:
                break
            payload = bytes(self.buf[6:6 + n])
            if (sum(payload) & 0xFF) != self.buf[6 + n]:
                del self.buf[0]
                continue
            del self.buf[:7 + n]
            out.append((chr(kind), payload))
        return out


# ---------------------------------------------------------------- device

class Device:
    def __init__(self, baud=2000000, madctl=0x60, brightness=255, board_config=None):
        self.baud = baud
        self.madctl = madctl
        self.brightness = brightness
        self.events = queue.Queue()   # ("status", text) | ("touch", state, x, y, z)
        self.connected = False
        self.port = None
        self.stats = {"rects": 0, "bytes": 0, "errors": 0, "frames": 0, "last_ms": 0.0}
        self._lock = threading.Lock()
        self._pending = None
        self._full = True
        self._config_dirty = True
        self.fw_version = None
        self._flash_failed_at = 0.0
        self.updating = False
        self._last_flash = 0.0
        self.board_config = board_config          # callable -> dict, sent as 'C' (firmware v3+)
        self._sent_config = None
        self._config_checked = 0.0
        self.net = None                           # (wifi, rssi, http, age) from the board's hello
        self._net_said = None

    def start(self):
        threading.Thread(target=self._run, name="deck-device", daemon=True).start()
        return self

    def show(self, img):
        with self._lock:
            self._pending = img.copy()

    def set_brightness(self, value):
        """Backlight 0..255 (0 = screen asleep). Sent now, and again after any reconnect."""
        value = max(0, min(255, int(value)))
        if value != self.brightness:
            self.brightness = value
            self._config_dirty = True

    def set_madctl(self, value):
        self.madctl = value
        self._config_dirty = True
        self._full = True

    # ----- internals

    def _status(self, text):
        self.events.put(("status", text))

    def _run(self):
        announced_missing = False
        while True:
            ser = None
            try:
                ser = self._connect()
                if ser is None:
                    if not announced_missing and time.time() - self._last_flash > 30:
                        self._status("Device: board not on USB; waiting for it (checks every 2 s)")
                        announced_missing = True
                    time.sleep(2)
                    continue
                announced_missing = False
                self._serve(ser)
            except (serial.SerialException, OSError, TimeoutError) as e:
                self._status(f"Device: USB connection lost (board unplugged, reset, or loose cable); "
                             f"will reconnect when it's back [{e}]")
            finally:
                self.connected = False
                if ser is not None:
                    try:
                        ser.close()
                    except Exception:
                        pass
            time.sleep(1)

    def _connect(self):
        for p in list_ports.comports():
            if (p.vid, p.pid) not in KNOWN_USB:
                continue
            ser = serial.Serial()
            ser.port, ser.baudrate, ser.timeout, ser.write_timeout = p.device, self.baud, 0, 2
            ser.dtr = False   # don't hold the board in reset through the auto-reset circuit
            ser.rts = False
            try:
                ser.open()
            except serial.SerialException:
                continue      # busy (e.g. a firmware upload) or gone
            parser = Parser()
            for _ in range(10):   # the board may be rebooting: keep asking for ~4 s
                ser.write(packet("H"))
                deadline = time.time() + 0.4
                while time.time() < deadline:
                    for kind, payload in parser.feed(ser.read(4096)):
                        if kind == "H" and payload[:4] == b"DECK":
                            self.port = p.device
                            self._parser = parser
                            self.fw_version = payload[4]
                            if self._needs_update(payload[4]):
                                ser.close()
                                self._update(p.device, payload[4])
                                return None
                            self._status(f"Device: connected on {p.device} (firmware v{payload[4]})")
                            return ser
                    time.sleep(0.01)
            ser.close()
        return None

    def _needs_update(self, have):
        fw = bundled_firmware()
        return (fw is not None and have < fw[0]
                and time.time() - self._flash_failed_at > FLASH_RETRY_S)

    def _update(self, port, have):
        """Flash the bundled firmware over USB. The board reboots into it by itself."""
        version, path, offset = bundled_firmware()
        self.updating = True
        self._status(f"Device: updating firmware v{have} -> v{version} on {port} (about 15 s, don't unplug)")
        cmd = [str(ESPTOOL), "--chip", "esp32", "--port", port, "--baud", "921600",
               "--before", "default-reset", "--after", "hard-reset",
               "write-flash", offset, str(path)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            ok, tail = r.returncode == 0, (r.stdout + r.stderr).strip().splitlines()[-1:]
        except (OSError, subprocess.TimeoutExpired) as e:
            ok, tail = False, [str(e)]
        self.updating = False
        self._last_flash = time.time()
        if ok:
            self._status(f"Device: firmware v{version} installed; board is restarting")
        else:
            self._flash_failed_at = time.time()
            self._status(f"Device: firmware update failed, keeping v{have}; will try again in "
                         f"{FLASH_RETRY_S // 60} min [{' '.join(tail)}]")
        time.sleep(2)   # let it boot before the next hello

    WIFI_WORDS = {0: "not set up", 1: "joining", 2: "connected", 3: "can't join (wrong name/password, or out of range)"}

    def _report_net(self, wifi, rssi, http):
        said = (wifi, http if wifi == 2 else None)
        if said == self._net_said:
            return
        self._net_said = said
        text = f"Board Wi-Fi: {self.WIFI_WORDS.get(wifi, wifi)}"
        if wifi == 2:
            text += f" ({rssi} dBm)"
            if http == 200:
                text += ", Discord widget reachable"
            elif http:
                text += f", widget fetch failed (HTTP {http})"
        self._status(text)

    def _handle(self, kind, payload):
        if kind == "T" and len(payload) >= 7:
            state, x, y, z = struct.unpack_from("<BHHH", payload)
            self.events.put(("touch", state, x, y, z))
        elif kind == "H":
            self._last_heard = time.time()
            if len(payload) >= 15 and payload[:4] == b"DECK":
                wifi, rssi, http, age = struct.unpack_from("<BbhH", payload, 9)
                self.net = (wifi, rssi, http, age)
                self._report_net(wifi, rssi, http)
        elif kind == "F":                 # the board drew its own screen: resend everything
            self._full = True
        elif kind == "L":
            self._status("Board: " + payload.decode("utf-8", "replace"))
        elif kind == "K":
            self._acks.append(payload[0] if payload else 255)

    def _pump(self, ser):
        for kind, payload in self._parser.feed(ser.read(4096)):
            self._handle(kind, payload)

    def _wait_ack(self, ser, timeout=2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self._pump(ser)
            if self._acks:
                return self._acks.pop(0)
            time.sleep(0.001)
        raise TimeoutError("no ack from deck")

    def _serve(self, ser):
        self.connected = True
        self._acks = []
        self._last_heard = time.time()
        last_ping = 0
        prev = None
        self._full = True
        self._config_dirty = True
        while True:
            self._pump(ser)
            if self._config_dirty:
                self._config_dirty = False
                ser.write(packet("O", bytes([self.madctl])))
                ser.write(packet("B", bytes([self.brightness])))
                self._sent_config = None

            if self.board_config and (self.fw_version or 0) >= 3 and (
                    self._sent_config is None or time.time() - self._config_checked > 10):
                self._config_checked = time.time()   # re-read every 10 s: picks up an edited wifi.json
                cfg = self.board_config() or {}
                text = "".join(f"{k}={v}\n" for k, v in cfg.items() if v is not None)
                if text != self._sent_config:
                    ser.write(packet("C", text.encode("utf-8")[:1024]))
                    self._sent_config = text

            with self._lock:
                img, self._pending = self._pending, None
            if img is None and self._full and prev is not None:
                img = prev                    # board asked for a full frame: resend the last one
            if img is not None:
                if self._full:
                    prev, self._full = None, False
                t0 = time.perf_counter()
                for x, y, w, h in dirty_rects(prev, img):
                    raw = to_rgb565_be(img.crop((x, y, x + w, y + h)))
                    rle = rle_encode(raw)
                    enc, data = (1, rle) if len(rle) < len(raw) else (0, raw)
                    ser.write(packet("R", struct.pack("<HHHHB", x, y, w, h, enc) + data))
                    self.stats["rects"] += 1
                    self.stats["bytes"] += len(data)
                    if self._wait_ack(ser) != 0:
                        self.stats["errors"] += 1
                        self._full = True   # something got corrupted: redraw everything next time
                prev = img
                self.stats["frames"] += 1
                self.stats["last_ms"] = (time.perf_counter() - t0) * 1000

            now = time.time()
            if now - last_ping > 2:
                ser.write(packet("H"))
                last_ping = now
            if now - self._last_heard > 6:
                raise TimeoutError("deck stopped answering")
            time.sleep(0.004)
