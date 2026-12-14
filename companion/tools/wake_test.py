"""Check the board's "Turn PC on" packet without turning the PC off (deck app must be closed).

    py -I tools/wake_test.py

Asks the board (over USB) to send its Wake-on-LAN packet now, and listens for it on this PC's
UDP port 9. A magic packet that names this PC's MAC proves the board side works; whether the
PC then powers on is up to the BIOS and network card settings.
"""
import socket, sys, time
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parent.parent / "lib"), str(Path(__file__).resolve().parent.parent)]
import serial
from serial.tools import list_ports
from deck.device import KNOWN_USB, Parser, packet

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
sock.bind(("0.0.0.0", 9))
sock.settimeout(0.2)

port = next(p.device for p in list_ports.comports() if (p.vid, p.pid) in KNOWN_USB)
ser = serial.Serial()
ser.port, ser.baudrate, ser.timeout = port, 2000000, 0.05
ser.dtr = ser.rts = False
ser.open()
time.sleep(0.3)
ser.read(ser.in_waiting)
# Also a direct copy to this PC: tells "board can't send" apart from "router drops broadcasts".
me = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
me.connect(("10.255.255.255", 1))
my_ip = me.getsockname()[0]
me.close()
ser.write(packet("W", socket.inet_aton(my_ip)))

parser, answer, got = Parser(), None, []
t0 = time.time()
while time.time() - t0 < 4:
    for kind, payload in parser.feed(ser.read(ser.in_waiting or 1)):
        if kind == "W":
            answer = f"{payload[0] == 1} ({payload[1] if len(payload) > 1 else '?'} packets accepted)"
    try:
        data, src = sock.recvfrom(256)
        got.append((data, src))
    except socket.timeout:
        pass
ser.close()

print("board says sent:", answer)
print("this PC:", my_ip)
for data, src in got[:1]:
    ok = len(data) == 102 and data[:6] == b"\xff" * 6 and data[6:12] * 16 == data[6:]
    mac = ":".join(f"{b:02X}" for b in data[6:12])
    print(f"received {len(got)} packet(s) from {src[0]}; magic packet {'OK' if ok else 'BAD'} for {mac}")
if not got:
    print("nothing received on UDP 9 (Windows Firewall may block it; the board may still be fine)")
