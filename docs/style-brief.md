# Discord Deck: visual style brief

## What it is
A small 2.8" touch screen that sits next to my PC monitor. It has two screens, and I switch between them with a button on the screen:

1. **Discord screen**: shows who in my Discord server is online, who's in a voice channel, how long each call has run, and what people are playing.
2. **Controls screen**: a Stream Deck-style grid of 12 touch buttons that control my PC: audio output, Discord mute and deafen, media keys, soundboard hotkeys.

The current design is plain dark flat UI and looks boring. I want 3 or 4 distinct, good-looking style directions to choose from.

## Hard constraints (please respect these)
- **Canvas: exactly 320 × 240 px, landscape.** Design at 1:1, or at 3× (960 × 720) with everything scaled exactly 3×.
- **Physical size is tiny:** 2.8" diagonal, about 57 × 43 mm. Text under 10 px won't be readable, and 12 px or more is better.
- **Cheap TN LCD panel:** dark greys and subtle tones wash out, especially viewed at an angle. Use strong contrast, and don't rely on fine detail or thin 1 px lines for anything important.
- **16-bit colour (RGB565):** smooth gradients across large areas band. Flat colours, small gradients and solid shapes work best.
- **Resistive touch, pressed with a fingertip:** buttons should be at least about 70 × 55 px, with clear spacing.
- **Rendering:** each frame is drawn as a still image in Python (Pillow) and sent to the screen. Anything you can draw as a static image works: shapes, rounded corners, glows, textures, icons. No animation is needed, though a "pressed" state for buttons is.
- **Fonts:** must be free, open-licence fonts (Google Fonts or similar), because they get bundled with the app.
- **Icons:** one consistent icon set, ideally a free one (Tabler, Phosphor, Lucide or Material Symbols).

## Layout (keep the content and structure; change the look freely)
**Top bar (about 36 px tall), on both screens:**
- Screen title on the left ("Discord" or "Controls")
- A large switch button on the right that goes to the other screen. It's the most-pressed control, so make it obvious.
- An optional small clock

**Discord screen, below the top bar:**
- Left column, about 186 px, **"In voice"**:
  - Each voice channel shows its name and call duration (e.g. "General · 1:02:05").
  - Under it, one row per person in the channel: a small avatar circle or initial, the name, the game they're playing in smaller muted text, and status icons on the right for **muted mic**, **deafened** and **LIVE** (streaming).
- Right column, about 130 px, **"Online (9)"**:
  - Each person has a status indicator: **online** (green), **idle** (yellow) or **do not disturb** (red).
  - Each row shows the name and, underneath, the activity ("Playing Helldivers 2", "Idle" and so on).
  - When the list doesn't fit, it ends with "+4 more".
- An empty state for when nobody is in voice.

**Controls screen, below the top bar: a 4 × 3 button grid.** Each button has an icon and a short label:

| Row | Buttons |
|---|---|
| 1 | Headset · Speakers · Mute · Deafen |
| 2 | Vol − · Vol + · Play/Pause · Next |
| 3 | Sound 1 · Sound 2 · Voice FX · Audio Setup |

Each button needs these states drawn:
- **Normal**
- **Pressed** (finger down)
- **Active/on**: the selected output (Headset or Speakers), or Voice FX switched on
- **Danger-active**: Mute or Deafen switched on. It must be impossible to miss, for example red with a slashed icon.

The buttons fall into four categories, and a style may colour-code them: audio output, Discord, media, and soundboard/effects.

## Sample data to use in the mockups
- **Voice, General, 1:02:05:**
  - Ryker: playing Helldivers 2, streaming (LIVE)
  - Nova: muted
  - Pixel: muted and deafened
  - Sable: playing Helldivers 2
- **Voice, Squad Up, 9:00:**
  - Moss: playing Deep Rock Galactic
  - Juno
- **Online:**
  - Ryker: online, Helldivers 2
  - Sable: online, Helldivers 2
  - Nova: online
  - Pixel: idle
  - Moss: online, Deep Rock Galactic
  - Juno: do not disturb, Listening to Spotify
  - Vex: online, Elden Ring
  - Kai: idle
  - Wren: online
- **Controls:**
  - Headset active
  - Mute on (danger-active)
  - Voice FX on
  - Sound 1 shown pressed

## Please deliver, for each style direction
1. A name and a one-line mood ("synthwave arcade", "frosted glass" and so on).
2. **Two mockup images**, Discord screen and Controls screen, at 320 × 240 or exactly 960 × 720.
3. **A spec I can implement from:**
   - Colour palette as hex codes, each with its role: background, surface, text, muted text, accent, the four button-category colours, the status colours (online, idle, do not disturb, LIVE, muted)
   - Fonts: family, weight and pixel size for the title, names, small text and button labels
   - Corner radius, spacing and border/glow details
   - What changes between normal, pressed, active and danger-active buttons
   - Avatar style: circle, rounded square, initials or other
   - Icon set

Make the directions genuinely different from each other. Some ideas to push against: neon arcade, physical keycaps, sci-fi HUD, bold colour-block, retro handheld console. Avoid generic flat dark Discord grey, because that's what I'm replacing.
