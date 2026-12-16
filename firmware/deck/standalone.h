// The board's own Discord screen, shown while the PC app is away (PC off, asleep, app closed).
//
// The net task fetches the server widget over Wi-Fi and parses it into a Snap. loop() draws
// the screen in 16-row strips (no full-screen buffer, no flicker): every strip runs the whole
// scene with clipping, then goes to the panel in one SPI burst. The layout follows the PC's
// Discord page: voice channels left, ONLINE then OFFLINE right, rail with PC state and clock.
//
// Included from deck.ino after the display and Wi-Fi sections.

#include <ArduinoJson.h>
#include "assets.h"

static constexpr uint16_t rgb(uint8_t r, uint8_t g, uint8_t b) {
  return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3);
}
static constexpr uint16_t C_BG = rgb(10, 9, 7), C_AMBER = rgb(255, 176, 0), C_SOFT = rgb(201, 146, 24),
                          C_DIM = rgb(110, 81, 18), C_LINE = rgb(190, 132, 10), C_BAND = rgb(46, 35, 9),
                          C_RED = rgb(255, 52, 46), C_GREEN = rgb(52, 199, 89), C_YELLOW = rgb(255, 230, 40);

// ---------------------------------------------------------------- data

struct SMember { char name[40]; char game[40]; uint8_t status; int8_t chan; bool mute, deaf; };
struct SChan { char name[32]; int16_t pos; };
struct Snap { SMember m[40]; uint8_t nm; SChan c[12]; uint8_t nc; bool have; };

static Snap snapNet;                            // written by the net task
static portMUX_TYPE snapMux = portMUX_INITIALIZER_UNLOCKED;
static volatile uint32_t snapSeq = 0;
static volatile uint32_t lastOkMs = 0;
static volatile bool okOnce = false;

static void parseWidget(const String &body) {
  static Snap t;
  static char chanIds[12][24];
  memset(&t, 0, sizeof(t));
  JsonDocument filter;
  filter["channels"][0]["id"] = true;
  filter["channels"][0]["name"] = true;
  filter["channels"][0]["position"] = true;
  JsonObject fm = filter["members"].add<JsonObject>();
  for (const char *k : {"username", "status", "channel_id", "self_mute", "mute", "suppress", "self_deaf", "deaf"})
    fm[k] = true;
  fm["game"]["name"] = true;
  JsonDocument doc;
  if (deserializeJson(doc, body, DeserializationOption::Filter(filter))) return;

  for (JsonObject c : doc["channels"].as<JsonArray>()) {
    if (t.nc >= 12) break;
    strlcpy(chanIds[t.nc], c["id"] | "", sizeof(chanIds[0]));
    strlcpy(t.c[t.nc].name, c["name"] | "", sizeof(t.c[0].name));
    t.c[t.nc].pos = c["position"] | 0;
    t.nc++;
  }
  for (JsonObject m : doc["members"].as<JsonArray>()) {
    if (t.nm >= 40) break;
    SMember &s = t.m[t.nm++];
    strlcpy(s.name, m["username"] | "?", sizeof(s.name));
    strlcpy(s.game, m["game"]["name"] | "", sizeof(s.game));
    const char *st = m["status"] | "online";
    s.status = !strcmp(st, "idle") ? 1 : !strcmp(st, "dnd") ? 2 : 0;
    s.chan = -1;
    const char *cid = m["channel_id"] | "";
    for (int i = 0; cid[0] && i < t.nc; i++)
      if (!strcmp(cid, chanIds[i])) s.chan = i;
    s.mute = (m["self_mute"] | false) || (m["mute"] | false) || (m["suppress"] | false);
    s.deaf = (m["self_deaf"] | false) || (m["deaf"] | false);
  }
  t.have = true;
  portENTER_CRITICAL(&snapMux);
  memcpy(&snapNet, &t, sizeof(t));
  snapSeq++;
  portEXIT_CRITICAL(&snapMux);
  lastOkMs = millis();
  okOnce = true;
}

// ---------------------------------------------------------------- strip drawing

static const int SH = 16;                       // strip height; 240 / 16 = 15 strips
static uint16_t sbuf[SCR_W * SH];
static int sy0 = 0;                             // top row of the strip being drawn

