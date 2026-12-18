# RoboBook TPT-II (2026)

RoboBook adalah robot pustaka untuk anak, dibuat Regu 114 pada mata kuliah Tugas Proyek Teknik (TPT-II) 2026. Anak bisa memanggil robot dengan kata **"Vision"**, ngobrol tentang buku, minta dibacakan buku seperti mendongeng, dan main kuis tentang isi buku. Buku dipilih lewat layar menu sentuh, dan wajah robot menampilkan ekspresi sesuai suasana percakapan.

Semua pemrosesan suara anak (STT) dan LLM berjalan lokal di PC. Yang keluar ke internet hanya teks jawaban untuk dibuat suaranya oleh Edge TTS.

## Gambaran sistem

```
Mic USB (Jetson) ─ stt_service ─ Whisper di PC :9000 ─ wake word "Vision"
   └─ otak_xiaozhi (Jetson) ─ xiaozhi-esp32-server di PC :8100 ─ LLM Qwen 3.5 9B (Ollama, lokal)
        └─ jawaban + emosi ─ speaker Jetson + wajah ESP32-P4 (USB serial)
Baca buku / kuis : Jetson ─ tts-baca di PC :8881 (/cerita, /kuis, /tts, Edge TTS id-ID)
Buku baru        : web pustakawan ─ webhook n8n ─ OCR + embedding (qwen3-embedding) ─ PostgreSQL/pgvector
                   ─ MQTT robobook/buku + robobook/sampul ─ daftar buku di robot
Menu sentuh      : robobook_main.py + web/menu.html (kiosk di Jetson)
```

| Perangkat | Isi |
|---|---|
| PC (Windows, GPU NVIDIA) | Docker: xiaozhi-esp32-server, Whisper (faster-whisper large-v3-turbo), Ollama (qwen3.5:9b, qwen3-embedding), tts-baca, n8n, PostgreSQL + pgvector, Mosquitto MQTT |
| Jetson Orin Nano | Pengatur alur, STT client, klien xiaozhi, menu sentuh, mic + speaker USB |
| ESP32-P4-Module-DEV-KIT | Layar wajah robot (ekspresi + animasi mulut), tersambung USB ke Jetson |

## Isi repo

| Folder | Isi |
|---|---|
| [`jetson/`](jetson) | Program di Jetson: `robobook_main.py` (pengatur alur + server menu), `otak_xiaozhi.py` (klien xiaozhi), `alat_buku.py` (MCP tools: cari/buka/bacakan buku, kuis, isi buku), `robobook_face.py` (wajah), `stt/stt_service.py` (telinga: mic, VAD, Whisper, wake word), `stt_mqtt.py`, `buku_mqtt.py`, `kuis.py`, `modul_robobook.py`, `web/menu.html`, skrip `skrip/` (nyalakan, matikan, pasang, setelan audio), alat uji `alat/` |
| [`pc/`](pc) | Server di PC: `docker-compose.yml`, `whisper/` (Whisper lokal, API mirip OpenAI), `tts_baca/` (membacakan buku, mendongeng, kuis, proxy LLM ke Ollama), `data/` (setelan xiaozhi + prompt robot), `n8n/` (workflow *Robobook Buku Otomatis* dan *Robobook Cari Isi Buku*), `uji/` (halaman uji di browser) |
| [`esp32p4/`](esp32p4) | Firmware wajah `RoboBookFaceP4/` (Arduino, ESP32-P4) dan file `.bin` siap flash di `firmware/` |
| [`web_pustakawan/`](web_pustakawan) | `pdf_pipeline.py`: pipeline PDF buku (teks PyMuPDF, OCR EasyOCR dengan cadangan Tesseract) |
| [`dokumentasi/`](dokumentasi) | Dokumentasi Teknis + As Built Drawing (PDF dan DOCX), semua gambar dokumentasi, Form Pengujian Lapangan, foto robot dan simulasi tampilan |
| [`Reference/`](Reference) | Daftar pustaka: repository open source yang dipakai (sebagai git submodule) dan tautan model AI |

## Cara menjalankan (ringkas)

**PC** (dari folder `pc/`):

```powershell
docker compose up -d --build
```

Isi setelan di `pc/data/.config.yaml` dulu (alamat IP dan kunci diganti placeholder di repo ini). Workflow n8n diimpor dari `pc/n8n/*.json`.

**Jetson** (program dipasang di `~/kelompok114` dengan venv sendiri, lihat `jetson/skrip/pasang.sh`):

```bash
bash ~/kelompok114/nyalakan.sh   # menyalakan STT, otak, wajah, dan menu kiosk
bash ~/kelompok114/matikan.sh    # mematikan program RoboBook saja
```

**ESP32-P4**: flash `esp32p4/firmware/RoboBookFaceP4_mikbawaan_chip-sebelum-v3.bin` di alamat `0x0` (pilih file `chip-v3` untuk chip revisi 3), atau compile `esp32p4/RoboBookFaceP4/` dengan Arduino core ESP32 3.3.x.

Penjelasan lengkap tiap bagian ada di [`dokumentasi/Dokumentasi_Teknis_RoboBook_Rizky_revisi4.pdf`](dokumentasi/Dokumentasi_Teknis_RoboBook_Rizky_revisi4.pdf).

## Lisensi pihak ketiga

- Library grafis dan driver layar di `esp32p4/RoboBookFaceP4/src/` berasal dari Arduino_GFX, Waveshare, dan Espressif esp-bsp (Apache-2.0); lisensi dan asal-usulnya ada di `src/gfx/LICENSE_Arduino_GFX.txt` dan `src/displays/NOTICE`.
- Repository di `Reference/` hanya tautan (submodule) dan tetap memakai lisensi masing-masing.
