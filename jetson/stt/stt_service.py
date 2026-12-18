"""
stt_service.py - Layanan STT RoboBook ("telinga" robot)
=======================================================

Alur:  mikrofon -> VAD -> Whisper -> cek wake word -> kirim teks ke broker

Cara mendengar (mirip "Hai Google"):
  1. Robot diam menunggu dipanggil "Vision" (juga lolos: "visyen", "visen").
     Dengan Whisper di PC (--whisper-url), suara diintip selagi anak masih bicara: begitu "Vision"
     terdengar, status langsung "listening" (robot bunyi "ting"), tidak menunggu anak selesai.
  2. "Vision, ada buku apa?" sekaligus -> langsung dikirim.
     "Vision" saja -> robot mendengarkan; anak punya TUNGGU_PERINTAH_S detik untuk MULAI bicara,
     lalu direkam sampai anak berhenti bicara (bukan dipotong jam).
  3. Selama robot berpikir & menjawab, mic ditutup. Saat robot MEMBACAKAN BUKU (status "reading"),
     mic tetap dibuka tapi hanya menunggu "Vision" (lebih ketat), supaya anak bisa menyela bacaan.
  4. Setelah robot selesai menjawab, anak boleh langsung bertanya lagi TANPA "Vision"
     (asal mulai bicara dalam TUNGGU_LANJUTAN_S detik). Kalau diam, robot kembali menunggu "Vision".

Perintah cepat (lengkapnya di BACA_DULU.md):
  python stt_service.py --list-devices        daftar mikrofon
  python stt_service.py --tes-mic             rekam 5 detik, cek level, putar ulang
  python stt_service.py                       jalan tanpa broker (hasil tampil di terminal)
  python stt_service.py --broker localhost    kirim hasil ke broker MQTT

Topik MQTT (samakan dengan tim n8n dan tim wajah):
  kirim   robobook/stt/text      JSON berisi perintah hasil transkripsi
  kirim   robobook/stt/status    "standby" | "listening" | "processing" | "offline"
  dengar  robobook/robot/status  "speaking" -> mic ditutup, "reading" -> hanya menunggu "Vision",
                                 "idle" -> mic dibuka lagi
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import os
import queue
import re
import socket
import sys
import threading
import time
from datetime import datetime
from difflib import SequenceMatcher

import numpy as np

# ============================================================
# Konfigurasi (boleh diubah sesuai hasil uji)
# ============================================================
SAMPLE_RATE = 16000            # Whisper bekerja di 16 kHz mono
FRAME_MS = 30                  # panjang satu potongan audio yang dicek VAD
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000

PRE_ROLL_MS = 300              # audio sebelum suara terdeteksi ikut disimpan (awal kata tidak terpotong)
START_WINDOW = 10              # 10 frame terakhir (300 ms) dipakai untuk memutuskan "mulai bicara"
START_MIN_SPEECH = 6           # minimal 6 dari 10 frame itu berisi suara
END_SILENCE_MS = 800           # hening selama ini = kalimat selesai (anak sering berhenti sejenak saat berpikir)
MAX_UTTERANCE_S = 5  # kalimat lebih panjang dari ini dipotong paksa
MIN_UTTERANCE_S = 0.4          # bunyi lebih pendek dari ini diabaikan (batuk, ketukan)

INTIP_MULAI_S = 0.6            # deteksi dini "Vision": intip pertama setelah anak bicara selama ini
INTIP_TIAP_S = 0.4             # lalu diintip lagi tiap selang ini (hanya saat standby, satu per satu)
INTIP_MAKS_S = 3.5             # "Vision" biasanya di awal; setelah ini tidak diintip lagi (akhir kalimat tetap dicek)
INTIP_PROMPT = "Halo, ada buku cerita apa?"   # tanpa kata Vision supaya Whisper tidak "mengarang" Vision
BACA_POTONG_S = 2.5            # saat robot membacakan buku, suara dipotong per 2,5 dtk (suara robot tidak pernah hening)
WAKE_THRESHOLD_BACA = 0.9      # saat membaca lebih ketat: suara robot sendiri jangan sampai dianggap "Vision"

TUNGGU_PERINTAH_S = 8          # setelah "Vision" saja: batas waktu anak MULAI bicara (bukan lama bicaranya)
TUNGGU_LANJUTAN_S = 10         # setelah robot selesai menjawab: boleh tanya lagi tanpa "Vision" selama ini
TUNGGU_JAWABAN_S = 20          # pengaman: perintah terkirim tapi robot tidak pernah bicara -> kembali standby
RESUME_DELAY_S = 0.4           # jeda setelah robot selesai bicara sebelum mic dibuka (hindari gema)
MAX_SPEAKING_S = 60            # pengaman: kalau status "idle" tidak pernah datang, mic dibuka lagi

WAKE_WORD = "vision"
WAKE_VARIAN = ("vision", "visyen", "visen", "visien", "vishen")   # cara Whisper bahasa Indonesia menulis "vision"
WAKE_THRESHOLD = 0.8           # kemiripan minimal (0-1). 0.8 lolos "fisyen", "bisyen", "vi sen", "visi",
                               # tapi menolak "bisa", "visa", "misi", "versi", "televisi", "di sini"
INITIAL_PROMPT = "Vision, cari buku cerita. Main kuis."   # membantu Whisper menulis "Vision" dengan benar
NO_SPEECH_MAX = 0.6            # segmen yang menurut Whisper kemungkinan besar "bukan suara" dibuang

TOPIC_TEXT = "robobook/stt/text"
TOPIC_STATUS = "robobook/stt/status"
TOPIC_ROBOT = "robobook/robot/status"

# Kalimat "hantu" yang sering muncul dari Whisper saat audionya hanya bising.
# Hapus dari daftar kalau ternyata sering membuang ucapan asli.
HALUSINASI = {
    "terima kasih",
    "terima kasih telah menonton",
    "terima kasih sudah menonton",
    "sampai jumpa",
    "sampai jumpa lagi",
    "jangan lupa like dan subscribe",
}


# ============================================================
# Pengolahan teks
# ============================================================
def normalisasi(teks: str) -> str:
    """Huruf kecil, buang tanda baca, rapikan spasi."""
    teks = re.sub(r"[^\w\s]|_", " ", teks.lower())
    return re.sub(r"\s+", " ", teks).strip()


def cari_wake_word(teks: str, ambang: float = WAKE_THRESHOLD, boleh_di_akhir: bool = True) -> tuple[bool, str]:
    """Cari kata 'vision' (toleran terhadap salah ejaan Whisper).

    Mengembalikan (ketemu, sisa_kalimat), contoh:
      "Visyen, cari buku dongeng"   -> (True, "cari buku dongeng")
      "Ada buku apa aja, Vision?"   -> (True, "ada buku apa aja")   (wake word di akhir juga boleh)
      "aku bisa baca"               -> (False, "")
    """
    kata = normalisasi(teks).split()
    skor_terbaik, posisi = 0.0, None
    for i in range(len(kata)):
        for n in (1, 2, 3):                      # "vision" / "vi sen" / "vi si on"
            if i + n > len(kata):
                break
            kandidat = "".join(kata[i:i + n])
            skor = max(SequenceMatcher(None, kandidat, v).ratio() for v in WAKE_VARIAN)
            if skor > skor_terbaik:
                skor_terbaik, posisi = skor, (i, n)
    if posisi is not None and skor_terbaik >= ambang:
        i, n = posisi
        sesudah, sebelum = " ".join(kata[i + n:]), " ".join(kata[:i])
        if boleh_di_akhir and not sesudah and len(sebelum.split()) >= 2:     # "ada buku apa, vision?"
            return True, sebelum
        return True, sesudah
    return False, ""


def bersihkan_halusinasi(teks: str) -> str:
    t = normalisasi(teks)
    if not t or t in HALUSINASI or t.startswith(("terima kasih telah menonton", "terima kasih sudah menonton")):
        return ""
    return teks.strip()


# ============================================================
# Audio
# ============================================================
def ubah_sample_rate(audio: np.ndarray, rate_asal: int) -> np.ndarray:
    """Ubah audio ke 16 kHz (mic USB sering hanya mendukung 44,1 atau 48 kHz)."""
    audio = np.asarray(audio, dtype=np.float32)
    if rate_asal == SAMPLE_RATE or len(audio) == 0:
        return audio
    if rate_asal % SAMPLE_RATE == 0:                      # misal 48 kHz: rata-rata tiap 3 sampel
        k = rate_asal // SAMPLE_RATE
        n = len(audio) // k * k
        return audio[:n].reshape(-1, k).mean(axis=1).astype(np.float32)
    n_baru = int(round(len(audio) * SAMPLE_RATE / rate_asal))
    x_lama = np.arange(len(audio)) / rate_asal
    x_baru = np.arange(n_baru) / SAMPLE_RATE
    return np.interp(x_baru, x_lama, audio).astype(np.float32)


def pilih_setelan_mic(sd, device=None) -> tuple[int, int]:
    """Cari sample rate dan jumlah kanal yang didukung mic. Utamakan 16 kHz mono."""
    info = sd.query_devices(device, "input")
    rate_default = int(info["default_samplerate"])
    kanal_maks = max(1, int(info["max_input_channels"]))
    for rate, kanal in ((SAMPLE_RATE, 1), (rate_default, 1), (rate_default, kanal_maks)):
        try:
            sd.check_input_settings(device=device, samplerate=rate, channels=kanal, dtype="float32")
            return rate, kanal
        except Exception:
            continue
    raise RuntimeError("Mikrofon tidak bisa dibuka. Cek daftar dengan --list-devices lalu pilih dengan --mic.")


class Gerbang:
    """Menutup mic saat robot bicara, supaya robot tidak mendengar suaranya sendiri."""

    def __init__(self):
        self._lock = threading.Lock()
        self._bicara_sejak = None
        self._buka_lagi = 0.0
        self.baca = False              # robot membacakan buku: mic terbuka, hanya untuk "Vision"

    def robot_bicara(self):
        with self._lock:
            self._bicara_sejak = time.monotonic()
            self.baca = False

    def robot_baca(self):
        with self._lock:
            self._bicara_sejak = None
            self.baca = True

    def robot_selesai(self):
        with self._lock:
            self._bicara_sejak = None
            self._buka_lagi = time.monotonic() + RESUME_DELAY_S
            self.baca = False

    def tertutup(self) -> bool:
        with self._lock:
            sekarang = time.monotonic()
            if self._bicara_sejak is not None:
                if sekarang - self._bicara_sejak > MAX_SPEAKING_S:     # pengaman
                    self._bicara_sejak = None
                    return False
                return True
            return sekarang < self._buka_lagi


class Mikrofon:
    """Ambil audio dari mic, ubah ke 16 kHz mono, lalu potong per 30 ms."""

    def __init__(self, device=None, gerbang: Gerbang | None = None, gain: float = 1.0):
        import sounddevice as sd          # di-import di sini supaya benchmark tidak wajib punya mic
        self.sd = sd
        self.device = device
        self.gerbang = gerbang
        self.gain = gain
        self.rate, self.kanal = pilih_setelan_mic(sd, device)
        self.q: queue.Queue = queue.Queue()
        self.stream = None

    def _callback(self, indata, frames, waktu, status):
        if status:
            print(f"[MIC] {status}", file=sys.stderr)
        if self.gerbang is not None and self.gerbang.tertutup():
            self.q.put(None)              # tanda untuk membuang audio (robot sedang bicara)
        else:
            self.q.put(indata[:, 0].copy())

    def mulai(self):
        self.stream = self.sd.InputStream(
            samplerate=self.rate, channels=self.kanal, dtype="float32",
            blocksize=int(self.rate * FRAME_MS / 1000), device=self.device, callback=self._callback)
        self.stream.start()
        nama = self.sd.query_devices(self.device, "input")["name"]
        catatan = "" if self.rate == SAMPLE_RATE else " -> diubah ke 16000 Hz"
        print(f"[MIC] {nama} | {self.rate} Hz, {self.kanal} kanal{catatan}, gain {self.gain:g}x")

    def berhenti(self):
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None

    def frame(self):
        """Generator potongan audio 30 ms (float32, 16 kHz). None = mic sedang ditutup."""
        sisa = np.zeros(0, dtype=np.float32)
        while True:
            try:
                blok = self.q.get(timeout=0.5)     # timeout supaya Ctrl+C tetap responsif di Windows
            except queue.Empty:
                continue
            if blok is None:
                sisa = np.zeros(0, dtype=np.float32)
                yield None
                continue
            blok = ubah_sample_rate(blok, self.rate)
            if self.gain != 1.0:
                blok = np.clip(blok * self.gain, -1.0, 1.0)
            sisa = np.concatenate([sisa, blok])
            while len(sisa) >= FRAME_SAMPLES:
                yield sisa[:FRAME_SAMPLES]
                sisa = sisa[FRAME_SAMPLES:]


class MikrofonUdp:
    """Mic di ESP32-P4: robobook_main.py --mic-esp PORT meneruskan paket PCM int16 16 kHz mono lewat UDP lokal.
    Antarmukanya sama dengan Mikrofon (mulai, berhenti, frame)."""

    def __init__(self, port: int, gerbang: Gerbang | None = None, host: str = "127.0.0.1", gain: float = 1.0):
        self.port, self.host, self.gerbang, self.gain = port, host, gerbang, gain
        self.rate, self.kanal = SAMPLE_RATE, 1
        self.sock = None
        self.jalan = False

    def mulai(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((self.host, self.port))
        self.sock.settimeout(0.5)
        self.jalan = True
        print(f"[MIC] ESP32-P4 lewat udp://{self.host}:{self.port} | {SAMPLE_RATE} Hz, 1 kanal, gain {self.gain:g}x")

    def berhenti(self):
        self.jalan = False
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def blok(self):
        """Generator potongan audio mentah (float32). None = belum ada data selama 0,5 detik."""
        while self.jalan:
            try:
                data, _ = self.sock.recvfrom(8192)
            except socket.timeout:
                yield None
                continue
            except OSError:
                return
            blok = np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
            yield np.clip(blok * self.gain, -1.0, 1.0) if self.gain != 1.0 else blok

    def frame(self):
        sisa = np.zeros(0, dtype=np.float32)
        terakhir = time.monotonic()
        for blok in self.blok():
            if blok is None:
                if time.monotonic() - terakhir > 5:
                    print("[MIC] Belum ada suara dari ESP32-P4. robobook_main.py sudah jalan dengan --mic-esp?",
                          file=sys.stderr)
                    terakhir = time.monotonic()
                continue
            terakhir = time.monotonic()
            if self.gerbang is not None and self.gerbang.tertutup():
                sisa = np.zeros(0, dtype=np.float32)
                yield None
                continue
            sisa = np.concatenate([sisa, blok])
            while len(sisa) >= FRAME_SAMPLES:
                yield sisa[:FRAME_SAMPLES]
                sisa = sisa[FRAME_SAMPLES:]


def tes_mic_udp(port: int, detik: int = 5, gain: float = 1.0):
    """Rekam 5 detik dari mic ESP32-P4, cek level, simpan ke tes_mic_esp.wav (putar: aplay tes_mic_esp.wav)."""
    import wave
    mic = MikrofonUdp(port, gain=gain)
    mic.mulai()
    print(f"[TES] Silakan bicara selama {detik} detik ...")
    potong, batas = [], time.monotonic() + detik
    for b in mic.blok():
        if b is not None:
            potong.append(b)
        if time.monotonic() > batas:
            break
    mic.berhenti()
    if not potong:
        print("[TES] Tidak ada data. Jalankan robobook_main.py dengan --esp ... --mic-esp", port)
        return
    audio = np.concatenate(potong)
    puncak = float(np.max(np.abs(audio)))
    print(f"[TES] {len(audio) / SAMPLE_RATE:.1f} detik diterima, level puncak {puncak:.2f} (ideal 0.1-0.9)")
    if puncak < 0.05:
        print(f"[TES] Terlalu pelan. Besarkan --gain (sekarang {gain:g}), atau cek kabel SD/WS/SCK.")
    elif puncak > 0.98:
        print(f"[TES] Suara pecah. Kecilkan --gain (sekarang {gain:g}).")
    else:
        print("[TES] Level bagus.")
    with wave.open("tes_mic_esp.wav", "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SAMPLE_RATE)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    print("[TES] Tersimpan di tes_mic_esp.wav")


class DetektorSuara:
    """VAD: memutuskan apakah potongan 30 ms berisi suara orang."""

    def __init__(self, tingkat: int = 2, energi: float = 0.0):
        self.energi = energi               # >0: suara juga harus sekian kali lebih keras dari bising ruangan
        try:
            import webrtcvad
            self._vad = webrtcvad.Vad(tingkat)
            self.jenis = f"webrtcvad (tingkat {tingkat})"
        except ImportError:
            self._vad = None
            self.jenis = "berbasis energi (webrtcvad belum terpasang)"
        if energi > 0:
            self.jenis += f" + gerbang energi {energi:g}x bising"
        self._bising = None
        self.terakhir_suara = 0.0         # kapan terakhir ada suara orang (untuk waktu tunggu)

    def ada_suara(self, frame: np.ndarray) -> bool:
        hasil = self._cek(frame)
        if hasil:
            self.terakhir_suara = time.monotonic()
        return hasil

    def _cek(self, frame: np.ndarray) -> bool:
        if self._vad is not None:
            pcm = (np.clip(frame, -1, 1) * 32767).astype(np.int16).tobytes()
            if not self._vad.is_speech(pcm, SAMPLE_RATE):
                return False
            if self.energi <= 0:
                return True
            # mic USB: desis/dengung terus-menerus bisa dikira suara oleh webrtcvad -> kalimat tidak pernah selesai
            rms = float(np.sqrt(np.mean(frame ** 2))) + 1e-9
            if self._bising is None or rms < self._bising:
                self._bising = rms                      # bising ikut turun cepat
            suara = rms > max(self.energi * self._bising, 0.003)
            if not suara:
                self._bising = 0.95 * self._bising + 0.05 * rms
            return suara
        # Cadangan: bandingkan energi dengan tingkat bising ruangan yang terus diperbarui
        rms = float(np.sqrt(np.mean(frame ** 2))) + 1e-9
        if self._bising is None:
            self._bising = rms
        suara = rms > max(3.0 * self._bising, 0.01)
        if not suara:
            self._bising = 0.95 * self._bising + 0.05 * rms
        return suara


def potong_kalimat(frames, vad: DetektorSuara, intip=None, maks_s=None):
    """Kumpulkan frame menjadi satu kalimat utuh: mulai saat ada suara, selesai saat hening.
    intip(audio_sejauh_ini, ke) dipanggil berkala selagi anak masih bicara (ke = 0 untuk intip pertama);
    harus cepat kembali (kerja beratnya di thread lain). maks_s(): batas panjang kalimat saat ini (detik)."""
    sebelum = collections.deque(maxlen=PRE_ROLL_MS // FRAME_MS)
    jendela = collections.deque(maxlen=START_WINDOW)
    rekaman: list = []
    aktif = False
    hening = 0
    batas_hening = END_SILENCE_MS // FRAME_MS
    batas_panjang = int(MAX_UTTERANCE_S * 1000 / FRAME_MS)
    minimal = int(MIN_UTTERANCE_S * SAMPLE_RATE)
    intip_awal = int(INTIP_MULAI_S * 1000 / FRAME_MS)
    intip_tiap = max(1, int(INTIP_TIAP_S * 1000 / FRAME_MS))
    intip_maks = int(INTIP_MAKS_S * 1000 / FRAME_MS)

    for f in frames:
        if f is None:                          # mic ditutup (robot bicara): buang semua
            sebelum.clear(); jendela.clear(); rekaman = []; aktif = False; hening = 0
            continue
        suara = vad.ada_suara(f)
        if not aktif:
            sebelum.append(f)
            jendela.append(suara)
            if sum(jendela) >= START_MIN_SPEECH:
                aktif, rekaman, hening = True, list(sebelum), 0
        else:
            rekaman.append(f)
            hening = 0 if suara else hening + 1
            n = len(rekaman)
            if intip is not None and intip_awal <= n <= intip_maks and (n - intip_awal) % intip_tiap == 0 and hening < 5:
                intip(np.concatenate(rekaman), (n - intip_awal) // intip_tiap)
            batas = int(maks_s() * 1000 / FRAME_MS) if maks_s is not None else batas_panjang
            if hening >= batas_hening or len(rekaman) >= batas:
                audio = np.concatenate(rekaman)
                aktif, rekaman = False, []
                sebelum.clear(); jendela.clear()
                if len(audio) >= minimal:
                    yield audio


# ============================================================
# Whisper
# ============================================================
class Transkriptor:
    """Bungkus faster-whisper (lebih cepat di CPU) atau openai-whisper."""

    def __init__(self, model: str = "small", engine: str = "auto", device: str = "cpu", beam: int = 1,
                 prompt: str = INITIAL_PROMPT):
        self.nama_model, self.beam, self.prompt = model, beam, prompt
        self.engine = None
        t0 = time.perf_counter()
        if engine in ("auto", "faster"):
            try:
                from faster_whisper import WhisperModel
                compute = "int8" if device == "cpu" else "float16"
                self.model = WhisperModel(model, device=device, compute_type=compute)
                self.engine = "faster-whisper"
            except ImportError:
                if engine == "faster":
                    raise
            except Exception as e:
                if engine == "faster":
                    raise
                print(f"[STT] faster-whisper gagal dimuat ({e}). Mencoba openai-whisper ...")
        if self.engine is None:
            import torch
            import whisper
            dev = "cuda" if device == "cuda" and torch.cuda.is_available() else "cpu"
            self.model = whisper.load_model(model, device=dev)
            self.fp16 = dev == "cuda"
            self.engine = "openai-whisper"
        self.waktu_muat = time.perf_counter() - t0
        print(f"[STT] Model '{model}' ({self.engine}) siap dalam {self.waktu_muat:.1f} detik")

    def transkripsi(self, audio: np.ndarray) -> tuple[str, float]:
        """Ubah audio 16 kHz menjadi teks. Mengembalikan (teks, waktu_proses_detik)."""
        t0 = time.perf_counter()
        audio = np.asarray(audio, dtype=np.float32)
        if self.engine == "faster-whisper":
            segmen, _ = self.model.transcribe(
                audio, language="id", beam_size=self.beam, initial_prompt=self.prompt,
                condition_on_previous_text=False, vad_filter=False)
            potongan = [s.text for s in segmen if s.no_speech_prob < NO_SPEECH_MAX]
        else:
            opsi = dict(language="id", fp16=self.fp16, initial_prompt=self.prompt,
                        condition_on_previous_text=False)
            if self.beam > 1:
                opsi["beam_size"] = self.beam
            hasil = self.model.transcribe(audio, **opsi)
            potongan = [s["text"] for s in hasil.get("segments", [])
                        if s.get("no_speech_prob", 0.0) < NO_SPEECH_MAX]
        teks = " ".join(p.strip() for p in potongan).strip()
        return bersihkan_halusinasi(teks), time.perf_counter() - t0


class TranskriptorHttp:
    """Whisper di PC (server whisper xiaozhi, GPU) lewat HTTP: jauh lebih cepat dari CPU Jetson.
    Suara tetap di jaringan lokal (kabel LAN Jetson <-> PC), tidak ke internet."""

    def __init__(self, url: str, prompt: str = INITIAL_PROMPT):
        self.url = url.rstrip("/") + "/v1/audio/transcriptions"
        self.prompt = prompt
        self.engine = "whisper-pc"
        self.cepat = True             # cukup cepat untuk mengintip "Vision" selagi anak bicara
        print(f"[STT] Whisper di PC: {self.url}")

    def transkripsi(self, audio: np.ndarray, prompt: str | None = None, diam: bool = False) -> tuple[str, float]:
        import io
        import urllib.request
        import uuid as _uuid
        import wave as _wave
        t0 = time.perf_counter()
        pcm = (np.clip(np.asarray(audio, dtype=np.float32), -1, 1) * 32767).astype(np.int16).tobytes()
        b = io.BytesIO()
        with _wave.open(b, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SAMPLE_RATE); w.writeframes(pcm)
        batas = _uuid.uuid4().hex
        badan = b"".join([
            f"--{batas}\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\nid\r\n".encode(),
            f"--{batas}\r\nContent-Disposition: form-data; name=\"prompt\"\r\n\r\n{prompt or self.prompt}\r\n".encode(),
            f"--{batas}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.wav\"\r\n"
            f"Content-Type: audio/wav\r\n\r\n".encode(), b.getvalue(), f"\r\n--{batas}--\r\n".encode()])
        req = urllib.request.Request(self.url, data=badan, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={batas}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                teks = json.loads(r.read().decode("utf-8")).get("text", "")
        except Exception as e:
            if not diam:
                print(f"[STT] Whisper di PC gagal: {e}")
            teks = ""
        return bersihkan_halusinasi(teks), time.perf_counter() - t0

    def panaskan(self):
        """Saat menyala: kirim 1 dtk desis pelan dua kali. Transkripsi pertama Whisper di GPU PC
        jauh lebih lambat (CUDA baru disiapkan), jadi jangan sampai itu kena ucapan pertama anak."""
        desis = (np.random.default_rng(0).standard_normal(SAMPLE_RATE) * 0.003).astype(np.float32)
        for i in (1, 2):
            _, proses = self.transkripsi(desis)
            print(f"[Pemanas] Whisper di PC #{i}: {proses:.2f} dtk")


# ============================================================
# Komunikasi (MQTT)
# ============================================================
class Pengirim:
    """Kirim hasil ke broker MQTT dan dengarkan status robot.
    Tanpa broker: hasil hanya ditampilkan di terminal (untuk uji di laptop)."""

    def __init__(self, broker: str | None = None, port: int = 1883, gerbang: Gerbang | None = None):
        self.gerbang = gerbang
        self.saat_robot_selesai = None      # diisi oleh LayananSTT
        self.tunggu_lanjutan = 0.0          # >0: jendela tanya lanjutan lebih lama (dikirim robot, mis. saat kuis)
        self.saat_robot_baca = None
        self.client = None
        if not broker:
            print("[MQTT] Tanpa broker: hasil hanya ditampilkan di terminal.")
            return
        import paho.mqtt.client as mqtt
        id_klien = f"stt-{socket.gethostname()}"
        try:
            self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=id_klien)   # paho-mqtt 2.x
        except AttributeError:
            self.client = mqtt.Client(client_id=id_klien)                                     # paho-mqtt 1.x
        self.client.on_connect = self._saat_terhubung
        self.client.on_message = self._saat_pesan
        self.client.will_set(TOPIC_STATUS, "offline", retain=True)
        try:
            self.client.connect(broker, port, keepalive=30)
        except OSError as e:
            raise SystemExit(f"[MQTT] Tidak bisa terhubung ke {broker}:{port} ({e}).\n"
                             "       Pastikan broker (Mosquitto) sudah jalan, atau jalankan tanpa --broker.")
        self.client.loop_start()

    def _saat_terhubung(self, client, userdata, flags, *args):
        client.subscribe(TOPIC_ROBOT)
        print(f"[MQTT] Terhubung. Mendengarkan status robot di '{TOPIC_ROBOT}'")

    def _saat_pesan(self, client, userdata, msg):
        isi = msg.payload.decode("utf-8", errors="ignore").strip()
        self.tunggu_lanjutan = 0.0
        try:
            data = json.loads(isi)
            if isinstance(data, dict):
                isi = str(data.get("status", ""))
                self.tunggu_lanjutan = float(data.get("tunggu") or 0)   # mis. kuis: anak perlu waktu berpikir
            elif isinstance(data, str):
                isi = data
        except ValueError:
            pass
        isi = isi.strip().lower()
        if isi == "reading":
            if self.gerbang:
                self.gerbang.robot_baca()
            print("[ROBOT] Membacakan buku -> mic hanya menunggu \"Vision\"")
            if self.saat_robot_baca:
                self.saat_robot_baca()
        elif isi == "speaking":
            if self.gerbang:
                self.gerbang.robot_bicara()
            print("[ROBOT] Sedang bicara -> mic ditutup sementara")
        elif isi == "idle":
            if self.gerbang:
                self.gerbang.robot_selesai()
            print("[ROBOT] Selesai bicara -> mic dibuka lagi")
            if self.saat_robot_selesai:
                self.saat_robot_selesai(self.tunggu_lanjutan or TUNGGU_LANJUTAN_S)

    def kirim(self, topik: str, isi, retain: bool = False):
        if self.client is None:
            return
        if not isinstance(isi, str):
            isi = json.dumps(isi, ensure_ascii=False)
        self.client.publish(topik, isi, qos=1, retain=retain)

    def tutup(self):
        if self.client is not None:
            self.kirim(TOPIC_STATUS, "offline", retain=True)
            time.sleep(0.3)
            self.client.loop_stop()
            self.client.disconnect()


# ============================================================
# Layanan utama (mesin status)
# ============================================================
class LayananSTT:
    """standby --(dengar "Vision")--> listening --(dengar perintah)--> kirim teks --> menunggu jawaban
    menunggu jawaban --(robot selesai bicara)--> listening (tanya lanjutan tanpa "Vision")
    listening --(tidak mulai bicara dalam batas waktu)--> standby"""

    def __init__(self, transkriptor, pengirim: Pengirim, gerbang: Gerbang, vad: DetektorSuara | None = None,
                 mic: Mikrofon | None = None, nama: str = "stt", log: str | None = None):
        self.transkriptor = transkriptor
        self.pengirim = pengirim
        self.gerbang = gerbang
        self.vad = vad
        self.mic = mic
        self.nama = nama
        self.log = log
        self._lock = threading.Lock()
        self.status = None
        self.batas_dengar = 0.0
        self.menunggu_sampai = 0.0     # >0: perintah sudah terkirim, menunggu robot menjawab
        self.jalan = False
        self._id_ucapan = 0            # nomor ucapan yang sedang direkam (untuk intip "Vision")
        self._intip_jalan = False
        self._dini = 0                 # nomor ucapan yang membangunkan robot lewat intip (0 = tidak ada)

    # ---- status ----
    def set_status(self, status: str):
        with self._lock:
            berubah = status != self.status
            self.status = status
        if berubah:
            self.pengirim.kirim(TOPIC_STATUS, status, retain=True)
            print(f"[STATUS] {status}")

    def buka_jendela_dengar(self, detik: float = TUNGGU_PERINTAH_S):
        """Siap menerima perintah tanpa harus memanggil "Vision" lagi."""
        with self._lock:
            self.batas_dengar = time.monotonic() + detik
            self.menunggu_sampai = 0.0
        self.set_status("listening")

    def robot_selesai(self, detik: float = TUNGGU_LANJUTAN_S):
        """Robot selesai menjawab: anak boleh langsung bertanya lagi tanpa "Vision"."""
        self.buka_jendela_dengar(detik)

    def robot_baca(self):
        """Robot mulai/lanjut membacakan buku: tunggu "Vision" saja (perintah "bacakan" sudah dijawab)."""
        with self._lock:
            self.menunggu_sampai = 0.0
            self.batas_dengar = 0.0    # jendela tanya lanjutan ditutup: suara robot jangan dianggap perintah
        self.set_status("standby")

    def _ambang(self) -> float:
        return WAKE_THRESHOLD_BACA if self.gerbang.baca else WAKE_THRESHOLD

    def cek_waktu(self):
        sekarang = time.monotonic()
        with self._lock:
            habis = self.status == "listening" and sekarang > self.batas_dengar
            tak_dijawab = self.menunggu_sampai and sekarang > self.menunggu_sampai
        if tak_dijawab and not self.gerbang.tertutup():
            print("[STT] Robot tidak menjawab -> kembali menunggu \"Vision\"")
            with self._lock:
                self.menunggu_sampai = 0.0
            self.set_status("standby")
            return
        # batas waktu hanya untuk MULAI bicara: selagi anak masih bicara, jangan kembali ke standby
        masih_bicara = self.vad is not None and sekarang - self.vad.terakhir_suara < 1.5
        if habis and not masih_bicara and not self.gerbang.tertutup():
            self.set_status("standby")

    # ---- deteksi dini "Vision" ----
    def intip(self, audio: np.ndarray, ke: int):
        """Dipanggil selagi anak masih bicara. Kalau "Vision" sudah terdengar, langsung "listening"."""
        with self._lock:
            if ke == 0:
                self._id_ucapan += 1
            boleh = (self.status == "standby" and not self.menunggu_sampai and not self._intip_jalan
                     and not self._dini)
            if boleh:
                self._intip_jalan = True
            id_ucapan = self._id_ucapan
        if not boleh:
            return
        threading.Thread(target=self._intip_kerja, args=(audio, id_ucapan), daemon=True).start()

    def _intip_kerja(self, audio: np.ndarray, id_ucapan: int):
        try:
            teks, proses = self.transkriptor.transkripsi(audio, prompt=INTIP_PROMPT, diam=True)
            ketemu, _ = cari_wake_word(teks, self._ambang()) if teks else (False, "")
            with self._lock:
                masih = id_ucapan == self._id_ucapan and self.status == "standby" and not self.menunggu_sampai
                if ketemu and masih:
                    self._dini = id_ucapan
                    self.batas_dengar = time.monotonic() + TUNGGU_PERINTAH_S
            if ketemu and masih:
                print(f'[WAKE] Vision terdengar saat anak masih bicara ("{teks}", {proses:.2f} s)')
                self.set_status("listening")
        finally:
            with self._lock:
                self._intip_jalan = False

    # ---- inti ----
    def proses_kalimat(self, audio: np.ndarray):
        durasi = len(audio) / SAMPLE_RATE
        with self._lock:
            dini, self._dini = self._dini == self._id_ucapan and self._dini != 0, 0
            self._id_ucapan += 1         # ucapan ini selesai: hasil intip yang telat diabaikan
            menunggu = bool(self.menunggu_sampai)
        if menunggu:                                  # robot sedang menyiapkan jawaban: ucapan lain diabaikan
            print(f"[STT] (diabaikan, robot sedang menyiapkan jawaban; audio {durasi:.1f} s)")
            return
        with self._lock:
            mode = self.status
            # ucapan yang dimulai sebelum waktu tunggu habis tetap dianggap perintah
            if mode != "listening" and time.monotonic() - durasi <= self.batas_dengar:
                mode = "listening"
        if mode == "listening" and not getattr(self.transkriptor, "cepat", False):
            self.set_status("processing")   # Whisper lambat (CPU): beri tahu robot sedang memproses
        teks, proses = self.transkriptor.transkripsi(audio)
        rtf = proses / durasi if durasi else 0.0
        info = f"audio {durasi:.1f} s, proses {proses:.1f} s, RTF {rtf:.2f}"
        # saat membaca, kata sebelum "Vision" adalah suara robot sendiri: jangan dianggap perintah
        ketemu, sisa = cari_wake_word(teks, self._ambang(), not self.gerbang.baca) if teks else (False, "")
        if not (self.gerbang.baca and mode != "listening" and not ketemu):   # saat membaca: log hanya kalau dipanggil
            print(f'[STT] "{teks}" ({info})' if teks else f"[STT] (tidak ada kata) ({info})")
            self._catat(mode, teks, durasi, proses)
        if dini and not ketemu:                       # intip salah dengar: ternyata bukan "Vision"
            print("[WAKE] Ternyata bukan \"Vision\" -> kembali menunggu")
            self.set_status("standby")
            return
        if mode != "listening":                       # standby: hanya bereaksi kalau dipanggil
            if not ketemu:
                return
            print("[WAKE] Vision dipanggil!")
            if sisa:
                self._kirim_perintah(sisa, teks, durasi, proses)
            else:
                self.buka_jendela_dengar() if self.gerbang.baca else self._kirim_perintah(teks, teks, durasi, proses)
            return

        perintah = sisa if ketemu else teks           # buang kata "vision" kalau diulang
        if perintah:
            self._kirim_perintah(perintah, teks, durasi, proses)
        elif ketemu:
            self.buka_jendela_dengar() if self.gerbang.baca else self._kirim_perintah(teks, teks, durasi, proses)
        else:
            self.set_status("listening")              # cuma bising -> lanjut menunggu (waktu tidak diperpanjang)

    def _kirim_perintah(self, perintah: str, mentah: str, durasi: float, proses: float):
        pesan = {
            "text": perintah,
            "raw": mentah,
            "durasi_audio": round(durasi, 2),
            "waktu_proses": round(proses, 2),
            "rtf": round(proses / durasi, 2) if durasi else None,
            "perangkat": self.nama,
            "waktu": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        self.pengirim.kirim(TOPIC_TEXT, pesan)
        print(f"[KIRIM] {json.dumps(pesan, ensure_ascii=False)}")
        # tunggu robot menjawab; tanya lanjutan dibuka lagi saat robot selesai bicara (robot_selesai)
        with self._lock:
            self.menunggu_sampai = time.monotonic() + TUNGGU_JAWABAN_S
        self.set_status("processing")

    def _catat(self, mode, teks: str, durasi: float, proses: float):
        if not self.log:
            return
        baru = not os.path.exists(self.log)
        with open(self.log, "a", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if baru:
                w.writerow(["waktu", "mode", "teks", "durasi_audio_s", "waktu_proses_s", "rtf"])
            w.writerow([datetime.now().isoformat(timespec="seconds"), mode or "standby", teks,
                        f"{durasi:.2f}", f"{proses:.2f}", f"{proses / durasi:.2f}" if durasi else ""])

    # ---- jalan ----
    def _penjaga(self):
        while self.jalan:
            time.sleep(0.25)
            self.cek_waktu()

    def jalankan(self):
        self.jalan = True
        self.mic.mulai()
        threading.Thread(target=self._penjaga, daemon=True).start()
        self.set_status("standby")
        print(f"[VAD] {self.vad.jenis}")
        print('[STT] Siap. Panggil "Vision" ...  (Ctrl+C untuk berhenti)')
        intip = self.intip if getattr(self.transkriptor, "cepat", False) else None
        maks = lambda: BACA_POTONG_S if self.gerbang.baca else MAX_UTTERANCE_S
        for audio in potong_kalimat(self.mic.frame(), self.vad, intip, maks):
            self.proses_kalimat(audio)

    def berhenti(self):
        self.jalan = False
        if self.mic is not None:
            self.mic.berhenti()
        self.pengirim.tutup()


# ============================================================
# Tes mikrofon
# ============================================================
def tes_mic(device=None, detik: int = 5, gain: float = 1.0):
    import sounddevice as sd
    rate, kanal = pilih_setelan_mic(sd, device)
    print(f"[TES] Mic: {sd.query_devices(device, 'input')['name']} ({rate} Hz)")
    print(f"[TES] Silakan bicara selama {detik} detik ...")
    rekaman = sd.rec(int(detik * rate), samplerate=rate, channels=kanal, dtype="float32", device=device)
    sd.wait()
    audio = np.clip(rekaman[:, 0] * gain, -1.0, 1.0)
    puncak = float(np.max(np.abs(audio)))
    print(f"[TES] Level puncak: {puncak:.2f} (ideal antara 0.1 dan 0.9)")
    if puncak < 0.05:
        print(f"[TES] Terlalu pelan. Besarkan --gain (sekarang {gain:g}) atau volume input (alsamixer).")
    elif puncak > 0.98:
        print(f"[TES] Suara pecah. Kecilkan --gain (sekarang {gain:g}) atau jauhkan mic.")
    else:
        print("[TES] Level bagus.")
    try:
        print("[TES] Memutar ulang rekaman ...")
        sd.play(audio, rate)
        sd.wait()
    except Exception as e:
        print(f"[TES] Tidak bisa memutar ulang ({e}), tapi rekaman berhasil.")


def main():
    p = argparse.ArgumentParser(description="Layanan STT RoboBook (telinga robot)")
    p.add_argument("--model", default="small", help="tiny | base | small | medium (default: small)")
    p.add_argument("--engine", default="auto", choices=["auto", "faster", "openai"],
                   help="mesin Whisper (default: auto = faster-whisper kalau ada)")
    p.add_argument("--device", default="cpu", choices=["cpu", "cuda"], help="cpu atau cuda (GPU)")
    p.add_argument("--beam", type=int, default=1, help="1 = paling cepat, 5 = lebih teliti tapi lambat")
    p.add_argument("--whisper-url", default=None,
                   help="pakai Whisper di PC (GPU), mis. http://192.168.50.1:9000 - model Jetson tidak dimuat")
    p.add_argument("--vad", type=int, default=2, choices=[0, 1, 2, 3],
                   help="ketegasan VAD 0-3; makin besar makin ketat menyaring bising (default 2)")
    p.add_argument("--energi", type=float, default=0.0,
                   help="gerbang energi: suara harus N kali lebih keras dari bising ruangan (mis. 3; 0 = mati)")
    p.add_argument("--mic", default=None,
                   help="nomor atau nama mikrofon (lihat --list-devices), atau udp:5005 untuk mic di ESP32-P4")
    p.add_argument("--broker", default=None, help="alamat broker MQTT, misal localhost")
    p.add_argument("--port", type=int, default=1883)
    p.add_argument("--nama", default=socket.gethostname(), help="nama perangkat yang ditulis di pesan")
    p.add_argument("--log", default=None, help="simpan setiap transkripsi ke CSV, misal log_stt.csv")
    p.add_argument("--list-devices", action="store_true", help="tampilkan daftar perangkat audio")
    p.add_argument("--tes-mic", action="store_true", help="rekam 5 detik, cek level, lalu putar ulang")
    p.add_argument("--gain", type=float, default=None,
                   help="penguat suara mic; default 2x untuk mic ESP32-P4 (udp:...), 1x untuk mic USB")
    a = p.parse_args()

    mic = int(a.mic) if a.mic is not None and a.mic.isdigit() else a.mic

    if a.list_devices:
        import sounddevice as sd
        print(sd.query_devices())
        return
    port_udp = int(a.mic[4:]) if isinstance(mic, str) and mic.startswith("udp:") else None
    if a.tes_mic:
        tes_mic_udp(port_udp, gain=a.gain or 2.0) if port_udp else tes_mic(mic, gain=a.gain or 1.0)
        return

    gerbang = Gerbang()
    pengirim = Pengirim(a.broker, a.port, gerbang)        # cek broker dulu sebelum memuat model yang berat
    transkriptor = TranskriptorHttp(a.whisper_url) if a.whisper_url else Transkriptor(a.model, a.engine, a.device, a.beam)
    if hasattr(transkriptor, "panaskan"):
        threading.Thread(target=transkriptor.panaskan, daemon=True).start()   # mic tetap langsung mendengar
    layanan = LayananSTT(
        transkriptor=transkriptor,
        pengirim=pengirim, gerbang=gerbang, vad=DetektorSuara(a.vad, a.energi),
        mic=MikrofonUdp(port_udp, gerbang, gain=a.gain or 2.0) if port_udp else Mikrofon(mic, gerbang, gain=a.gain or 1.0), nama=a.nama, log=a.log)
    pengirim.saat_robot_selesai = layanan.robot_selesai
    pengirim.saat_robot_baca = layanan.robot_baca
    try:
        layanan.jalankan()
    except KeyboardInterrupt:
        print("\n[STT] Berhenti.")
    finally:
        layanan.berhenti()


if __name__ == "__main__":
    main()
