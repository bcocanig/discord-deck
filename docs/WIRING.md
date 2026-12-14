# Wiring

Fourteen female-to-female jumpers, one for each pin on the display's header. No splitting and
no soldering. The touch controller gets its own three pins, so nothing is shared.

Unplug the USB cable while you wire.

## Pin by pin

Display pins are numbered from the end marked VCC. On the ESP32, the pins are labelled on the
board (D5, D18 and so on); "3V3" and "GND" are the power pins.

| # | Display pin | ESP32 pin | What it does |
|---|---|---|---|
| 1 | VCC | **3V3** | Power for the display (3.3 V) |
| 2 | GND | **GND** | Ground |
| 3 | CS | **D5** | Chip select: "this message is for the screen" |
| 4 | RESET | **D17** | Resets the screen at start-up |
| 5 | DC | **D16** | Data or command: says whether the bytes are pixels or instructions |
| 6 | SDI (MOSI) | **D23** | Data from the ESP32 to the screen |
| 7 | SCK | **D18** | Clock for the screen's data line |
| 8 | LED | **D22** | Backlight; the ESP32 dims it with PWM |
| 9 | SDO (MISO) | **D19** | Data back from the screen (used to read its ID) |
| 10 | T_CLK | **D25** | Touch clock |
| 11 | T_CS | **D21** | Touch chip select |
| 12 | T_DIN | **D26** | Data to the touch chip |
| 13 | T_DO | **D27** | Touch readings back to the ESP32 |
| 14 | T_IRQ | **D4** | Goes low while the screen is being pressed |

The display's SD-card pins (if your board has a second, 4-pin header) are not used.

## Check it

1. Plug the ESP32 into the PC.
2. Flash `firmware/hwtest` (see [BUILD.md](BUILD.md)) if you want to test the screen on its own:
   it prints the panel ID to the serial monitor (115200 baud) and draws colour bands. Its touch
   readout still expects the older shared wiring below, so check touch with the real firmware.
3. Or flash the real firmware straight away and start the PC app. When the board connects, the
   app log says `touch: own pins D25/D26/D27 (probe own N, ...)`. A number between 40 and 4050
   means the touch chip answered.

## Older wiring (shared SPI)

Earlier builds ran the touch chip on the screen's SCK/MOSI/MISO lines (T_CLK to D18, T_DIN to D23,
T_DO to D19) using split jumpers. The firmware detects this at boot and still works, but the
pin-per-pin wiring above is easier and is what the firmware expects first.

## Mounting

Both boards have mounting holes in their corners. The case holds the display on four posts
behind the glass and the ESP32 on four posts on the back lid, pins facing the screen, so the
jumpers run straight across the gap between them. Leave the jumpers on the display's header
pointing backwards; they need about 15 mm plus room to bend.
