// Discord Deck firmware.
//
// The PC renders every pixel. This firmware only:
//   - draws rectangles of RGB565 pixels it receives over USB serial (raw or RLE),
//   - reports touches (raw XPT2046 readings; the PC applies calibration),
//   - answers heartbeats, sets orientation and backlight.
//
// Wire format, both directions:
//   0xA5, type (1 byte), length (u32 LE), payload (length bytes), sum8 of payload
//
// PC -> ESP32
//   'H'  hello / heartbeat (empty)          -> replies 'H': "DECK", fw u8, width u16, height u16
//   'R'  rect: x,y,w,h (u16 LE), enc u8 (0 raw, 1 RLE), pixels (RGB565 big-endian)
//                                           -> replies 'K': status u8 (0 ok, 1 bad sum, 2 bad size, 3 timeout)
//   'O'  orientation: MADCTL byte
//   'B'  backlight: 0..255
//   'D'  send a screenshot of the PC-off screen as 'P' packets (debug)
//   'C'  config: UTF-8 "key=value" lines (ssid, pass, guild, tz, members, owner). Saved in flash (NVS) only
//        when changed; a new ssid/pass makes the board rejoin Wi-Fi.
// With Wi-Fi set up, the board shows its own Discord screen (standalone.h) whenever the PC
// app has been silent for 6 s, and hands the screen back as soon as the app talks again.
// Hello reply from v3 adds: wifi u8 (0 not set, 1 joining, 2 connected, 3 failed),
//   rssi i8, last widget HTTP code i16, seconds since that fetch u16 (0xFFFF = never).
// ESP32 -> PC
//   'P'  screenshot strip of the PC-off screen, in answer to 'D' (row y u16, 320 RGB565 BE pixels)
//   'F'  please send a full frame (the board drew its own screen while the PC was away)
//   'L'  log line (UTF-8 text) for the PC app's log, e.g. why a widget fetch failed
//   'T'  touch: state u8 (1 down, 2 move, 0 up), x u16, y u16, z u16 (raw 0..4095)
//
// RLE (PackBits on 16-bit pixels): control byte c;
//   c & 0x80 -> next pixel repeated (c & 0x7F) + 1 times
//   else     -> (c + 1) literal pixels follow

#include <SPI.h>

#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <WiFiUdp.h>
#include <driver/gpio.h>

static const uint8_t FW_VERSION = 17;

// Wiring: all on the board's bottom row (see progress doc).
static const int PIN_SCK = 18, PIN_MISO = 19, PIN_MOSI = 23;
static const int PIN_CS = 5, PIN_DC = 16, PIN_RST = 17, PIN_BL = 22;
static const int PIN_TCS = 21, PIN_TIRQ = 4;
// Touch on its own pins (one jumper per display pin, no splitting). Boards still wired the old
// way (touch sharing the screen's SCK/MOSI/MISO) are detected at boot and keep working.
static const int PIN_TCLK = 25, PIN_TDIN = 26, PIN_TDO = 27;

static const uint16_t SCR_W = 320, SCR_H = 240;
static const uint32_t BAUD = 2000000;
static const uint8_t MAGIC = 0xA5;

SPISettings lcdSet(40000000, MSBFIRST, SPI_MODE0);
SPISettings touchSet(2000000, MSBFIRST, SPI_MODE0);
SPIClass touchSpi(HSPI);
static SPIClass *tbus = &SPI;               // set in touchStart()
static char touchReport[96] = "";
static uint32_t touchReportAt = 0;           // sent a few seconds after the PC connects


static uint8_t madctl = 0x60;        // landscape (MV | MX), RGB order: BGR swapped red/blue
static uint8_t brightness = 255;
static bool linkUp = false;
static uint32_t lastRx = 0;

// Colours (RGB565) for the boot screen, matching the PC's amber HUD theme.
static const uint16_t COL_BG = 0x0840, COL_BAND = 0x2901, COL_AMBER = 0xFD80, COL_DIM = 0x6A82;

// ---------------------------------------------------------------- Wi-Fi + settings

