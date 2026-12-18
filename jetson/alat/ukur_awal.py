"""
ukur_awal.py  (RoboBook, Kelompok 114)
======================================
Mengukur bagian mana yang lambat saat robot baru menyala. Tiap bagian dicoba DUA kali:
kalau percobaan pertama jauh lebih lama dari yang kedua, bagian itu "dingin" saat awal.

Jalankan di Jetson (robot boleh sedang menyala, tidak mengganggu percakapannya):
    python3 ~/kelompok114/alat/ukur_awal.py
    python3 ~/kelompok114/alat/ukur_awal.py --pc 192.168.50.1      (alamat PC ditulis sendiri)

Yang diukur:
  1. Whisper di PC (port 9000)        : 1 dtk desis pelan -> teks
  2. Edge TTS di tts-baca (port 8881) : "Halo." -> WAV
  3. LLM "Otomatis" (port 8881 /v1)   : Groq, atau AI lokal kalau Groq sedang diistirahatkan
  4. Otak xiaozhi (port 8100)         : sambungan baru + pertanyaan pendek sampai suara pertama
Hanya teks pendek yang dikirim; tidak ada suara anak.
"""
import argparse
import io
import json
import os
import subprocess
import sys
import time
import urllib.request
import uuid
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "robobook_face"))


def alamat_pc() -> str:
    pc_sh = os.path.join(HERE, "..", "pc.sh")
    if os.path.isfile(pc_sh):
        try:
            ip = subprocess.run(["bash", pc_sh], capture_output=True, text=True, timeout=10).stdout.strip()
            if ip:
                return ip.splitlines()[-1]
        except Exception:
            pass
    return "192.168.50.1"


def http(url: str, data=None, jenis="application/json", batas=90.0) -> bytes:
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": jenis})
    with urllib.request.urlopen(req, timeout=batas) as r:
        return r.read()


def ukur(fungsi):
    t0 = time.monotonic()
    try:
        ket = fungsi()
        return time.monotonic() - t0, ket or ""
    except Exception as e:
        return None, "GAGAL: {}".format(e)


def whisper(pc: str):
    pcm = bytes(bytearray((i * 37) % 7 for i in range(32000)))   # 1 dtk desis sangat pelan, 16 kHz
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(pcm)
    batas = uuid.uuid4().hex
    badan = (("--{0}\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\nid\r\n"
              "--{0}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.wav\"\r\n"
              "Content-Type: audio/wav\r\n\r\n").format(batas).encode() + b.getvalue() + "\r\n--{}--\r\n".format(batas).encode())
    return lambda: "teks: " + repr(json.loads(http("http://{}:9000/v1/audio/transcriptions".format(pc), badan,
                                                   "multipart/form-data; boundary=" + batas, 30)).get("text", ""))


def edge(pc: str):
    return lambda: "{} kB".format(len(http("http://{}:8881/tts".format(pc), json.dumps({"text": "Halo."}).encode())) // 1024)


def llm(pc: str):
    isi = {"model": "otomatis", "stream": False, "max_tokens": 10, "temperature": 0.2,
           "messages": [{"role": "user", "content": "Jawab satu kata saja: siap."}]}
    return lambda: "model " + json.loads(http("http://{}:8881/v1/chat/completions".format(pc),
                                              json.dumps(isi).encode(), batas=240)).get("model", "?")


def xiaozhi(pc: str, port: int):
    from otak_xiaozhi import WsKlien
    url = "ws://{}:{}/xiaozhi/v1/".format(pc, port)
    hasil = []
    t0 = time.monotonic()
    ws = WsKlien(url, {"Authorization": "Bearer robobook", "Protocol-Version": "1", "Device-Id": "02:00:00:b0:0c:15",
                       "Client-Id": str(uuid.uuid4())}, timeout=10.0)
    ws.sock.settimeout(40.0)
    try:
        ws.kirim_teks(json.dumps({"type": "hello", "version": 1, "transport": "websocket",
                                  "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1,
                                                   "frame_duration": 60}}))
        while True:
            jenis, isi = ws.terima()
            if jenis == "teks" and '"hello"' in isi:
                break
        print("  {:<40} {:>8}".format("Otak xiaozhi: sambung + hello", "{:.2f} dtk".format(time.monotonic() - t0)))
        for no in (1, 2):
            t1 = time.monotonic()
            ws.kirim_teks(json.dumps({"type": "listen", "state": "detect", "text": "Ini tes. Jawab satu kata saja: siap."}))
            suara = kalimat = None
            while time.monotonic() - t1 < 40:
                jenis, isi = ws.terima()
                if jenis == "biner":
                    suara = suara or time.monotonic() - t1
                elif '"sentence_start"' in isi:
                    kalimat = kalimat or time.monotonic() - t1
                elif '"tts"' in isi and '"stop"' in isi:
                    break
            suara = suara or kalimat   # tanpa suara sama sekali: pakai waktu teks kalimat pertama
            hasil.append(suara)
            print("  {:<40} {:>8}  selesai {:.1f} dtk".format("Otak xiaozhi (suara pertama) #{}".format(no),
                  "{:.2f} dtk".format(suara) if suara else "-", time.monotonic() - t1), flush=True)
            time.sleep(1.0)
    finally:
        ws.tutup()
    return hasil


def main():
    ap = argparse.ArgumentParser(description="Ukur bagian yang lambat saat RoboBook baru menyala")
    ap.add_argument("--pc", default=None, help="alamat PC (bawaan: dari ~/kelompok114/pc.sh)")
    ap.add_argument("--xz-port", type=int, default=8100)
    a = ap.parse_args()
    pc = a.pc or alamat_pc()
    print("PC:", pc)
    pasangan = []   # (nama, percobaan 1, percobaan 2) dalam detik, None = gagal
    for nama, f in (("Whisper di PC", whisper(pc)), ("Edge TTS (tts-baca)", edge(pc)), ("LLM Otomatis", llm(pc))):
        d = []
        for no in (1, 2):
            dt, ket = ukur(f)
            d.append(dt)
            print("  {:<40} {:>8}  {}".format("{} #{}".format(nama, no), "{:.2f} dtk".format(dt) if dt is not None else "-",
                                             ket), flush=True)
        pasangan.append((nama, d[0], d[1]))
    try:
        d = xiaozhi(pc, a.xz_port)
        pasangan.append(("Otak xiaozhi", d[0], d[1]))
    except Exception as e:
        print("  Otak xiaozhi GAGAL:", e)

    print("\nKesimpulan:")
    ada = False
    for nama, d1, d2 in pasangan:
        if d1 is None or d2 is None:
            ada = True
            print("  GAGAL: {} (lihat baris di atas)".format(nama))
        elif d1 > 1.5 and d1 > 2 * d2:
            ada = True
            print("  DINGIN SAAT AWAL: {} ({:.1f} dtk, lalu {:.1f} dtk)".format(nama, d1, d2))
        elif d2 > 3.0:
            ada = True
            print("  LAMBAT TERUS: {} ({:.1f} dtk)".format(nama, d2))
    if not ada:
        print("  Semua bagian sudah cepat (tidak ada yang dingin).")
    print("Kirim semua tulisan di atas ke Claude kalau masih ada yang lambat.")


if __name__ == "__main__":
    main()
