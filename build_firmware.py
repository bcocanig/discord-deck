"""Build the deck firmware and stage it for the companion app's auto-update.

    py -I build_firmware.py

Compiles firmware/deck with arduino-cli, then copies the app image to
companion/firmware/deck.bin and writes deck.json with the FW_VERSION from deck.ino.
The running app notices the newer version the next time the board says hello and
flashes it over USB by itself. Bump FW_VERSION in deck.ino for every release.
"""
import json, os, re, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# arduino-cli and its data folder (see docs/BUILD.md); override with the DECK_TOOLS environment variable
TOOLS = Path(os.environ.get("DECK_TOOLS", Path.home() / "DiscordDeckTools"))
BUILD = TOOLS / "build" / "deck"
SKETCH = ROOT / "firmware" / "deck"
OUT = ROOT / "companion" / "firmware"

version = int(re.search(r"FW_VERSION\s*=\s*(\d+)", (SKETCH / "deck.ino").read_text("utf-8")).group(1))
cmd = [str(TOOLS / "bin" / "arduino-cli.exe"), "compile", "--config-file", str(TOOLS / "arduino-cli.yaml"),
       "--fqbn", "esp32:esp32:esp32", "--build-path", str(BUILD), str(SKETCH)]
subprocess.run([sys.executable, "-I", str(ROOT / "firmware" / "gen_assets.py")], check=True)
print("Building firmware v%d ..." % version)
if subprocess.run(cmd).returncode:
    sys.exit("Build failed; nothing staged.")
OUT.mkdir(parents=True, exist_ok=True)
shutil.copyfile(BUILD / "deck.ino.bin", OUT / "deck.bin")
(OUT / "deck.json").write_text(json.dumps({"version": version, "bin": "deck.bin", "offset": "0x10000"}, indent=2))
print("Staged firmware v%d in %s" % (version, OUT))