Preferences prefs;
static String cfgSsid, cfgPass, cfgTz;
static String cfgMembers, cfgOwner;        // known member names (\x1f-separated), server owner
static String cfgTouch, cfgWol, cfgPcIp;   // touch calibration (6 numbers), PC's MAC and last IP for Wake-on-LAN
static float tcal[6];                       // raw touch -> screen pixels (same fit as the PC's)
static bool tcalOk = false;
static uint8_t wolMac[6];
static bool wolOk = false;

static void parseTouch() {
  tcalOk = sscanf(cfgTouch.c_str(), "%f,%f,%f,%f,%f,%f", &tcal[0], &tcal[1], &tcal[2], &tcal[3], &tcal[4], &tcal[5]) == 6;
}

static void parseWol() {
  unsigned b[6];
  wolOk = sscanf(cfgWol.c_str(), "%x:%x:%x:%x:%x:%x", &b[0], &b[1], &b[2], &b[3], &b[4], &b[5]) == 6;
  for (int i = 0; i < 6; i++) wolMac[i] = b[i];
}

// Wake-on-LAN: the magic packet (6 x FF, then the MAC 16 times) as a broadcast on the LAN.
// Sent to the all-ones and the subnet broadcast, ports 9 and 7, three times over.
static uint8_t wakeSentOk = 0;              // packets the stack accepted, last time (for the debug reply)
static bool sendWake(IPAddress extra = IPAddress()) {
  wakeSentOk = 0;
  if (!wolOk || WiFi.status() != WL_CONNECTED) return false;
  uint8_t pkt[102];
  memset(pkt, 0xFF, 6);
  for (int i = 0; i < 16; i++) memcpy(pkt + 6 + i * 6, wolMac, 6);
  IPAddress ip = WiFi.localIP(), mask = WiFi.subnetMask(), bc;
  for (int i = 0; i < 4; i++) bc[i] = ip[i] | ~mask[i];
  // Plus a direct copy to the PC's last address: reaches it while the router still remembers it.
  IPAddress last;
  if (extra == IPAddress() && last.fromString(cfgPcIp)) extra = last;
  WiFiUDP udp;
  for (int rep = 0; rep < 3; rep++)
    for (IPAddress to : {IPAddress(255, 255, 255, 255), bc, extra})
      for (uint16_t port : {9, 7}) {
        if (to == IPAddress()) continue;
        if (udp.beginPacket(to, port) && udp.write(pkt, sizeof(pkt)) == sizeof(pkt) && udp.endPacket()) wakeSentOk++;
        delay(5);
      }
  return wakeSentOk > 0;
}
static void parseWidget(const String &body);   // standalone.h
static char cfgGuild[24] = "";              // read by the network task
static volatile int16_t lastHttp = 0;
static volatile uint32_t lastFetchMs = 0;
static volatile bool fetchedOnce = false;
static char netNote[160] = "";              // written by the net task, sent by loop()
static volatile uint32_t netNoteSeq = 0;

static void setNote(const char *fmt, ...) {
  char tmp[160];
  va_list ap; va_start(ap, fmt); vsnprintf(tmp, sizeof(tmp), fmt, ap); va_end(ap);
  if (strcmp(tmp, netNote) == 0) return;
  strcpy(netNote, tmp);
  netNoteSeq++;
}

static void wifiStart() {
  WiFi.disconnect(true);
  if (!cfgSsid.length()) return;
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.setTxPower(WIFI_POWER_8_5dBm);   // full power dips the 3.3 V rail on these boards -> lost packets
  WiFi.begin(cfgSsid.c_str(), cfgPass.c_str());
  WiFi.setTxPower(WIFI_POWER_8_5dBm);
}

static void timeStart() {
  if (cfgTz.length()) configTzTime(cfgTz.c_str(), "pool.ntp.org", "time.nist.gov");
}

static uint8_t wifiState() {
  if (!cfgSsid.length()) return 0;
  wl_status_t st = WiFi.status();
  if (st == WL_CONNECTED) return 2;
  if (st == WL_NO_SSID_AVAIL || st == WL_CONNECT_FAILED) return 3;
  return 1;
}