static void sFill(int x, int y, int w, int h, uint16_t c) {
  int y0 = max(y, sy0), y1 = min(y + h, sy0 + SH), x0 = max(x, 0), x1 = min(x + w, (int)SCR_W);
  for (int yy = y0; yy < y1; yy++) {
    uint16_t *row = sbuf + (yy - sy0) * SCR_W;
    for (int xx = x0; xx < x1; xx++) row[xx] = c;
  }
}

static inline uint16_t blend(uint16_t bg, uint16_t fg, uint8_t a) {   // a = 0..15
  if (a == 0) return bg;
  if (a == 15) return fg;
  uint16_t r = (((fg >> 11) * a) + ((bg >> 11) * (15 - a))) / 15;
  uint16_t g = ((((fg >> 5) & 63) * a) + (((bg >> 5) & 63) * (15 - a))) / 15;
  uint16_t b = (((fg & 31) * a) + ((bg & 31) * (15 - a))) / 15;
  return (r << 11) | (g << 5) | b;
}

// A w x h 4-bit alpha bitmap at (x, y), clipped to the strip and to [xmin, xmax).
static void sAlpha(int x, int y, int w, int h, const uint8_t *bits, uint16_t fg, int xmin = 0, int xmax = SCR_W) {
  int r0 = max(y, sy0), r1 = min(y + h, sy0 + SH);
  xmin = max(xmin, 0); xmax = min(xmax, (int)SCR_W);
  for (int yy = r0; yy < r1; yy++) {
    uint16_t *row = sbuf + (yy - sy0) * SCR_W;
    int base = (yy - y) * w;
    for (int c = 0; c < w; c++) {
      int xx = x + c;
      if (xx < xmin || xx >= xmax) continue;
      int i = base + c;
      uint8_t a = (bits[i >> 1] >> ((i & 1) ? 0 : 4)) & 15;
      if (a) row[xx] = blend(row[xx], fg, a);
    }
  }
}

static uint32_t nextCp(const char *&p) {
  uint8_t c = (uint8_t)*p++;
  if (c < 0x80) return c;
  int n = c >= 0xF0 ? 3 : c >= 0xE0 ? 2 : 1;
  uint32_t cp = c & (0x3F >> n);
  while (n-- && ((uint8_t)*p & 0xC0) == 0x80) cp = (cp << 6) | ((uint8_t)*p++ & 0x3F);
  return cp;
}

static int glyphOf(uint32_t cp) {
  if (cp >= 32 && cp <= 126) return cp - 32;
  if (cp >= 160 && cp <= 255) return 95 + cp - 160;
  if (cp == 0x2026) return 191;
  return '?' - 32;
}

static int cpCount(const char *s) {
  int n = 0;
  for (; *s; s++) if (((uint8_t)*s & 0xC0) != 0x80) n++;
  return n;
}

// Width in pixels of s once fitted to maxw (an ellipsis replaces what doesn't fit).
static int textW(const char *s, const Font &f, int maxw = 9999) {
  int n = cpCount(s), maxc = max(0, maxw / f.adv);
  return min(n, maxc) * f.adv;
}

// Text with its left edge at x and its vertical middle at ymid (Pillow anchor "lm").
static void sText(int x, int ymid, const char *s, const Font &f, uint16_t fg, int maxw = 9999) {
  int y = ymid - f.h / 2;
  if (y + f.h <= sy0 || y >= sy0 + SH) return;
  int n = cpCount(s), maxc = max(0, maxw / f.adv);
  bool cut = n > maxc;
  int lim = cut ? maxc - 1 : n;
  const int gbytes = (f.adv * f.h + 1) / 2;
  const char *p = s;
  for (int i = 0; i < lim; i++, x += f.adv)
    sAlpha(x, y, f.adv, f.h, f.bits + glyphOf(nextCp(p)) * gbytes, fg);
  if (cut && maxc > 0) sAlpha(x, y, f.adv, f.h, f.bits + 191 * gbytes, fg);
}

static void sTextR(int xr, int ymid, const char *s, const Font &f, uint16_t fg, int maxw = 9999) {
  sText(xr - textW(s, f, maxw), ymid, s, f, fg, maxw);
}

