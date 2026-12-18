// RoboBookFaceP4_main.cpp : kode utama wajah RoboBook untuk ESP32-P4 + Waveshare 7-DSI-TOUCH-A.
// Pengaturan ada di pengaturan.h. Penjelasan protokol ada di RoboBookFaceP4.ino.
#ifndef BOARD_HAS_PSRAM
#error "Aktifkan PSRAM: Tools > PSRAM > Enabled"
#endif

#define CURRENT_SCREEN SCREEN_7_DSI_TOUCH_A   // harus sebelum include apa pun
#include <Arduino.h>
#ifndef CONFIG_IDF_TARGET_ESP32P4
#error "Pilih board: Tools > Board > esp32 > ESP32P4 Dev Module"
#endif
#include "pengaturan.h"
#include "src/gfx/Arduino_GFX_Library.h"
#include "src/displays/gt911.h"
#include "src/displays/displays_config.h"
#include "klip_daftar.h"
#include "mik.h"
#include <esp_cache.h>
#include <esp_heap_caps.h>
#include <ctype.h>
#include <math.h>
#if PAKAI_PPA && __has_include("driver/ppa.h")
#include "driver/ppa.h"
#define HAS_PPA 1
#else
#define HAS_PPA 0
#endif

static const int PANEL_W = 720, PANEL_H = 1280;            // orientasi asli panel (portrait)
static const int CW = 1280 / RENDER_SCALE, CH = 720 / RENDER_SCALE;

Arduino_ESP32DSIPanel *dsipanel = new Arduino_ESP32DSIPanel(
  display_cfg.hsync_pulse_width, display_cfg.hsync_back_porch, display_cfg.hsync_front_porch,
  display_cfg.vsync_pulse_width, display_cfg.vsync_back_porch, display_cfg.vsync_front_porch,
  display_cfg.prefer_speed, display_cfg.lane_bit_rate);
Arduino_DSI_Display *gfx = new Arduino_DSI_Display(
  display_cfg.width, display_cfg.height, dsipanel, 0, true, -1,
  display_cfg.init_cmds, display_cfg.init_cmds_size);
// Kanvas dengan buffer sendiri (rata 128 byte) supaya bisa dibaca langsung oleh hardware PPA
class BufCanvas : public Arduino_Canvas {
public:
  BufCanvas(int16_t w, int16_t h, Arduino_G *o) : Arduino_Canvas(w, h, o) {}
  void useBuffer(uint16_t *b) { _framebuffer = b; }
};
BufCanvas *cv = new BufCanvas(CW, CH, gfx);
static const size_t CANVAS_BYTES = (size_t)CW * CH * 2;
static const size_t PANEL_BYTES = (size_t)PANEL_W * PANEL_H * 2;

static esp_lcd_touch_handle_t tp = NULL;

// ---------------- warna ----------------
static constexpr uint16_t rgb(uint8_t r, uint8_t g, uint8_t b) { return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3); }
static const uint16_t C_BG = rgb((WARNA_LATAR >> 16) & 0xFF, (WARNA_LATAR >> 8) & 0xFF, WARNA_LATAR & 0xFF);
static const uint16_t C_EYE = rgb(0xE6, 0xF4, 0xFF), C_CHEEK = rgb(0xFF, 0x8F, 0xB1);
static const uint16_t C_MOUTH = rgb(0x06, 0x10, 0x1F), C_TONGUE = rgb(0xFF, 0x7A, 0x93);
static const uint16_t C_WARM = rgb(0xFF, 0xD2, 0x7A), C_STAR = rgb(0xFF, 0xC9, 0x4D), C_TEAR = rgb(0x7C, 0xC4, 0xFF);

static uint16_t blend(uint16_t fg, uint16_t bg, float a) {
  if (a <= 0) return bg;
  if (a >= 1) return fg;
  uint32_t A = (uint32_t)(a * 32);
  uint32_t f = (fg | ((uint32_t)fg << 16)) & 0x07E0F81F, b = (bg | ((uint32_t)bg << 16)) & 0x07E0F81F;
  uint32_t r = (((f - b) * A) >> 5) + b;
  r &= 0x07E0F81F;
  return (uint16_t)(r | (r >> 16));
}
static inline uint16_t mixc(uint16_t fg, float a) { return blend(fg, C_BG, a); }

// ---------------- parameter ekspresi (sama dengan versi web) ----------------
struct Params {
  float eyeW, eyeH, eyeR, eyeY, topCover, topTilt, botCover, eyeHR, topCoverR, topTiltR;
  float gx, gy, mouthW, mouthC, mouthOpen, mouthWave, mouthX, mouthY, cheek, tilt, scale, star, spiral, bounce;
};
static const int NPARAM = sizeof(Params) / sizeof(float);
enum Accent { A_NONE, A_RIPPLES, A_DOTS, A_BOOK, A_QUESTION, A_TEAR, A_EXCLAIM, A_SPARKLES, A_ZZZ, A_COUNT };
static const char *EXPR_NAMES[] = { "idle", "happy", "listening", "thinking", "speaking", "reading",
                                    "confused", "sad", "surprised", "excited", "sleepy", "dizzy" };
static const int EXPR_COUNT = 12;
struct ExprDef { Params p; uint8_t accent; bool wander; };

