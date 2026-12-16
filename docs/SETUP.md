# Setting up the PC app

The app is `companion/virtual_screen.py`. It opens a window showing exactly what the deck shows,
mirrors it to the board when the board is plugged in, and turns taps on the board into clicks.
It also runs with no board at all, which is handy for trying it out.

Secrets never go in the repo folder. They live in `%USERPROFILE%\.discorddeck\`.

## 1. Python and packages

Install Python 3.11 or newer from python.org (tick "Add to PATH"; the `py` launcher is used
below). Then, from the repo folder:

```powershell
py -m pip install --target companion\lib -r companion\requirements.txt
```

The packages go into `companion\lib`, which the app adds to its own path, so they don't touch
any other Python setup.

Try it with made-up data:

```powershell
py companion\virtual_screen.py --mock --no-device
```

Keys in the window: Tab switches pages, D / B / E show demo, busy and empty data, S saves a
screenshot, +/- zoom, K calibrates touch, F flips the panel 180 degrees, L goes back to live data.

## 2. Discord: the server widget

This gives the online list, voice channels and games.

1. In Discord, open **Server Settings → Widget** (near the bottom of the list) and turn on
   **Enable Server Widget**. You need the Manage Server permission.
2. Copy the **Server ID** shown on that page.
3. Copy `companion\config\members.example.json` to `companion\config\members.json` and put the
   Server ID in `guild_id`.
4. Optional: list everyone's display names in `members`, and the owner's in `owner`. The widget
   only reports people who are online, so this list is how the deck shows who's offline. New
   names are added automatically as people come online.

The widget hides member IDs and doesn't say who is invisible, and it never reports speaking.
That's what the next step adds for your own call.

## 3. Discord: your own call (local RPC)

This gives speaking rings, your mute and deafen state, and makes the Mute and Deafen buttons work.

1. Go to <https://discord.com/developers/applications> and create a **New Application**
   (any name, for example "Discord Deck").
2. Under **OAuth2**, add the redirect `http://localhost` and save.
3. Copy the **Client ID** into `client_id` in `members.json`.
4. Click **Reset Secret**, copy the client secret, and create
   `%USERPROFILE%\.discorddeck\secrets.env` containing one line:

   ```
   DISCORD_CLIENT_SECRET=paste-it-here
   ```

5. Start the app with Discord running. Discord shows an **Authorize** popup once; accept it.
   The token is saved next to the secret and refreshed automatically.

## 4. Spotify (optional)

The Spotify page works without any setup for what's playing and the play, pause, skip and seek
buttons (it reads Windows' media controls). Playlists, Up next and switching devices need the
Web API:

1. Go to <https://developer.spotify.com/dashboard>, create an app, tick **Web API**, and add the
   redirect URI `http://127.0.0.1:47614/callback`.
2. Copy `companion\config\spotify.example.json` to `spotify.json` and put the app's Client ID in it.
   No client secret is needed.
3. Open the Spotify page on the deck and tap the login prompt. Your browser opens once to approve;
   the token is saved in `%USERPROFILE%\.discorddeck\spotify_token.json`. Spotify Premium is needed
   for playback control through the Web API.

## 5. Buttons and audio

`companion\config\buttons.json` sets what the Controls page does:

- `output.devices`: the two audio outputs the output button switches between. `match` is part of
  the device's name as Windows shows it in Sound settings (for example "Headset" or your
  speaker model).
- `controls`: each button's label, icon (a [Tabler icon](https://tabler.io/icons) name) and
  action: `discord` (toggle_mute, toggle_deafen), `media` keys, `hotkey`, or `launch` a program.

`companion\config\deck.json` has the general settings: brightness, `sleep_after_minutes`
(the screen turns off when you're idle or the PC is locked), voice-join alerts, and `wake_mac`.

## 6. Touch calibration

The first time a board connects, the app asks for a 5-tap calibration: tap each crosshair on the
real screen. Redo it any time with K in the window, or Settings → Calibrate on the deck
(tap the status block at the bottom of the left rail to open Settings). If the picture is upside
down, press F.

## 7. PC-off screen (Wi-Fi)

Create `%USERPROFILE%\.discorddeck\wifi.json`:

```json
{ "ssid": "YourNetwork", "password": "your-wifi-password" }
```

The app sends it to the board, which stores it in its own flash and joins the network (2.4 GHz
only; the network name is case-sensitive). The log shows `Board Wi-Fi: ...` lines. From then on,
when the PC app stops (PC off, asleep, or app closed), the board shows the voice channels and
online list itself after about 6 seconds, updated every 30 seconds. To save the backlight it dims
to 5% after a minute; a tap lights it up for 15 minutes.

The board must stay powered when the PC is off. Plug it into a USB charger, a powered hub, or a
USB port that stays live in standby (many motherboards have a BIOS setting for this).

## 8. Turn PC on (Wake-on-LAN)

The PC-off screen shows a **TURN PC ON** button. Tap it twice within 4 seconds to send a magic
packet to the PC (if the screen is dimmed, the first tap only lights it up). For it to work:

- The PC must be on a **wired** network connection.
- In the BIOS: turn **ErP** off and turn on **Wake on LAN** (sometimes called "Power on by PCIe").
- In Windows, Device Manager → your Ethernet adapter → Properties:
  - **Advanced**: "Wake on Magic Packet" enabled.
  - **Power Management**: "Allow this device to wake the computer" ticked.
- Fast Startup can stop wake from a full shutdown on some boards. If it doesn't wake, turn
  Fast Startup off (Control Panel → Power Options → Choose what the power buttons do).

`wake_mac` in `deck.json` is `"auto"` by default, which uses the wired adapter's MAC address.
You can also set a MAC address explicitly (`"AA:BB:CC:DD:EE:FF"`), or `"off"` to hide the button.
To check the board can reach the PC, close the app and run `py -I companion\tools\wake_test.py`.

## 9. Start with Windows

Right-click `Install Autostart.ps1` → Run with PowerShell. It adds a Startup shortcut that runs
the app minimized to the tray, with no console window. `Remove Autostart.ps1` undoes it.
Logs go to `companion\state\deck.log`.