static void loadSettings() {
  prefs.begin("deck", true);
  cfgSsid = prefs.getString("ssid", "");
  cfgPass = prefs.getString("pass", "");
  cfgTz = prefs.getString("tz", "");
  cfgMembers = prefs.getString("members", "");
  cfgOwner = prefs.getString("owner", "");
  cfgTouch = prefs.getString("touch", "");
  cfgWol = prefs.getString("wol", "");
  cfgPcIp = prefs.getString("pcip", "");
  madctl = prefs.getUChar("madctl", madctl);
  prefs.getString("guild", cfgGuild, sizeof(cfgGuild));
  prefs.end();
  parseTouch();
  parseWol();
}

// One "key=value" line from a 'C' packet. Returns true if it changed something.
static bool setKey(const String &k, const String &v, bool &wifiChanged) {
  String *dst = nullptr;
  if (k == "ssid") dst = &cfgSsid;
  else if (k == "pass") dst = &cfgPass;
  else if (k == "tz") dst = &cfgTz;
  else if (k == "members") dst = &cfgMembers;
  else if (k == "owner") dst = &cfgOwner;
  else if (k == "touch") dst = &cfgTouch;
  else if (k == "wol") dst = &cfgWol;
  else if (k == "pcip") dst = &cfgPcIp;
  if (dst) {
    if (*dst == v) return false;
    *dst = v;
    if (k == "ssid" || k == "pass") wifiChanged = true;
    if (k == "touch") parseTouch();
    if (k == "wol") parseWol();
  } else if (k == "guild") {
    if (v == cfgGuild || v.length() >= sizeof(cfgGuild)) return false;
    strncpy(cfgGuild, v.c_str(), sizeof(cfgGuild) - 1);
  } else {
    return false;
  }
  prefs.begin("deck", false);
  prefs.putString(k.c_str(), v);
  prefs.end();
  return true;
}

static void applyConfig(const char *txt) {
  bool wifiChanged = false, tzChanged = false;
  String all(txt);
  int start = 0;
  while (start < (int)all.length()) {
    int nl = all.indexOf('\n', start);
    if (nl < 0) nl = all.length();
    String line = all.substring(start, nl);
    start = nl + 1;
    int eq = line.indexOf('=');
    if (eq <= 0) continue;
    String k = line.substring(0, eq), v = line.substring(eq + 1);
    if (setKey(k, v, wifiChanged) && k == "tz") tzChanged = true;
  }
  if (wifiChanged) wifiStart();
  if (tzChanged) timeStart();
}

static int tcpTry(IPAddress ip, uint16_t port) {
  NetworkClient c;
  uint32_t t0 = millis();
  bool ok = c.connect(ip, port, 5000);
  c.stop();
  return ok ? int(millis() - t0) : -1;
}

// Diagnostic (not called normally): which destinations answer at all (ms, -1 = no answer in 5 s).
static void netCheck() {
  IPAddress d, g = WiFi.gatewayIP();
  WiFi.hostByName("discord.com", d);
  setNote("net: me %s gw %s dns %s mask %s", WiFi.localIP().toString().c_str(), g.toString().c_str(),
          WiFi.dnsIP().toString().c_str(), WiFi.subnetMask().toString().c_str());
  vTaskDelay(pdMS_TO_TICKS(400));
  int a = tcpTry(g, 80), b = tcpTry(IPAddress(1, 1, 1, 1), 443), c = tcpTry(IPAddress(8, 8, 8, 8), 53);
  int e = tcpTry(d, 443), f = tcpTry(d, 80);
  setNote("net: tcp router:80 %d, 1.1.1.1:443 %d, 8.8.8.8:53 %d, discord:443 %d, discord:80 %d", a, b, c, e, f);
  vTaskDelay(pdMS_TO_TICKS(400));
}

