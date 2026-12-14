# Building and flashing the firmware

You flash the board by hand once. After that, the PC app updates it automatically whenever
`companion/firmware/deck.json` has a newer version than the board.

## 1. USB driver

Plug the ESP32 in. If no new COM port appears in Device Manager, install the driver for its
USB chip: **CH340** (WCH) or **CP2102** (Silicon Labs), whichever is printed on the small chip
next to the USB socket.

## 2. Toolchain (arduino-cli)

Everything goes in one folder, `%USERPROFILE%\DiscordDeckTools` by default (set the
`DECK_TOOLS` environment variable to use another one).

1. Download **arduino-cli** for Windows from <https://arduino.github.io/arduino-cli/latest/installation/>
   and put `arduino-cli.exe` in `%USERPROFILE%\DiscordDeckTools\bin`.
2. Create `%USERPROFILE%\DiscordDeckTools\arduino-cli.yaml` (replace `YOU` with your user name):

   ```yaml
   board_manager:
     additional_urls:
       - https://espressif.github.io/arduino-esp32/package_esp32_index.json
   directories:
     data: C:/Users/YOU/DiscordDeckTools/arduino15
     downloads: C:/Users/YOU/DiscordDeckTools/staging
     user: C:/Users/YOU/DiscordDeckTools/sketchbook
   ```

3. Install the ESP32 core and the one library the firmware uses:

   ```powershell
   cd $env:USERPROFILE\DiscordDeckTools
   .\bin\arduino-cli.exe --config-file arduino-cli.yaml core update-index
   .\bin\arduino-cli.exe --config-file arduino-cli.yaml core install esp32:esp32
   .\bin\arduino-cli.exe --config-file arduino-cli.yaml lib install ArduinoJson@7.4.3
   ```

   Tested with esp32 core 4.0.0 and ArduinoJson 7.4.3.

4. The asset generator (`firmware/gen_assets.py`) needs Pillow from `companion/lib`, so do step 1
   of [SETUP.md](SETUP.md) first.

## 3. First flash

From the repo folder, with the board plugged in (replace `COM3` with your board's port):

```powershell
py -I firmware\gen_assets.py
$t = "$env:USERPROFILE\DiscordDeckTools"
& "$t\bin\arduino-cli.exe" --config-file "$t\arduino-cli.yaml" compile --upload -p COM3 --fqbn esp32:esp32:esp32 firmware\deck
```

This writes the bootloader, partition table and app. If the upload can't connect, hold the
board's **BOOT** button while it says "Connecting...".

Want to test the wiring first? Flash `firmware\hwtest` the same way.

## 4. Updates after that

1. Change the firmware, and bump `FW_VERSION` in `firmware/deck/deck.ino`.
2. Run:

   ```powershell
   py -I build_firmware.py
   ```

   It regenerates `assets.h`, compiles, and copies the app image to `companion/firmware/deck.bin`
   with the new version in `deck.json`.
3. Restart the PC app (or replug the board). It sees the board's older version and flashes the
   new one over USB in about 7 seconds. Your settings on the board (Wi-Fi, touch calibration)
   are kept.

The automatic flash uses `companion/tools/esptool.exe`. Download the Windows build from
<https://github.com/espressif/esptool/releases> (the `esptool-...-windows-amd64.zip` asset) and
put `esptool.exe` there. Without it the app still runs, it just can't update the board.

## Notes

- The app image is close to the default partition's 1.3 MB limit (about 88%). Big additions to
  the PC-off screen (more fonts) may need the "Huge APP" partition scheme, which also means
  doing the first flash again.
- The board's screenshot tool (`companion/tools/deck_screenshot.py`) and the Wake-on-LAN test
  (`companion/tools/wake_test.py`) talk to the board directly, so close the PC app first.
