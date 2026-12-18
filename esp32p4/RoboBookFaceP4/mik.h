// mik.h : mikrofon untuk RoboBookFaceP4.
//   MIK_SUMBER 1 : mic bawaan board ESP32-P4-NANO lewat codec ES8311 (I2C 7/8, I2S MCLK13 BCLK12 WS10 DIN11)
//   MIK_SUMBER 0 : INMP441 eksternal di MIK_SCK/MIK_WS/MIK_SD (satu atau dua mic, MIK_DUA)
// Suara 16 kHz 16 bit mono dikirim lewat Serial yang sama dengan perintah wajah, sebagai paket biner:
//   A5 5A <seq lo> <seq hi> <len lo> <len hi> <len byte PCM int16 little-endian>
// Teks dari ESP32 selalu ASCII, jadi byte 0xA5 tidak pernah muncul di teks; robobook_face.py
// memisahkan paket suara dari baris teks berdasarkan penanda itu.
// Paket hanya dikirim setelah "A 1" dan berhenti sendiri kalau Jetson diam > 12 detik
// (robobook_face.py mengirim ping "P" tiap 5 detik).
#pragma once
#if PAKAI_MIK
#include <ESP_I2S.h>

static I2SClass mikI2S;
static volatile bool mikAktif = false;
static volatile uint32_t mikSampai = 0;
static bool mikSiap = false;
#ifndef MIK_SUMBER
#define MIK_SUMBER 0
#endif
#ifndef MIK_PILIH
#define MIK_PILIH 0
#endif
static volatile int mikPilih = MIK_PILIH;          // 0 = rata-rata, 1 = slot kiri, 2 = slot kanan, 3 = yang lebih keras

#ifndef MIK_DUA
#define MIK_DUA 0
#endif
#if MIK_SUMBER == 1
#define MIK_KANAL 2                                 // ES8311: bingkai I2S stereo 16 bit, ADC mono di salah satu slot
#else
#define MIK_KANAL (MIK_DUA ? 2 : 1)
#endif

#if MIK_SUMBER == 1
// ---------------- ES8311 (diringkas dari driver es8311 resmi Espressif, esp-bsp) ----------------
#include <driver/i2c_master.h>
#define ES_MCLK 13
#define ES_BCLK 12
#define ES_WS 10
#define ES_DOUT 9                                   // ESP -> codec (speaker, tidak dipakai)
#define ES_DIN 11                                   // codec -> ESP (mic)
#define ES_ALAMAT 0x18
#define ES_PA 53                                    // enable penguat speaker NS4150B
extern DEV_I2C_Port handle;                         // bus I2C internal (7/8) yang sudah dibuka DEV_I2C_Init()
static i2c_master_dev_handle_t esDev = nullptr;
static esp_err_t esTulis(uint8_t reg, uint8_t v) {
  uint8_t b[2] = {reg, v};
  return i2c_master_transmit(esDev, b, 2, 100);
}
static esp_err_t esBaca(uint8_t reg, uint8_t *v) { return i2c_master_transmit_receive(esDev, &reg, 1, v, 1, 100); }
#define ES_CEK(x) do { esp_err_t e_ = (x); if (e_ != ESP_OK) return e_; } while (0)
static esp_err_t esMulai() {
  if (!esDev) {
    i2c_device_config_t c = {};
    c.dev_addr_length = I2C_ADDR_BIT_LEN_7;
    c.device_address = ES_ALAMAT;
    c.scl_speed_hz = 100000;
    ES_CEK(i2c_master_bus_add_device(handle.bus, &c, &esDev));
  }
  uint8_t r;
  ES_CEK(esTulis(0x00, 0x1F)); delay(20);           // reset
  ES_CEK(esTulis(0x00, 0x00));
  ES_CEK(esTulis(0x00, 0x80));                       // power on
  ES_CEK(esTulis(0x01, 0x3F));                       // semua clock aktif, MCLK dari pin MCLK
  ES_CEK(esBaca(0x06, &r)); ES_CEK(esTulis(0x06, r & ~0x20));
  // pembagi clock untuk MCLK 4,096 MHz (256 x 16 kHz): pre_div 1, mult 1x, osr 0x10, bclk_div 4, lrck 0x00FF
  ES_CEK(esBaca(0x02, &r)); ES_CEK(esTulis(0x02, r & 0x07));
  ES_CEK(esTulis(0x03, 0x10));
  ES_CEK(esTulis(0x04, 0x10));
  ES_CEK(esTulis(0x05, 0x00));
  ES_CEK(esBaca(0x06, &r)); ES_CEK(esTulis(0x06, (r & 0xE0) | 3));
  ES_CEK(esBaca(0x07, &r)); ES_CEK(esTulis(0x07, r & 0xC0));
  ES_CEK(esTulis(0x08, 0xFF));
  ES_CEK(esBaca(0x00, &r)); ES_CEK(esTulis(0x00, r & 0xBF));   // slave, format I2S
  ES_CEK(esTulis(0x09, 0x0C));                       // SDP in 16 bit
  ES_CEK(esTulis(0x0A, 0x0C));                       // SDP out 16 bit
  ES_CEK(esTulis(0x0D, 0x01));                       // nyalakan rangkaian analog
  ES_CEK(esTulis(0x0E, 0x02));                       // PGA + modulator ADC aktif
  ES_CEK(esTulis(0x12, 0x02));                       // DAC (speaker) dimatikan: kita hanya merekam
  ES_CEK(esTulis(0x13, 0x10));
  ES_CEK(esTulis(0x31, 0x60));                       // DAC dibisukan
  ES_CEK(esTulis(0x32, 0x00));                       // volume DAC 0
  ES_CEK(esTulis(0x1C, 0x6A));                       // buang DC offset, lewati equalizer ADC
  ES_CEK(esTulis(0x37, 0x08));
  ES_CEK(esTulis(0x17, 0xC8));                       // volume ADC
  ES_CEK(esTulis(0x14, 0x1A));                       // mic analog, PGA maksimal
  ES_CEK(esTulis(0x16, MIK_ES_GAIN));                // penguat mic: 0 = 0 dB ... 7 = 42 dB
  return ESP_OK;
}
#endif

