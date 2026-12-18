"""
robobook_main.py  (RoboBook, Kelompok 114 TPT ITB)
==================================================
PENGATUR ALUR: satu-satunya bagian yang memutuskan layar mana yang tampil, kapan mikrofon
mendengar, dan kapan robot bicara. Menu (browser) dan wajah (ESP32-P4) hanya menampilkan.

    Mik/ketik -> STT --+                       +--> TTS -> speaker
                       +--> PENGATUR ALUR -----+--> Menu (web/menu.html, http://127.0.0.1:8770)
    Sentuhan menu -----+    (file ini)         +--> Wajah (ESP32-P4 lewat COM, atau browser)
                                               +--> Otak (n8n) untuk pertanyaan bebas

Contoh menjalankan (Anaconda Prompt, di folder ini):
    python robobook_main.py                         # semua tiruan, buka menu di browser
    python robobook_main.py --esp COM15             # + wajah di monitor Waveshare
    python robobook_main.py --esp COM15 --kiosk     # browser layar penuh
    python robobook_main.py --tts http://localhost:5000/tts         # TTS Piper (tts_server.py)
    python robobook_main.py --tts http://127.0.0.1:8880/tts         # TTS VoxCPM2 teman
    python robobook_main.py --otak http://<ip-server>:5678/webhook/robobook/tanya   # n8n lewat Webhook
    python robobook_main.py --otak mqtt://<ip-pc>:1883 --tts http://<ip-pc>:8880/tts  # n8n lewat MQTT
    python robobook_main.py --stt whisper           # mikrofon sungguhan (butuh Whisper)
    python robobook_main.py --stt mqtt://<ip-pc>:1883  # telinga = stt_service.py teman lewat MQTT

Saat jalan, ketik ucapan di terminal ini lalu Enter (mis. "vision", "cari buku",
"dunia sophie", "bacakan", "jeda", "lanjut", "kembali"). Ketik q untuk keluar.
Python 3.6+ (Jetson Nano) sampai 3.12.
"""

import argparse
import os
import queue
import random
import re
from contextlib import contextmanager
import sys
import threading
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional

import alat_buku
import kuis
from modul_robobook import (BUNYI_TING, BUNYI_TUNG, OtakN8n, OtakTiruan, PemutarAudio, SttTiruan, TtsHttp, TtsTiruan,
                            cocokkan_buku, durasi_wav_ms, isi_dari_pdf, muat_buku, pecah_emosi, perkiraan_ms)
from robobook_face import Backend, FaceController, WebBackend, SerialBackend, open_kiosk
from robobook_menu import MenuServer

HERE = Path(__file__).resolve().parent

# "cukup bacanya", "udah ya", "stop" ... saat membaca -> bacaan dihentikan (tanpa AI, langsung)
KATA_STOP_BACA = (" cukup", "udah", " selesai", "hentikan", "berhenti", " stop", "sampai sini", "nggak usah",
                  "gak usah", " ga usah", "jangan dibaca", "jangan baca", "jangan dilanjut", "tidak usah")
BACA_DEPAN = 3   # berapa kalimat disiapkan suaranya lebih dulu (menutup jeda kalau Edge TTS sesekali lambat)
KATA_BANGUN = ("vision", "visyen", "visen", "robobook", "robo book", "robot book", "halo robo", "hai robo", "halo", "hai")
_BUAT_TTS = object()   # penanda: audio belum ada, buat lewat self.tts
JEDA_VISION_S = 8.0    # bacaan dijeda karena "Vision", lalu anak diam selama ini -> bacaan dilanjutkan
CERITA_HALAMAN = 4     # pendongeng: halaman per permintaan ke server
CERITA_HURUF = 2500    # ... atau sampai sebanyak ini huruf
CERITA_DEPAN = 12      # pendongeng menyiapkan paling banyak sekian kalimat di depan yang sedang dibaca
KEMBALI_KE = {"menu": "sapa", "koleksi": "menu", "detail": "koleksi", "baca": "detail", "sapa": "sapa", "kuis": "menu",
              "ngobrol": "menu"}
# robot bisa disela dengan "Vision" saat bicara biasa (kuis, ngobrol), seperti saat membacakan buku.
# ROBOBOOK_SELA=0 -> perilaku lama (mic ditutup selama robot bicara)
SELA_VISION = os.environ.get("ROBOBOOK_SELA", "1") != "0"
# Wajah saat membacakan buku: tetap "reading". ROBOBOOK_WAJAH_BACA=emosi = ganti ekspresi per kalimat (cara lama).
WAJAH_BACA_EMOSI = os.environ.get("ROBOBOOK_WAJAH_BACA", "") == "emosi"
NAMA_SENDIRI = re.compile(r"vi[sz]i?y?e?n|vision", re.I)   # robot menyebut namanya sendiri -> jangan menyela diri
KUIS_JUMLAH = 4        # soal per permainan
KUIS_TUNGGU_S = 15.0   # saat kuis: anak boleh mulai menjawab tanpa "Vision" selama ini setelah soal dibacakan
# Whisper sering salah tulis "kuis": "quiz", "kuiz", bahkan "Main question?"
KATA_KUIS = ("kuis", "quiz", "quis", "kwis", "kuiz", "kuys", "kuist", "question", "tebak")
KATA_STOP_KUIS = KATA_STOP_BACA + (" kembali", " balik", " menu", "udahan", "keluar")
# Mode Ngobrol: selama layar Ngobrol terbuka, anak boleh bicara tanpa "Vision" sampai sekian detik
# setelah robot selesai menjawab (lalu ketuk tombol mic atau panggil "Vision" lagi).
NGOBROL_TUNGGU_S = float(os.environ.get("ROBOBOOK_NGOBROL_TUNGGU", "20"))
KATA_NGOBROL = ("ngobrol", "mengobrol", "ngobrul", "ngobor", "bercakap", "curhat")
# keluar dari Ngobrol (kalimat utuh / frasa jelas saja, supaya "aku udah baca bukunya" tidak dianggap pamit)
KATA_STOP_NGOBROL = ("udahan", "sudahan", "dadah", "sampai jumpa", "selesai ngobrol", "berhenti ngobrol",
                     "udah ngobrolnya", "sudah ngobrolnya", "kembali ke menu", "balik ke menu", "ke menu")
STOP_NGOBROL_SINGKAT = ("udah", "sudah", "selesai", "stop", "berhenti", "kembali", "balik", "menu", "cukup", "dah",
                        "keluar", "udah dulu", "sudah dulu", "udah ya", "sudah ya")
OBROLAN_MAKS = 12      # gelembung obrolan yang disimpan untuk layar


def ada(teks: str, kata) -> bool:
    return any(k in teks for k in kata)


