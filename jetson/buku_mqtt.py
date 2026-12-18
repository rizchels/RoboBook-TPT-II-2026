"""
buku_mqtt.py  (RoboBook, Kelompok 114 TPT ITB)
==============================================
Daftar buku dari database (Postgres di PC) lewat n8n + MQTT, menggantikan data/buku.json.

  dengar  robobook/buku   (retained)  {"buku": [ {...}, ... ]}  atau langsung [ {...}, ... ]
          tiap buku: id, judul, penulis, kategori, sinopsis, pdf, isi (opsional),
                     sampul_b64 (opsional, JPG/PNG base64) atau sampul (nama file di data/sampul)
                     atau sampul_file (nama file sampul yang dikirim terpisah, lihat di bawah)
  dengar  robobook/sampul/<nama file>   (retained)  isi file JPG/PNG mentah atau base64-nya (dari n8n), satu pesan per sampul
          (sampul dikirim terpisah supaya pesan daftar buku tidak kebesaran untuk broker)
          nama kolom bahasa Inggris (title, author, category, synopsis/description) juga diterima.

Pesan retained = broker menyimpan daftar terakhir, jadi Jetson langsung menerimanya begitu tersambung.
Daftar terakhir disimpan ke data/buku_db.json supaya menu tetap lengkap walau PC sedang mati.
Butuh: pip install paho-mqtt
"""

import base64
import binascii
import json
import re
import threading
import uuid
from pathlib import Path
from typing import Callable, List, Optional
from urllib.parse import unquote, urlparse

KUNCI = {
    "id": ("id", "book_id", "buku_id"),
    "judul": ("judul", "title", "nama"),
    "penulis": ("penulis", "author", "pengarang"),
    "kategori": ("kategori", "category", "genre"),
    "sinopsis": ("sinopsis", "synopsis", "description", "deskripsi", "ringkasan", "summary"),
    "pdf": ("pdf", "pdf_path", "file", "file_path"),
    "isi": ("isi", "content"),
    "sampul": ("sampul", "cover", "cover_file"),
    "sampul_b64": ("sampul_b64", "cover_b64", "cover_base64"),
    "sampul_file": ("sampul_file", "thumbnail_file"),
}


def nama_aman(nama: str) -> str:
    """Nama file sampul dari PC -> nama file di data/sampul (db_<nama>, hanya huruf/angka/._-)."""
    return "db_" + re.sub(r"[^\w.-]", "_", str(nama).rsplit("/", 1)[-1])


def _ambil(b: dict, kunci: str):
    for k in KUNCI[kunci]:
        if b.get(k) not in (None, ""):
            return b[k]
    return None


def rapikan(daftar_mentah: list, folder_sampul: Path) -> List[dict]:
    """Samakan bentuk tiap buku dengan muat_buku(); sampul base64 ditulis ke data/sampul/db_<id>.<ext>."""
    hasil = []
    folder_sampul.mkdir(parents=True, exist_ok=True)
    for i, b in enumerate(daftar_mentah):
        if not isinstance(b, dict):
            continue
        try:
            bid = int(_ambil(b, "id") or i + 1)
        except (TypeError, ValueError):
            bid = i + 1
        sampul = str(_ambil(b, "sampul") or "")
        b64 = _ambil(b, "sampul_b64")
        if b64:
            b64 = str(b64)
            m = re.match(r"data:image/(\w+);base64,", b64)
            ext = "png" if (m and m.group(1) == "png") else "jpg"
            try:
                data = base64.b64decode(b64[m.end():] if m else b64)
                sampul = "db_{}.{}".format(bid, ext)
                (folder_sampul / sampul).write_bytes(data)
            except (binascii.Error, ValueError, OSError) as e:
                print("[Buku] Sampul buku {} gagal disimpan: {}".format(bid, e))
                sampul = ""
        file_terpisah = _ambil(b, "sampul_file")
        if not sampul and file_terpisah and (folder_sampul / nama_aman(file_terpisah)).is_file():
            sampul = nama_aman(file_terpisah)          # sampul sudah datang lewat robobook/sampul/<nama>
        if sampul and not (folder_sampul / sampul).is_file():
            sampul = ""
        hasil.append({
            "id": bid,
            "judul": str(_ambil(b, "judul") or "Tanpa judul"),
            "penulis": str(_ambil(b, "penulis") or ""),
            "kategori": str(_ambil(b, "kategori") or "Koleksi Lainnya"),
            "sinopsis": str(_ambil(b, "sinopsis") or "Sinopsis belum tersedia."),
            "sampul": sampul,
            "pdf": str(_ambil(b, "pdf") or ""),
            "isi": _ambil(b, "isi") or None,
            "sampul_file": str(file_terpisah or ""),
        })
    return hasil