static ExprDef makeExpr(int id) {
  ExprDef e; Params &p = e.p;
  p.eyeW = 110; p.eyeH = 150; p.eyeR = 40; p.eyeY = 0; p.topCover = 0; p.topTilt = 0; p.botCover = 0;
  p.eyeHR = -1; p.topCoverR = -1; p.topTiltR = -999;
  p.gx = 0; p.gy = 0; p.mouthW = 70; p.mouthC = 0.5f; p.mouthOpen = 0; p.mouthWave = 0; p.mouthX = 0; p.mouthY = 0;
  p.cheek = 0.35f; p.tilt = 0; p.scale = 1; p.star = 0; p.spiral = 0; p.bounce = 0;
  e.accent = A_NONE; e.wander = true;
  switch (id) {
    case 1: p.eyeW = 122; p.botCover = 0.55f; p.mouthW = 112; p.mouthC = 1; p.mouthOpen = 0.38f; p.cheek = 0.95f; p.eyeY = 4; break;
    case 2: p.eyeW = 118; p.eyeH = 168; p.eyeR = 46; p.eyeY = -6; p.mouthW = 40; p.mouthC = 0.25f; p.cheek = 0.3f; p.tilt = 5;
            e.accent = A_RIPPLES; e.wander = false; break;
    case 3: p.eyeW = 104; p.eyeH = 132; p.eyeR = 38; p.topCover = 0.16f; p.topTilt = -4; p.gx = 0.75f; p.gy = -0.85f;
            p.mouthW = 46; p.mouthC = -0.15f; p.mouthX = 26; p.cheek = 0.15f; e.accent = A_DOTS; e.wander = false; break;
    case 4: p.eyeW = 112; p.eyeH = 144; p.gy = -0.1f; p.mouthW = 82; p.mouthC = 0.6f; p.mouthOpen = 0.12f; p.cheek = 0.5f; break;
    case 5: p.eyeW = 116; p.eyeH = 132; p.botCover = 0.42f; p.gy = 0.6f; p.mouthW = 64; p.mouthC = 0.7f; p.cheek = 0.5f;
            e.accent = A_BOOK; e.wander = false; break;
    case 6: p.eyeW = 100; p.eyeH = 140; p.topCover = 0.06f; p.eyeHR = 112; p.topCoverR = 0.34f; p.topTiltR = 14;
            p.mouthW = 58; p.mouthC = -0.25f; p.mouthWave = 0.55f; p.mouthX = 16; p.tilt = -7; p.cheek = 0.1f;
            p.gx = -0.25f; p.gy = -0.3f; e.accent = A_QUESTION; e.wander = false; break;
    case 7: p.eyeW = 104; p.eyeH = 132; p.topCover = 0.3f; p.topTilt = -18; p.gy = 0.45f; p.mouthW = 72; p.mouthC = -0.75f;
            p.cheek = 0; e.accent = A_TEAR; e.wander = false; break;
    case 8: p.eyeW = 134; p.eyeH = 134; p.eyeR = 67; p.eyeY = -8; p.gy = -0.15f; p.mouthW = 46; p.mouthC = 0; p.mouthOpen = 1;
            p.cheek = 0.2f; p.scale = 1.05f; e.accent = A_EXCLAIM; e.wander = false; break;
    case 9: p.eyeW = 130; p.star = 1; p.mouthW = 124; p.mouthC = 1; p.mouthOpen = 0.62f; p.cheek = 1; p.bounce = 1;
            e.accent = A_SPARKLES; e.wander = false; break;
    case 10: p.eyeW = 114; p.topCover = 0.8f; p.topTilt = 4; p.gy = 0.35f; p.mouthW = 30; p.mouthC = 0; p.mouthOpen = 0.16f;
             p.cheek = 0.2f; e.accent = A_ZZZ; e.wander = false; break;
    case 11: p.spiral = 1; p.mouthW = 70; p.mouthC = -0.2f; p.mouthWave = 1; p.cheek = 0; e.wander = false; break;
    default: break;
  }
  if (p.eyeHR < 0) p.eyeHR = p.eyeH;
  if (p.topCoverR < 0) p.topCoverR = p.topCover;
  if (p.topTiltR < -900) p.topTiltR = p.topTilt;
  return e;
}

// ---------------- state ----------------
static ExprDef target; static Params cur; static float accentA[A_COUNT];
static int exprId = 0; static float T = 0;
static float blinkT = -1, nextBlink = 2; static bool dbl = false;
static float saccX = 0, saccY = 0, saccTX = 0, saccTY = 0, saccNext = 1.5f;
static bool lookOn = false; static float lookTX = 0, lookTY = 0, lookX = 0, lookY = 0;
static bool talking = false;
static float extLevel = 0; static uint32_t extUntil = 0;
static float popT = 1;
static uint32_t lastSerialMs = 0, lastDemoMs = 0, localReactUntil = 0; static int exprBeforeReact = 0;
static float S = 1, OX = 0, OY = 0, SC = 1, COS_T = 1, SIN_T = 0, BOB = 0;

static float frand(float a, float b) { return a + (b - a) * (float)random(0, 10001) / 10000.0f; }
static float approachf(float c, float t, float k, float dt) { return c + (t - c) * (1.0f - expf(-k * dt)); }
static inline void P(float x, float y, int &X, int &Y) {
  float dx = (x - 400) * SC, dy = (y - 250) * SC;
  float rx = dx * COS_T - dy * SIN_T, ry = dx * SIN_T + dy * COS_T;
  X = (int)lroundf(OX + (400 + rx) * S); Y = (int)lroundf(OY + (250 + BOB + ry) * S);
}
static inline int L(float v) { return (int)lroundf(v * S * SC); }

