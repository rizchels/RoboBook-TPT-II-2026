# Reference

Daftar pustaka (repository dan model open source) yang dipakai RoboBook TPT-II (2026).

Folder di sini yang berupa repository GitHub disimpan sebagai **git submodule** (tautan ke repository aslinya pada commit tertentu), jadi kode pihak lain tidak disalin ke repo ini. Klik foldernya di GitHub untuk membuka repository aslinya, atau ambil isinya dengan:

```bash
git submodule update --init --depth 1 Reference/<nama-folder>
```

Model di Hugging Face dan Ollama Library bukan repository GitHub, jadi cukup dicantumkan sebagai tautan.

| No | Sumber | Dipakai untuk | Tautan | Di folder ini |
|---|---|---|---|---|
| [1] | OpenAI, "openai/whisper-large-v3-turbo," Hugging Face | Model STT (speech-to-text) utama di PC | https://huggingface.co/openai/whisper-large-v3-turbo | – |
| [2] | OpenAI, "openai/whisper-large-v3," Hugging Face | Model dasar Whisper large-v3 | https://huggingface.co/openai/whisper-large-v3 | – |
| [3] | SYSTRAN, "faster-whisper: Faster Whisper transcription with CTranslate2," GitHub | Engine Whisper di container `robobook-whisper` | https://github.com/SYSTRAN/faster-whisper | [`faster-whisper/`](faster-whisper) |
| [4] | Qwen Team, "Qwen/Qwen3.5-9B," Hugging Face | LLM lokal untuk ngobrol, mendongeng, dan kuis | https://huggingface.co/Qwen/Qwen3.5-9B | – |
| [5] | Ollama, "qwen3.5 tags," Ollama Library (diakses 17 Desember 2026) | Versi Qwen 3.5 9B yang dijalankan di Ollama | https://ollama.com/library/qwen3.5/tags | – |
| [6] | Qwen Team, "Qwen/Qwen3-Embedding-0.6B," Hugging Face | Model embedding untuk pencarian isi buku | https://huggingface.co/Qwen/Qwen3-Embedding-0.6B | – |
| [7] | Ollama, "qwen3-embedding tags," Ollama Library | Versi embedding yang dijalankan di Ollama | https://ollama.com/library/qwen3-embedding/tags | – |
| [8] | rany2, "edge-tts," GitHub | TTS (text-to-speech) suara Bahasa Indonesia | https://github.com/rany2/edge-tts | [`edge-tts/`](edge-tts) |
| [9] | xinnan-tech, "xiaozhi-esp32-server," GitHub (diakses 17 Desember 2026) | Server percakapan suara di PC | https://github.com/xinnan-tech/xiaozhi-esp32-server | [`xiaozhi-esp32-server/`](xiaozhi-esp32-server) |
| [10] | JaidedAI, "EasyOCR," GitHub (diakses 18 Desember 2026) | OCR halaman buku hasil scan | https://github.com/JaidedAI/EasyOCR | [`EasyOCR/`](EasyOCR) |
| [11] | tesseract-ocr, "Tesseract OCR," GitHub (diakses 18 Desember 2026) | OCR cadangan | https://github.com/tesseract-ocr/tesseract | [`tesseract/`](tesseract) |

Commit yang ditautkan adalah commit terbaru di branch utama masing-masing repository pada 18 Desember 2026.