// Runs on the other CPU core so HTTPS never stalls drawing or touch.
static void netTask(void *) {
  for (;;) {

    if (WiFi.status() == WL_CONNECTED && cfgGuild[0]) {
      int code = -1;
      IPAddress ip;
      if (!WiFi.hostByName("discord.com", ip)) {
        setNote("widget: DNS lookup of discord.com failed (dns %s)", WiFi.dnsIP().toString().c_str());
      } else {
        WiFiClientSecure tls;
        tls.setInsecure();                  // public, read-only data; nothing secret is sent
        tls.setHandshakeTimeout(30);
        HTTPClient http;
        http.setConnectTimeout(15000);
        http.setTimeout(15000);
        http.setUserAgent("DiscordDeck/1.0");
        String url = String("https://discord.com/api/guilds/") + cfgGuild + "/widget.json";
        uint32_t t0 = millis();
        if (http.begin(tls, url)) {
          code = http.GET();
          if (code == 200) {
            parseWidget(http.getString());
            setNote("widget: OK");
          } else {
            char err[64] = "";
            tls.lastError(err, sizeof(err));
            setNote("widget: HTTP %d (%s) after %u ms, tls '%s', heap %u", code, http.errorToString(code).c_str(),
                    unsigned(millis() - t0), err, ESP.getFreeHeap());
          }
          http.end();
        }
      }
      lastHttp = code;
      lastFetchMs = millis();
      fetchedOnce = true;
      vTaskDelay(pdMS_TO_TICKS(code == 200 ? 30000 : 10000));   // retry sooner after a failure
    } else {
      vTaskDelay(pdMS_TO_TICKS(1000));
    }
  }
}

// ---------------------------------------------------------------- display

static void dcCmd(uint8_t c) {
  digitalWrite(PIN_DC, LOW);
  SPI.transfer(c);
  digitalWrite(PIN_DC, HIGH);
}

static void lcdCommand(uint8_t c, const uint8_t *d, size_t n) {
  SPI.beginTransaction(lcdSet);
  digitalWrite(PIN_CS, LOW);
  dcCmd(c);
  if (n) SPI.writeBytes(d, n);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
}

static void setWindow(uint16_t x, uint16_t y, uint16_t w, uint16_t h) {
  uint16_t x1 = x + w - 1, y1 = y + h - 1;
  uint8_t c[4] = {uint8_t(x >> 8), uint8_t(x), uint8_t(x1 >> 8), uint8_t(x1)};
  uint8_t r[4] = {uint8_t(y >> 8), uint8_t(y), uint8_t(y1 >> 8), uint8_t(y1)};
  lcdCommand(0x2A, c, 4);
  lcdCommand(0x2B, r, 4);
}

static void beginPixels(uint16_t x, uint16_t y, uint16_t w, uint16_t h) {
  setWindow(x, y, w, h);
  SPI.beginTransaction(lcdSet);
  digitalWrite(PIN_CS, LOW);
  dcCmd(0x2C);
}

static void endPixels() {
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
}

static void fillRect(uint16_t x, uint16_t y, uint16_t w, uint16_t h, uint16_t color) {
  static uint8_t buf[128];
  for (int i = 0; i < 128; i += 2) { buf[i] = color >> 8; buf[i + 1] = color & 0xFF; }
  beginPixels(x, y, w, h);
  uint32_t bytes = uint32_t(w) * h * 2;
  while (bytes) {
    uint32_t n = bytes > sizeof(buf) ? sizeof(buf) : bytes;
    SPI.writeBytes(buf, n);
    bytes -= n;
  }
  endPixels();
}

static void lcdInit() {
  digitalWrite(PIN_RST, LOW);  delay(20);
  digitalWrite(PIN_RST, HIGH); delay(150);
  lcdCommand(0x01, nullptr, 0); delay(150);   // software reset
  lcdCommand(0x11, nullptr, 0); delay(120);   // sleep out
  uint8_t colmod = 0x55;
  lcdCommand(0x3A, &colmod, 1);               // 16-bit colour
  lcdCommand(0x36, &madctl, 1);
  lcdCommand(0x29, nullptr, 0); delay(20);    // display on
}

static void setBacklight(uint8_t v) { ledcWrite(PIN_BL, v); }

static void bootScreen() {
  fillRect(0, 0, SCR_W, SCR_H, COL_BG);
  fillRect(0, 0, 25, SCR_H, COL_BAND);
  fillRect(25, 0, 1, SCR_H, COL_AMBER);
  // "Waiting for PC" (no Wi-Fi set up, so no screen of its own): a dim bar with an amber block, centred in the content area.
  fillRect(93, 117, 160, 6, COL_DIM);
  fillRect(93, 117, 40, 6, COL_AMBER);
}

#include "standalone.h"

// ---------------------------------------------------------------- serial protocol

