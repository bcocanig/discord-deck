"""Save what the board's own PC-off screen looks like, as a PNG (deck app must be closed).

    py -I tools/deck_screenshot.py out.png

The board sends one 'P' packet per row; the USB link toward the PC drops the odd byte, so
this asks for a few dumps and keeps every row that arrived intact.
"""
import struct, sys, time
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parent.parent / "lib"), str(Path(__file__).resolve().parent.parent)]
import serial
from serial.tools import list_ports
from PIL import Image
from deck.device import KNOWN_USB, Parser, packet

port = next(p.device for p in list_ports.comports() if (p.vid, p.pid) in KNOWN_USB)
ser = serial.Serial()
ser.port, ser.baudrate, ser.timeout = port, 2000000, 0.05
ser.dtr = ser.rts = False                     # don't reset the board
ser.open()
ser.set_buffer_size(rx_size=1 << 20, tx_size=4096)
time.sleep(0.3)
ser.read(ser.in_waiting)
img, rows = Image.new("RGB", (320, 240)), {}
for attempt in range(8):
    parser = Parser()
    ser.write(packet("D"))
    t0 = time.time()
    while time.time() - t0 < 2.5:
        for kind, payload in parser.feed(ser.read(ser.in_waiting or 1)):
            if kind == "P" and len(payload) == 642:
                rows[struct.unpack_from("<H", payload)[0]] = payload[2:]
    if len(rows) >= 240:
        break
ser.close()
for y, px in rows.items():
    for x in range(320):
        v = (px[2 * x] << 8) | px[2 * x + 1]
        r, g, b = (v >> 11) << 3, ((v >> 5) & 63) << 2, (v & 31) << 3
        img.putpixel((x, y), (r | r >> 5, g | g >> 6, b | b >> 5))
img.save(sys.argv[1] if len(sys.argv) > 1 else "deck_screen.png")
print(f"rows {len(rows)}/240 from {port} after {attempt + 1} dump(s)")