static void quad(int x0, int y0, int x1, int y1, int x2, int y2, int x3, int y3, uint16_t c) {
  cv->fillTriangle(x0, y0, x1, y1, x2, y2, c); cv->fillTriangle(x0, y0, x2, y2, x3, y3, c);
}
static void segWide(int x0, int y0, int x1, int y1, int r, uint16_t c) {
  float dx = x1 - x0, dy = y1 - y0, len = sqrtf(dx * dx + dy * dy);
  if (len < 0.5f) { cv->fillCircle(x1, y1, r, c); return; }
  int nx = (int)lroundf(-dy / len * r), ny = (int)lroundf(dx / len * r);
  quad(x0 + nx, y0 + ny, x1 + nx, y1 + ny, x1 - nx, y1 - ny, x0 - nx, y0 - ny, c);
  cv->fillCircle(x1, y1, r, c);
}
static void thickLine(float x0, float y0, float x1, float y1, float r, uint16_t c) {   // koordinat logis
  int ax, ay, bx, by; P(x0, y0, ax, ay); P(x1, y1, bx, by);
  cv->fillCircle(ax, ay, L(r), c); segWide(ax, ay, bx, by, L(r), c);
}

// ---------------- lip-sync (bentuk mulut / viseme) ----------------
// Tidak membaca kata per kata. Huruf vokal dan konsonan dipetakan ke bentuk mulut, lalu
// direntangkan sepanjang durasi audio TTS sehingga terlihat seperti mengucapkan kalimatnya.
enum Vis { V_REST, V_A, V_E, V_O, V_U, V_M, V_C, V_F, V_COUNT };
static const float VIS_W[V_COUNT] = { 1.00f, 1.00f, 1.28f, 0.60f, 0.46f, 0.92f, 0.95f, 0.86f };  // lebar relatif
static const float VIS_O[V_COUNT] = { 0.00f, 0.95f, 0.42f, 0.85f, 0.52f, 0.00f, 0.28f, 0.12f };  // bukaan
static uint8_t charVis(char ch) {
  switch (ch) {
    case 'a': return V_A;
    case 'e': case 'i': case 'y': return V_E;
    case 'o': return V_O;
    case 'u': case 'w': return V_U;
    case 'm': case 'b': case 'p': return V_M;
    case 'f': case 'v': return V_F;
  }
  return (ch >= 'a' && ch <= 'z') ? V_C : V_REST;
}
static float charWeight(char ch) {
  if (ch == '.' || ch == '!' || ch == '?' || ch == ',' || ch == ';' || ch == ':') return 2.6f;
  if (ch == ' ') return 0.9f;
  uint8_t v = charVis(ch);
  if (v == V_A || v == V_E || v == V_O || v == V_U) return 1.3f;
  return v == V_REST ? 0.5f : 0.75f;
}
#define SPEECH_MAX 240
static uint8_t spVis[SPEECH_MAX]; static uint32_t spEnd[SPEECH_MAX];
static int spN = 0, spIdx = 0; static uint32_t spStart = 0, spTotal = 0;
static float visW = 1, visO = 0;
static uint8_t procVis = V_REST; static float procNext = 0;

static void startSpeech(uint32_t ms, const char *text) {
  char low[SPEECH_MAX]; int n = 0; float wsum = 0;
  for (const char *q = text; *q && n < SPEECH_MAX; q++) { low[n] = (char)tolower((unsigned char)*q); wsum += charWeight(low[n]); n++; }
  if (!n) return;
  if (ms == 0) ms = (uint32_t)(wsum * 70);           // tanpa durasi: perkiraan laju bicara
  float acc = 0;
  for (int i = 0; i < n; i++) { acc += charWeight(low[i]); spVis[i] = charVis(low[i]); spEnd[i] = (uint32_t)(acc / wsum * ms); }
  spN = n; spIdx = 0; spStart = millis(); spTotal = ms;
}
static void stopSpeech() { spN = 0; }
static uint8_t randomVis() {
  int r = random(100);
  if (r < 12) return V_REST;
  if (r < 40) return V_A;
  if (r < 62) return V_E;
  if (r < 75) return V_O;
  if (r < 82) return V_U;
  if (r < 91) return V_M;
  return V_C;
}

// ---------------- gambar ----------------
static void drawEye(int side, float blink) {
  bool isR = side > 0;
  float w = cur.eyeW, h = isR ? cur.eyeHR : cur.eyeH;
  float cx = 400 + side * 150 + cur.gx * 24 + saccX * 24 + lookX * 30;
  float cy = 215 + cur.eyeY + cur.gy * 18 + saccY * 14 + lookY * 18;
  float hb = fmaxf(6, h * (1 - 0.94f * blink)), top = cy - hb / 2;
  int X, Y; P(cx, cy, X, Y);
  if (cur.star > 0.5f) {
    float R = w * 0.62f * (0.7f + 0.3f * cur.star) * (1 - 0.85f * blink), rot = sinf(T * 2.2f) * 0.18f * side;
    int px[10], py[10];
    for (int i = 0; i < 10; i++) {
      float a = rot - (float)M_PI / 2 + i * (float)M_PI / 5, rr = (i % 2) ? R * 0.48f : R;
      P(cx + cosf(a) * rr, cy + sinf(a) * rr, px[i], py[i]);
    }
    for (int i = 0; i < 10; i++) cv->fillTriangle(X, Y, px[i], py[i], px[(i + 1) % 10], py[(i + 1) % 10], C_EYE);
  } else if (cur.spiral > 0.5f) {
    float rot = T * 5 * side; int px = 0, py = 0, r = max(2, L(5));
    for (int i = 0; i <= 60; i++) {
      float a = rot + i * 0.32f, rr = 4 + i * 0.95f; int qx, qy;
      P(cx + cosf(a) * rr, cy + sinf(a) * rr, qx, qy);
      if (i) segWide(px, py, qx, qy, r, C_EYE); else cv->fillCircle(qx, qy, r, C_EYE);
      px = qx; py = qy;
    }
  } else {
    int ww = L(w), hh = L(hb), rr = min(L(cur.eyeR), hh / 2);
    cv->fillRoundRect(X - ww / 2, Y - hh / 2, ww, hh, rr, C_EYE);
  }
  float tc = isR ? cur.topCoverR : cur.topCover;
  float tilt = (isR ? cur.topTiltR : cur.topTilt) * (float)M_PI / 180.0f, inner = isR ? -1 : 1;
  if (tc > 0.005f) {
    float y0 = top + tc * hb, sl = tanf(tilt) * inner, ext = w;
    int ax, ay, bx, by, cx2, cy2, dx, dy;
    P(cx - ext, top - 200, ax, ay); P(cx + ext, top - 200, bx, by);
    P(cx + ext, y0 + sl * ext, cx2, cy2); P(cx - ext, y0 - sl * ext, dx, dy);
    quad(ax, ay, bx, by, cx2, cy2, dx, dy, C_BG);
  }
  if (cur.botCover > 0.005f) {
    float Rb = w * 0.78f; int bx, by;
    P(cx, top + hb + Rb - cur.botCover * hb, bx, by);
    cv->fillCircle(bx, by, L(Rb), C_BG);
  }
}