static void sendMsg(uint8_t type, const uint8_t *payload, uint32_t n) {
  uint8_t head[6] = {MAGIC, type, uint8_t(n), uint8_t(n >> 8), uint8_t(n >> 16), uint8_t(n >> 24)};
  uint8_t sum = 0;
  for (uint32_t i = 0; i < n; i++) sum += payload[i];
  Serial.write(head, 6);
  if (n) Serial.write(payload, n);
  Serial.write(&sum, 1);
}

static bool readExact(uint8_t *buf, size_t n, uint32_t timeoutMs) {
  size_t got = 0;
  uint32_t t0 = millis();
  while (got < n) {
    int a = Serial.available();
    if (a > 0) {
      size_t want = n - got;
      if ((size_t)a < want) want = a;
      got += Serial.read(buf + got, want);
      t0 = millis();
    } else if (millis() - t0 > timeoutMs) {
      return false;
    }
  }
  return true;
}

static uint16_t rd16(const uint8_t *p) { return p[0] | (p[1] << 8); }

// Rect decoding state, kept across serial chunks.
static uint8_t outBuf[2048];
static size_t outN = 0;
static uint32_t pixelsLeft = 0;

static inline void flushOut() {
  if (outN) { SPI.writeBytes(outBuf, outN); outN = 0; }
}

static inline void emitPixel(uint8_t hi, uint8_t lo) {
  if (!pixelsLeft) return;               // ignore overflow from a bad stream
  outBuf[outN++] = hi;
  outBuf[outN++] = lo;
  pixelsLeft--;
  if (outN == sizeof(outBuf)) flushOut();
}

static void handleRect(uint32_t len) {
  uint8_t head[9];
  uint8_t status = 0;
  if (len < 9 || !readExact(head, 9, 200)) { status = 3; sendMsg('K', &status, 1); return; }
  uint8_t sum = 0;
  for (int i = 0; i < 9; i++) sum += head[i];
  uint16_t x = rd16(head), y = rd16(head + 2), w = rd16(head + 4), h = rd16(head + 6);
  uint8_t enc = head[8];
  bool fits = w && h && x + w <= SCR_W && y + h <= SCR_H;

  if (fits) beginPixels(x, y, w, h);
  pixelsLeft = fits ? uint32_t(w) * h : 0;
  outN = 0;

  static uint8_t in[1024];
  uint32_t remaining = len - 9;
  uint8_t state = 0, hi = 0, count = 0;  // RLE: 0 ctrl, 1 run hi, 2 run lo, 3 lit hi, 4 lit lo
  while (remaining) {
    size_t n = remaining > sizeof(in) ? sizeof(in) : remaining;
    if (!readExact(in, n, 200)) { status = 3; break; }
    remaining -= n;
    for (size_t i = 0; i < n; i++) sum += in[i];
    if (!fits) continue;
    if (enc == 0) {
      // Raw big-endian pixels go straight to the panel.
      size_t bytes = n;
      if (bytes > pixelsLeft * 2) bytes = pixelsLeft * 2;
      flushOut();
      SPI.writeBytes(in, bytes);
      pixelsLeft -= bytes / 2;
    } else {
      for (size_t i = 0; i < n; i++) {
        uint8_t b = in[i];
        switch (state) {
          case 0: if (b & 0x80) { count = (b & 0x7F) + 1; state = 1; } else { count = b + 1; state = 3; } break;
          case 1: hi = b; state = 2; break;
          case 2: for (uint8_t k = 0; k < count; k++) emitPixel(hi, b); state = 0; break;
          case 3: hi = b; state = 4; break;
          case 4: emitPixel(hi, b); state = (--count) ? 3 : 0; break;
        }
      }
    }
  }
  if (fits) { flushOut(); endPixels(); }

  if (status == 0) {
    uint8_t theirSum;
    if (!readExact(&theirSum, 1, 200)) status = 3;
    else if (theirSum != sum) status = 1;
    else if (!fits || pixelsLeft) status = 2;
  }
  sendMsg('K', &status, 1);
}

static void markAlive() {
  lastRx = millis();
  if (!linkUp) {
    linkUp = true;
    standaloneShown = false;
    setBacklight(brightness);
    sendMsg('F', nullptr, 0);                // our own screen is up: ask for a whole frame
    touchReportAt = millis() + 3000;          // after the PC's connect handshake, which drops logs
  }
}