static void sTextC(int cx, int ymid, const char *s, const Font &f, uint16_t fg) {
  sText(cx - textW(s, f) / 2, ymid, s, f, fg);
}

static void sIcon(int cx, int cy, const Icon &ic, uint16_t fg) {
  sAlpha(cx - ICON_PX / 2, cy - ICON_PX / 2, ICON_PX, ICON_PX, ic.bits, fg);
}

static void sDot(int x, int y, uint16_t c) {          // 7 x 7 disc, top-left at (x, y)
  static const uint8_t inset[7] = {2, 1, 0, 0, 0, 1, 2};
  for (int r = 0; r < 7; r++) sFill(x + inset[r], y + r, 7 - 2 * inset[r], 1, c);
}

static void sBand(int x0, int x1, int y, const char *left, const char *right) {
  sFill(x0, y, x1 - x0 + 1, 15, C_BAND);
  sFill(x0, y + 15, x1 - x0 + 1, 1, C_LINE);
  int rw = right ? textW(right, F_BAND) + 8 : 0;
  sText(x0 + 6, y + 8, left, F_BAND, C_AMBER, x1 - x0 - 10 - rw);
  if (right) sTextR(x1 - 5, y + 8, right, F_BAND, C_AMBER);
}

// ---------------------------------------------------------------- the scene

static const uint16_t STATUS_COL[3] = {C_GREEN, C_YELLOW, C_RED};
static const int RAIL = 26, SPLIT = 190;

// "Turn PC on" button along the bottom of the voice side (only once the PC sent its MAC).
// First tap arms it, a second tap within 4 s sends the Wake-on-LAN packet.
static const int WB_X0 = RAIL + 4, WB_X1 = SPLIT - 5, WB_Y0 = SCR_H - 30, WB_Y1 = SCR_H - 5;
static uint32_t wakeArmedUntil = 0, wakeSentAt = 0;
static bool wakeFailed = false;

static bool wakeButton() { return wolOk && tcalOk; }

static void drawWakeButton() {
  if (!wakeButton()) return;
  uint32_t now = millis();
  bool armed = (int32_t)(wakeArmedUntil - now) > 0;
  bool sent = wakeSentAt && now - wakeSentAt < 90000;
  const char *label = armed ? "TAP AGAIN TO WAKE" : sent ? (wakeFailed ? "NO WI-FI - TRY AGAIN" : "WAKING PC...") : "TURN PC ON";
  uint16_t fill = armed ? C_AMBER : C_BAND, ink = armed ? C_BG : C_AMBER;
  int w = WB_X1 - WB_X0 + 1, h = WB_Y1 - WB_Y0 + 1;
  sFill(WB_X0, WB_Y0, w, h, C_LINE);                   // 1 px border
  sFill(WB_X0 + 1, WB_Y0 + 1, w - 2, h - 2, fill);
  int tw = textW(label, F_BAND) + 17, tx = (WB_X0 + WB_X1) / 2 - tw / 2, cy = (WB_Y0 + WB_Y1) / 2 + 1;
  sIcon(tx + 6, cy, IC_POWER, ink);
  sText(tx + 17, cy, label, F_BAND, ink);
}

static void fmtAge(char *out, size_t n, uint32_t s) {
  if (s < 100) snprintf(out, n, "%us", (unsigned)s);
  else if (s < 6000) snprintf(out, n, "%um", (unsigned)(s / 60));
  else snprintf(out, n, "%uh", (unsigned)min<uint32_t>(s / 3600, 99));
}