static void drawMouth() {
  const int N = 20;
  float round_ = fmaxf(0, fminf(1, (1 - visW) / 0.5f));                 // 1 = bentuk O/U
  float w = cur.mouthW * visW, open = fminf(1.3f, cur.mouthOpen + visO * 0.75f);
  float cc = cur.mouthC * (1 - 0.7f * round_);
  float lift = 0.5f * (1 - fmaxf(0, fminf(1, cc)));
  lift = lift + (0.5f - lift) * round_;
  float cx = 400 + cur.mouthX, cy = 362 + cur.mouthY;
  int ux[N + 1], uy[N + 1], lx[N + 1], ly[N + 1];
  for (int i = 0; i <= N; i++) {
    float u = -1 + 2.0f * i / N, x = cx + u * w / 2, bend = 1 - u * u;
    float y = cy + cc * 26 * bend + cur.mouthWave * 7 * sinf(u * (float)M_PI * 2.5f + T * 6);
    float o = open * 64 * sqrtf(bend);
    P(x, y - o * lift, ux[i], uy[i]); P(x, y + o * (1 - lift), lx[i], ly[i]);
  }
  int r = max(2, L(5.5f));
  int gap = ly[N / 2] - uy[N / 2];
  if (gap > r) {                                                         // rongga mulut + lidah
    for (int i = 0; i < N; i++) quad(ux[i], uy[i], ux[i + 1], uy[i + 1], lx[i + 1], ly[i + 1], lx[i], ly[i], C_MOUTH);
    if (gap > L(20)) {
      int trx = max(2, (int)((lx[N] - lx[0]) * 0.27f)), trY = max(2, min(gap / 3, L(15)));
      cv->fillEllipse(lx[N / 2], ly[N / 2] - trY, trx, trY, C_TONGUE);
    }
  }
  cv->fillCircle(ux[0], uy[0], r, C_EYE);
  for (int i = 0; i < N; i++) { segWide(ux[i], uy[i], ux[i + 1], uy[i + 1], r, C_EYE); segWide(lx[i], ly[i], lx[i + 1], ly[i + 1], r, C_EYE); }
}

static void drawCheeks() {
  if (cur.cheek < 0.02f) return;
  uint16_t c = mixc(C_CHEEK, 0.5f * cur.cheek);
  for (int s = -1; s <= 1; s += 2) { int X, Y; P(400 + s * 212, 312 + cur.eyeY * 0.3f, X, Y); cv->fillEllipse(X, Y, L(36), L(19), c); }
}

static void sparkle4(float x, float y, float s, uint16_t c) {
  int X, Y, ax, ay, bx, by, cx2, cy2, dx, dy;
  P(x, y, X, Y); P(x, y - s, ax, ay); P(x + s, y, bx, by); P(x, y + s, cx2, cy2); P(x - s, y, dx, dy);
  int k = max(1, L(s * 0.22f));
  cv->fillTriangle(ax, ay, X - k, Y, X + k, Y, c); cv->fillTriangle(cx2, cy2, X - k, Y, X + k, Y, c);
  cv->fillTriangle(bx, by, X, Y - k, X, Y + k, c); cv->fillTriangle(dx, dy, X, Y - k, X, Y + k, c);
}
// huruf vektor (tanpa font): "?" dan "Z" tetap halus di resolusi berapa pun
static void glyphQuestion(float x, float y, float s, uint16_t c) {
  float px = 0, py = 0;
  for (int i = 0; i <= 14; i++) {
    float a = (float)M_PI * (1.05f + 1.45f * i / 14), qx = x + cosf(a) * 15 * s, qy = y - 14 * s + sinf(a) * 15 * s;
    if (i) thickLine(px, py, qx, qy, 5.5f * s, c);
    px = qx; py = qy;
  }
  thickLine(px, py, x, y + 6 * s, 5.5f * s, c);
  int X, Y; P(x, y + 24 * s, X, Y); cv->fillCircle(X, Y, L(6.5f * s), c);
}
static void glyphZ(float x, float y, float s, uint16_t c) {
  float h = 14 * s, r = 3.6f * s;
  thickLine(x - h, y - h, x + h, y - h, r, c); thickLine(x + h, y - h, x - h, y + h, r, c); thickLine(x - h, y + h, x + h, y + h, r, c);
}