class RoboBook:
    def __init__(self, buku: List[dict], menu: MenuServer, face: FaceController, stt, tts, otak,
                 batas_diam_s: float = 90.0) -> None:
        self.buku = buku
        self.menu, self.face, self.stt, self.tts, self.otak = menu, face, stt, tts, otak
        self.batas_diam = batas_diam_s
        self.sesi = uuid.uuid4().hex[:12]
        self.pemutar = PemutarAudio()
        self._lock = threading.RLock()
        self._q = queue.Queue()  # type: queue.Queue
        self._jalan = True
        self._henti_bicara = threading.Event()
        self._henti_baca = threading.Event()
        self._jeda = threading.Event()
        self.sedang_bicara = threading.Event()
        self._baca_thread = None  # type: Optional[threading.Thread]
        self._ptt_sampai = 0.0
        self._jeda_vision = 0.0  # >0: bacaan dijeda karena anak memanggil "Vision" (lanjut sendiri kalau diam)
        self._ting_terakhir = 0.0  # kapan "ting" terakhir dibunyikan (cegah ting dobel)
        self._sibuk_otak = False
        self._tahan_bicara = 0   # >0 selama robot bicara / membacakan / memutar jawaban berpotongan
        self._ucapan = []        # [(waktu mulai, teks)] kalimat robot terakhir (cek "Vision" dari suara robot sendiri)
        self.terakhir_aktif = time.monotonic()
        self._kuis = None  # type: Optional[dict]   # permainan kuis yang sedang jalan (soal, nomor, skor)
        self._suara_kuis = {}    # teks -> Future berisi WAV: suara soal kuis disiapkan sebelum dibacakan
        self._pool_kuis = None
        self.st = {
            "layar": "sapa", "arah": "maju", "buku_id": None, "sorot": None,
            "suara": {"status": "siap", "teks": ""}, "baca": None, "kuis": None, "obrolan": None, "tujuan": None, "topik": None,
            "versi": 0, "versi_buku": 0,
            "info": {"stt": getattr(stt, "nama", "?"), "tts": getattr(tts, "nama", "?"),
                     "otak": getattr(otak, "nama", "?"), "suara_ada": self.pemutar.ada_suara},
        }

    # ------------------------------------------------------------------ mulai
    def mulai(self) -> None:
        self._kirim()
        self.face.event("idle")
        if hasattr(self.otak, "pasang_alat"):
            self.otak.pasang_alat(self._alat)
        for target in (self._pekerja, self._loop_stt, self._penjaga):
            threading.Thread(target=target, daemon=True).start()

    def berhenti(self) -> None:
        if hasattr(self.stt, "tutup"):
            self.stt.tutup()
        self._jalan = False
        self._henti_baca.set()
        self.pemutar.berhenti()

    # ------------------------------------------------------------- masukan luar
    def aksi(self, data: dict) -> None:
        """Ketukan dari menu (thread HTTP). Jeda/Lanjut langsung; yang lain menyela suara lalu diantrekan."""
        a = str(data.get("a") or "")
        self.terakhir_aktif = time.monotonic()
        if a == "jeda":
            self._set_jeda(True)
            return
        if a == "lanjut":
            self._set_jeda(False)
            return
        if a == "bicara" and self._baca_aktif():
            return
        self._henti_bicara.set()
        if a != "bicara" or self.st["layar"] == "ngobrol":   # di Ngobrol, ketuk mic = sela robot lalu dengarkan
            self.pemutar.berhenti()
        self._q.put(("aksi", data))

    def ucap_ketik(self, teks: str) -> None:
        """Ucapan yang diketik (terminal / kotak uji). Dengan STT tiruan, ikut animasi mendengar."""
        teks = (teks or "").strip()
        if not teks:
            return
        if isinstance(self.stt, SttTiruan):
            self.stt.masukkan(teks)
        else:
            self._q.put(("ucap", teks.lower()))

    @contextmanager
    def _robot_bicara(self):
        """Satu blok bicara utuh (bisa berisi banyak kalimat). STT lewat MQTT diberi tahu sekali di awal
        dan sekali di akhir, supaya mic tidak dibuka di jeda antarkalimat lalu mendengar suara robot."""
        with self._lock:
            self._tahan_bicara += 1
            awal = self._tahan_bicara == 1
        if awal and hasattr(self.stt, "robot_bicara"):
            # SELA_VISION: mic tetap terbuka tapi hanya menunggu "Vision" (mode "reading" di stt_service)
            self.stt.robot_bicara(True, baca=SELA_VISION)
        try:
            yield
        finally:
            with self._lock:
                self._tahan_bicara -= 1
                akhir = self._tahan_bicara == 0
            if akhir and hasattr(self.stt, "robot_bicara"):
                # bacaan buku baru dimulai di dalam blok ini (perintah "bacakan"): langsung mode baca,
                # jangan sempat "idle" supaya suara robot tidak didengar sebagai pertanyaan
                membaca = self._baca_aktif() and not self._jeda.is_set()
                self.stt.robot_bicara(membaca, baca=membaca)

    def buku_diperbarui(self) -> None:
        """Daftar buku berubah (dari database lewat n8n): menu memuat ulang daftar."""
        with self._lock:
            self.st["versi_buku"] += 1
        self._kirim()

    def wajah_disentuh(self) -> None:
        if self.st["layar"] == "sapa":
            self.aksi({"a": "mulai"})
        elif self._baca_aktif():   # sentuh wajah saat membaca = jeda / lanjut
            self._jeda_vision = 0.0
            self.aksi({"a": "lanjut" if self._jeda.is_set() else "jeda"})

    # ------------------------------------------------------------- state & UI
    def _kirim(self) -> None:
        with self._lock:
            self.st["versi"] += 1
            snap = dict(self.st)
            snap["suara"] = dict(self.st["suara"])
            snap["baca"] = dict(self.st["baca"]) if self.st["baca"] else None
            snap["kuis"] = dict(self.st["kuis"]) if self.st["kuis"] else None
            snap["obrolan"] = [dict(x) for x in self.st["obrolan"]] if self.st["obrolan"] is not None else None
        self.menu.kirim_state(snap)
        if hasattr(self.otak, "kabar_status"):
            self.otak.kabar_status({"layar": snap["layar"], "buku_id": snap["buku_id"],
                                    "suara": snap["suara"]["status"], "teks": snap["suara"]["teks"]})

    def _ke(self, layar: str, arah: str = "maju", **lain) -> None:
        with self._lock:
            self.st["layar"], self.st["arah"], self.st["sorot"] = layar, arah, None
            if layar != "baca":
                self.st["baca"] = None
            if layar != "kuis":
                self.st["kuis"] = None
                self._kuis = None
                self._tunggu_jawaban(False)
            if layar != "ngobrol":
                self.st["obrolan"] = None
            else:
                if self.st["obrolan"] is None:
                    self.st["obrolan"] = []
                if hasattr(self.stt, "tunggu_lanjutan"):
                    self.stt.tunggu_lanjutan = NGOBROL_TUNGGU_S   # jawab lagi tanpa "Vision"
            self.st["tujuan"] = lain.pop("tujuan", None)   # "kuis": koleksi dipakai untuk memilih buku kuis
            self.st["topik"] = lain.pop("topik", None)     # Ngobrol tentang satu buku: id buku itu
            self.st.update(lain)
        self._kirim()

    def _suara(self, status: str, teks: str = "") -> None:
        with self._lock:
            self.st["suara"] = {"status": status, "teks": teks}
        self._kirim()
        if status == "dengar":
            self.face.event("listen")
        elif status in ("proses", "lanjut"):
            self.face.event("think")
        elif status == "bingung":
            self.face.event("not_understood")
        elif status == "siap" and self.face.base in ("listening", "thinking"):
            self.face.event("idle")

    def _buku(self, bid) -> Optional[dict]:
        for b in self.buku:
            if b["id"] == bid:
                return b
        return None

    # ------------------------------------------------------------- bicara
    def _bicara(self, teks: str, emosi: Optional[str] = None, henti: Optional[threading.Event] = None,
                audio=_BUAT_TTS, ms: int = 0) -> bool:
        """Satu ucapan: TTS -> putar -> wajah lip-sync -> bar suara. False kalau disela.
        audio diisi kalau WAV sudah dibuat di PC (OtakMqtt); None = tampilkan teks tanpa suara."""
        henti = henti or self._henti_bicara
        if henti.is_set() or not teks:
            return False
        with self._robot_bicara():
            return self._bicara_isi(teks, emosi, henti, audio, ms)

    def _bicara_isi(self, teks, emosi, henti, audio, ms) -> bool:
        self._tambah_obrolan("robot", teks)
        self._suara("bicara", teks)
        self._ucapan = self._ucapan[-3:] + [(time.monotonic(), teks)]
        if audio is _BUAT_TTS:
            audio = self.tts.buat(teks)
        if henti.is_set():
            return False
        ms = durasi_wav_ms(audio) or ms or perkiraan_ms(teks)
        if emosi:
            self.face.set_expression(emosi)
        self.sedang_bicara.set()
        try:
            with self.face.speaking(teks, audio, mode=None if emosi else "answer", caption_hold_s=0, ms=ms):
                ok = self.pemutar.putar(audio, ms)
        finally:
            self.sedang_bicara.clear()
        return ok

    def _bicara_segmen(self, segmen: List[dict]) -> None:
        for s in segmen:
            if not self._bicara(s["teks"], s.get("emosi")):
                break
        self.face.event("idle")
        if self.st["suara"]["status"] == "bicara":
            self._suara("siap")

    def _katakan(self, teks: str, emosi: Optional[str] = None) -> None:
        self._bicara_segmen([{"teks": teks, "emosi": emosi}])

    # ------------------------------------------------------------- pekerja
    def _pekerja(self) -> None:
        while self._jalan:
            try:
                jenis, isi = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            self.terakhir_aktif = time.monotonic()
            self._henti_bicara.clear()
            try:
                if jenis == "aksi":
                    self._tangani_aksi(isi)
                else:
                    self._tangani_ucap(isi)
            except Exception as e:  # jangan sampai satu error mematikan robot
                print("[Alur] Error:", repr(e))
                self.face.event("idle")
                self._suara("siap")

    def _tangani_aksi(self, d: dict) -> None:
        a, layar = d.get("a"), self.st["layar"]
        if a == "mulai":
            self._bangun()
        elif a == "buka":
            tujuan = d.get("layar")
            if tujuan == "koleksi":
                self._ke("koleksi")
                self._katakan("Ini koleksi bukunya. Pilih satu ya!", "happy")
            elif tujuan == "menu":
                self._ke("menu", "mundur")
        elif a == "kuis":
            self._kuis_atau_pilih(d.get("id"))
        elif a == "kuis_pilih":
            self._pilih_buku_kuis()
        elif a == "jawab":
            if self._kuis and not self._kuis["selesai"] and d.get("id") is not None:
                self._jawab_kuis(pilih=int(d["id"]))
        elif a == "ngobrol":
            self._mulai_ngobrol(d.get("id"))
        elif a == "tanya":   # contoh pertanyaan yang diketuk di layar Ngobrol
            teks = str(d.get("teks") or "").strip()
            if teks:
                self._tangani_ucap(teks.lower())
        elif a == "buku":
            if self.st.get("tujuan") == "kuis":
                self._mulai_kuis(int(d.get("id")))
            else:
                self._buka_buku(int(d.get("id")), bacakan=False, lewat_suara=False)
        elif a == "bacakan":
            b = self._buku(int(d.get("id") or self.st["buku_id"] or 0))
            if b:
                self._mulai_baca(b)
        elif a == "sinopsis":
            b = self._buku(int(d.get("id") or self.st["buku_id"] or 0))
            if b:
                self._bicara_segmen(pecah_emosi(b["sinopsis"], "happy"))
        elif a in ("berhenti", "kembali"):
            self._kembali()
        elif a == "ulangi":
            b = self._buku(self.st["buku_id"])
            if b:
                self._mulai_baca(b)
        elif a == "buku_lain":
            self._hentikan_baca()
            self._ke("koleksi", "mundur")
        elif a == "bicara":
            detik = NGOBROL_TUNGGU_S if layar == "ngobrol" else 8.0
            self._ptt_sampai = time.monotonic() + detik
            self._suara("dengar", "")
            if hasattr(self.stt, "buka_dengar"):
                self.stt.buka_dengar(detik)   # telinga (stt_service) ikut mendengar tanpa "Vision"
        elif a == "diam":
            if layar != "sapa":
                self._hentikan_baca()
                self._ke("sapa", "mundur", buku_id=None)
                self._suara("siap")
                self.face.event("idle")

    def _tangani_ucap(self, teks: str) -> None:
        t = " " + teks.lower().strip(" .,!?") + " "
        layar = self.st["layar"]
        self._ptt_sampai = 0.0
        if layar == "kuis" and self._kuis and self._ucap_kuis(t, teks):
            return
        if layar == "ngobrol":
            self._ucap_ngobrol(t, teks)
            return
        if layar == "sapa" and getattr(self.stt, "sudah_bangun", False):
            # STT lewat MQTT hanya mengirim teks setelah "Vision" dipanggil, dan kata itu sudah dibuang
            if self._perintah(t, teks, "menu", setelah_bangun=True):
                return
            self.face.event("wake")
            self._ke("menu")
            layar = "menu"
        elif layar == "sapa":
            if not ada(t, KATA_BANGUN):
                self._suara("siap")
                return
            sisa = t
            for k in KATA_BANGUN:
                sisa = sisa.replace(k, " ")
            if len(sisa.split()) >= 2 and self._perintah(" " + sisa.strip() + " ", teks, "menu", setelah_bangun=True):
                return
            self._suara("paham", teks)
            self._bangun()
            return
        if self._perintah(t, teks, layar):
            return
        if self._baca_aktif() and not self._jeda.is_set():
            return   # sedang membacakan: ucapan lain diabaikan supaya cerita tidak tertimpa (saat dijeda boleh bertanya)
        self._jawab_bebas(teks)

    def _perintah(self, t: str, asli: str, layar: str, setelah_bangun: bool = False) -> bool:
        """Perintah tetap (cepat, tanpa AI). True kalau dikenali."""
        def paham():
            self._suara("paham", asli)
            self.face.event("book_found" if "buku" in t else "greet")
            time.sleep(0.7)

        if (layar == "baca" or self._baca_aktif()) and ada(t, KATA_STOP_BACA):
            print("[Baca] Anak minta berhenti membaca:", asli)
            self._kembali()
            self._katakan("Oke, bacaannya aku hentikan ya.", "happy")
            return True
        if layar == "baca" and ada(t, (" jeda", "tunggu", "pause")):
            self._set_jeda(True)
            return True
        if layar == "baca" and ada(t, ("lanjut", " terus")):
            self._set_jeda(False)
            return True
        if ada(t, (" kembali", " balik", "mundur")):
            paham()
            self._kembali()
            return True
        if ada(t, (" berhenti", " stop", " udahan", " sudah ")):
            paham()
            if layar == "baca":
                self._kembali()
            else:
                self._suara("siap")
            return True
        if ada(t, (" menu", "beranda")):
            paham()
            self._hentikan_baca()
            self._ke("menu", "mundur")
            return True
        if layar in ("sapa", "menu", "detail") and ada(t, KATA_NGOBROL):   # "ayo ngobrol", di detail: tentang buku itu
            paham()
            self._mulai_ngobrol(self.st["buku_id"] if layar == "detail" else None)
            return True
        bid = cocokkan_buku(t, self.buku)
        if ada(t, KATA_KUIS):   # dicek sebelum judul buku: "main kuis" jangan sampai dikira judul buku
            paham()
            b = self._buku(bid)   # "main kuis dunia sophie" -> kuis buku itu (judul harus disebut utuh)
            self._kuis_atau_pilih(bid if b and " " + b["judul"].lower() + " " in t else None)
            return True
        if bid is not None and layar == "koleksi" and self.st.get("tujuan") == "kuis":
            paham()
            self._mulai_kuis(bid)
            return True
        if bid is not None:
            paham()
            self._buka_buku(bid, bacakan=ada(t, ("baca", "cerita", "dengar")), lewat_suara=True)
            return True
        if ada(t, ("cari buku", "cek buku", "koleksi", "daftar buku", "lihat buku", "pilih buku", "buku lain")):
            paham()
            self._hentikan_baca()
            self._ke("koleksi")
            self._katakan("Ini koleksi bukunya. Sebut judulnya atau ketuk sampulnya ya!", "happy")
            return True
        if layar == "detail" and ada(t, ("bacakan", " baca", "ceritakan", "dengar cerita")):
            paham()
            self._mulai_baca(self._buku(self.st["buku_id"]))
            return True
        if layar == "detail" and ada(t, ("sinopsis", "tentang apa", "ringkasan")):
            paham()
            b = self._buku(self.st["buku_id"])
            self._bicara_segmen(pecah_emosi(b["sinopsis"], "happy"))
            return True
        if layar == "baca" and ada(t, ("ulang",)):
            paham()
            self._mulai_baca(self._buku(self.st["buku_id"]))
            return True
        if setelah_bangun:
            return False
        return False

    def _bangun(self) -> None:
        self.face.event("wake")
        time.sleep(0.4)
        self._ke("menu")
        self.face.event("greet")
        self._katakan("Halo! Mau ngapain hari ini?", "happy")

    def _kembali(self) -> None:
        self._hentikan_baca()
        layar = self.st["layar"]
        if layar == "ngobrol" and self._buku(self.st["topik"]):
            self._ke("detail", "mundur", buku_id=self.st["topik"])
        else:
            self._ke(KEMBALI_KE.get(layar, "menu"), "mundur")
        self._suara("siap")
        self.face.event("idle")

    def _buka_buku(self, bid: int, bacakan: bool, lewat_suara: bool) -> None:
        b = self._buku(bid)
        if not b:
            return
        self._hentikan_baca()
        if lewat_suara and self.st["layar"] == "koleksi":
            with self._lock:
                self.st["sorot"] = bid
            self._kirim()
            time.sleep(0.9)  # anak sempat melihat buku yang dimaksud disorot
        self._ke("detail", "maju", buku_id=bid)
        self.face.event("book_found")
        if bacakan:
            time.sleep(0.5)
            self._mulai_baca(b)
        elif lewat_suara:
            self._katakan("Ini dia, buku {}! Mau aku bacakan?".format(b["judul"]), "excited")

    # ------------------------------------------------------------- ngobrol
    def _mulai_ngobrol(self, bid=None) -> None:
        """Ngobrol bebas, atau ngobrol tentang satu buku (bid): pertanyaan dijawab dari isi buku (alat isi_buku)."""
        self._hentikan_baca()
        b = self._buku(int(bid)) if bid else None
        if b:
            self._ke("ngobrol", "maju", topik=b["id"], buku_id=b["id"])
            self.face.event("greet")
            self._katakan("Ayo ngobrol tentang buku {}! Tanya apa aja, misalnya siapa tokohnya.".format(b["judul"]), "happy")
            return
        self._ke("ngobrol", "maju")
        self.face.event("greet")
        self._katakan("Ayo ngobrol! Langsung bicara aja, nggak usah panggil Vision. Mau tanya apa?", "happy")

    def _ucap_ngobrol(self, t: str, asli: str) -> None:
        """Ucapan anak di layar Ngobrol: semua dijawab otak (LLM), kecuali pamit / kembali ke menu."""
        if ada(t, KATA_STOP_NGOBROL) or t.strip(" .,!?") in STOP_NGOBROL_SINGKAT:
            self._suara("paham", asli)
            topik = self._buku(self.st["topik"])
            if topik and not ada(t, ("menu",)):
                self._ke("detail", "mundur", buku_id=topik["id"])
            else:
                self._ke("menu", "mundur")
            self._katakan("Oke! Makasih sudah ngobrol sama aku.", "happy")
            return
        self._tambah_obrolan("anak", asli)
        self._jawab_bebas(asli)

    def _tambah_obrolan(self, dari: str, teks: str) -> None:
        """Gelembung obrolan di layar Ngobrol. Kalimat robot yang berurutan digabung jadi satu gelembung."""
        teks = (teks or "").strip()
        if not teks:
            return
        with self._lock:
            ob = self.st.get("obrolan")
            if ob is None or self.st["layar"] != "ngobrol":
                return
            if dari == "anak":
                teks = teks[:1].upper() + teks[1:]
            if ob and ob[-1]["dari"] == dari == "robot":
                teks = ob[-1]["teks"] + " " + teks
                ob.pop()
            g = {"dari": dari, "teks": teks[-600:]}
            if dari == "robot":
                buku = [i for i in self._judul_disebut(teks) if i != self.st["topik"]]   # buku topik tak perlu kartu
                if buku:
                    g["buku"] = buku   # kartu sampul + judul di bawah gelembung, ketuk -> halaman buku itu
            ob.append(g)
            del ob[:-OBROLAN_MAKS]
        self._kirim()

    def _judul_disebut(self, teks: str, maks: int = 4) -> List[int]:
        """Id buku yang judulnya disebut robot (urut sesuai urutan disebut). Judul utuh, atau semua kata
        penting judul (minimal 2 kata) ada di kalimat robot."""
        rapi = lambda x: " " + " ".join(re.findall(r"[a-z0-9]+", (x or "").lower())) + " "
        t = rapi(teks)
        kata_t = set(t.split())
        ketemu = []
        for b in self.buku:
            j = rapi(b.get("judul"))
            if j.strip() and j in t:
                ketemu.append((t.index(j), b["id"]))
                continue
            penting = alat_buku._kata(b.get("judul"))
            if len(penting) >= 2 and all(k in kata_t for k in penting):
                ketemu.append((min(t.index(" " + k + " ") for k in penting), b["id"]))
        return [bid for _, bid in sorted(ketemu)][:maks]

    def _buku_konteks(self) -> Optional[dict]:
        """Buku yang sedang dibahas. Di Ngobrol hanya topiknya (buku_id bisa sisa layar sebelumnya)."""
        return self._buku(self.st["topik"] if self.st["layar"] == "ngobrol" else self.st["buku_id"])

    def _jawab_bebas(self, teks: str) -> None:
        self._sibuk_otak = True   # selama menunggu otak, status "proses" jangan direset loop STT
        try:
            self._suara("proses", teks)
            if hasattr(self.otak, "tanya_stream"):
                self._jawab_stream(teks)
            else:
                self._jawab_sekaligus(teks)
        finally:
            self._sibuk_otak = False

    def _jawab_sekaligus(self, teks: str) -> None:
        try:
            segmen = self.otak.tanya(teks, self.sesi, self._buku_konteks())
        except Exception as e:
            print("[Otak] Error:", e)
            segmen = []
        if not segmen:
            self._suara("bingung", "")
            time.sleep(2.0)
            if self.st["suara"]["status"] == "bingung":
                self._suara("siap")
            return
        self._bicara_segmen(segmen)

    def _jawab_stream(self, teks: str) -> None:
        """Putar tiap potongan begitu tiba dari n8n (MQTT). Ekspresi diganti tepat di awal potongan."""
        with self._robot_bicara():
            self._jawab_stream_isi(teks)

    def _jawab_stream_isi(self, teks: str) -> None:
        henti = self._henti_bicara
        aksi = None
        ada = False
        for s in self.otak.tanya_stream(teks, self.sesi, self._buku_konteks(), self.st["layar"], henti=henti):
            if s.get("tunggu"):
                self._suara("lanjut", self.st["suara"].get("teks", ""))   # kalimat berikut masih dibuat di PC
                continue
            if s.get("aksi"):
                aksi = s["aksi"]
                continue
            ada = True
            if not self._bicara(s["teks"], s.get("emosi") or "speaking", henti=henti, audio=s.get("audio"), ms=s.get("ms") or 0):
                return   # disela (ketukan / ucapan baru): sisa potongan diabaikan, n8n diberi tahu lewat robobook/batal
        if henti.is_set():
            return
        self.face.event("idle")
        if self.st["suara"]["status"] in ("bicara", "proses", "lanjut"):
            self._suara("siap")
        if not ada and not aksi:
            self._suara("bingung", "")
        if aksi:
            self._jalankan_aksi_otak(aksi)

    def _alat(self, nama: str, arg: dict):
        """Alat MCP untuk otak xiaozhi (dipanggil dari thread WebSocket saat LLM memakai alat).
        Kembali (isi_hasil, aksi_tunda): isi_hasil dibaca server, aksi_tunda dijalankan setelah jawaban selesai."""
        daftar = self.buku
        if nama == "cari_buku":
            kunci = str(arg.get("kata_kunci") or "")
            if not alat_buku._kata(kunci) and self.st["layar"] in ("sapa", "menu") and not self._baca_aktif():
                self._ke("koleksi")                      # "ada buku apa saja?" -> tampilkan koleksi
            return alat_buku.teks_hasil_cari(daftar, kunci), None
        if nama in ("buka_buku", "bacakan_buku"):
            judul = str(arg.get("judul") or "").strip()
            b = alat_buku.cari_judul(daftar, judul) if judul else self._buku(self.st["buku_id"])
            if not b:
                if judul:
                    return alat_buku.teks_hasil_cari(daftar, judul), None
                return "Belum ada buku yang terbuka di layar. Tanya anak mau buku apa, lalu pakai cari_buku.", None
            if nama == "buka_buku":
                if not self._baca_aktif():
                    self._ke("detail", "maju", buku_id=b["id"])
                    self.face.event("book_found")
                return alat_buku.ucapkan("Ini dia, buku {}! Mau aku bacakan?".format(b["judul"])), None
            return alat_buku.diam(), {"buku_id": b["id"], "bacakan": True}   # pembuka diucapkan _mulai_baca
        if nama == "isi_buku":
            judul = str(arg.get("judul") or "").strip()
            b = alat_buku.cari_judul(daftar, judul) if judul else self._buku_konteks()
            if not b:
                if judul:
                    return alat_buku.teks_hasil_cari(daftar, judul), None
                return "Belum jelas buku yang mana. Tanya anak judul bukunya.", None
            tanya = str(arg.get("pertanyaan") or "")
            return (alat_buku.potongan_vektor(self._url_cari_isi(), b, tanya)
                    or alat_buku.potongan_isi(b, self._isi_kuis(b), tanya)), None
        if nama == "kembali_ke_menu":
            return alat_buku.ucapkan("Oke, kita kembali ke menu ya."), {"layar": "menu"}
        if nama == "main_kuis":
            judul = str(arg.get("judul") or "").strip()
            b = alat_buku.cari_judul(daftar, judul) if judul else None
            return alat_buku.diam(), {"kuis": b["id"] if b else 0}   # pembuka kuis diucapkan _mulai_kuis
        raise ValueError("alat tidak dikenal: " + nama)

    def _jalankan_aksi_otak(self, aksi: dict) -> None:
        """Arahan UX dari otak, mis. {"buka_buku": "Dunia Sophie"}, {"buku_id": 3, "bacakan": True}
        atau {"layar": "koleksi"}."""
        if "kuis" in aksi:
            self._kuis_atau_pilih(aksi["kuis"] or None)
            return
        bid = aksi.get("buku_id")
        if bid is not None and self._buku(bid):
            self._buka_buku(bid, bacakan=bool(aksi.get("bacakan")), lewat_suara=False)
            return
        judul = aksi.get("buka_buku")
        if judul:
            bid = cocokkan_buku(" " + str(judul).lower() + " ", self.buku)
            if bid is not None:
                self._buka_buku(bid, bacakan=bool(aksi.get("bacakan")), lewat_suara=False)
                return
        layar = aksi.get("layar")
        if layar in ("menu", "koleksi"):
            self._hentikan_baca()
            self._ke(layar, "maju" if layar == "koleksi" else "mundur")

    # ------------------------------------------------------------- membacakan
    # ------------------------------------------------------------- main kuis
    def _tunggu_jawaban(self, on: bool) -> None:
        """Saat kuis: jendela menjawab tanpa "Vision" dibuat lebih lama (anak perlu waktu berpikir)."""
        if hasattr(self.stt, "tunggu_lanjutan"):
            self.stt.tunggu_lanjutan = KUIS_TUNGGU_S if on else 0.0

    def _isi_kuis(self, b: dict) -> str:
        isi = b.get("isi")
        if isinstance(isi, list):
            isi = "\n\n".join(str(x) for x in isi)
        if not isi and b.get("pdf"):
            isi = isi_dari_pdf(b["pdf"], maks_karakter=6000)
        return str(isi or b.get("sinopsis") or "")

    def _kirim_kuis(self, **ubah) -> None:
        with self._lock:
            if self.st["kuis"] is not None:
                self.st["kuis"].update(ubah)
        self._kirim()

    def _kuis_atau_pilih(self, bid=None) -> None:
        """Judul disebut / buku sedang dibuka -> langsung kuis buku itu. Dari menu -> anak memilih bukunya dulu."""
        if bid and self._buku(int(bid)):
            self._mulai_kuis(int(bid))
        elif self.st["layar"] in ("detail", "baca", "kuis") and self._buku(self.st["buku_id"]):
            self._mulai_kuis(self.st["buku_id"])
        else:
            self._pilih_buku_kuis()

    def _pilih_buku_kuis(self) -> None:
        self._hentikan_baca()
        self._ke("koleksi", "maju", tujuan="kuis")
        self._katakan("Mau main kuis tentang buku apa? Sebut judulnya atau ketuk sampulnya ya!", "happy")

    def _mulai_kuis(self, bid=None) -> None:
        """Main kuis tentang satu buku: buku yang sedang dibuka/terakhir dibaca, atau buku acak.
        Pembuka sampai soal pertama selesai dibacakan = satu blok bicara, supaya mic tidak sempat terbuka
        di tengahnya lalu mendengar suara robot sendiri sebagai jawaban."""
        with self._robot_bicara():
            self._mulai_kuis_isi(bid)

    def _mulai_kuis_isi(self, bid=None) -> None:
        self._hentikan_baca()
        self._kuis = None
        b = self._buku(int(bid)) if bid else self._buku(self.st["buku_id"])
        if not b:
            ada_isi = [x for x in self.buku if x.get("isi")] or self.buku
            if not ada_isi:
                self._katakan("Maaf, belum ada buku untuk kuis.", "sad")
                return
            b = random.choice(ada_isi)
        self._ke("kuis", "maju", buku_id=b["id"],
                 kuis={"judul": b["judul"], "no": 0, "jumlah": 0, "skor": 0, "tanya": "", "pilihan": [],
                       "dipilih": None, "benar": None, "hasil": None, "selesai": False, "siap": False})
        self.face.event("book_found")
        self._katakan("Ayo main kuis tentang buku {}! Sebentar ya, aku siapkan soalnya.".format(b["judul"]), "excited")
        self._suara("proses", "")
        t0 = time.monotonic()
        soal = self.tts.kuis(b["judul"], self._isi_kuis(b), KUIS_JUMLAH) if hasattr(self.tts, "kuis") else None
        if soal:
            print("[Kuis] {} soal dari AI ({:.1f} dtk)".format(len(soal), time.monotonic() - t0))
        else:
            soal = kuis.soal_cadangan(b, self.buku)
            print("[Kuis] Pakai soal cadangan ({} soal)".format(len(soal)))
        if self.st["layar"] != "kuis":
            return
        if not soal:
            self._katakan("Maaf, soal kuisnya belum bisa dibuat. Kita baca bukunya dulu yuk!", "sad")
            self._ke("detail", "mundur", buku_id=b["id"])
            return
        self._kuis = {"buku": b, "soal": soal[:KUIS_JUMLAH], "no": 0, "skor": 0, "selesai": False, "bingung": 0}
        self._siapkan_suara_kuis(self._kuis["soal"])
        self._kirim_kuis(jumlah=len(self._kuis["soal"]), siap=True)
        self._tunggu_jawaban(True)
        self._tanya_kuis()

    def _tanya_kuis(self) -> None:
        k = self._kuis
        s = k["soal"][k["no"]]
        k["bingung"] = 0
        bagian = kuis.bagian_soal(k["no"] + 1, s)
        self._audio_kuis(bagian[0])   # tunggu suara kalimat pertama siap: soal tampil bersamaan dengan suaranya
        self._kirim_kuis(no=k["no"] + 1, tanya=s["tanya"], pilihan=s["pilihan"], dipilih=None, benar=None, hasil=None)
        self._katakan_kuis(bagian, "happy")

    def _siapkan_suara_kuis(self, soal: List[dict]) -> None:
        """Buat suara semua soal + tanggapan benar/salah di latar (urut soal 1 dulu), supaya tidak ada
        jeda beberapa detik menunggu TTS di PC setiap kali soal muncul."""
        if self._pool_kuis is not None:
            self._pool_kuis.shutdown(wait=False)
        self._pool_kuis = ThreadPoolExecutor(max_workers=2)
        self._suara_kuis = {}
        for no, s in enumerate(soal):
            for teks in kuis.bagian_soal(no + 1, s) + [kuis.teks_benar(s), kuis.teks_salah(s)]:
                if teks not in self._suara_kuis:
                    self._suara_kuis[teks] = self._pool_kuis.submit(self.tts.buat, teks)

    def _audio_kuis(self, teks: str):
        f = self._suara_kuis.get(teks)
        if f is None:
            return _BUAT_TTS
        try:
            audio = f.result(timeout=20)
        except Exception:
            audio = None
        return audio if audio else _BUAT_TTS   # gagal disiapkan: buat sekarang

    def _katakan_kuis(self, bagian: List[str], emosi: str) -> None:
        for teks in bagian:
            if not self._bicara(teks, emosi, audio=self._audio_kuis(teks)):
                break
        self.face.event("idle")
        if self.st["suara"]["status"] == "bicara":
            self._suara("siap")

    def _ucap_kuis(self, t: str, asli: str) -> bool:
        """Ucapan anak saat layar kuis. True kalau sudah ditangani di sini."""
        k = self._kuis
        if k["selesai"]:
            if ada(t, ("buku lain", "ganti buku", "buku yang lain")):
                self._suara("paham", asli)
                self._pilih_buku_kuis()
                return True
            if ada(t, (" lagi", " mau", " boleh", " ayo", " iya", " ya ", " yuk", " oke")):
                self._suara("paham", asli)
                self._mulai_kuis(k["buku"]["id"])
                return True
            if ada(t, (" tidak", " nggak", " enggak", " gak ", " ga ", "udah", " sudah", " cukup")):
                self._suara("paham", asli)
                self._ke("menu", "mundur")
                self._katakan("Oke! Terima kasih sudah main kuis bersamaku.", "happy")
                return True
            return False   # perintah lain ("cari buku", judul buku, pertanyaan) diurus seperti biasa
        s = k["soal"][k["no"]]
        opsi = " " + " ".join(s["pilihan"]).lower() + " "
        stop = [x for x in KATA_STOP_KUIS if x in t and x not in opsi]   # "udahan" -> keluar, kecuali kata itu isi jawaban
        i = None if stop else kuis.cocok_jawaban(asli, s["pilihan"])
        if stop:
            self._suara("paham", asli)
            self._ke("menu", "mundur")
            self._katakan("Oke, kuisnya kita sudahi dulu ya.", "happy")
            return True
        if i is None and ada(t, ("ulang", "apa tadi", "lagi dong", "ga dengar", "gak dengar", "nggak dengar")):
            self._suara("paham", asli)
            self._katakan_kuis(kuis.bagian_soal(k["no"] + 1, s), "happy")
            return True
        self._suara("paham", asli)
        self._jawab_kuis(pilih=i, teks=asli)
        return True

    def _jawab_kuis(self, pilih: Optional[int] = None, teks: str = "") -> None:
        with self._robot_bicara():   # tanggapan + soal berikutnya = satu blok bicara (lihat _mulai_kuis)
            self._jawab_kuis_isi(pilih, teks)

    def _jawab_kuis_isi(self, pilih: Optional[int] = None, teks: str = "") -> None:
        k = self._kuis
        s = k["soal"][k["no"]]
        if pilih is None or not 0 <= pilih < len(s["pilihan"]):
            k["bingung"] += 1
            if k["bingung"] >= 2:
                self._katakan_kuis(["Jawabannya pilih A, B, atau C ya."] + kuis.bagian_soal(k["no"] + 1, s), "confused")
            else:
                self._katakan("Hmm, jawabannya A, B, atau C?", "confused")
            return
        benar = pilih == s["benar"]
        if benar:
            k["skor"] += 1
        print("[Kuis] Soal {}: anak pilih {} -> {}".format(k["no"] + 1, kuis.HURUF[pilih], "BENAR" if benar else "salah"))
        self._kirim_kuis(dipilih=pilih, benar=s["benar"], hasil="benar" if benar else "salah", skor=k["skor"])
        if benar:
            self.face.event("book_found")
            self._katakan_kuis([kuis.teks_benar(s)], "excited")
        else:
            self._katakan_kuis([kuis.teks_salah(s)], "confused")
        if self._kuis is not k:
            return   # anak keluar dari kuis saat robot bicara
        time.sleep(0.3)
        k["no"] += 1
        if k["no"] < len(k["soal"]):
            self._tanya_kuis()
            return
        k["selesai"] = True
        n = len(k["soal"])
        self._kirim_kuis(selesai=True, skor=k["skor"], hasil=None)
        self._tunggu_jawaban(False)
        print("[Kuis] Selesai: {} dari {}".format(k["skor"], n))
        self._katakan("Kuis selesai! Kamu benar {} dari {} soal. {} Mau main lagi?".format(
            k["skor"], n, kuis.pujian(k["skor"], n)), "excited" if k["skor"] * 2 >= n else "happy")

    def _baca_aktif(self) -> bool:
        return self._baca_thread is not None and self._baca_thread.is_alive()

    def _hentikan_baca(self) -> None:
        if self._baca_aktif():
            self._henti_baca.set()   # event milik pembacaan yang sedang jalan saja
            self._jeda.clear()
            self.pemutar.berhenti()
            self._baca_thread.join(timeout=3.0)
        self._baca_thread = None

    def _set_jeda(self, on: bool) -> None:
        if not self._baca_aktif():
            return
        if on:
            self._jeda.set()
            self.pemutar.berhenti()
        else:
            self._jeda.clear()
        with self._lock:
            if self.st["baca"]:
                self.st["baca"]["jeda"] = on
            self.st["suara"] = {"status": "siap" if on else "bicara", "teks": ""}
        self._kirim()
        self.face.event("idle" if on else "reading")

    def _url_cari_isi(self) -> str:
        """Alamat webhook n8n "Robobook Cari Isi Buku" di PC (host sama dengan server tts-baca). Ganti: ROBOBOOK_CARI_ISI."""
        url = os.environ.get("ROBOBOOK_CARI_ISI")
        if url is not None:
            return url                                     # ROBOBOOK_CARI_ISI= (kosong) -> cocok kata saja
        m = re.match(r"(https?://[^/:]+)", getattr(self.tts, "url", "") or "")
        return m.group(1) + ":5678/webhook/cari-isi-buku" if m else ""

    def _isi_buku(self, b: dict) -> List[dict]:
        isi = b.get("isi")
        if isinstance(isi, list):
            isi = " ".join(str(x) for x in isi)
        if isi:
            seg = pecah_emosi(str(isi), "reading")
        elif b.get("pdf") and isi_dari_pdf(b["pdf"]):
            seg = pecah_emosi(isi_dari_pdf(b["pdf"]), "reading")
        elif not isinstance(self.otak, OtakTiruan):
            seg = self.otak.tanya("Ceritakan isi buku {} untuk anak-anak.".format(b["judul"]), self.sesi, b)
        else:
            seg = pecah_emosi(b["sinopsis"], "reading")
        pembuka = {"emosi": "happy", "teks": "Baiklah, aku bacakan buku {} ya.".format(b["judul"])}
        return [pembuka] + seg

    def _mulai_baca(self, b: Optional[dict]) -> None:
        if not b:
            return
        self._hentikan_baca()
        self._suara("proses", "")
        self._henti_baca = threading.Event()   # event baru per pembacaan, supaya thread lama tidak ikut lanjut
        lengkap = threading.Event()            # semua kalimat sudah ada (pendongeng mengisi sambil membaca)
        halaman = [h for h in re.split(r"\n\s*\n", str(b.get("isi") or "")) if h.strip()]
        if getattr(self.tts, "pendongeng", False) and len(halaman) > 1:
            segmen = [{"emosi": "happy", "teks": "Baiklah, aku bacakan buku {} ya.".format(b["judul"])}]
            threading.Thread(target=self._isi_pendongeng, args=(b, halaman, segmen, lengkap, self._henti_baca),
                             daemon=True).start()
        else:
            segmen = self._isi_buku(b)
            lengkap.set()
        self._jeda.clear()
        self._ke("baca", "maju", buku_id=b["id"],
                 baca={"kalimat": [s["teks"] for s in segmen], "idx": 0, "jeda": False, "selesai": False})
        self._baca_thread = threading.Thread(target=self._jalan_baca, args=(segmen, self._henti_baca, lengkap),
                                             daemon=True)
        self._baca_thread.start()

    def _isi_pendongeng(self, b: dict, halaman: List[str], segmen: List[dict], lengkap: threading.Event,
                        henti: threading.Event) -> None:
        """Ubah halaman jadi narasi pendongeng sedikit demi sedikit (beberapa halaman sekali minta),
        selalu beberapa kalimat di depan bacaan. Halaman aturan / penokohan dilewati oleh server."""
        try:
            i, sebelumnya = 0, ""
            while i < len(halaman) and not henti.is_set():
                with self._lock:
                    idx = (self.st["baca"] or {}).get("idx", 0)
                if len(segmen) - idx > CERITA_DEPAN:      # sudah cukup jauh di depan: tunggu bacaan menyusul
                    time.sleep(0.5)
                    continue
                potong, huruf = [], 0
                while i < len(halaman) and len(potong) < CERITA_HALAMAN and huruf < CERITA_HURUF:
                    potong.append(halaman[i])
                    huruf += len(halaman[i])
                    i += 1
                baru = self.tts.cerita(b["judul"], potong, sebelumnya)
                if baru is None:                          # server gagal: teks asli
                    baru = pecah_emosi(" ".join(potong), "reading")
                if henti.is_set():
                    break
                if baru:
                    sebelumnya = baru[-1]["teks"]
                    with self._lock:
                        segmen.extend(baru)
                        if self.st["baca"] is not None and self.st["buku_id"] == b["id"]:
                            self.st["baca"]["kalimat"] = [s["teks"] for s in segmen]
                    self._kirim()
        finally:
            lengkap.set()

    def _kabar_robot(self, status: str) -> None:
        """Status robot untuk stt_service: reading (mic hanya menunggu "Vision") / idle (mic dibuka biasa)."""
        if hasattr(self.stt, "robot_bicara") and not self._tahan_bicara:
            self.stt.robot_bicara(status != "idle", baca=(status == "reading"))

    def _tts_baca(self, s: dict):
        if getattr(self.tts, "pendongeng", False):
            return self.tts.buat(s["teks"], emosi=s.get("emosi"), suara=s.get("suara"))
        return self.tts.buat(s["teks"])

    def _jalan_baca(self, segmen: List[dict], henti: threading.Event, lengkap: Optional[threading.Event] = None) -> None:
        try:
            self._jalan_baca_isi(segmen, henti, lengkap)
        finally:
            self._jeda_vision = 0.0
            self._kabar_robot("idle")

    def _jalan_baca_isi(self, segmen: List[dict], henti: threading.Event,
                        lengkap: Optional[threading.Event] = None) -> None:
        pool = ThreadPoolExecutor(max_workers=2)
        siap = {0: pool.submit(self._tts_baca, segmen[0])}
        i, n = 0, len(segmen)
        gagal = 0   # berapa kalimat berturut-turut tanpa suara dari server TTS
        try:
            while not henti.is_set():
                n = len(segmen)
                if i >= n:
                    if lengkap is None or lengkap.is_set():
                        break
                    time.sleep(0.1)   # pendongeng masih menyiapkan kalimat berikutnya
                    continue
                if self._jeda.is_set():
                    self._kabar_robot("idle")   # dijeda: anak boleh bicara biasa (bertanya, "lanjut", "berhenti")
                    time.sleep(0.1)
                    continue
                self._kabar_robot("reading")
                s = segmen[i]
                with self._lock:
                    if self.st["baca"]:
                        self.st["baca"]["idx"] = i
                    self.st["suara"] = {"status": "bicara", "teks": ""}
                self._kirim()
                fut = siap.pop(i, None) or pool.submit(self._tts_baca, s)
                for j in range(i + 1, min(i + 1 + BACA_DEPAN, len(segmen))):   # siapkan beberapa kalimat berikutnya
                    if j not in siap:
                        siap[j] = pool.submit(self._tts_baca, segmen[j])
                audio = fut.result()
                if audio is None and not isinstance(self.tts, TtsTiruan):
                    gagal += 1
                    if gagal >= 2:   # server suara mati: jangan membaca tanpa suara sampai buku habis
                        print("[Baca] Server suara ({}) tidak menjawab, bacaan dihentikan.".format(self.tts.nama))
                        self._suara("bingung", "Maaf, suara bacaku sedang bermasalah.")
                        self.face.event("not_understood")
                        break
                else:
                    gagal = 0
                if henti.is_set():
                    break
                if self._jeda.is_set():
                    siap[i] = pool.submit(lambda a=audio: a)
                    continue
                ms = durasi_wav_ms(audio) or perkiraan_ms(s["teks"])
                emosi = s.get("emosi") if (WAJAH_BACA_EMOSI or i == 0) else None   # i == 0: kalimat pembuka
                self.face.set_expression(emosi or "reading")
                self.sedang_bicara.set()
                try:
                    with self.face.speaking(s["teks"], audio, mode=None, caption_hold_s=0, ms=ms):
                        ok = self.pemutar.putar(audio, ms)
                finally:
                    self.sedang_bicara.clear()
                if not ok:
                    if self._jeda.is_set():
                        siap[i] = pool.submit(lambda a=audio: a)   # ulangi kalimat ini setelah Lanjut
                        continue
                    break
                i += 1
            n = len(segmen)
            if i >= n and not henti.is_set():
                with self._lock:
                    if self.st["baca"]:
                        self.st["baca"].update({"selesai": True, "idx": n - 1})
                    self.st["suara"] = {"status": "siap", "teks": ""}
                self._kirim()
                self.face.event("reading_done")
                time.sleep(1.2)
                self._bicara("Ceritanya selesai! Kalau mau main kuis tentang buku ini, bilang main kuis ya.",
                             "happy", henti=henti)
                if not henti.is_set():
                    self._suara("siap")
        finally:
            pool.shutdown(wait=False)
            if self.face.base not in ("idle",) and not self._jeda.is_set():
                self.face.event("idle")

    # ------------------------------------------------------------- loop latar
    def _kabar_stt(self, status: str) -> None:
        if status == "bangun":   # anak baru memanggil "Vision" (STT lewat MQTT), mungkin masih bicara
            # ala Siri: langsung "ting" + wajah mendengar, tanpa salam (salam akan menutup mic dan
            # memotong pertanyaan anak yang belum selesai)
            self.terakhir_aktif = time.monotonic()
            if self._baca_aktif() and not self._jeda.is_set():
                self._set_jeda(True)              # dipanggil saat membaca: jeda dulu, dengarkan anak
                self._jeda_vision = time.monotonic()
            sela = False
            if not self._baca_aktif() and SELA_VISION and (self._tahan_bicara or self.sedang_bicara.is_set()):
                if not self._sela_bicara():
                    return
                sela = True
            now = time.monotonic()
            if now - self._ting_terakhir > 4.0 and self.st["suara"]["status"] != "dengar":
                self._ting_terakhir = now
                print("[Bunyi] ting (Vision terdengar)")
                self.pemutar.bunyi(BUNYI_TING)
            else:
                print("[Bunyi] ting dilewati (baru saja berbunyi / sudah mendengar)")
            if self.st["layar"] == "sapa":
                self._ke("menu")
            if sela:   # bar "Aku mendengarkan..." setelah suara robot benar-benar berhenti
                threading.Thread(target=self._dengar_setelah_diam, daemon=True).start()
            status = "dengar"
        if self._sibuk_otak or self._tahan_bicara:
            return   # robot sedang berpikir / bicara: bar suara jangan ditimpa status mic
        if self._baca_aktif() and not self._jeda.is_set():
            return   # sedang membacakan: mic hanya menunggu "Vision", suara robot sendiri jangan ubah wajah/bar
        if status in ("dengar", "proses"):
            self._suara(status, "")
        elif status == "siap" and self.st["suara"]["status"] in ("dengar", "proses") and not self._sibuk_otak:
            self._suara("siap")

    def _sela_bicara(self) -> bool:
        """Anak memanggil "Vision" saat robot bicara (kuis, ngobrol): robot langsung diam lalu mendengarkan.
        False kalau "Vision" itu ternyata suara robot sendiri yang sedang menyebut namanya."""
        now = time.monotonic()
        if any(now - t < 6.0 and NAMA_SENDIRI.search(teks) for t, teks in self._ucapan):
            print("[Sela] \"Vision\" dari suara robot sendiri -> diabaikan")
            if hasattr(self.stt, "ulangi_status"):
                self.stt.ulangi_status()          # stt_service kembali hanya menunggu "Vision"
            return False
        print("[Sela] Vision dipanggil saat robot bicara -> robot berhenti dan mendengarkan")
        self._henti_bicara.set()
        self.pemutar.berhenti()
        return True

    def _gema_sendiri(self, teks: str, mentah: str) -> bool:
        """Mic menangkap kalimat robot yang menyebut "Vision" ("Maaf ya, Vision lagi bingung ...") lalu sisanya
        terkirim sebagai pertanyaan. Ciri: ada "Vision" di teks mentah, robot menyebut Vision <10 dtk lalu,
        dan sebagian besar kata teks ada di kalimat robot itu."""
        kata = re.findall(r"\w+", teks.lower())
        if not kata or not NAMA_SENDIRI.search(mentah or ""):
            return False
        now = time.monotonic()
        for t, ucap in self._ucapan:
            if now - t < 10.0 and NAMA_SENDIRI.search(ucap):
                milik = set(re.findall(r"\w+", ucap.lower()))
                if sum(k in milik for k in kata) >= 0.6 * len(kata):
                    return True
        return False

    def _dengar_setelah_diam(self) -> None:
        batas = time.monotonic() + 3.0
        while (self._tahan_bicara or self.sedang_bicara.is_set()) and time.monotonic() < batas:
            time.sleep(0.05)
        self._suara("dengar", "")

    def _loop_stt(self) -> None:
        while self._jalan:
            if getattr(self.stt, "pakai_mik", False) and (self.sedang_bicara.is_set() or self._baca_aktif()):
                time.sleep(0.1)   # mik tidak merekam saat robot bicara (cegah robot mendengar suaranya sendiri)
                continue
            try:
                teks = self.stt.dengar(self._kabar_stt)
            except Exception as e:
                print("[STT] Error:", e)
                time.sleep(1.0)
                continue
            if teks and self._gema_sendiri(teks, getattr(self.stt, "mentah_terakhir", "")):
                print("[Sela] \"{}\" = suara robot sendiri (robot baru menyebut Vision) -> diabaikan".format(teks))
                if hasattr(self.stt, "ulangi_status"):
                    self.stt.ulangi_status()          # stt_service kembali ke status robot sekarang
                continue
            if teks:
                self.terakhir_aktif = time.monotonic()
                self._jeda_vision = 0.0           # anak bicara: bacaan tidak dilanjutkan otomatis
                self._henti_bicara.set()
                if not self._baca_aktif():
                    self.pemutar.berhenti()
                if getattr(self.stt, "sudah_bangun", False):
                    print("[Bunyi] tung (pertanyaan dikirim)")
                    self.pemutar.bunyi(BUNYI_TUNG)   # "tung": robot berhenti mendengar, pertanyaan diproses
                self._q.put(("ucap", teks))
            elif self.st["suara"]["status"] == "proses" and self._q.empty() and not self._sibuk_otak:
                self._suara("siap")

    def _penjaga(self) -> None:
        while self._jalan:
            time.sleep(0.5)
            if hasattr(self.stt, "detak"):
                self.stt.detak()
            now = time.monotonic()
            st = self.st["suara"]["status"]
            if self._jeda_vision and now - self._jeda_vision > JEDA_VISION_S:
                self._jeda_vision = 0.0
                if self._baca_aktif() and self._jeda.is_set() and not self._sibuk_otak:
                    print("[Baca] Anak diam setelah memanggil Vision -> bacaan dilanjutkan")
                    self._set_jeda(False)
            if st == "dengar" and self._ptt_sampai and now > self._ptt_sampai:
                self._ptt_sampai = 0.0
                self._suara("siap")
            if (self.st["layar"] != "sapa" and not self._baca_aktif() and not self.sedang_bicara.is_set()
                    and now - self.terakhir_aktif > self.batas_diam and self._q.empty()):
                self.terakhir_aktif = now
                self._q.put(("aksi", {"a": "diam"}))


# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description="Pengatur alur RoboBook: menu + wajah + STT + TTS + otak")
    ap.add_argument("--esp", help="port ESP32-P4 wajah, mis. COM15 (Windows), /dev/ttyACM0 atau auto (Jetson)")
    ap.add_argument("--esp-baud", type=int, default=115200,
                    help="baud serial ESP32-P4; 2000000 kalau mic ikut lewat ESP32 (sama dengan BAUD di pengaturan.h)")
    ap.add_argument("--mic-esp", type=int, metavar="PORT_UDP", default=0,
                    help="teruskan suara mic dari ESP32-P4 ke stt_service.py --mic udp:PORT di Jetson ini, mis. 5005")
    ap.add_argument("--mic-slot", default="", choices=["", "B", "L", "R", "O", "b", "l", "r", "o"],
                    help="slot mic ESP32-P4: B = rata-rata 2 mic INMP441 (stereo), L/R = satu mic, O = otomatis. "
                         "Kosong = bawaan firmware")
    ap.add_argument("--wajah-web", action="store_true", help="tampilkan juga wajah di browser (http://127.0.0.1:8765)")
    ap.add_argument("--stt", default="tiruan", help="tiruan | whisper | mqtt://<ip-broker>:1883 (stt_service.py teman)")
    ap.add_argument("--whisper-model", default="small")
    ap.add_argument("--tts", default="tiruan", help="tiruan | URL server TTS, mis. http://localhost:5000/tts")
    ap.add_argument("--otak", default="tiruan",
                    help="tiruan | URL Webhook n8n | mqtt://[user:sandi@]<ip-broker>:1883[/awalan-topik] | "
                         "ws://<ip-pc>:8000/xiaozhi/v1/ (server xiaozhi)")
    ap.add_argument("--buku", default=str(HERE / "data" / "buku.json"))
    ap.add_argument("--buku-lokal", action="store_true",
                    help="pakai data/buku.json saja, jangan ambil daftar buku dari database lewat MQTT")
    ap.add_argument("--sampul", default=str(HERE / "data" / "sampul"))
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 kalau menu dibuka dari perangkat lain")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--kiosk", action="store_true", help="buka browser layar penuh (keluar: Alt+F4)")
    ap.add_argument("--tanpa-browser", action="store_true", help="jangan buka browser otomatis")
    ap.add_argument("--uji", action="store_true", help="tampilkan kotak ketik ucapan di layar menu")
    ap.add_argument("--putar", choices=["90", "-90"], default=None,
                    help="monitor dipasang tegak tapi sistem operasinya masih landscape: menu memutar dirinya 90 atau -90 derajat")
    ap.add_argument("--batas-diam", type=float, default=90.0, help="detik tanpa interaksi sebelum kembali ke layar Sapa")
    a = ap.parse_args()

    cache_buku = HERE / "data" / "buku_db.json"
    # daftar buku dari database lewat MQTT: pakai alamat otak, atau alamat STT kalau otaknya xiaozhi
    url_buku = a.otak if a.otak.startswith("mqtt://") else (a.stt if a.stt.startswith("mqtt://") else "")
    buku_mqtt = bool(url_buku) and not a.buku_lokal
    buku = muat_buku(cache_buku if buku_mqtt and cache_buku.is_file() else Path(a.buku), Path(a.sampul))
    if a.stt == "whisper":
        from modul_robobook import SttWhisper
        stt = SttWhisper(a.whisper_model)
    elif a.stt.startswith("mqtt://"):
        from stt_mqtt import SttMqtt
        stt = SttMqtt(a.stt)
    else:
        stt = SttTiruan()
    tts = TtsTiruan() if a.tts == "tiruan" else TtsHttp(a.tts)
    if a.otak == "tiruan":
        otak = OtakTiruan()
    elif a.otak.startswith("mqtt://"):
        from otak_mqtt import OtakMqtt
        otak = OtakMqtt(a.otak)
    elif a.otak.startswith("ws://"):
        from otak_xiaozhi import OtakXiaozhi
        otak = OtakXiaozhi(a.otak)
    else:
        otak = OtakN8n(a.otak)

    backends = []  # type: List[Backend]
    if a.wajah_web:
        try:
            backends.append(WebBackend(port=8765))
        except OSError as e:
            print("[Wajah] Port 8765 dipakai:", e)
    if a.esp:
        on_audio = None
        if a.mic_esp:
            import socket
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            tujuan = ("127.0.0.1", a.mic_esp)
            on_audio = lambda pcm: udp.sendto(pcm, tujuan)  # noqa: E731
            print("[Mic] Suara ESP32-P4 diteruskan ke udp://127.0.0.1:{}".format(a.mic_esp))
        try:
            backends.append(SerialBackend(a.esp, baud=a.esp_baud, on_audio=on_audio, mic_slot=a.mic_slot))
        except Exception as e:
            print("[Wajah] Gagal membuka {}: {}. Lanjut tanpa wajah ESP32.".format(a.esp, e))
    face = FaceController(backends or [Backend()])

    robot = None  # type: Optional[RoboBook]
    menu = MenuServer(host=a.host, port=a.port, folder_sampul=Path(a.sampul),
                      on_aksi=lambda d: robot and robot.aksi(d),
                      on_ucap=lambda t: robot and robot.ucap_ketik(t),
                      daftar_buku=lambda: buku)
    robot = RoboBook(buku, menu, face, stt, tts, otak, batas_diam_s=a.batas_diam)
    for b in backends:
        if hasattr(b, "on_touch"):
            b.on_touch = robot.wajah_disentuh
    pantau_buku = None
    if buku_mqtt:
        from buku_mqtt import BukuMqtt
        pantau_buku = BukuMqtt(url_buku, buku, Path(a.sampul), cache_buku,
                               saat_berubah=lambda: robot and robot.buku_diperbarui())
    robot.mulai()

    param = [p for p in (("uji=1" if a.uji else ""), ("putar=" + a.putar if a.putar else "")) if p]
    url = menu.url + ("?" + "&".join(param) if param else "")
    print("=" * 64)
    print(" RoboBook berjalan. Menu: " + url)
    print(" STT : {}\n TTS : {}{}\n Otak: {}".format(stt.nama, tts.nama,
          "" if robot.pemutar.ada_suara else "  (pemutar audio tidak ditemukan)", otak.nama))
    print(" Wajah: " + (", ".join(type(b).__name__ for b in backends) or "tidak ada (tambahkan --esp COM15)"))
    print(" Ketik ucapan lalu Enter, mis.: vision | cari buku | dunia sophie | bacakan | kembali")
    print(" Ketik q lalu Enter untuk keluar.")
    print("=" * 64)
    if not a.tanpa_browser:
        if a.kiosk:
            open_kiosk(url)
        else:
            webbrowser.open(url)
    try:
        for line in sys.stdin:
            line = line.strip()
            if line.lower() in ("q", "quit", "keluar"):
                break
            robot.ucap_ketik(line)
    except KeyboardInterrupt:
        pass
    finally:
        robot.berhenti()
        if pantau_buku:
            pantau_buku.tutup()
        face.close()
        menu.tutup()


if __name__ == "__main__":
    main()