class BukuMqtt:
    def __init__(self, url: str, buku: List[dict], folder_sampul: Path, cache: Path,
                 saat_berubah: Optional[Callable[[], None]] = None) -> None:
        try:
            import paho.mqtt.client as mqtt  # type: ignore
        except ImportError as e:
            raise RuntimeError("Butuh: pip install paho-mqtt ({})".format(e))
        u = urlparse(url if "://" in url else "mqtt://" + url)
        self.host, self.port = u.hostname or "127.0.0.1", u.port or 1883
        awalan = (u.path or "").strip("/") or "robobook"
        self.topik = awalan + "/buku"
        self.topik_sampul = awalan + "/sampul/"
        self._kabar = None                            # timer: kabari menu sekali setelah sampul-sampul tiba
        self.buku, self.folder_sampul, self.cache = buku, Path(folder_sampul), Path(cache)
        self.saat_berubah = saat_berubah
        self._lock = threading.Lock()
        id_klien = "robobook-buku-" + uuid.uuid4().hex[:6]
        try:
            self._c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=id_klien)
        except AttributeError:
            self._c = mqtt.Client(client_id=id_klien)
        if u.username:
            self._c.username_pw_set(unquote(u.username), unquote(u.password or ""))
        self._c.on_connect = lambda c, *a: c.subscribe([(self.topik, 1), (self.topik_sampul + "+", 1)])
        self._c.on_message = self._saat_pesan
        self._c.reconnect_delay_set(1, 10)
        self._c.connect_async(self.host, self.port, keepalive=30)
        self._c.loop_start()
        print("[Buku] Menunggu daftar buku dari {}:{}/{}".format(self.host, self.port, self.topik))

    def _saat_pesan(self, client, userdata, msg) -> None:
        if msg.topic.startswith(self.topik_sampul):
            return self._saat_sampul(msg.topic[len(self.topik_sampul):], msg.payload)
        try:
            data = json.loads(msg.payload.decode("utf-8"))
        except ValueError as e:
            print("[Buku] Pesan daftar buku bukan JSON: {}".format(e))
            return
        mentah = data.get("buku") if isinstance(data, dict) else data
        if not isinstance(mentah, list) or not mentah:
            print("[Buku] Daftar buku kosong, tetap pakai daftar lama")
            return
        baru = rapikan(mentah, self.folder_sampul)
        with self._lock:
            self.buku[:] = baru                       # list yang sama dipakai menu dan pengatur alur
            try:
                simpan = [dict(b) for b in baru]
                self.cache.write_text(json.dumps(simpan, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError as e:
                print("[Buku] Cache gagal disimpan: {}".format(e))
        print("[Buku] {} buku dari database".format(len(baru)))
        if self.saat_berubah:
            self.saat_berubah()

    def _saat_sampul(self, nama: str, data: bytes) -> None:
        """Satu file sampul mentah dari PC: simpan, pasang ke buku yang memakainya, kabari menu (sekali saja)."""
        if data and data[:3] != b"\xff\xd8\xff" and data[:4] != b"\x89PNG":
            try:
                data = base64.b64decode(data, validate=True)   # dari n8n: node MQTT-nya hanya bisa kirim teks
            except (binascii.Error, ValueError):
                pass
        if not data or data[:3] != b"\xff\xd8\xff" and data[:4] != b"\x89PNG":
            print("[Buku] Sampul {} bukan JPG/PNG, dilewati".format(nama))
            return
        file = nama_aman(nama)
        try:
            self.folder_sampul.mkdir(parents=True, exist_ok=True)
            (self.folder_sampul / file).write_bytes(data)
        except OSError as e:
            print("[Buku] Sampul {} gagal disimpan: {}".format(nama, e))
            return
        with self._lock:
            for b in self.buku:
                if b.get("sampul_file") and nama_aman(b["sampul_file"]) == file:
                    b["sampul"] = file
        if self._kabar:
            self._kabar.cancel()
        self._kabar = threading.Timer(1.0, self._sampul_selesai)
        self._kabar.daemon = True
        self._kabar.start()

    def _sampul_selesai(self) -> None:
        with self._lock:
            n = sum(1 for b in self.buku if b.get("sampul", "").startswith("db_"))
            try:
                self.cache.write_text(json.dumps([dict(b) for b in self.buku], ensure_ascii=False, indent=1),
                                      encoding="utf-8")
            except OSError:
                pass
        print("[Buku] Sampul dari database: {} buku".format(n))
        if self.saat_berubah:
            self.saat_berubah()

    def tutup(self) -> None:
        self._c.loop_stop()
        try:
            self._c.disconnect()
        except Exception:
            pass
