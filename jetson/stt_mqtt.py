"""
stt_mqtt.py  (RoboBook, Kelompok 114 TPT ITB)
=============================================
Telinga lewat MQTT: menerima hasil stt_service.py (program STT teman) dan memberi tahu
stt_service.py kapan robot sedang bicara, supaya mic ditutup.

  dengar  robobook/stt/text      {"text","raw","perangkat",...}   teks sudah tanpa kata "RoboBook"
  dengar  robobook/stt/status    standby | listening | processing | offline
  kirim   robobook/robot/status  speaking | reading | idle   (diulang tiap 20 dtk selama robot bicara,
                                                     supaya pengaman 60 dtk di stt_service.py tidak
                                                     membuka mic di tengah jawaban panjang;
                                                     reading = membacakan buku, mic hanya menunggu "Vision")

Kontrak sama dengan SttWhisper: dengar(kabar) -> teks atau None.
Butuh: pip install paho-mqtt
"""

import json
import queue
import threading
import time
import uuid
from typing import Callable, Optional
from urllib.parse import unquote, urlparse


class SttMqtt:
    pakai_mik = False      # mic ada di stt_service.py; ia sendiri yang menutup mic saat robot bicara
    sudah_bangun = True    # teks hanya dikirim setelah anak memanggil "RoboBook"
    ULANG_BICARA_S = 20.0

    def __init__(self, url: str, perangkat: Optional[str] = None) -> None:
        try:
            import paho.mqtt.client as mqtt  # type: ignore
        except ImportError as e:
            raise RuntimeError("Butuh: pip install paho-mqtt ({})".format(e))
        u = urlparse(url if "://" in url else "mqtt://" + url)
        self.host, self.port = u.hostname or "127.0.0.1", u.port or 1883
        self.awalan = (u.path or "").strip("/") or "robobook"
        self.perangkat = perangkat          # None = terima dari perangkat STT mana pun
        self.nama = "MQTT {}:{}/{}/stt".format(self.host, self.port, self.awalan)
        self._q = queue.Queue()  # type: queue.Queue
        self._teks_terakhir = 0.0
        self._status_robot = "idle"
        self._kirim_terakhir = 0.0
        self._idle_terakhir = 0.0
        self.tunggu_lanjutan = 0.0          # >0: setelah robot bicara, anak boleh menjawab tanpa "Vision" selama ini (kuis)
        self._tersambung = threading.Event()

        id_klien = "robobook-telinga-" + uuid.uuid4().hex[:6]
        try:
            self._c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=id_klien)
        except AttributeError:
            self._c = mqtt.Client(client_id=id_klien)
        if u.username:
            self._c.username_pw_set(unquote(u.username), unquote(u.password or ""))
        self._c.on_connect = self._saat_sambung
        self._c.on_disconnect = lambda *a: self._tersambung.clear()
        self._c.on_message = self._saat_pesan
        self._c.reconnect_delay_set(1, 10)
        self._c.connect_async(self.host, self.port, keepalive=30)
        self._c.loop_start()
        if not self._tersambung.wait(5.0):
            print("[STT] Belum tersambung ke broker {}:{}, tetap mencoba di latar.".format(self.host, self.port))

    def _saat_sambung(self, client, userdata, flags, rc, *props) -> None:
        if (getattr(rc, "value", rc) or 0) != 0:
            print("[STT] Broker menolak sambungan:", rc)
            return
        client.subscribe([(self.awalan + "/stt/text", 1), (self.awalan + "/stt/status", 1)])
        self._tersambung.set()
        if self._status_robot in ("speaking", "reading"):   # sambung ulang di tengah bicara: kabari lagi
            self._kirim_status(self._status_robot)
        print("[STT] Tersambung ke broker", self.nama)

    def _saat_pesan(self, client, userdata, msg) -> None:
        isi = msg.payload.decode("utf-8", "ignore").strip()
        if msg.topic.endswith("/stt/status"):
            try:
                d = json.loads(isi)
                isi = str(d.get("status", "")) if isinstance(d, dict) else str(d)
            except ValueError:
                pass
            if not msg.retain:   # status lama yang tersimpan di broker tidak berarti anak sedang bicara
                self._q.put(("status", isi.strip().lower()))
            return
        try:
            d = json.loads(isi)
        except ValueError:
            d = {"text": isi}
        if not isinstance(d, dict):
            return
        if self.perangkat and d.get("perangkat") not in (None, self.perangkat):
            return
        teks = str(d.get("text") or "").strip()
        if teks:
            self._teks_terakhir = time.monotonic()
            self.mentah_terakhir = str(d.get("raw") or teks)   # dengan kata "Vision" (cek gema suara robot)
            self._q.put(("teks", teks))

    # ------------------------------------------------------------- kontrak STT
    def dengar(self, kabar: Callable[[str], None], timeout: float = 0.5) -> Optional[str]:
        """Tunggu teks dari stt_service.py. Status STT diteruskan ke menu lewat kabar():
        "bangun" (anak baru memanggil RoboBook), "dengar", "proses", "siap"."""
        batas = time.monotonic() + timeout
        while True:
            sisa = batas - time.monotonic()
            if sisa <= 0:
                return None
            try:
                jenis, isi = self._q.get(timeout=sisa)
            except queue.Empty:
                return None
            if jenis == "teks":
                return isi.lower()
            if isi == "listening":
                # "listening" juga datang tepat setelah teks terkirim atau setelah robot selesai bicara
                # (jendela tanya lanjutan 8 dtk): itu bukan panggilan "RoboBook" yang baru
                now = time.monotonic()
                if now - self._teks_terakhir < 1.5:
                    continue                  # teks barusan sedang diurus pengatur alur; jangan timpa wajahnya
                kabar("dengar" if now - self._idle_terakhir < 1.5 else "bangun")
            elif isi == "processing":
                kabar("proses")
                batas = time.monotonic() + 15.0   # Whisper sedang bekerja: tunggu teksnya
            elif isi in ("standby", "offline"):
                kabar("siap")
                return None

    # ------------------------------------------------------------- status robot
    def _kirim_status(self, status: str) -> None:
        if self._tersambung.is_set():
            isi = status
            if status == "idle" and self.tunggu_lanjutan > 0:
                isi = json.dumps({"status": "idle", "tunggu": self.tunggu_lanjutan})
            self._c.publish(self.awalan + "/robot/status", isi, qos=1)
            self._kirim_terakhir = time.monotonic()

    def robot_bicara(self, aktif: bool, baca: bool = False) -> None:
        """Dipanggil pengatur alur saat robot mulai/selesai bicara (sekali per jawaban, bukan per kalimat).
        baca=True: robot membacakan buku -> stt_service tetap membuka mic, tapi hanya menunggu "Vision"."""
        status = ("reading" if baca else "speaking") if aktif else "idle"
        if status != self._status_robot:
            self._status_robot = status
            if not aktif:
                self._idle_terakhir = time.monotonic()
            self._kirim_status(status)

    def buka_dengar(self, detik: float) -> None:
        """Anak mengetuk tombol mic: minta stt_service langsung mendengar tanpa "Vision" selama sekian detik
        (dikirim sebagai "idle" + tunggu, sama seperti jendela tanya lanjutan setelah robot bicara)."""
        if self._tersambung.is_set() and self._status_robot == "idle":
            self._c.publish(self.awalan + "/robot/status", json.dumps({"status": "idle", "tunggu": detik}), qos=1)
            self._kirim_terakhir = time.monotonic()

    def ulangi_status(self) -> None:
        """Kirim ulang status robot sekarang (mis. "reading" -> stt_service kembali hanya menunggu "Vision")."""
        self._kirim_status(self._status_robot)

    def detak(self) -> None:
        """Dipanggil berkala: ulangi "speaking" supaya mic tidak dibuka paksa di tengah jawaban panjang."""
        if self._status_robot in ("speaking", "reading") and time.monotonic() - self._kirim_terakhir > self.ULANG_BICARA_S:
            self._kirim_status(self._status_robot)

    def tutup(self) -> None:
        self.robot_bicara(False)
        time.sleep(0.2)
        self._c.loop_stop()
        self._c.disconnect()
