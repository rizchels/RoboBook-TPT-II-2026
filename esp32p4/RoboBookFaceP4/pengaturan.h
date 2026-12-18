// pengaturan.h : satu-satunya file yang biasanya perlu diubah.
#pragma once

// ---------------- tampilan ----------------
#define RENDER_SCALE 1          // 1 = gambar 1280x720 (tajam). 2 = 640x360 lalu diperbesar 2x (lebih ringan).
                                // Lihat baris "FPS ... render ..ms" di Serial Monitor: kalau render > 25 ms, pakai 2.
#define FLIP_180 0              // 1 kalau wajah tampil terbalik (atas-bawah)
#define BRIGHTNESS 230          // kecerahan lampu latar 0..255
#define WARNA_LATAR 0x0D1B33    // warna latar (RRGGBB). Biru gelap = 0x0D1B33, hitam = 0x000000

// ---------------- kecepatan ----------------
#define FPS_MAKS 50             // batas atas frame per detik. Panel 7-DSI-TOUCH-A refresh sekitar 57 Hz,
                                // jadi di atas itu tidak ada gunanya.
#define KECEPATAN_TRANSISI 13   // makin besar makin cepat pindah ekspresi. 9 = lembut, 13 = sigap, 20 = sangat cepat
#define PAKAI_PPA 1             // 1 = putar & perbesar gambar pakai hardware PPA (cepat).
                                // Ubah ke 0 kalau gambar tampil cermin/rusak, lalu laporkan.

// ---------------- lain-lain ----------------
#define DEMO_WHEN_IDLE_MS 15000 // putar semua ekspresi bila 15 dtk tanpa data serial (uji tanpa laptop). 0 = mati
#define BAUD 2000000           // HARUS sama dengan --esp-baud di Jetson. 2000000 perlu untuk suara mic.
                                // Kalau mic tidak dipakai (PAKAI_MIK 0) boleh kembali ke 115200.

// ---------------- mikrofon ----------------
// Kabel: VDD->3V3, GND->GND, SCK->MIK_SCK, WS->MIK_WS, SD->MIK_SD (dua mic: kelima pin itu paralel)
//        L/R mic 1 -> GND (kanal kiri), L/R mic 2 -> 3V3 (kanal kanan)
// Suara dikirim ke Jetson lewat kabel serial yang sama, hanya setelah Jetson mengirim "A 1".
#define PAKAI_MIK 1             // 0 = tanpa mikrofon
#define MIK_SUMBER 1            // 1 = mic bawaan board (codec ES8311, tanpa kabel), 0 = INMP441 eksternal di pin bawah
#define MIK_ES_GAIN 4           // penguat mic bawaan: 0 = 0 dB, 1 = 6 dB ... 7 = 42 dB (tiap langkah 6 dB)
#define MIK_SCK 20              // BCLK
#define MIK_WS 21               // LRCLK
#define MIK_SD 22               // data dari mic
#define MIK_DUA 1               // 1 = baca dua slot I2S (kiri+kanan), 0 = satu slot saja
#define MIK_PILIH 1             // slot: 0 = rata-rata kiri+kanan (stereo 2 mic), 1 = kiri, 2 = kanan, 3 = otomatis
                                // Jetson bisa menimpa ini tiap kali: --mic-slot B/L/R/O (jalankan.sh SLOT=...)
                                // INMP441 di board ini (2026-10-27): mic dengan L/R ke GND masuk slot KANAN.
#define MIK_RATE 16000          // Whisper bekerja di 16 kHz
#define MIK_GESER 14            // sampel 32 bit digeser ke 16 bit. Lebih kecil = lebih keras (13 = 2x, 12 = 4x)
