"""
server.py - Whisper lokal untuk server xiaozhi (RoboBook Kelompok 114)

Meniru API OpenAI  POST /v1/audio/transcriptions  supaya xiaozhi bisa memakainya (ASR type: openai),
tapi suara TIDAK keluar dari PC: semuanya diproses di GPU PC sendiri.
Bahasa selalu dipaksa Indonesia (xiaozhi tidak mengirim parameter bahasa).

Setelan lewat environment (lihat docker-compose.yml):
  WHISPER_MODEL   large-v3-turbo | medium | small      (bawaan large-v3-turbo)
  WHISPER_DEVICE  cuda | cpu                            (bawaan cuda)
  WHISPER_LANG    id
  WHISPER_PROMPT  kalimat contoh supaya ejaan "Vision" dan nama buku benar
"""
import os
import tempfile
import time

from fastapi import FastAPI, File, Form, UploadFile
from faster_whisper import WhisperModel

MODEL = os.environ.get("WHISPER_MODEL", "large-v3-turbo")
DEVICE = os.environ.get("WHISPER_DEVICE", "cuda")
BAHASA = os.environ.get("WHISPER_LANG", "id")
PROMPT = os.environ.get("WHISPER_PROMPT", "Vision, ada buku cerita apa saja di perpustakaan?")

# Kalimat "hantu" yang sering muncul dari Whisper saat audionya hanya bising
HALUSINASI = ("terima kasih telah menonton", "terima kasih sudah menonton", "jangan lupa like",
              "sampai jumpa di video", "terima kasih.")

print(f"[Whisper] memuat {MODEL} di {DEVICE} ...", flush=True)
t0 = time.time()
model = WhisperModel(MODEL, device=DEVICE, compute_type="float16" if DEVICE == "cuda" else "int8")
print(f"[Whisper] siap dalam {time.time() - t0:.1f} dtk", flush=True)

app = FastAPI()


@app.get("/health")
def health():
    return {"status": "ok", "model": MODEL, "device": DEVICE, "bahasa": BAHASA}


@app.post("/v1/audio/transcriptions")
async def transkripsi(file: UploadFile = File(...), model_name: str = Form("", alias="model"),
                      language: str = Form(""), prompt: str = Form("")):
    data = await file.read()
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        f.write(data)
        jalur = f.name
    try:
        t0 = time.time()
        segmen, info = model.transcribe(jalur, language=language or BAHASA, beam_size=1,
                                        initial_prompt=prompt or PROMPT, vad_filter=False,
                                        condition_on_previous_text=False)
        teks = " ".join(s.text.strip() for s in segmen if s.no_speech_prob < 0.6).strip()
        if teks.lower().startswith(HALUSINASI):
            teks = ""
        print(f'[Whisper] {info.duration:.1f} dtk audio -> {time.time() - t0:.2f} dtk: "{teks}"', flush=True)
        return {"text": teks}
    finally:
        os.remove(jalur)
