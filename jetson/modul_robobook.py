"""
modul_robobook.py  (RoboBook, Kelompok 114 TPT ITB)
===================================================
Modul yang bisa ditukar-tukar oleh pengatur alur (robobook_main.py):

  STT   : SttTiruan (ketik di terminal / kotak uji)  |  SttWhisper (mikrofon + Whisper)
  TTS   : TtsTiruan (tanpa suara, durasi diperkirakan) |  TtsHttp (Piper /tts, VoxCPM2 :8880/tts)
  Otak  : OtakTiruan (jawaban aturan sederhana)       |  OtakN8n (Webhook n8n, AI Agent)

Setiap modul punya bentuk yang sama, jadi modul teman (STT/TTS/n8n) tinggal dipasang
lewat argumen tanpa mengubah menu dan wajah. Kontrak singkat:

  stt.dengar(kabar)  -> teks (str) atau None kalau tidak ada ucapan.
                        kabar("dengar") dipanggil saat suara mulai ditangkap,
                        kabar("proses") saat suara sedang diubah jadi teks.
  tts.buat(teks)     -> bytes audio WAV, atau None (pengatur alur tetap jalan tanpa suara).
  otak.tanya(teks, sesi, buku) -> list segmen [{"emosi": <ekspresi wajah|None>, "teks": "..."}]

Hanya library standar Python. Jalan di Python 3.6 (Jetson Nano JetPack 4.x) sampai 3.12.
"""

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Callable, List, Optional

# ---------------------------------------------------------------------------
# Emosi: tag dari prompt AI Agent n8n -> nama ekspresi wajah RoboBook
# ---------------------------------------------------------------------------
# Semua tag VoxCPM2 dipetakan ke 12 ekspresi yang ada di firmware ESP32-P4. Tag yang tidak ada di
# sini (serious, shh) memakai ekspresi awal segmen (mis. "reading" saat membacakan buku).
PETA_EMOSI = {
    "excited": "excited",
    "happy": "happy",
    "calm": "happy",
    "curious": "thinking",
    "sad": "sad",
    "surprised": "surprised",
    "scared": "surprised",   # firmware tidak punya wajah takut
    "angry": "confused",     # firmware tidak punya wajah marah; robot anak tidak perlu marah
    "whispers": "reading",
    "sleepy": "sleepy",
    "laughs": "happy",
    "sigh": "sad",
    "hmm": "thinking",
}
_POLA_TAG = re.compile(r"\[(excited|happy|calm|curious|sad|surprised|scared|angry|serious|whispers|sleepy"
                       r"|laughs|sigh|hmm|shh)\]", re.I)
_POLA_TAG_LAIN = re.compile(r"\[[^\]]{1,24}\]")
_POLA_KALIMAT = re.compile(r"[^.!?]+[.!?]*")


def pecah_emosi(teks: str, emosi_awal: Optional[str] = None) -> List[dict]:
    """'[excited] Wah! Seru. [sad] Sayang sekali.' ->
       [{'emosi':'excited','teks':'Wah!'}, {'emosi':'excited','teks':'Seru.'}, {'emosi':'sad','teks':'Sayang sekali.'}]
    Tag dibuang dari teks supaya tidak ikut dibacakan TTS."""
    bagian = _POLA_TAG.split(teks or "")
    hasil = []

    def tambah(tag: Optional[str], potongan: str) -> None:
        emosi = PETA_EMOSI.get(tag.lower(), emosi_awal) if tag else emosi_awal
        for k in _POLA_KALIMAT.findall(potongan or ""):
            k = re.sub(r"\s+", " ", _POLA_TAG_LAIN.sub("", k)).strip()
            if k and re.search(r"\w", k):
                hasil.append({"emosi": emosi, "teks": k})

    tambah(None, bagian[0])
    for i in range(1, len(bagian), 2):
        tambah(bagian[i], bagian[i + 1] if i + 1 < len(bagian) else "")
    return hasil


# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------
def durasi_wav_ms(data: Optional[bytes]) -> int:
    if not data or data[:4] != b"RIFF":
        return 0
    try:
        import io
        with wave.open(io.BytesIO(data), "rb") as w:
            return int(w.getnframes() * 1000 / max(1, w.getframerate()))
    except Exception:
        return 0


def perkiraan_ms(teks: str) -> int:
    """Perkiraan lama bicara kalau tidak ada audio: sekitar 65 ms per huruf, minimal 1,2 detik."""
    return max(1200, int(len(teks or "") * 65))


def buat_bunyi(nada, volume: float = 0.35, rate: int = 24000, hening_awal_ms: int = 150) -> bytes:
    """Bunyi pendek ala Siri dari beberapa nada [(frekuensi_hz, ms), ...] -> WAV mono 16-bit.
    hening_awal_ms: speaker HDMI sering "bangun" telat, tanpa jeda awal bunyinya bisa terpotong."""
    import math
    from array import array
    sampel = array("h", [0] * (rate * hening_awal_ms // 1000))
    for frek, ms in nada:
        n = rate * ms // 1000
        for i in range(n):
            t = i / rate
            naik = min(1.0, i / (rate * 0.005))                 # 5 ms fade-in supaya tidak "klik"
            turun = math.exp(-4.0 * i / n)                       # meluruh seperti lonceng
            nilai = math.sin(2 * math.pi * frek * t) + 0.25 * math.sin(4 * math.pi * frek * t)
            sampel.append(int(32767 * volume * naik * turun * nilai / 1.25))
    sampel.extend([0] * (rate * 40 // 1000))
    if sys.byteorder == "big":
        sampel.byteswap()
    import io
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(sampel.tobytes())
    return b.getvalue()


BUNYI_TING = buat_bunyi([(1318.5, 90), (1760.0, 200)])          # naik: "aku dengar"
BUNYI_TUNG = buat_bunyi([(523.3, 60), (392.0, 120)], 0.2)       # rendah & pelan: "sudah, aku proses"
                                                                 # (jauh dari nada ting supaya tidak terdengar "ting lagi")


class PemutarAudio:
    """Memutar WAV dan bisa dihentikan dari thread lain (tombol Jeda / Berhenti).
    Windows: winsound (bawaan Python). Linux/Jetson: aplay, paplay, atau ffplay. macOS: afplay.
    Kalau tidak ada pemutar, program tetap menunggu selama durasi audio (tanpa suara)."""

    def __init__(self) -> None:
        self._henti = threading.Event()
        self._proc = None  # type: Optional[subprocess.Popen]
        self._proc_bunyi = None  # type: Optional[subprocess.Popen]
        self._file_bunyi = {}  # type: dict
        self._win = sys.platform.startswith("win")
        self._cmd = None  # type: Optional[List[str]]
        if not self._win:
            for c in (["aplay", "-q"], ["paplay"], ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"], ["afplay"]):
                if shutil.which(c[0]):
                    self._cmd = c
                    break
            # Pilih speaker tanpa mengubah setelan audio sistem (Jetson dipakai bersama), mis.
            # ROBOBOOK_SPEAKER=plughw:CARD=Device  (nama kartu dari "aplay -l")
            alat = os.environ.get("ROBOBOOK_SPEAKER")
            if alat and shutil.which("aplay"):
                self._cmd = ["aplay", "-q", "-D", alat]
        self.ada_suara = self._win or self._cmd is not None

    def bunyi(self, data: Optional[bytes]) -> None:
        """Bunyi pendek (ting/tung) tanpa menunggu selesai. Tidak mengganggu putar()."""
        if not data or not self.ada_suara:
            return
        try:
            path = self._file_bunyi.get(id(data))
            if path is None:
                fd, path = tempfile.mkstemp(suffix=".wav", prefix="robobook_bunyi_")
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                self._file_bunyi[id(data)] = path
            if self._win:
                import winsound  # type: ignore
                winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
                return
            if self._proc_bunyi is not None and self._proc_bunyi.poll() is None:
                self._proc_bunyi.terminate()
            self._proc_bunyi = subprocess.Popen(self._cmd + [path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            print("[Audio] Bunyi gagal:", e)

    def _tunggu_bunyi(self) -> None:
        """Speaker (ALSA hw) hanya bisa dipakai satu pemutar: tunggu ting selesai dulu."""
        p = self._proc_bunyi
        if p is not None and p.poll() is None:
            try:
                p.wait(timeout=0.8)
            except Exception:
                p.terminate()

    def putar(self, data: Optional[bytes], durasi_ms: int) -> bool:
        """Blok sampai selesai. True = selesai normal, False = dihentikan."""
        self._henti.clear()
        self._tunggu_bunyi()
        path = None
        mulai = time.monotonic()
        try:
            if data and self.ada_suara:
                fd, path = tempfile.mkstemp(suffix=".wav", prefix="robobook_")
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                if self._win:
                    import winsound  # type: ignore
                    winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
                else:
                    self._proc = subprocess.Popen(self._cmd + [path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            batas = mulai + max(200, durasi_ms) / 1000.0 + 0.15
            while True:
                if self._henti.is_set():
                    self._hentikan_sekarang()
                    return False
                if self._proc is not None and self._proc.poll() is not None and not durasi_ms:
                    return True
                if time.monotonic() >= batas and (self._proc is None or self._proc.poll() is not None or durasi_ms):
                    return True
                time.sleep(0.03)
        finally:
            if self._proc is not None:
                try:
                    self._proc.wait(timeout=0.5)
                except Exception:
                    self._hentikan_sekarang()
                self._proc = None
            if path:
                for _ in range(10):
                    try:
                        os.remove(path)
                        break
                    except OSError:
                        time.sleep(0.05)

    def berhenti(self) -> None:
        self._henti.set()

    def _hentikan_sekarang(self) -> None:
        if self._win:
            try:
                import winsound  # type: ignore
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        if self._proc is not None:
            try:
                self._proc.terminate()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# TTS
# ---------------------------------------------------------------------------
class TtsTiruan:
    nama = "tiruan (tanpa suara)"

    def buat(self, teks: str) -> Optional[bytes]:
        return None


class TtsHttp:
    """POST {"text": "..."} ke server TTS, balasannya file audio WAV.
    Cocok untuk tts_server.py (Piper, http://localhost:5000/tts) dan VoxCPM2 (http://127.0.0.1:8880/tts)."""

    def __init__(self, url: str, kunci_teks: str = "text", timeout: float = 45.0) -> None:
        self.url, self.kunci, self.timeout = url, kunci_teks, timeout
        self.nama = "HTTP " + url
        # server tts-baca di PC (port 8881) juga bisa: nada per emosi + /cerita (pendongeng)
        self.pendongeng = url.rstrip("/").endswith("/tts") and ":8881" in url

    def cerita(self, judul: str, halaman: List[str], sebelumnya: str = "") -> Optional[List[dict]]:
        """Teks halaman -> narasi pendongeng [{"emosi","teks"(,"tokoh","suara")}] ([] = bukan cerita). None kalau gagal."""
        url = self.url.rstrip("/")[:-len("/tts")] + "/cerita"
        body = json.dumps({"judul": judul, "halaman": halaman, "sebelumnya": sebelumnya}).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:   # server bisa menunggu kuota Groq / LLM lokal
                d = json.loads(r.read().decode("utf-8"))
            return [x for x in d.get("segmen") or [] if x.get("teks")]
        except Exception as e:
            print("[Cerita] Gagal memanggil {}: {}".format(url, e))
            return None

    def kuis(self, judul: str, isi: str, jumlah: int = 4) -> Optional[List[dict]]:
        """Isi buku -> soal pilihan ganda [{"tanya","pilihan"[3],"benar","penjelasan"}] dari AI di PC. None kalau gagal."""
        if not self.pendongeng:
            return None
        url = self.url.rstrip("/")[:-len("/tts")] + "/kuis"
        body = json.dumps({"judul": judul, "isi": isi, "jumlah": jumlah}).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.loads(r.read().decode("utf-8"))
            soal = [x for x in d.get("soal") or []
                    if x.get("tanya") and len(x.get("pilihan") or []) == 3 and x.get("benar") in (0, 1, 2)]
            return soal or None
        except Exception as e:
            print("[Kuis] Gagal memanggil {}: {}".format(url, e))
            return None

    def buat(self, teks: str, emosi: Optional[str] = None, suara: Optional[str] = None) -> Optional[bytes]:
        isi = {self.kunci: teks}
        if emosi and self.pendongeng:
            isi["emosi"] = emosi          # nada & kecepatan suara mengikuti emosi kalimat
        if suara and self.pendongeng:
            isi["suara"] = suara          # suara tokoh yang sedang berbicara (dari /cerita)
        body = json.dumps(isi).encode("utf-8")
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = r.read()
        except Exception as e:
            print("[TTS] Gagal memanggil {}: {}".format(self.url, e))
            return None
        if data[:4] != b"RIFF":
            print("[TTS] Balasan bukan WAV ({} byte). Suara dilewati, cek format server TTS.".format(len(data)))
            return None
        return data


# ---------------------------------------------------------------------------
# STT
# ---------------------------------------------------------------------------
class SttTiruan:
    """Ucapan diketik (terminal atau kotak uji di menu). Cocok untuk demo di laptop tanpa mikrofon."""
    nama = "tiruan (ketik ucapan)"
    pakai_mik = False

    def __init__(self) -> None:
        self._q = queue.Queue()  # type: queue.Queue

    def masukkan(self, teks: str) -> None:
        if teks and teks.strip():
            self._q.put(teks.strip())

    def dengar(self, kabar: Callable[[str], None], timeout: float = 0.5) -> Optional[str]:
        try:
            teks = self._q.get(timeout=timeout)
        except queue.Empty:
            return None
        kabar("dengar")
        time.sleep(0.7)   # supaya status "mendengarkan" sempat terlihat
        kabar("proses")
        time.sleep(0.4)
        return teks.lower()


class SttWhisper:
    """Mikrofon + Whisper lokal, pengaturan sama dengan main2_revised.py hasil perbaikan tim:
    energy threshold 1200, cek RMS minimal 0.008, filter frasa halusinasi."""
    pakai_mik = True
    FRASA_NOISE = ("terima kasih kerana menonton", "terima kasih", "subscribe", "like", "komen", "suka")

    def __init__(self, model: str = "small", energi: int = 1200, rms_min: float = 0.008) -> None:
        try:
            import speech_recognition as sr  # type: ignore
            import numpy as np  # type: ignore
            import whisper  # type: ignore
        except ImportError as e:
            raise RuntimeError("Butuh: pip install SpeechRecognition pyaudio openai-whisper numpy ({})".format(e))
        self.sr, self.np = sr, np
        print("[STT] Memuat Whisper '{}' ...".format(model))
        self.model = whisper.load_model(model)
        self.rec = sr.Recognizer()
        self.rec.energy_threshold = energi
        self.rec.dynamic_energy_threshold = False
        self.rms_min = rms_min
        self.nama = "Whisper " + model

    def dengar(self, kabar: Callable[[str], None], timeout: float = 5.0) -> Optional[str]:
        sr, np = self.sr, self.np
        try:
            with sr.Microphone(sample_rate=16000) as mic:
                audio = self.rec.listen(mic, timeout=timeout, phrase_time_limit=6)
        except sr.WaitTimeoutError:
            return None
        except Exception as e:
            print("[STT] Mikrofon error:", e)
            time.sleep(1.0)
            return None
        raw = audio.get_raw_data(convert_rate=16000, convert_width=2)
        x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if x.size == 0 or float(np.sqrt(np.mean(x * x))) < self.rms_min:
            return None
        kabar("proses")
        try:
            hasil = self.model.transcribe(x, language="id", fp16=False,
                                          initial_prompt="Halo RoboBook, aku mau cari buku cerita.",
                                          no_speech_threshold=0.6, logprob_threshold=-1.0)
        except Exception as e:
            print("[STT] Whisper error:", e)
            return None
        teks = (hasil.get("text") or "").strip().lower()
        if not teks or teks.strip(" .!?") in self.FRASA_NOISE:
            return None
        return teks


# ---------------------------------------------------------------------------
# Otak (jawaban bebas)
# ---------------------------------------------------------------------------
class OtakTiruan:
    """Jawaban aturan sederhana (seperti ngobrol_dengan_ai di main2), sudah memakai tag emosi
    yang sama dengan prompt AI Agent n8n, supaya alurnya sama persis saat n8n dipasang."""
    nama = "tiruan (aturan sederhana)"

    def tanya(self, teks: str, sesi: str, buku: Optional[dict] = None) -> List[dict]:
        t = (teks or "").lower()
        if any(k in t for k in ("nama", "siapa kamu")):
            j = "[excited] Aku RoboBook, robot teman bacamu di perpustakaan! [calm] Aku bisa carikan buku dan membacakannya."
        elif any(k in t for k in ("dino", "dinosaurus")):
            j = "[excited] Wah, kamu suka dinosaurus ya! [curious] Coba bilang cari buku, siapa tahu ada buku dino."
        elif any(k in t for k in ("sedih", "takut", "marah")):
            j = "[sad] Tidak apa-apa, semua orang pernah merasa begitu. [calm] Mau aku bacakan cerita supaya lebih senang?"
        elif any(k in t for k in ("terima kasih", "makasih")):
            j = "[laughs] Sama-sama, teman! [calm] Datang lagi ya."
        elif buku and any(k in t for k in ("tentang apa", "ceritanya", "isinya")):
            j = "[curious] " + (buku.get("sinopsis") or "Aku belum tahu isi buku ini.")
        else:
            j = "[curious] Hmm, pertanyaan yang menarik! [calm] Nanti otakku yang asli bisa menjawabnya. Mau cari buku dulu?"
        return pecah_emosi(j)


class OtakN8n:
    """Panggil Webhook n8n. Kirim {"sesi","teks","buku_id","judul"}.
    Terima {"segmen":[{"emosi","teks"}...]} (setelah node Pecah Emosi), atau {"output": "..."} mentah dari AI Agent."""

    def __init__(self, url: str, timeout: float = 90.0) -> None:
        self.url, self.timeout = url, timeout
        self.nama = "n8n " + url

    def tanya(self, teks: str, sesi: str, buku: Optional[dict] = None) -> List[dict]:
        body = {"sesi": sesi, "teks": teks, "buku_id": (buku or {}).get("id"), "judul": (buku or {}).get("judul")}
        req = urllib.request.Request(self.url, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = json.loads(r.read().decode("utf-8") or "{}")
        except Exception as e:
            print("[Otak] n8n gagal:", e)
            return [{"emosi": "confused", "teks": "Aduh, otakku sedang tidak tersambung. Coba lagi sebentar lagi ya."}]
        if isinstance(data, list) and data:
            data = data[0]
        if isinstance(data, dict) and isinstance(data.get("segmen"), list):
            out = []
            for s in data["segmen"]:
                if isinstance(s, dict) and str(s.get("teks", "")).strip():
                    em = s.get("emosi")
                    out.append({"emosi": PETA_EMOSI.get(em, em), "teks": str(s["teks"]).strip()})
            if out:
                return out
        if isinstance(data, dict) and data.get("output"):
            return pecah_emosi(str(data["output"]))
        print("[Otak] Balasan n8n tidak dikenali:", str(data)[:200])
        return [{"emosi": "confused", "teks": "Maaf, jawabanku hilang di jalan. Coba tanya lagi ya."}]


# ---------------------------------------------------------------------------
# Data buku
# ---------------------------------------------------------------------------
def muat_buku(path: Path, folder_sampul: Path) -> List[dict]:
    """Baca daftar buku dari JSON. Nanti bisa diganti dengan tabel books di Postgres / n8n."""
    daftar = json.loads(Path(path).read_text(encoding="utf-8"))
    hasil = []
    for i, b in enumerate(daftar):
        sampul = b.get("sampul") or ""
        if sampul and not (Path(folder_sampul) / sampul).is_file():
            print("[Buku] Sampul tidak ada, pakai sampul warna: {}".format(sampul))
            sampul = ""
        hasil.append({
            "id": int(b.get("id", i + 1)),
            "judul": str(b.get("judul") or "Tanpa judul"),
            "penulis": str(b.get("penulis") or ""),
            "kategori": str(b.get("kategori") or "Koleksi Lainnya"),
            "sinopsis": str(b.get("sinopsis") or "Sinopsis belum tersedia."),
            "sampul": sampul,
            "pdf": str(b.get("pdf") or ""),
            "isi": b.get("isi") or None,
            "sampul_file": str(b.get("sampul_file") or ""),   # sampul dari database (buku_mqtt)
        })
    return hasil


def isi_dari_pdf(path: str, maks_karakter: int = 1500) -> Optional[str]:
    """Ambil sampai 3 halaman narasi pertama (logika sama dengan _bacakan_pdf di main2). Butuh PyMuPDF."""
    try:
        import fitz  # type: ignore
    except ImportError:
        print("[PDF] PyMuPDF belum terpasang (pip install pymupdf), pakai sinopsis.")
        return None
    p = Path(path)
    if not p.is_file():
        alt = Path("buku_pdf") / p.name
        if not alt.is_file():
            print("[PDF] File tidak ada:", path)
            return None
        p = alt
    lewati = ("daftar isi", "table of contents", "kata pengantar", "preface", "penerbit", "copyright",
              "isbn", "hak cipta", "tentang penulis", "ucapan terima kasih")
    teks, diambil = "", 0
    try:
        doc = fitz.open(str(p))
        for i in range(min(30, len(doc))):
            t = re.sub(r"https?://\S+|\S+@\S+", "", doc[i].get_text())
            t = re.sub(r"[_\-]{2,}|[|•●▪«»§©®™<>*#@~^\[\]{}\\/]", " ", t)
            t = re.sub(r"\s+", " ", t).strip()
            if len(t) < 200 or any(k in t.lower()[:300] for k in lewati):
                continue
            if sum(c.isdigit() for c in t) / max(1, len(t)) > 0.15:
                continue
            teks += t + " "
            diambil += 1
            if diambil >= 3:
                break
        doc.close()
    except Exception as e:
        print("[PDF] Gagal membaca:", e)
        return None
    teks = teks.strip()
    if len(teks) > maks_karakter:
        teks = teks[:maks_karakter]
        akhir = max(teks.rfind("."), teks.rfind("!"), teks.rfind("?"))
        if akhir > maks_karakter // 2:
            teks = teks[:akhir + 1]
    return teks or None


_STOP = {"bacakan", "baca", "buka", "mau", "aku", "saya", "tolong", "buku", "cerita", "yang", "tentang",
         "robobook", "robo", "book", "the", "ini", "itu", "deh", "dong", "sih", "ceritakan", "dengar"}


def _bunyi(w: str) -> str:
    """Samakan ejaan yang bunyinya mirip, karena STT sering menulis 'sofi' untuk 'Sophie'."""
    for a, b in (("ph", "f"), ("ie", "i"), ("y", "i"), ("ck", "k"), ("c", "k"), ("q", "k"), ("v", "f"), ("oo", "u")):
        w = w.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", w)


def _kata(teks: str) -> set:
    return {_bunyi(w) for w in re.split(r"[^a-z0-9]+", (teks or "").lower()) if len(w) > 3 and w not in _STOP}


def cocokkan_buku(teks: str, daftar: List[dict]) -> Optional[int]:
    """Cari buku yang judulnya disebut (logika _match_book_by_voice di main2, plus cocok sebagian)."""
    ku = _kata(teks)
    if not ku:
        return None
    terbaik, skor_terbaik = None, 0.0
    for b in daftar:
        kj = _kata(b["judul"])
        skor = float(len(ku & kj))
        for a in ku:
            for c in kj:
                if a != c and min(len(a), len(c)) >= 4 and (a in c or c in a):
                    skor += 0.5
        if skor > skor_terbaik:
            terbaik, skor_terbaik = b["id"], skor
    return terbaik if skor_terbaik >= 1 else None