static void drawAccents() {
  float a; int X, Y;
  if ((a = accentA[A_RIPPLES]) > 0.02f) {
    for (int s = -1; s <= 1; s += 2) for (int k = 0; k < 3; k++) {
      float ph = fmodf(T * 0.9f + k / 3.0f, 1.0f), r = 26 + ph * 46, ax = 400 + s * 268;
      uint16_t c = mixc(C_EYE, a * (1 - ph) * 0.8f); float px = 0, py = 0;
      for (int j = 0; j <= 12; j++) {
        float ang = (s < 0) ? (float)M_PI * (0.72f + 0.56f * j / 12) : (float)M_PI * (-0.28f + 0.56f * j / 12);
        float qx = ax + cosf(ang) * r, qy = 215 + sinf(ang) * r;
        if (j) thickLine(px, py, qx, qy, 3.5f, c);
        px = qx; py = qy;
      }
    }
  }
  if ((a = accentA[A_DOTS]) > 0.02f)
    for (int d = 0; d < 3; d++) {
      float b = fmaxf(0, sinf(T * 6 - d * 0.9f));
      P(560 + d * 34, 92 - b * 14, X, Y); cv->fillCircle(X, Y, L(11), mixc(C_WARM, a * (0.45f + 0.55f * b)));
    }
  if ((a = accentA[A_BOOK]) > 0.02f) {
    uint16_t c = mixc(C_WARM, a); float by = 452, fl = sinf(T * 1.4f) * 4;
    int x0, y0, x1, y1, x2, y2, x3, y3;
    P(400, by - 10, x0, y0); P(338, by - 24 - fl, x1, y1); P(338, by + 14, x2, y2); P(400, by + 26, x3, y3);
    quad(x0, y0, x1, y1, x2, y2, x3, y3, c);
    P(462, by - 24 + fl, x1, y1); P(462, by + 14, x2, y2);
    quad(x0, y0, x1, y1, x2, y2, x3, y3, c);
    segWide(x0, y0, x3, y3, max(1, L(1.5f)), C_BG);
  }
  if ((a = accentA[A_QUESTION]) > 0.02f) glyphQuestion(622, 96 + sinf(T * 2.4f) * 6, 1.4f, mixc(C_WARM, a));
  if ((a = accentA[A_TEAR]) > 0.02f) {
    float ph = fmodf(T * 0.45f, 1.0f); uint16_t c = mixc(C_TEAR, a * fminf(1, (1 - ph) * 2.2f));
    float tx = 588, ty = 292 + ph * 58; int ax, ay, bx, by, cx2, cy2;
    P(tx, ty - 22, ax, ay); P(tx - 7, ty - 2, bx, by); P(tx + 7, ty - 2, cx2, cy2);
    cv->fillTriangle(ax, ay, bx, by, cx2, cy2, c); P(tx, ty - 1, X, Y); cv->fillCircle(X, Y, L(8), c);
  }
  if ((a = accentA[A_EXCLAIM]) > 0.02f) {
    uint16_t c = mixc(C_WARM, a);
    for (int s = -1; s <= 1; s += 2) for (int j = -1; j <= 1; j++) {
      float ang = -(float)M_PI / 2 + s * 0.55f + j * 0.42f, r2 = 128 + sinf(T * 9 + j) * 5, ox = 400 + s * 150, oy = 200;
      thickLine(ox + cosf(ang) * 102, oy + sinf(ang) * 102, ox + cosf(ang) * r2, oy + sinf(ang) * r2, 4, c);
    }
  }
  if ((a = accentA[A_SPARKLES]) > 0.02f) {
    const float pts[5][3] = { {150, 90, 0}, {662, 110, 1.3f}, {118, 330, 2.1f}, {690, 330, 0.7f}, {400, 70, 2.8f} };
    for (int i = 0; i < 5; i++) sparkle4(pts[i][0], pts[i][1], 9 + 11 * (0.5f + 0.5f * sinf(T * 4 + pts[i][2])), mixc(C_STAR, a));
  }
  if ((a = accentA[A_ZZZ]) > 0.02f)
    for (int z = 0; z < 3; z++) {
      float ph = fmodf(T * 0.35f + z / 3.0f, 1.0f);
      glyphZ(590 + ph * 70, 130 - ph * 90, 0.55f + ph * 0.6f, mixc(C_EYE, a * sinf(ph * (float)M_PI) * 0.9f));
    }
}

// ---------------- update ----------------
static void setExpression(int id) {
  if (id < 0 || id >= EXPR_COUNT) return;
  if (id != exprId) popT = 0;
  exprId = id; target = makeExpr(id);
}