static void pollSerial() {
  while (Serial.available()) {
    if (Serial.peek() != MAGIC) { Serial.read(); continue; }   // resync
    uint8_t head[6];
    if (!readExact(head, 6, 50)) return;
    uint8_t type = head[1];
    uint32_t len = head[2] | (head[3] << 8) | (uint32_t(head[4]) << 16) | (uint32_t(head[5]) << 24);
    if (type == 'R') {
      if (len > 2 + SCR_W * SCR_H * 3) continue;               // nonsense length: resync
      handleRect(len);
      markAlive();
      continue;
    }
    if (len > (type == 'C' ? 1024u : 64u)) continue;          // nonsense length: resync
    static uint8_t payload[1026];
    if (!readExact(payload, len + 1, 50)) return;
    uint8_t sum = 0;
    for (uint32_t i = 0; i < len; i++) sum += payload[i];
    if (sum != payload[len]) continue;
    if (type != 'D' && type != 'W') markAlive();   // debug requests don't end the PC-off screen
    if (type == 'H') {
      uint8_t ws = wifiState();
      int8_t rssi = ws == 2 ? (int8_t)WiFi.RSSI() : 0;
      int16_t http = lastHttp;
      uint32_t age = fetchedOnce ? (millis() - lastFetchMs) / 1000 : 0xFFFF;
      if (age > 0xFFFE && fetchedOnce) age = 0xFFFE;
      uint8_t r[15] = {'D', 'E', 'C', 'K', FW_VERSION,
                       uint8_t(SCR_W), uint8_t(SCR_W >> 8), uint8_t(SCR_H), uint8_t(SCR_H >> 8),
                       ws, (uint8_t)rssi, uint8_t(http), uint8_t(uint16_t(http) >> 8),
                       uint8_t(age), uint8_t(age >> 8)};
      sendMsg('H', r, sizeof(r));
    } else if (type == 'O' && len >= 1) {
      if (madctl != payload[0]) {
        madctl = payload[0];
        prefs.begin("deck", false);
        prefs.putUChar("madctl", madctl);    // the PC-off screen uses the same orientation
        prefs.end();
      }
      lcdCommand(0x36, &madctl, 1);
    } else if (type == 'B' && len >= 1) {
      brightness = payload[0];
      if (brightness) pcBright = brightness;
      setBacklight(brightness);
    } else if (type == 'D') {
      standaloneDump();
    } else if (type == 'W') {               // debug: send the wake packet now
      IPAddress extra = len >= 4 ? IPAddress(payload[0], payload[1], payload[2], payload[3]) : IPAddress();
      uint8_t r[2] = {(uint8_t)sendWake(extra), wakeSentOk};
      sendMsg('W', r, 2);
    } else if (type == 'C') {
      payload[len] = 0;
      applyConfig((const char *)payload);
    }
  }
}

static void linkWatch() {
  // No heartbeat for 6 s: the PC app has gone. Dim the backlight until it returns.
  if (linkUp && millis() - lastRx > 6000) {
    linkUp = false;
    if (!cfgSsid.length()) setBacklight(brightness / 6);
    else soloLight(brightness ? SOLO_START_MS : 0);        // stay dark if the PC had the screen asleep
  }
}

// ---------------------------------------------------------------- touch

static uint16_t xpt(uint8_t cmd) {
  tbus->beginTransaction(touchSet);
  digitalWrite(PIN_TCS, LOW);
  tbus->transfer(cmd);
  uint16_t v = tbus->transfer16(0) >> 3;
  digitalWrite(PIN_TCS, HIGH);
  tbus->endTransaction();
  return v & 0x0FFF;
}

// Which wiring is this? Ask the touch chip on its own pins for a temperature reading: a real
// chip answers with a mid-range number, an unconnected pin (pulled down) reads 0.
static uint16_t touchProbe() {               // median of 5 temperature readings on the current bus
  uint16_t v[5];
  for (int i = 0; i < 5; i++) v[i] = xpt(0x84);
  for (int i = 1; i < 5; i++)
    for (int j = i; j > 0 && v[j] < v[j - 1]; j--) { uint16_t t = v[j]; v[j] = v[j - 1]; v[j - 1] = t; }
  return v[2];
}

