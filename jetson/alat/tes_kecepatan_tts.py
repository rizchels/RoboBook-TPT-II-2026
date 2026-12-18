"""
tes_kecepatan_tts.py - ukur kecepatan VoxCPM di PC untuk beberapa nilai "steps".

Pakai:  ~/kelompok114/venv/bin/python ~/kelompok114/alat/tes_kecepatan_tts.py
        (opsi: --pc 192.168.50.1  --steps 10,7,5,3  --tanpa-putar)

Untuk tiap nilai steps: minta suara ke http://<pc>:8880/tts, catat lama pembuatannya, putar di speaker,
lalu tampilkan tabel. RTF = lama membuat / panjang suara. RTF di bawah 1 artinya suara jadi lebih cepat
daripada diputar, jadi robot bisa bicara tanpa jeda antar kalimat.
"""
import argparse
import io
import json
import subprocess
import time
import urllib.request
import wave
from pathlib import Path

TEKS = "Halo, aku RoboBook. Mau baca buku apa hari ini? Aku punya banyak cerita seru untukmu."
SPEAKER = "plughw:CARD=HDA,DEV=3"


def minta(url, teks, steps):
    body = {"text": teks}
    if steps:
        body["steps"] = steps
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=300) as r:
        data = r.read()
    return data, time.monotonic() - t0


def main():
    ap = argparse.ArgumentParser(description="Ukur kecepatan VoxCPM")
    ap.add_argument("--pc", default="192.168.50.1")
    ap.add_argument("--steps", default="10,7,5,3")
    ap.add_argument("--teks", default=TEKS)
    ap.add_argument("--tanpa-putar", action="store_true")
    a = ap.parse_args()
    url = f"http://{a.pc}:8880/tts"
    folder = Path(__file__).resolve().parent.parent / "log"
    folder.mkdir(exist_ok=True)

    print("Pemanasan (hasil ini tidak dihitung) ...")
    try:
        minta(url, "Halo.", None)
    except Exception as e:
        raise SystemExit(f"Server TTS tidak bisa dihubungi di {url}: {e}")

    hasil = []
    for s in [int(x) for x in a.steps.split(",") if x.strip()]:
        print(f"\n== steps {s} ==")
        try:
            data, lama = minta(url, a.teks, s)
        except Exception as e:
            print(f"   gagal: {e}")
            continue
        if data[:4] != b"RIFF":
            print(f"   balasan bukan WAV ({len(data)} byte)")
            continue
        with wave.open(io.BytesIO(data)) as w:
            durasi = w.getnframes() / w.getframerate()
        nama = folder / f"tts_steps_{s}.wav"
        nama.write_bytes(data)
        rtf = lama / durasi if durasi else 0
        print(f"   dibuat {lama:.1f} dtk | suara {durasi:.1f} dtk | RTF {rtf:.2f}")
        hasil.append((s, lama, durasi, rtf))
        if not a.tanpa_putar:
            print("   memutar ... dengarkan kualitasnya")
            subprocess.run(["aplay", "-q", "-D", SPEAKER, str(nama)])

    print("\n== Ringkasan ==")
    print(" steps | dibuat (dtk) | suara (dtk) | RTF")
    for s, lama, durasi, rtf in hasil:
        print(f" {s:5d} | {lama:12.1f} | {durasi:11.1f} | {rtf:.2f}" + ("  <- tanpa jeda" if rtf < 1 else ""))
    print(f"\nRekaman tersimpan di {folder}/tts_steps_*.wav (putar ulang: aplay -D {SPEAKER} <file>)")


if __name__ == "__main__":
    main()