static void update(float dt) {
  T += dt;
  float *c = (float *)&cur; const float *t = (const float *)&target.p;
  for (int i = 0; i < NPARAM; i++) c[i] = approachf(c[i], t[i], KECEPATAN_TRANSISI, dt);
  for (int i = 1; i < A_COUNT; i++) accentA[i] = approachf(accentA[i], target.accent == i ? 1.0f : 0.0f, KECEPATAN_TRANSISI * 0.8f, dt);
  popT = fminf(1, popT + dt * 3.2f);
  if (blinkT < 0 && T > nextBlink && cur.spiral < 0.5f) blinkT = 0;
  if (blinkT >= 0) {
    blinkT += dt;
    if (blinkT > 0.17f) {
      blinkT = -1;
      if (!dbl && random(100) < 20) { dbl = true; nextBlink = T + 0.12f; }
      else { dbl = false; nextBlink = T + (exprId == 10 ? frand(3, 6) : frand(2.2f, 5.5f)); }
    }
  }
  if (target.wander && !lookOn) {
    if (T > saccNext) { saccTX = frand(-0.35f, 0.35f); saccTY = frand(-0.22f, 0.22f); saccNext = T + frand(1.2f, 3.5f); }
  } else { saccTX = 0; saccTY = 0; }
  saccX = approachf(saccX, saccTX, 14, dt); saccY = approachf(saccY, saccTY, 14, dt);
  lookX = approachf(lookX, lookOn ? lookTX : 0, 6, dt); lookY = approachf(lookY, lookOn ? lookTY : 0, 6, dt);
  // bentuk mulut: jadwal teks (S) > bicara prosedural (T 1) > diam
  uint8_t v = V_REST; float gain = 1;
  uint32_t now = millis();
  if (spN) {
    uint32_t el = now - spStart;
    if (el >= spTotal) stopSpeech();
    else { while (spIdx < spN - 1 && spEnd[spIdx] < el) spIdx++; v = spVis[spIdx]; }
  }
  if (!spN && talking) {
    if (T > procNext) { procVis = randomVis(); procNext = T + frand(0.08f, 0.17f); }
    v = procVis;
  }
  if (now < extUntil) {                     // level audio asli dari Jetson memperbesar / menutup mulut
    gain = 0.2f + 0.8f * extLevel;
    if (!spN && !talking) v = extLevel > 0.08f ? V_A : V_REST;
  }
  visW = approachf(visW, VIS_W[v], 30, dt);
  visO = approachf(visO, VIS_O[v] * gain, 30, dt);
}

static void render() {
  cv->fillScreen(C_BG);
  S = fminf(CW / 800.0f, CH / 500.0f); OX = (CW - 800 * S) / 2; OY = (CH - 500 * S) / 2;
  BOB = sinf(T * (float)M_PI * 2 * 0.22f) * 4 - fabsf(sinf(T * (float)M_PI * 2 * 1.6f)) * 12 * cur.bounce;
  SC = cur.scale * (1 + 0.035f * sinf(popT * (float)M_PI));
  float tilt = (cur.tilt + sinf(T * 3) * 6 * cur.spiral) * (float)M_PI / 180.0f;
  COS_T = cosf(tilt); SIN_T = sinf(tilt);
  float bl = 0;
  if (blinkT >= 0) { float p = blinkT / 0.17f; bl = p < 0.5f ? p * 2 : (1 - p) * 2; }
  drawEye(-1, bl); drawEye(1, bl); drawMouth(); drawCheeks(); drawAccents();
}

// Salin kanvas landscape ke framebuffer panel portrait (diputar 90 derajat searah jarum jam, opsional diperbesar 2x).
// Jalur utama: hardware PPA ESP32-P4. Cadangan: CPU per blok 32x32 (lebih ramah cache).
// Pemetaan sama dengan rotasi 1 milik Arduino_DSI_Display: piksel logis (x, y) -> fb[x * 720 + (719 - y)].
#if HAS_PPA
static ppa_client_handle_t ppaClient = NULL;
#endif
static bool usePPA = false;
static void initBlit() {
#if HAS_PPA
  ppa_client_config_t cfg = {};
  cfg.oper_type = PPA_OPERATION_SRM;
  cfg.max_pending_trans_num = 1;
  usePPA = (ppa_register_client(&cfg, &ppaClient) == ESP_OK);
#endif
}
static void blitToPanel() {
  uint16_t *fb = gfx->getFramebuffer();
  uint16_t *src = cv->getFramebuffer();
#if HAS_PPA
  if (usePPA) {
    esp_cache_msync(src, CANVAS_BYTES, ESP_CACHE_MSYNC_FLAG_DIR_C2M | ESP_CACHE_MSYNC_FLAG_UNALIGNED);
    ppa_srm_oper_config_t op = {};
    op.in.buffer = src; op.in.pic_w = CW; op.in.pic_h = CH; op.in.block_w = CW; op.in.block_h = CH;
    op.in.srm_cm = PPA_SRM_COLOR_MODE_RGB565;
    op.out.buffer = fb; op.out.buffer_size = PANEL_BYTES; op.out.pic_w = PANEL_W; op.out.pic_h = PANEL_H;
    op.out.srm_cm = PPA_SRM_COLOR_MODE_RGB565;
    op.rotation_angle = FLIP_180 ? PPA_SRM_ROTATION_ANGLE_90 : PPA_SRM_ROTATION_ANGLE_270;   // CCW
    op.scale_x = (float)RENDER_SCALE; op.scale_y = (float)RENDER_SCALE;
    op.mode = PPA_TRANS_MODE_BLOCKING;
    if (ppa_do_scale_rotate_mirror(ppaClient, &op) == ESP_OK) return;
    usePPA = false;
    Serial.println("ERR PPA gagal, pindah ke blit CPU");
  }
#endif
  const int TS = 32;
  for (int r0 = 0; r0 < PANEL_H; r0 += TS)
    for (int c0 = 0; c0 < PANEL_W; c0 += TS)
      for (int r = r0, rEnd = min(r0 + TS, PANEL_H); r < rEnd; r++) {
        uint16_t *row = fb + (size_t)r * PANEL_W;
        int lx = (FLIP_180 ? (PANEL_H - 1 - r) : r) / RENDER_SCALE;
        for (int c = c0, cEnd = min(c0 + TS, PANEL_W); c < cEnd; c++) {
          int ly = FLIP_180 ? c : (PANEL_W - 1 - c);
          row[c] = src[(ly / RENDER_SCALE) * CW + lx];
        }
      }
  esp_cache_msync(fb, PANEL_BYTES, ESP_CACHE_MSYNC_FLAG_DIR_C2M | ESP_CACHE_MSYNC_FLAG_UNALIGNED);
}

