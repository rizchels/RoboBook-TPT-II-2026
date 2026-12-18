"""
cek_mic.py - cek dua mic INMP441 di ESP32-P4 langsung lewat kabel USB (tanpa STT, tanpa menu).

Pakai:  ~/kelompok114/venv/bin/python ~/kelompok114/alat/cek_mic.py
        (opsi: --port /dev/ttyACM0  --detik 4)
Syarat: robobook_main.py / jalankan.sh / service lama TIDAK sedang memakai port ESP32
        (jalankan demo_mulai.sh dulu).

Untuk tiap slot (L = mic dengan L/R ke 3V3, R = mic dengan L/R ke GND, B = rata-rata keduanya)
skrip meminta suara selama beberapa detik, menampilkan level, dan menyimpan rekaman ~/kelompok114/log/cek_<slot>.wav.
"""
import argparse
import glob
import struct
import sys
import time
import wave
from pathlib import Path

import numpy as np
import serial

RATE = 16000
SLOT = {"R": "mic 1 (L/R ke GND)", "L": "mic 2 (L/R ke 3V3)", "B": "rata-rata 2 mic (stereo)"}


def nilai(x):
    """puncak, rata-rata (RMS), dan persen energi di pita suara manusia (300-3400 Hz).
    Suara asli biasanya > 30%. Dengung, DC, atau sinyal dari pin yang mengambang hampir 0%."""
    f = x.astype(np.float64)
    puncak = int(np.abs(f).max())
    rms = float(np.sqrt(np.mean(f ** 2)))
    spek = np.abs(np.fft.rfft(f - f.mean())) ** 2
    hz = np.fft.rfftfreq(f.size, 1 / RATE)
    total = spek.sum() + (f.mean() ** 2) * f.size * f.size   # DC ikut dihitung sebagai "bukan suara"
    persen = 100 * spek[(hz >= 300) & (hz <= 3400)].sum() / total if total > 0 else 0
    return puncak, rms, persen


def cari_port(port):
    if port != "auto":
        return port
    ada = sorted(glob.glob("/dev/ttyACM*")) + sorted(glob.glob("/dev/ttyUSB*"))
    if not ada:
        sys.exit("ESP32 tidak terdeteksi. Cek kabel USB-C (port UART) ESP32-P4.")
    return ada[0]


class Pembaca:
    """Pisahkan paket suara (A5 5A seq len PCM) dari baris teks ESP32."""

    def __init__(self, ser):
        self.ser, self.buf, self.teks = ser, b"", b""

    def baca(self, detik):
        pcm, akhir = [], time.time() + detik
        while time.time() < akhir:
            self.buf += self.ser.read(4096)
            while self.buf:
                i = self.buf.find(b"\xa5\x5a")
                if i != 0:
                    potong = self.buf if i < 0 else self.buf[:i]
                    self._teks(potong)
                    self.buf = b"" if i < 0 else self.buf[i:]
                    continue
                if len(self.buf) < 6:
                    break
                n = struct.unpack_from("<H", self.buf, 4)[0]
                if n > 4096:                       # bukan paket, buang penandanya
                    self.buf = self.buf[2:]
                    continue
                if len(self.buf) < 6 + n:
                    break
                pcm.append(np.frombuffer(self.buf[6:6 + n], dtype="<i2"))
                self.buf = self.buf[6 + n:]
        return np.concatenate(pcm) if pcm else np.zeros(0, dtype=np.int16)

    def _teks(self, b):
        self.teks += b
        while b"\n" in self.teks:
            baris, self.teks = self.teks.split(b"\n", 1)
            s = baris.decode("ascii", "ignore").strip()
            if s.startswith(("OK", "ERR ", "TOUCH")):      # sisanya potongan suara yang terbaca sebagai teks
                print("   [ESP32]", s)

    def tulis(self, s):
        self.ser.write((s + "\n").encode())