static void mikTugas(void *) {
  const int N = MIK_RATE / 50;                       // 20 ms per paket
#if MIK_SUMBER == 1
  static int16_t mentah[2 * (MIK_RATE / 50)];
  const int perSampel = 2 * 2;
#else
  static int32_t mentah[MIK_KANAL * (MIK_RATE / 50)];
  const int perSampel = 4 * MIK_KANAL;
#endif
  static uint8_t paket[6 + 2 * (MIK_RATE / 50)];
  uint16_t seq = 0;
  for (;;) {
    size_t dapat = mikI2S.readBytes((char *)mentah, sizeof(mentah));
    if (!dapat) { vTaskDelay(pdMS_TO_TICKS(10)); continue; }
    if (!mikAktif || (int32_t)(millis() - mikSampai) > 0) continue;   // tetap dibaca supaya buffer I2S tidak penuh
    int n = min<int>(N, dapat / perSampel);
    paket[0] = 0xA5; paket[1] = 0x5A;
    paket[2] = seq & 0xFF; paket[3] = seq >> 8;
    paket[4] = (2 * n) & 0xFF; paket[5] = (2 * n) >> 8;
#if MIK_SUMBER == 1 || MIK_DUA
    int pilih = mikPilih;
    if (pilih == 3) {                                // pilih slot yang berisi suara (slot satunya biasanya kosong)
      int64_t eL = 0, eR = 0;
      for (int i = 0; i < n; i++) { eL += abs((int32_t)mentah[2 * i]); eR += abs((int32_t)mentah[2 * i + 1]); }
      pilih = eL >= eR ? 1 : 2;
    }
#endif
    for (int i = 0; i < n; i++) {
#if MIK_SUMBER == 1
      int32_t v = pilih == 1 ? mentah[2 * i] : pilih == 2 ? mentah[2 * i + 1]
                : ((int32_t)mentah[2 * i] + mentah[2 * i + 1]) / 2;
#elif MIK_DUA
      int32_t v = pilih == 1 ? mentah[2 * i] >> MIK_GESER
                : pilih == 2 ? mentah[2 * i + 1] >> MIK_GESER
                : ((mentah[2 * i] >> 1) + (mentah[2 * i + 1] >> 1)) >> MIK_GESER;   // rata-rata kiri & kanan
#else
      int32_t v = mentah[i] >> MIK_GESER;
#endif
      if (v > 32767) v = 32767; else if (v < -32768) v = -32768;
      paket[6 + 2 * i] = v & 0xFF; paket[7 + 2 * i] = (v >> 8) & 0xFF;
    }
    Serial.write(paket, 6 + 2 * n);                 // satu kali tulis = tidak terselip teks lain
    seq++;
  }
}

static void mikMulai() {
#if MIK_SUMBER == 1
  pinMode(ES_PA, OUTPUT);                            // penguat speaker NS4150B mati, supaya speaker board tidak berdesis
  digitalWrite(ES_PA, LOW);
  mikI2S.setPins(ES_BCLK, ES_WS, -1, ES_DIN, ES_MCLK);   // hanya terima (mic), tidak kirim ke speaker
  bool ok = mikI2S.begin(I2S_MODE_STD, MIK_RATE, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO, I2S_STD_SLOT_BOTH);
  if (ok) {                                          // MCLK sudah jalan, baru atur codec
    esp_err_t e = esMulai();
    if (e != ESP_OK) {
      Serial.printf("ERR mik: ES8311 tidak menjawab di I2C (%s), dicoba lagi saat A 1\n", esp_err_to_name(e));
      mikI2S.end();
      return;
    }
  }
#else
  mikI2S.setPins(MIK_SCK, MIK_WS, -1, MIK_SD);
#if MIK_DUA
  bool ok = mikI2S.begin(I2S_MODE_STD, MIK_RATE, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO, I2S_STD_SLOT_BOTH);
#else
  bool ok = mikI2S.begin(I2S_MODE_STD, MIK_RATE, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT);
#endif
#endif
  if (!ok) {
    Serial.printf("ERR mik: I2S gagal dimulai (%s), dicoba lagi saat A 1\n", esp_err_to_name(mikI2S.lastError()));
    return;
  }
  xTaskCreatePinnedToCore(mikTugas, "mik", 4096, nullptr, 5, nullptr, 0);
  mikSiap = true;
}

// dipanggil tiap ada baris dari Jetson
static void mikPerpanjang() { mikSampai = millis() + 12000; }
static bool mikSetel(bool on) {
  if (on && !mikSiap) mikMulai();                    // kadang gagal saat baru menyala: coba lagi
  mikAktif = on; mikPerpanjang(); return mikSiap || !on;
}
#endif