// ---------------- klip animasi (frame-by-frame, seperti flipbook) ----------------
// Klip dibuat dari GIF/PNG lewat tools/png_ke_klip.py. Diperbesar kelipatan bulat agar pas di kanvas.
static const KlipInfo *klip = nullptr;
static int klipFrame = 0; static uint32_t klipNext = 0; static bool klipUlang = false;

static const KlipInfo *cariKlip(const char *nama) {
  for (int i = 0; i < JUMLAH_KLIP; i++) if (DAFTAR_KLIP[i] && strcmp(DAFTAR_KLIP[i]->nama, nama) == 0) return DAFTAR_KLIP[i];
  return nullptr;
}
static bool mulaiKlip(const char *nama, bool ulang) {
  const KlipInfo *k = cariKlip(nama);
  if (!k) return false;
  klip = k; klipFrame = 0; klipNext = 0; klipUlang = ulang;
  return true;
}
static void gambarFrameKlip(const KlipInfo *k, int f) {
  int s = max(1, min(CW / k->w, CH / k->h));
  int ox = (CW - k->w * s) / 2, oy = (CH - k->h * s) / 2;
  cv->fillScreen(k->palet[0]);                 // warna pertama palet = latar klip
  const uint8_t *p = k->data + k->posisi[f], *end = k->data + k->posisi[f + 1];
  int x = 0, y = 0;
  while (p < end && y < k->h) {
    uint8_t b = *p++;
    uint16_t col = k->palet[b >> 4];
    uint32_t run = (b & 15) + 1;
    if ((b & 15) == 15) {                      // panjang >= 16: varint
      uint32_t v = 0; int sh = 0; uint8_t c;
      do { c = *p++; v |= (uint32_t)(c & 0x7F) << sh; sh += 7; } while ((c & 0x80) && p < end);
      run = v + 16;
    }
    while (run && y < k->h) {                  // pecah per baris
      uint32_t n = min<uint32_t>(run, (uint32_t)(k->w - x));
      cv->fillRect(ox + x * s, oy + y * s, n * s, s, col);
      x += n; run -= n;
      if (x >= k->w) { x = 0; y++; }
    }
  }
}
// dipanggil tiap loop; true = klip sedang tampil (wajah tidak digambar)
static bool layaniKlip() {
  if (!klip) return false;
  uint32_t now = millis();
  if (klipNext && now < klipNext) return true;
  if (klipFrame >= klip->frames) {
    if (klipUlang) klipFrame = 0;
    else { klip = nullptr; popT = 0; return false; }   // selesai: kembali ke wajah
  }
  gambarFrameKlip(klip, klipFrame);
  blitToPanel();
  klipNext = now + klip->jeda[klipFrame];
  klipFrame++;
  return true;
}

// ---------------- serial ----------------
static char lineBuf[256]; static uint16_t lineLen = 0;
static void handleLine(char *s) {
  while (*s == ' ') s++;
  if (!*s) return;
  char cmd = s[0]; char *arg = s + 1; while (*arg == ' ') arg++;
  bool ok = true;
  switch (cmd) {
    case 'E': case 'e': {
      int id = -1;
      if (*arg >= '0' && *arg <= '9') id = atoi(arg);
      else for (int i = 0; i < EXPR_COUNT; i++) if (strcmp(arg, EXPR_NAMES[i]) == 0) { id = i; break; }
      if (id >= 0 && id < EXPR_COUNT) { setExpression(id); localReactUntil = 0; } else ok = false;
    } break;
    case 'T': case 't': talking = atoi(arg) != 0; if (!talking) stopSpeech(); break;
    case 'S': case 's': {                   // S <durasi_ms> <teks>  -> lip-sync mengikuti teks
      char *rest = arg; uint32_t ms = strtoul(arg, &rest, 10);
      while (*rest == ' ') rest++;
      startSpeech(ms, rest);
    } break;
    case 'M': case 'm': extLevel = constrain(atoi(arg), 0, 100) / 100.0f; extUntil = millis() + 250; break;
    case 'L': case 'l': {
      int x, y;
      if (sscanf(arg, "%d %d", &x, &y) == 2) { lookOn = true; lookTX = constrain(x, -100, 100) / 100.0f; lookTY = constrain(y, -100, 100) / 100.0f; }
      else lookOn = false;
    } break;
    case 'B': case 'b': blinkT = 0; break;
    case 'P': case 'p': break;
    case 'A': case 'a':                     // A 1 = kirim suara mic ke Jetson, A 0 = berhenti; A 1 L / A 1 R / A 1 B = slot kiri / kanan / rata-rata (uji)
#if PAKAI_MIK
      mikPilih = strchr(arg, 'L') || strchr(arg, 'l') ? 1 : strchr(arg, 'R') || strchr(arg, 'r') ? 2
               : strchr(arg, 'B') || strchr(arg, 'b') ? 0 : strchr(arg, 'O') || strchr(arg, 'o') ? 3 : MIK_PILIH;
      ok = mikSetel(atoi(arg) != 0);
#else
      ok = false;
#endif
      break;
    case 'G': case 'g': {                   // G <nama> [ulang] : putar klip ; G : berhenti
      if (!*arg) { klip = nullptr; break; }
      char nama[32] = {0}, opsi[16] = {0};
      sscanf(arg, "%31s %15s", nama, opsi);
      ok = mulaiKlip(nama, strcmp(opsi, "ulang") == 0);
    } break;
    default: ok = false;
  }
  if (cmd != 'M' && cmd != 'm') { Serial.print(ok ? "OK " : "ERR "); Serial.println(s); }
}
static void pollSerial() {
  while (Serial.available()) {
    char ch = (char)Serial.read(); lastSerialMs = millis();
    if (ch == '\n' || ch == '\r') {
      if (lineLen) {
        lineBuf[lineLen] = 0; handleLine(lineBuf); lineLen = 0;
#if PAKAI_MIK
        mikPerpanjang();
#endif
      }
    }
    else if (lineLen < sizeof(lineBuf) - 1) lineBuf[lineLen++] = ch;
  }
}