static void drawRail() {
  sFill(0, 0, RAIL - 1, SCR_H, C_BAND);
  sFill(RAIL - 1, 0, 1, SCR_H, C_LINE);
  int cx = (RAIL - 1) / 2;
  sIcon(cx, 14, IC_DEVICE_DESKTOP_OFF, C_SOFT);
  sTextC(cx, 31, "PC", F_TAG, C_SOFT);
  sTextC(cx, 42, "OFF", F_TAG, C_SOFT);

  // Wi-Fi and data age: green = fresh, amber = getting old, red = no Wi-Fi.
  bool wifiUp = WiFi.status() == WL_CONNECTED;
  uint32_t age = okOnce ? (millis() - lastOkMs) / 1000 : 0;
  uint16_t c = !wifiUp ? C_RED : (okOnce && age < 90) ? C_GREEN : C_AMBER;
  sIcon(cx, 150, wifiUp ? IC_WIFI : IC_WIFI_OFF, c);
  char buf[8] = "--";
  if (okOnce) fmtAge(buf, sizeof(buf), age);
  sTextC(cx, 166, buf, F_TAG, C_SOFT);

  struct tm t;
  if (getLocalTime(&t, 0)) {
    char hh[3], mm[3];
    snprintf(hh, 3, "%02d", t.tm_hour);
    snprintf(mm, 3, "%02d", t.tm_min);
    sTextC(cx, SCR_H - 28 + 9, hh, F_TAG, C_SOFT);
    sTextC(cx, SCR_H - 28 + 21, mm, F_TAG, C_SOFT);
  }
}

static void drawVoice(const Snap &s) {
  const int x0 = RAIL, x1 = SPLIT - 1, tx0 = x0 + 5, tx1 = x1 - 4, bottom = wakeButton() ? WB_Y0 - 3 : SCR_H;
  // Channels that have people, in Discord's order.
  int order[12], no = 0;
  for (int i = 0; i < s.nc; i++) {
    bool used = false;
    for (int j = 0; j < s.nm && !used; j++) used = s.m[j].chan == i;
    if (used) order[no++] = i;
  }
  for (int a = 1; a < no; a++)
    for (int b = a; b > 0 && s.c[order[b]].pos < s.c[order[b - 1]].pos; b--) { int t = order[b]; order[b] = order[b - 1]; order[b - 1] = t; }

  if (!no) {
    sBand(x0, x1, 0, "VOICE", nullptr);
    const char *msg = s.have ? "NOBODY IN VOICE"
                    : !cfgSsid.length() ? "NO WI-FI SET UP"
                    : WiFi.status() != WL_CONNECTED ? "JOINING WI-FI..." : "LOADING...";
    sTextC((x0 + x1) / 2, bottom / 2 + 8, msg, F_BAND, C_SOFT);
    return;
  }
  int total = 0, needed = 0;
  for (int k = 0; k < no; k++) {
    needed += 18;
    for (int j = 0; j < s.nm; j++)
      if (s.m[j].chan == order[k]) { total++; needed += s.m[j].game[0] ? 27 : 17; }
  }
  int pad = max(0, min(6, (bottom - needed) / max(1, total)));
  int y = 0, shown = 0;
  for (int k = 0; k < no; k++) {
    if (y + 16 + 17 > bottom) break;
    int count = 0;
    for (int j = 0; j < s.nm; j++) count += s.m[j].chan == order[k];
    char label[48], num[6];
    strlcpy(label, s.c[order[k]].name, sizeof(label));
    for (char *p = label; *p; p++) if (*p >= 'a' && *p <= 'z') *p -= 32;
    snprintf(num, sizeof(num), "%d", count);
    sBand(x0, x1, y, label, num);
    y += 18;
    for (int j = 0; j < s.nm; j++) {
      const SMember &m = s.m[j];
      if (m.chan != order[k]) continue;
      bool two = m.game[0];
      int rowH = (two ? 27 : 17) + pad;
      if (y + rowH > bottom - (shown + 1 < total ? 12 : 0)) break;
      int ry = y + pad / 2;
      int iy = two ? ry + 21 : ry + 8, ix = tx1;
      if (m.deaf) { sIcon(ix - 7, iy, IC_HEADPHONES_OFF, C_SOFT); ix -= 15; }
      if (m.mute) { sIcon(ix - 7, iy, IC_MICROPHONE_OFF, C_SOFT); ix -= 15; }
      uint16_t col = STATUS_COL[m.status];
      sDot(tx0, ry + 5, col);
      int nx = tx0 + 10;
      sText(nx, ry + 8, m.name, F_NAME, col, (two ? tx1 : ix) - nx - 3);
      if (two) sText(nx, iy, m.game, F_SUB, C_SOFT, ix - nx - 3);
      y += rowH;
      shown++;
    }
  }
  if (total > shown) {
    char more[16];
    snprintf(more, sizeof(more), "+%d more", total - shown);
    sText(tx0, min(y + 5, bottom - 6), more, F_SUB, C_SOFT);
  }
}

