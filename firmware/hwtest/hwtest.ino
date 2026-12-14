// Discord Deck - hardware bring-up test.
// Raw SPI on purpose: no display library, so it works whether the panel is
// an ILI9341 or an ST7789. Prints the panel ID, draws colour bands, and
// reports raw XPT2046 touch readings over serial (115200).

#include <SPI.h>

const int PIN_SCK = 18, PIN_MISO = 19, PIN_MOSI = 23;
// All on the board's bottom row (3V3 side); the top row is off the breadboard.
// Avoids D2/D15 (boot strapping) and RX0/TX0 (USB serial).
const int PIN_CS = 5, PIN_DC = 16, PIN_RST = 17, PIN_BL = 22;
const int PIN_TCS = 21, PIN_TIRQ = 4;

SPISettings lcdSlow(1000000, MSBFIRST, SPI_MODE0);
SPISettings lcdFast(27000000, MSBFIRST, SPI_MODE0);
SPISettings touchSet(2000000, MSBFIRST, SPI_MODE0);

static void cmdByte(uint8_t c) {
  digitalWrite(PIN_DC, LOW);
  SPI.transfer(c);
  digitalWrite(PIN_DC, HIGH);
}

static void sendCmd(uint8_t c, const uint8_t *d = nullptr, size_t n = 0) {
  SPI.beginTransaction(lcdFast);
  digitalWrite(PIN_CS, LOW);
  cmdByte(c);
  for (size_t i = 0; i < n; i++) SPI.transfer(d[i]);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
}

// RDDID (0x04): 24 bits after one dummy bit. ST7789 answers 85 85 52.
static uint32_t readId04() {
  SPI.beginTransaction(lcdSlow);
  digitalWrite(PIN_CS, LOW);
  cmdByte(0x04);
  uint32_t r = 0;
  for (int i = 0; i < 4; i++) r = (r << 8) | SPI.transfer(0);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
  return (r >> 7) & 0xFFFFFF;
}

// ILI9341 ID4 (0xD3) via the 0xD9 index trick. ILI9341 answers 00 93 41.
static uint8_t readD3(uint8_t idx) {
  uint8_t sel = 0x10 + idx;
  sendCmd(0xD9, &sel, 1);
  SPI.beginTransaction(lcdSlow);
  digitalWrite(PIN_CS, LOW);
  cmdByte(0xD3);
  uint8_t b = SPI.transfer(0);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
  return b;
}

static void setWindow(uint16_t x0, uint16_t y0, uint16_t x1, uint16_t y1) {
  uint8_t c[4] = {uint8_t(x0 >> 8), uint8_t(x0), uint8_t(x1 >> 8), uint8_t(x1)};
  sendCmd(0x2A, c, 4);
  uint8_t r[4] = {uint8_t(y0 >> 8), uint8_t(y0), uint8_t(y1 >> 8), uint8_t(y1)};
  sendCmd(0x2B, r, 4);
}

static void fillRect(uint16_t x, uint16_t y, uint16_t w, uint16_t h, uint16_t color) {
  setWindow(x, y, x + w - 1, y + h - 1);
  SPI.beginTransaction(lcdFast);
  digitalWrite(PIN_CS, LOW);
  cmdByte(0x2C);
  for (uint32_t i = 0; i < uint32_t(w) * h; i++) SPI.transfer16(color);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
}

static uint16_t xptRead(uint8_t command) {
  SPI.beginTransaction(touchSet);
  digitalWrite(PIN_TCS, LOW);
  SPI.transfer(command);
  uint16_t v = SPI.transfer16(0) >> 3;
  digitalWrite(PIN_TCS, HIGH);
  SPI.endTransaction();
  return v & 0x0FFF;
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println();
  Serial.println("=== Discord Deck hwtest ===");
  Serial.printf("Chip: %s rev %d, %d cores, %d MHz\n", ESP.getChipModel(),
                ESP.getChipRevision(), ESP.getChipCores(), ESP.getCpuFreqMHz());
  Serial.printf("Flash: %u bytes, free heap: %u bytes\n", ESP.getFlashChipSize(),
                ESP.getFreeHeap());

  pinMode(PIN_CS, OUTPUT);   digitalWrite(PIN_CS, HIGH);
  pinMode(PIN_TCS, OUTPUT);  digitalWrite(PIN_TCS, HIGH);
  pinMode(PIN_DC, OUTPUT);   digitalWrite(PIN_DC, HIGH);
  pinMode(PIN_RST, OUTPUT);
  pinMode(PIN_BL, OUTPUT);   digitalWrite(PIN_BL, HIGH);
  pinMode(PIN_TIRQ, INPUT_PULLUP);
  SPI.begin(PIN_SCK, PIN_MISO, PIN_MOSI);

  digitalWrite(PIN_RST, LOW);  delay(20);
  digitalWrite(PIN_RST, HIGH); delay(150);

  uint32_t id04 = readId04();
  uint8_t d1 = readD3(1), d2 = readD3(2), d3 = readD3(3);
  Serial.printf("RDDID 0x04: %06lX\n", (unsigned long)id04);
  Serial.printf("ID4   0xD3: %02X %02X %02X\n", d1, d2, d3);
  if (d2 == 0x93 && d3 == 0x41)      Serial.println("PANEL: ILI9341");
  else if ((id04 >> 16) == 0x85)     Serial.println("PANEL: ST7789");
  else if (id04 == 0 || id04 == 0xFFFFFF) Serial.println("PANEL: no answer (check wiring, MISO on D19)");
  else                               Serial.println("PANEL: unknown");

  sendCmd(0x01); delay(150);          // software reset
  sendCmd(0x11); delay(120);          // sleep out
  uint8_t colmod = 0x55;  sendCmd(0x3A, &colmod, 1);  // 16-bit colour
  uint8_t madctl = 0x08;  sendCmd(0x36, &madctl, 1);  // portrait, BGR
  sendCmd(0x29); delay(20);           // display on

  fillRect(0, 0, 240, 107, 0xF800);   // red
  fillRect(0, 107, 240, 106, 0x07E0); // green
  fillRect(0, 213, 240, 107, 0x001F); // blue
  fillRect(90, 130, 60, 60, 0xFFFF);  // white square
  Serial.println("Drew bands: red top, green middle, blue bottom, white square.");
  Serial.println("Touch the screen to see raw readings.");
}

void loop() {
  static uint32_t last = 0;
  if (digitalRead(PIN_TIRQ) == LOW) {
    uint16_t x = xptRead(0xD0), y = xptRead(0x90), z1 = xptRead(0xB0);
    Serial.printf("TOUCH x=%4u y=%4u z1=%4u\n", x, y, z1);
    delay(100);
  }
  if (millis() - last > 3000) {
    last = millis();
    Serial.printf("alive %lus, T_IRQ=%d\n", (unsigned long)(millis() / 1000), digitalRead(PIN_TIRQ));
  }
}