static void touchStart() {
  touchSpi.begin(PIN_TCLK, PIN_TDO, PIN_TDIN);
  gpio_pulldown_en((gpio_num_t)PIN_TDO);      // (pinMode here would unhook the pin from SPI)
  tbus = &touchSpi;
  uint16_t own = touchProbe();
  bool ok = own > 40 && own < 4050;
  uint16_t shared = 0;
  if (!ok) {
    touchSpi.end();
    tbus = &SPI;
    shared = touchProbe();
  }
  snprintf(touchReport, sizeof(touchReport), "touch: %s (probe own %u, shared %u)",
           ok ? "own pins D25/D26/D27" : "sharing the screen's pins (old wiring)", own, shared);
}

static uint16_t median5(uint8_t cmd) {
  uint16_t v[5];
  for (int i = 0; i < 5; i++) v[i] = xpt(cmd);
  for (int i = 1; i < 5; i++)
    for (int j = i; j > 0 && v[j] < v[j - 1]; j--) { uint16_t t = v[j]; v[j] = v[j - 1]; v[j - 1] = t; }
  return v[2];
}

static void sendTouch(uint8_t state, uint16_t x, uint16_t y, uint16_t z) {
  uint8_t p[7] = {state, uint8_t(x), uint8_t(x >> 8), uint8_t(y), uint8_t(y >> 8), uint8_t(z), uint8_t(z >> 8)};
  sendMsg('T', p, 7);
}

static void pollTouch() {
  static uint32_t lastPoll = 0, lastMove = 0;
  static bool down = false;
  static uint8_t upCount = 0;
  static uint16_t lx = 0, ly = 0;
  if (millis() - lastPoll < 8) return;
  lastPoll = millis();

  bool pressed = false;
  uint16_t x = 0, y = 0, z = 0;
  if (digitalRead(PIN_TIRQ) == LOW) {
    z = xpt(0xB0);
    if (z > 60) {
      x = median5(0xD0);
      y = median5(0x90);
      pressed = true;
    }
  }
  if (pressed) {
    upCount = 0;
    if (!down) {
      down = true;
      lx = x; ly = y; lastMove = millis();
      sendTouch(1, x, y, z);
      if (!linkUp) standaloneTap(x, y);
    } else if ((abs(int(x) - int(lx)) > 6 || abs(int(y) - int(ly)) > 6) && millis() - lastMove >= 20) {
      lx = x; ly = y; lastMove = millis();
      sendTouch(2, x, y, z);
    }
  } else if (down && ++upCount >= 3) {   // 3 empty polls in a row = finger lifted
    down = false;
    sendTouch(0, lx, ly, 0);
  }
}

// ---------------------------------------------------------------- main

void setup() {
  Serial.setRxBufferSize(16384);
  Serial.begin(BAUD);

  pinMode(PIN_CS, OUTPUT);  digitalWrite(PIN_CS, HIGH);
  pinMode(PIN_TCS, OUTPUT); digitalWrite(PIN_TCS, HIGH);
  pinMode(PIN_DC, OUTPUT);  digitalWrite(PIN_DC, HIGH);
  pinMode(PIN_RST, OUTPUT);
  pinMode(PIN_TIRQ, INPUT_PULLUP);
  ledcAttach(PIN_BL, 5000, 8);
  setBacklight(brightness);

  loadSettings();                            // first: it holds the screen orientation
  SPI.begin(PIN_SCK, PIN_MISO, PIN_MOSI);
  touchStart();
  lcdInit();
  bootScreen();

  if (cfgSsid.length()) soloLight(SOLO_START_MS);          // until the PC app says hello
  wifiStart();
  timeStart();
  xTaskCreatePinnedToCore(netTask, "net", 12288, nullptr, 1, nullptr, 0);
}

void loop() {
  static uint32_t sentSeq = 0;
  if (linkUp && touchReportAt && (int32_t)(millis() - touchReportAt) >= 0) {
    touchReportAt = 0;
    sendMsg('L', (const uint8_t *)touchReport, strlen(touchReport));
  }
  if (linkUp && netNoteSeq != sentSeq) {
    sentSeq = netNoteSeq;
    char copy[160];
    strcpy(copy, netNote);
    sendMsg('L', (const uint8_t *)copy, strlen(copy));
  }
  pollSerial();
  pollTouch();
  linkWatch();
  standaloneTick();
}