// ---------------- sentuhan ----------------
static bool wasPressed = false; static uint32_t lastTouchPoll = 0;
static void pollTouch() {
  if (!tp || millis() - lastTouchPoll < 30) return;
  lastTouchPoll = millis();
  uint16_t x[5], y[5], st[5]; uint8_t n = 0;
  esp_lcd_touch_read_data(tp);
  bool pressed = esp_lcd_touch_get_coordinates(tp, x, y, st, &n, 5) && n > 0 && !(x[0] == 1 && y[0] == 1);
  if (pressed && !wasPressed) {
    Serial.printf("TOUCH %u %u\n", (unsigned)x[0], (unsigned)y[0]);
    blinkT = 0;
    if (millis() - lastSerialMs > 10000) {           // tanpa komputer: reaksi lokal Senang 1,2 detik
      if (!localReactUntil) exprBeforeReact = exprId;
      setExpression(1); localReactUntil = millis() + 1400; startSpeech(700, "hai!");
    }
  }
  wasPressed = pressed;
}

// ---------------- setup & loop ----------------
static uint32_t lastFrameUs = 0, fpsT0 = 0, frames = 0; static uint64_t renderUs = 0, blitUs = 0;

void setup() {
  Serial.setTxBufferSize(4096);             // paket suara tidak menahan loop gambar
  Serial.begin(BAUD);
  DEV_I2C_Port port = DEV_I2C_Init();
  display_init(port);
  tp = touch_gt911_init(port);
  if (!gfx->begin()) Serial.println("ERR gfx->begin() gagal");
  uint16_t *buf = (uint16_t *)heap_caps_aligned_alloc(128, CANVAS_BYTES, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (!buf) { Serial.println("ERR kanvas: PSRAM tidak cukup"); while (true) delay(1000); }
  cv->useBuffer(buf);
  cv->begin(GFX_SKIP_OUTPUT_BEGIN);
  initBlit();
  gfx->fillScreen(C_BG);
  set_display_backlight(port, BRIGHTNESS);
  randomSeed(micros());
  target = makeExpr(0); cur = target.p;
  for (int i = 0; i < A_COUNT; i++) accentA[i] = 0;
  lastFrameUs = micros(); fpsT0 = millis();
  Serial.printf("OK RoboBookFaceP4 siap %dx%d skala %d sentuh %s blit %s\n", CW, CH, RENDER_SCALE,
                tp ? "ada" : "tidak ada", usePPA ? "PPA" : "CPU");
  Serial.printf("OK klip tersedia (%d):", JUMLAH_KLIP);
  for (int i = 0; i < JUMLAH_KLIP; i++) Serial.printf(" %s", DAFTAR_KLIP[i]->nama);
  Serial.println();
#if PAKAI_MIK
  mikMulai();
  Serial.printf("OK mik %s %s slot %s SCK %d WS %d SD %d %d Hz\n", mikSiap ? "siap" : "gagal",
                MIK_SUMBER == 1 ? "bawaan-ES8311" : "INMP441",
                MIK_KANAL == 1 ? "kiri" : mikPilih == 1 ? "kiri" : mikPilih == 2 ? "kanan" : mikPilih == 3 ? "otomatis" : "rata-rata",
                MIK_SUMBER == 1 ? 12 : MIK_SCK, MIK_SUMBER == 1 ? 10 : MIK_WS, MIK_SUMBER == 1 ? 11 : MIK_SD, MIK_RATE);
#endif
}

void loop() {
  pollSerial();
  pollTouch();
  if (localReactUntil && millis() > localReactUntil) { setExpression(exprBeforeReact); localReactUntil = 0; }
#if DEMO_WHEN_IDLE_MS > 0
  if (!klip && millis() - lastSerialMs > DEMO_WHEN_IDLE_MS && millis() - lastDemoMs > 2500) {
    static int demoKlip = 0;
    lastDemoMs = millis();
    if (exprId == EXPR_COUNT - 1 && JUMLAH_KLIP > 0 && demoKlip < JUMLAH_KLIP) { mulaiKlip(DAFTAR_KLIP[demoKlip++]->nama, false); return; }
    demoKlip = 0;
    setExpression((exprId + 1) % EXPR_COUNT);
    if (exprId == 4) startSpeech(2300, "Hai! Aku RoboBook, teman bacamu.");
    else if (exprId == 5) startSpeech(2300, "Pada suatu hari, ada kancil.");
  }
#endif
  if (layaniKlip()) { lastFrameUs = micros(); return; }
  uint32_t now = micros();
  float dt = (now - lastFrameUs) / 1e6f;
  if (dt < 1.0f / FPS_MAKS) return;
  lastFrameUs = now;
  update(fminf(dt, 0.1f));                  // batas 0,1 dtk: animasi tetap waktu-nyata walau FPS turun
  uint32_t t0 = micros();
  render();
  uint32_t t1 = micros();
  blitToPanel();
  renderUs += t1 - t0; blitUs += micros() - t1;
  frames++;
  if (millis() - fpsT0 >= 5000) {
    unsigned long n = frames ? frames : 1;
    Serial.printf("FPS %lu render %lums blit %lums\n", (unsigned long)(frames * 1000UL / (millis() - fpsT0)),
                  (unsigned long)(renderUs / n / 1000), (unsigned long)(blitUs / n / 1000));
    frames = 0; renderUs = 0; blitUs = 0; fpsT0 = millis();
  }
}