static void drawMembers(const Snap &s) {
  const int x0 = SPLIT + 1, x1 = SCR_W - 1, tx0 = x0 + 5, nx = tx0 + 10, bottom = SCR_H;
  char num[8];
  snprintf(num, sizeof(num), "%d", s.nm);
  sBand(x0, x1, 0, "ONLINE", s.have ? num : nullptr);
  int y = 17, shown = 0;

  // Offline = known members not in the widget.
  const char *offline[40];
  static char names[1024];
  int noff = 0;
  strlcpy(names, cfgMembers.c_str(), sizeof(names));
  for (char *p = names; s.have && *p && noff < 40;) {
    char *e = strchr(p, '\x1f');
    if (e) *e = 0;
    bool on = false;
    for (int j = 0; j < s.nm && !on; j++) on = !strcmp(s.m[j].name, p);
    if (!on && *p) offline[noff++] = p;
    if (!e) break;
    p = e + 1;
  }
  int reserve = noff ? 16 + 14 : 0;

  for (int j = 0; j < s.nm; j++) {
    const SMember &m = s.m[j];
    bool voice = m.chan >= 0;
    const char *act = voice ? nullptr : m.game[0] ? m.game : m.status == 1 ? "Idle" : m.status == 2 ? "Do not disturb" : nullptr;
    int rowH = act ? 25 : 16;
    if (y + rowH > bottom - reserve - (shown + 1 < s.nm ? 12 : 0)) break;
    uint16_t col = STATUS_COL[m.status];
    if (voice) sIcon(tx0 + 3, y + 8, IC_VOLUME, col);
    else sDot(tx0, y + 5, col);
    bool owner = cfgOwner.length() && cfgOwner == m.name;
    int nw = textW(m.name, F_BAND, x1 - nx - 3 - (owner ? 13 : 0));
    sText(nx, y + 8, m.name, F_BAND, col, x1 - nx - 3 - (owner ? 13 : 0));
    if (owner) sIcon(nx + nw + 7, y + 8, IC_CROWN, C_SOFT);
    if (act) sText(nx, y + 19, act, F_SUB, C_SOFT, x1 - nx - 3);
    y += rowH;
    shown++;
  }
  if (s.nm > shown) {
    char more[16];
    snprintf(more, sizeof(more), "+%d more", s.nm - shown);
    sText(tx0, y + 6, more, F_SUB, C_SOFT);
    y += 13;
  }
  if (!noff) return;
  y += 3;
  sFill(x0, y, x1 - x0 + 1, 1, C_DIM);
  snprintf(num, sizeof(num), "%d", noff);
  sText(tx0, y + 8, "OFFLINE", F_BAND, C_SOFT);
  sTextR(x1 - 5, y + 8, num, F_BAND, C_SOFT);
  y += 17;
  int fit = max(0, (bottom - y) / 14);
  if (fit < 2 && noff > fit) return;
  int show = noff <= fit ? noff : max(0, fit - 1);
  for (int i = 0; i < show; i++, y += 14) sText(tx0, y + 7, offline[i], F_SUB, C_DIM, x1 - tx0 - 3);
  if (show < noff) {
    char more[16];
    snprintf(more, sizeof(more), "+%d more", noff - show);
    sText(tx0, y + 7, more, F_SUB, C_DIM);
  }
}

static void drawScene(const Snap &s) {
  drawRail();
  sFill(SPLIT, 0, 1, SCR_H, C_LINE);
  drawVoice(s);
  drawMembers(s);
  drawWakeButton();
}