def main():
    ap = argparse.ArgumentParser(description="Cek dua mic INMP441 di ESP32-P4")
    ap.add_argument("--port", default="auto")
    ap.add_argument("--baud", type=int, default=2000000)
    ap.add_argument("--detik", type=float, default=4)
    a = ap.parse_args()

    port = cari_port(a.port)
    try:
        ser = serial.Serial(port, a.baud, timeout=0.05)
    except serial.SerialException as e:
        sys.exit(f"Tidak bisa membuka {port}: {e}\n"
                 f"-> jalankan: sudo chmod 666 {port}   dan pastikan jalankan.sh / service lama sudah berhenti")
    p = Pembaca(ser)
    print(f"Port {port}. Reset ESP32 ...")
    try:
        ser.dtr, ser.rts = False, True
        time.sleep(0.3)
        ser.rts = False
    except Exception:
        pass                                      # port tanpa jalur RTS: lewati reset
    p.baca(4)                                     # tampilkan log nyala, cari baris "OK mik siap ..."
    p.tulis("")                                   # buang byte acak sisa reset (kalau tidak, perintah pertama ditolak)
    p.baca(0.3)

    hasil = {}
    for slot in ("R", "L", "B"):
        print(f"\n== Slot {slot}: {SLOT[slot]} ==")
        for _ in range(3):                        # nyalakan suara slot ini; ulangi kalau perintah ditolak
            p.tulis(f"A 1 {slot}")
            if p.baca(0.6).size:
                break
        input(f"Tekan Enter, lalu bicara terus ('satu dua tiga ...') di depan mic selama {a.detik:g} detik.")
        ser.reset_input_buffer()                  # buang suara yang menumpuk selama menunggu Enter
        p.buf = b""
        p.tulis(f"A 1 {slot}")                    # ESP32 berhenti kirim kalau 12 dtk tidak ada perintah: nyalakan lagi
        p.baca(0.2)
        x = p.baca(a.detik)
        if 0 < x.size < 0.8 * a.detik * RATE:
            print(f"   (hanya {x.size / RATE:.1f} dtk suara yang sampai; kabel USB / port ESP32 kurang stabil)")
        if x.size == 0:
            print("   TIDAK ADA paket suara. Lihat pesan [ESP32] di atas (ERR A 1? firmware bukan versi mik?).")
            hasil[slot] = False
            continue
        puncak, rms, persen = nilai(x)
        bar = "#" * min(40, int(rms / 50))
        if puncak < 300:
            status, ok = "HENING (kabel/mic?)", False
        elif persen < 20:
            status, ok = "BUKAN SUARA, cuma dengung/DC (mic rusak atau kabel SD / L/R longgar)", False
        elif puncak >= 32000:
            status, ok = "PECAH (terlalu dekat / terlalu keras)", True
        elif puncak < 3000:
            status, ok = "PELAN (dekatkan mulut 10 cm, atau kabel kurang kencang)", True
        else:
            status, ok = "BAGUS", True
        print(f"   {x.size / RATE:.1f} dtk | puncak {puncak:5d} | rata-rata {rms:7.0f} | suara {persen:3.0f}% {bar}")
        print(f"   -> {status}")
        folder = Path(__file__).resolve().parent.parent / "log"
        folder.mkdir(exist_ok=True)
        nama = folder / f"cek_{slot}.wav"
        with wave.open(str(nama), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(x.astype("<i2").tobytes())
        print(f"   rekaman: {nama}  (dengar: aplay -D plughw:CARD=HDA,DEV=3 {nama})")
        hasil[slot] = ok

    p.tulis("A 0")
    ser.close()
    r, l = hasil.get("R", False), hasil.get("L", False)
    print("\n== Kesimpulan ==")
    if r and l:
        print("Kedua mic hidup -> pakai SLOT=B (bawaan jalankan.sh).")
    elif r:
        print("Hanya mic 1 (L/R ke GND) yang hidup -> pakai SLOT=R, lalu cek kabel mic 2.")
    elif l:
        print("Hanya mic 2 (L/R ke 3V3) yang hidup -> pakai SLOT=L, lalu cek kabel mic 1.")
    else:
        print("Kedua mic hening -> cek kabel VDD/GND/SCK/WS/SD (lihat panduan, langkah 1).")


if __name__ == "__main__":
    main()
