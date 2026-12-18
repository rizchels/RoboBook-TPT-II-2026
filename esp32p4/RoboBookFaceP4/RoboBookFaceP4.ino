/*
 * RoboBookFaceP4.ino  (RoboBook, Kelompok 114 TPT ITB)
 * Wajah robot 12 ekspresi untuk ESP32-P4 + Waveshare 7-DSI-TOUCH-A (720x1280, MIPI-DSI, touch GT911/GT9271).
 * Parameter ekspresi SAMA dengan web/face-engine.js dan esp32/RoboBookFace.ino.
 *
 * Disusun mengikuti contoh resmi Waveshare ESP32-P4-Platform (examples/arduino, HelloWorld & Drawing_board):
 *   - Arduino-ESP32 core 3.3.11, board "ESP32P4 Dev Module"
 *   - Tools > PSRAM: Enabled ; Flash Size: 16MB ; Partition: "3MB APP/9.9MB FATFS"
 *   - Tools > Chip Variant: sesuaikan revisi chip (v3.00 ke atas = "v3.00 or newer", board lama v1.x = "Before v3.00")
 *   - Library SUDAH DIBAWA di folder src/ (Arduino_GFX 1.6.0 versi Waveshare + driver layar/sentuh).
 *     Tidak perlu install library apa pun dari Library Manager.
 *
 * Gambar dirender ke kanvas landscape di PSRAM, lalu disalin (diputar) ke framebuffer panel yang aslinya portrait.
 *
 * Protokol serial BAUD (pengaturan.h, 2000000 bila mic dipakai) lewat port Type-C UART (CH343),
 * satu perintah per baris (dikirim robobook_face.py):
 *   E <nama|0..11>  ganti ekspresi      T 0|1  mulut bicara prosedural      M <0..100> level mulut dari audio
 *   L <x> <y>       arah pandang -100..100, "L" saja = lepas                B  kedip      P  ping
 *   S <ms> <teks>   lip-sync: bentuk mulut mengikuti huruf teks, direntangkan selama <ms> (0 = perkiraan)
 *                   contoh di Serial Monitor:  S 1500 Hai! Aku RoboBook
 *   G <nama>        putar klip animasi sekali ; "G <nama> ulang" berulang ; "G" saja = berhenti
 *                   klip dibuat dari GIF/PNG dengan tools/png_ke_klip.py (lihat README)
 *   A 1|0           mulai/berhenti kirim suara mic INMP441 (mik.h); berhenti sendiri bila Jetson diam 12 dtk
 * Pesan keluar: "OK ..." , "TOUCH x y" saat layar disentuh, "FPS n render a ms blit b ms" tiap 5 detik.
 */
/*
 * Isi folder:
 *   RoboBookFaceP4.ino        file ini (hanya penjelasan, sengaja tanpa kode)
 *   pengaturan.h              RENDER_SCALE, FLIP_180, BRIGHTNESS, DEMO_WHEN_IDLE_MS, pin mic
 *   mik.h                     mic I2S -> paket suara biner lewat Serial (A5 5A seq len PCM)
 *   RoboBookFaceP4_main.cpp   kode wajah
 *   src/gfx/                  Arduino_GFX 1.6.0 (BSD, lihat LICENSE_Arduino_GFX.txt)
 *   src/displays/             driver panel + sentuh GT911 dari Waveshare (Apache-2.0, lihat NOTICE)
 *
 * Kode sengaja ditaruh di file .cpp, bukan di .ino, supaya Arduino IDE tidak membuat prototype otomatis
 * yang sering error pada fungsi yang memakai struct buatan sendiri.
 */