// toSerial: send the rows to the PC as 'P' packets (y u16 + 320 pixels) instead of the panel,
// so the PC can save a screenshot of the PC-off screen ('D' request, for checking).
static void renderStandalone(const Snap &s, bool toSerial = false) {
  for (sy0 = 0; sy0 < (int)SCR_H; sy0 += SH) {
    for (int i = 0; i < SCR_W * SH; i++) sbuf[i] = C_BG;
    drawScene(s);
    for (int i = 0; i < SCR_W * SH; i++) sbuf[i] = (sbuf[i] >> 8) | (sbuf[i] << 8);   // panel wants big-endian
    if (toSerial) {                          // one 'P' per row: a dropped byte costs one row
      static uint8_t pkt[2 + SCR_W * 2];
      for (int r = 0; r < SH; r++) {
        int y = sy0 + r;
        pkt[0] = uint8_t(y); pkt[1] = uint8_t(y >> 8);
        memcpy(pkt + 2, sbuf + r * SCR_W, SCR_W * 2);
        sendMsg('P', pkt, sizeof(pkt));
      }
      continue;
    }
    beginPixels(0, sy0, SCR_W, SH);
    SPI.writeBytes((const uint8_t *)sbuf, sizeof(sbuf));
    endPixels();
  }
}

static void standaloneDump() {
  static Snap s;
  portENTER_CRITICAL(&snapMux);
  memcpy(&s, &snapNet, sizeof(s));
  portEXIT_CRITICAL(&snapMux);
  renderStandalone(s, true);
}

// ---------------------------------------------------------------- mode + brightness

static bool standaloneShown = false;
static uint32_t lastStandDraw = 0, drawnSeq = 0;
static uint8_t pcBright = 255;                 // the PC's last non-zero brightness

// Nobody is usually around while the PC is off, so the screen rests at 5% and only lights up for
// a minute when the PC goes away, or for 15 minutes after a tap.
static const uint8_t SOLO_DIM = 13;                          // 5% of 255
static const uint32_t SOLO_START_MS = 60UL * 1000, SOLO_TAP_MS = 15UL * 60 * 1000;
static bool soloLit = false;
static uint32_t soloLitAt = 0, soloLitFor = 0;

static void soloLight(uint32_t ms) {           // 0 = dim now
  soloLit = ms > 0;
  soloLitAt = millis();
  soloLitFor = ms;
  setBacklight(soloLit ? pcBright : min<uint8_t>(pcBright, SOLO_DIM));
  const char *msg = soloLit ? "solo: screen lit" : "solo: screen dimmed";
  sendMsg('L', (const uint8_t *)msg, strlen(msg));
}

// Called from loop(): draws the PC-off screen when the app is away and Wi-Fi is set up.
static void standaloneTick() {
  if (linkUp || !cfgSsid.length()) return;
  if (soloLit && millis() - soloLitAt >= soloLitFor) soloLight(0);
  static bool wasArmed = false;
  bool armed = (int32_t)(wakeArmedUntil - millis()) > 0;
  bool due = !standaloneShown || snapSeq != drawnSeq || millis() - lastStandDraw > 5000 || armed != wasArmed;
  wasArmed = armed;
  if (!due) return;
  static Snap s;
  portENTER_CRITICAL(&snapMux);
  memcpy(&s, &snapNet, sizeof(s));
  drawnSeq = snapSeq;
  portEXIT_CRITICAL(&snapMux);
  renderStandalone(s);
  lastStandDraw = millis();
  standaloneShown = true;
}

// A finger landed while the PC-off screen is up (raw XPT2046 reading).
static void standaloneTap(uint16_t rx, uint16_t ry) {
  if (!cfgSsid.length()) return;
  bool wasLit = soloLit;
  soloLight(SOLO_TAP_MS);
  standaloneShown = false;                     // redraw now
  if (!wasLit || !wakeButton()) return;        // the tap that lights the screen does nothing else
  float sx = tcal[0] * rx + tcal[1] * ry + tcal[2], sy = tcal[3] * rx + tcal[4] * ry + tcal[5];
  bool onButton = sx >= WB_X0 - 6 && sx <= WB_X1 + 6 && sy >= WB_Y0 - 10;
  if (!onButton) { wakeArmedUntil = 0; return; }
  if ((int32_t)(wakeArmedUntil - millis()) > 0) {
    wakeArmedUntil = 0;
    wakeFailed = !sendWake();
    wakeSentAt = millis() | 1;
  } else {
    wakeArmedUntil = millis() + 4000;
    wakeSentAt = 0;
  }
}
