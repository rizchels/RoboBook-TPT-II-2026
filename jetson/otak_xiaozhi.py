"""
otak_xiaozhi.py  (RoboBook, Kelompok 114 TPT ITB)
=================================================
Otak lewat server xiaozhi di PC (ws://<ip-pc>:8000/xiaozhi/v1/).
Jetson mengirim TEKS ucapan anak (hasil Whisper di PC), server membalas sambil mengalir:
  {"type":"llm","emotion":...}            -> ekspresi wajah
  {"type":"tts","state":"sentence_start"} -> teks kalimat berikutnya
  biner (Opus 60 ms)                      -> suara kalimat itu (Edge TTS)
  {"type":"tts","state":"stop"}           -> jawaban selesai
Tiap kalimat diubah jadi WAV lalu diserahkan ke pengatur alur seperti OtakMqtt (kontrak tanya_stream sama).
Alat buku (MCP, lihat alat_buku.py): server bertanya tools/list saat tersambung, lalu tools/call di tengah jawaban.

Tanpa pustaka tambahan: klien WebSocket kecil (socket bawaan) + pengurai Opus lewat libopus (ctypes).

Supaya jawaban pertama tidak lambat:
  - Penjaga sambungan: server xiaozhi menutup sambungan kalau lama tidak ada pertanyaan
    (close_connection_no_voice_time + 60 dtk) atau setelah anak pamit. Penjaga langsung menyambung
    lagi di latar, jadi pertanyaan berikutnya tidak menunggu sambungan + persiapan sesi baru.
  - Pemanasan: saat robot menyala, satu pertanyaan uji dikirim lewat sambungan TERPISAH (bukan
    percakapan robot), supaya LLM, Edge TTS, dan server xiaozhi sudah "panas" sebelum anak bertanya.
    Matikan dengan ROBOBOOK_PEMANAS=0.
"""

import base64
import ctypes
import ctypes.util
import hashlib
import io
import json
import os
import queue
import socket
import struct
import threading
import time
import uuid
import wave
from typing import Iterator, List, Optional
from urllib.parse import urlparse

from alat_buku import ALAT
from modul_robobook import perkiraan_ms

JEDA_KALIMAT_S = 0.25   # tidak ada suara baru selama ini = suara satu kalimat sudah lengkap
PEMANAS = os.environ.get("ROBOBOOK_PEMANAS", "1") != "0"
TEKS_PEMANAS = "Ini tes pemanasan sistem. Jawab satu kata saja: siap."
ID_PEMANAS = "02:00:00:b0:0c:14"   # perangkat "pemanas" terpisah: percakapan robot tidak ikut tercampur

# emosi xiaozhi (dari emoji di awal jawaban) -> 12 ekspresi firmware wajah
PETA_EMOSI_XZ = {
    "happy": "happy", "laughing": "excited", "funny": "excited", "silly": "excited", "loving": "happy",
    "kissy": "happy", "cool": "happy", "confident": "happy", "winking": "happy", "relaxed": "happy",
    "delicious": "happy", "neutral": "speaking", "sad": "sad", "crying": "sad", "surprised": "surprised",
    "shocked": "surprised", "thinking": "thinking", "confused": "confused", "embarrassed": "confused",
    "angry": "confused", "sleepy": "sleepy",
}


# ---------------------------------------------------------------------------
class WsKlien:
    """Klien WebSocket sederhana (RFC 6455): cukup untuk xiaozhi (teks + biner, ping/pong, tutup)."""

    def __init__(self, url: str, header: dict, timeout: float = 5.0) -> None:
        u = urlparse(url)
        port = u.port or (443 if u.scheme == "wss" else 80)
        if u.scheme == "wss":
            raise ValueError("wss:// belum didukung, pakai ws://")
        self.sock = socket.create_connection((u.hostname, port), timeout=timeout)
        kunci = base64.b64encode(os.urandom(16)).decode()
        jalur = (u.path or "/") + ("?" + u.query if u.query else "")
        baris = ["GET {} HTTP/1.1".format(jalur), "Host: {}:{}".format(u.hostname, port), "Upgrade: websocket",
                 "Connection: Upgrade", "Sec-WebSocket-Key: " + kunci, "Sec-WebSocket-Version: 13"]
        baris += ["{}: {}".format(k, v) for k, v in header.items()]
        self.sock.sendall(("\r\n".join(baris) + "\r\n\r\n").encode())
        balas = b""
        while b"\r\n\r\n" not in balas:
            d = self.sock.recv(4096)
            if not d:
                raise ConnectionError("server menutup sambungan saat jabat tangan")
            balas += d
        kepala, self._sisa = balas.split(b"\r\n\r\n", 1)
        if b" 101 " not in kepala.split(b"\r\n")[0]:
            raise ConnectionError("jabat tangan ditolak: " + kepala.split(b"\r\n")[0].decode(errors="ignore"))
        harap = base64.b64encode(hashlib.sha1((kunci + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
        if harap not in kepala:
            raise ConnectionError("jabat tangan tidak sah")
        self.sock.settimeout(None)
        self._kunci_kirim = threading.Lock()

    def _baca(self, n: int) -> bytes:
        while len(self._sisa) < n:
            d = self.sock.recv(65536)
            if not d:
                raise ConnectionError("sambungan ditutup server")
            self._sisa += d
        hasil, self._sisa = self._sisa[:n], self._sisa[n:]
        return hasil

    def _kirim_bingkai(self, opcode: int, data: bytes) -> None:
        kepala = bytearray([0x80 | opcode])
        n = len(data)
        if n < 126:
            kepala.append(0x80 | n)
        elif n < 65536:
            kepala += bytes([0x80 | 126]) + struct.pack("!H", n)
        else:
            kepala += bytes([0x80 | 127]) + struct.pack("!Q", n)
        topeng = os.urandom(4)
        isi = bytes(b ^ topeng[i % 4] for i, b in enumerate(data))
        with self._kunci_kirim:
            self.sock.sendall(bytes(kepala) + topeng + isi)

    def kirim_teks(self, teks: str) -> None:
        self._kirim_bingkai(0x1, teks.encode("utf-8"))

    def terima(self):
        """Tunggu satu pesan utuh: ("teks", str) atau ("biner", bytes). ConnectionError kalau ditutup."""
        potongan, jenis = b"", None
        while True:
            b1, b2 = self._baca(2)
            fin, opcode = b1 & 0x80, b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._baca(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._baca(8))[0]
            topeng = self._baca(4) if b2 & 0x80 else None
            data = self._baca(n)
            if topeng:
                data = bytes(b ^ topeng[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:
                raise ConnectionError("server menutup sambungan")
            if opcode == 0x9:
                self._kirim_bingkai(0xA, data)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2):
                jenis, potongan = opcode, data
            else:   # 0x0 lanjutan
                potongan += data
            if fin:
                return ("teks", potongan.decode("utf-8", errors="ignore")) if jenis == 0x1 else ("biner", potongan)

    def tutup(self) -> None:
        try:
            self._kirim_bingkai(0x8, b"")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
class PenguraiOpus:
    """Opus -> PCM 16-bit mono lewat libopus (paket libopus0, biasanya sudah ada di Ubuntu/JetPack)."""

    def __init__(self, rate: int) -> None:
        nama = ctypes.util.find_library("opus") or "libopus.so.0"
        self.lib = ctypes.CDLL(nama)
        self.lib.opus_decoder_create.restype = ctypes.c_void_p
        self.lib.opus_decoder_create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        self.lib.opus_decode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32,
                                         ctypes.POINTER(ctypes.c_int16), ctypes.c_int, ctypes.c_int]
        self.lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
        galat = ctypes.c_int()
        self.dec = self.lib.opus_decoder_create(rate, 1, ctypes.byref(galat))
        if galat.value != 0 or not self.dec:
            raise RuntimeError("opus_decoder_create gagal ({})".format(galat.value))
        self.rate = rate
        self._buf = (ctypes.c_int16 * 5760)()

    def urai(self, paket: bytes) -> bytes:
        n = self.lib.opus_decode(self.dec, paket, len(paket), self._buf, 5760, 0)
        return ctypes.string_at(self._buf, n * 2) if n > 0 else b""

    def __del__(self):
        try:
            self.lib.opus_decoder_destroy(self.dec)
        except Exception:
            pass


def jadikan_wav(pcm: bytes, rate: int) -> bytes:
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return b.getvalue()


# ---------------------------------------------------------------------------
class OtakXiaozhi:
    """Kontrak sama dengan OtakMqtt: tanya_stream() menghasilkan {"emosi","teks","audio","ms"} per kalimat."""

    def __init__(self, url: str, batas_awal_s: float = 30.0) -> None:
        self.url = url if url.endswith("/") else url + "/"
        self.nama = "xiaozhi " + urlparse(url).netloc
        self.batas_awal = batas_awal_s
        mac = uuid.getnode()
        self.device_id = ":".join("{:02x}".format((mac >> s) & 0xFF) for s in range(40, -1, -8))
        self.client_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "robobook-" + self.device_id))
        self.ws = None             # type: Optional[WsKlien]
        self.rate = 24000
        self._lock = threading.Lock()
        self._q = None             # type: Optional[queue.Queue]
        self._hello = threading.Event()
        self.pelaksana = None      # fungsi(nama_alat, argumen) -> (isi_hasil, aksi_tunda); lihat pasang_alat()
        self._jalan = True
        threading.Thread(target=self._jaga, daemon=True).start()

    # ------------------------------------------------------------- sambungan
    def _sambung(self) -> None:
        baru = False
        with self._lock:
            if self.ws is None:
                baru = True
                self._hello.clear()
                ws = WsKlien(self.url, {"Authorization": "Bearer robobook", "Protocol-Version": "1",
                                        "Device-Id": self.device_id, "Client-Id": self.client_id})
                self.ws = ws
                threading.Thread(target=self._baca_terus, args=(ws,), daemon=True).start()
                ws.kirim_teks(json.dumps({"type": "hello", "version": 1, "transport": "websocket",
                                          "features": {"mcp": True},
                                          "audio_params": {"format": "opus", "sample_rate": 16000,
                                                           "channels": 1, "frame_duration": 60}}))
        # sambungan yang sedang dibuka penjaga: tunggu hello-nya juga, jangan langsung bertanya
        if not self._hello.wait(5.0):
            self._putus()
            raise ConnectionError("server tidak membalas hello")
        if baru:
            print("[Otak] Tersambung ke", self.url)

    def _jaga(self) -> None:
        """Latar: panaskan sekali, lalu jaga supaya selalu ada sambungan siap pakai."""
        time.sleep(1.5)   # beri waktu pengatur alur memasang alat buku dulu (hindari dua sambungan sekaligus)
        if PEMANAS:
            self._panaskan()
        tunda = 2.0
        while self._jalan:
            if self.ws is None and self._q is None:   # tidak sedang menjawab: sambung lagi sekarang
                try:
                    self._sambung()
                    tunda = 2.0
                except Exception as e:
                    if tunda == 2.0:
                        print("[Otak] Server xiaozhi belum bisa disambung ({}); dicoba lagi di latar.".format(e))
                    time.sleep(tunda)
                    tunda = min(30.0, tunda * 2)
                    continue
            time.sleep(1.0)

    def _panaskan(self) -> None:
        """Satu pertanyaan uji lewat sambungan terpisah. Hasilnya tidak diputar, hanya dicatat waktunya."""
        t0 = time.monotonic()
        catat = {}
        ws = None
        try:
            ws = WsKlien(self.url, {"Authorization": "Bearer robobook", "Protocol-Version": "1", "Device-Id": ID_PEMANAS,
                                    "Client-Id": str(uuid.uuid5(uuid.NAMESPACE_DNS, "robobook-" + ID_PEMANAS))},
                         timeout=10.0)
            ws.sock.settimeout(30.0)
            ws.kirim_teks(json.dumps({"type": "hello", "version": 1, "transport": "websocket",
                                      "audio_params": {"format": "opus", "sample_rate": 16000,
                                                       "channels": 1, "frame_duration": 60}}))
            while True:
                jenis, isi = ws.terima()
                if jenis == "teks" and '"hello"' in isi:
                    break
            catat["sambung"] = time.monotonic() - t0
            t1 = time.monotonic()
            ws.kirim_teks(json.dumps({"type": "listen", "state": "detect", "text": TEKS_PEMANAS}))
            while time.monotonic() - t1 < 30.0:
                jenis, isi = ws.terima()
                if jenis == "biner":
                    catat.setdefault("suara pertama", time.monotonic() - t1)
                    continue
                if '"sentence_start"' in isi:
                    catat.setdefault("kalimat pertama", time.monotonic() - t1)
                elif '"stop"' in isi and '"tts"' in isi:
                    catat["selesai"] = time.monotonic() - t1
                    break
            print("[Pemanas] Otak xiaozhi: " + ", ".join("{} {:.1f} dtk".format(k, v) for k, v in catat.items()))
        except Exception as e:
            print("[Pemanas] Otak xiaozhi belum bisa dipanaskan ({}): {}".format(
                ", ".join("{} {:.1f} dtk".format(k, v) for k, v in catat.items()) or "belum tersambung", e))
        finally:
            if ws is not None:
                ws.tutup()

    def _putus(self) -> None:
        with self._lock:
            ws, self.ws = self.ws, None
        if ws is not None:
            ws.tutup()

    def _baca_terus(self, ws: WsKlien) -> None:
        try:
            while True:
                jenis, isi = ws.terima()
                if jenis == "biner":
                    q = self._q
                    if q is not None:
                        q.put(("audio", isi))
                    continue
                try:
                    m = json.loads(isi)
                except ValueError:
                    continue
                t = m.get("type")
                if t == "hello":
                    self.rate = int((m.get("audio_params") or {}).get("sample_rate") or 24000)
                    self._hello.set()
                elif t == "mcp":
                    self._jawab_mcp(ws, m.get("payload") or {})
                else:
                    q = self._q
                    if q is not None:
                        q.put(("pesan", m))
        except (ConnectionError, OSError) as e:
            if self.ws is ws:
                print("[Otak] Sambungan xiaozhi terputus:", e)
                self._putus()
            q = self._q
            if q is not None:
                q.put(("putus", None))

    def pasang_alat(self, pelaksana) -> None:
        """Daftarkan alat buku. Kalau sudah tersambung, putus: penjaga menyambung lagi dan server
        menanyakan tools/list lagi."""
        self.pelaksana = pelaksana
        if self.ws is not None:
            self._putus()

    def _jawab_mcp(self, ws: WsKlien, p: dict) -> None:
        """Server menanyakan / memanggil alat (MCP) milik Jetson."""
        if "id" not in p or "method" not in p:
            return
        if p["method"] == "initialize":
            hasil = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                     "serverInfo": {"name": "robobook-jetson", "version": "1"}}
        elif p["method"] == "tools/list":
            hasil = {"tools": ALAT if self.pelaksana else []}
            print("[Otak] Alat buku didaftarkan ke server: {}".format(len(hasil["tools"])))
        elif p["method"] == "tools/call" and self.pelaksana:
            # jangan menahan pembaca WebSocket: alat dijalankan di thread sendiri
            threading.Thread(target=self._jalankan_alat, args=(ws, p), daemon=True).start()
            return
        else:
            hasil = {"content": [{"type": "text", "text": "alat tidak tersedia"}], "isError": True}
        self._kirim_mcp(ws, p["id"], hasil)

    def _jalankan_alat(self, ws: WsKlien, p: dict) -> None:
        par = p.get("params") or {}
        nama, arg = par.get("name", ""), par.get("arguments") or {}
        print("[Alat] {} {}".format(nama, json.dumps(arg, ensure_ascii=False)))
        try:
            isi, tunda = self.pelaksana(nama, arg)
            hasil = {"content": [{"type": "text", "text": isi}], "isError": False}
        except Exception as e:
            print("[Alat] Error:", repr(e))
            isi, tunda = "", None
            hasil = {"content": [{"type": "text", "text": "alat gagal: {}".format(e)}], "isError": True}
        q = self._q
        if tunda and q is not None:
            q.put(("aksi", tunda))      # dijalankan pengatur alur setelah jawaban selesai diucapkan
        self._kirim_mcp(ws, p["id"], hasil)

    def _kirim_mcp(self, ws: WsKlien, id_pesan, hasil: dict) -> None:
        try:
            ws.kirim_teks(json.dumps({"type": "mcp", "payload": {"jsonrpc": "2.0", "id": id_pesan, "result": hasil}},
                                     ensure_ascii=False))
        except OSError:
            pass

    # ------------------------------------------------------------- tanya
    def tanya_stream(self, teks: str, sesi: str, buku: Optional[dict] = None, layar: Optional[str] = None,
                     henti: Optional[threading.Event] = None, suara: bool = True) -> Iterator[dict]:
        t_mulai = time.monotonic()
        self._q = queue.Queue()   # tanda "sedang bertanya" untuk penjaga (jangan menyambung bersamaan)
        for coba in (1, 2):
            try:
                self._sambung()
                break
            except Exception as e:
                if coba == 2:
                    print("[Otak] Gagal menyambung ke xiaozhi:", e)
                    self._q = None
                    yield {"emosi": "dizzy", "teks": "Aduh, aku tidak tersambung ke otakku. Coba lagi sebentar lagi ya.",
                           "audio": None, "ms": 0}
                    return
                time.sleep(0.5)
        q = queue.Queue()  # type: queue.Queue
        self._q = q
        t_tanya = time.monotonic()
        t_sambung = t_tanya - t_mulai
        if buku and buku.get("judul") and layar in ("detail", "baca"):
            teks = "{} (anak sedang melihat buku \"{}\")".format(teks, buku["judul"])
        elif buku and buku.get("judul") and layar == "ngobrol":
            teks = "{} (kita sedang ngobrol tentang buku \"{}\"; untuk isi, tokoh, atau alur ceritanya pakai alat isi_buku)".format(
                teks, buku["judul"])
        try:
            self.ws.kirim_teks(json.dumps({"type": "listen", "state": "detect", "text": teks}))
        except (OSError, AttributeError):
            self._q = None
            self._putus()
            yield {"emosi": "dizzy", "teks": "Aduh, sambunganku putus. Coba tanya lagi ya.", "audio": None, "ms": 0}
            return
        urai = PenguraiOpus(self.rate) if suara else None
        emosi = "speaking"
        kalimat, pcm = None, bytearray()
        ada = False
        batas = time.monotonic() + self.batas_awal
        selesai = False
        audio_terakhir = 0.0   # kapan potongan suara terakhir tiba
        sudah = False          # kalimat ini sudah diputar (sebagian) lewat jeda suara

        pertama = [0.0]

        def jadi():
            if not pertama[0]:
                pertama[0] = time.monotonic() - t_tanya
            t = (kalimat or "").strip()
            audio = jadikan_wav(bytes(pcm), self.rate) if pcm else None
            ms = int(len(pcm) / 2 * 1000 / self.rate) if pcm else perkiraan_ms(t)
            return {"emosi": emosi, "teks": t, "audio": audio, "ms": ms}

        try:
            while True:
                if henti is not None and henti.is_set():
                    return
                try:
                    jenis, m = q.get(timeout=0.05)
                except queue.Empty:
                    # Edge TTS mengirim suara satu kalimat sekaligus (beruntun). Kalau sudah JEDA_KALIMAT_S
                    # tidak ada suara baru, kalimat itu lengkap: putar sekarang, jangan menunggu kalimat
                    # berikutnya selesai dibuat (hemat ±1 detik di kalimat pertama).
                    if kalimat and pcm and time.monotonic() - audio_terakhir > JEDA_KALIMAT_S:
                        ada = sudah = True
                        yield jadi()
                        pcm = bytearray()
                        continue
                    if time.monotonic() > batas:
                        if not ada:
                            yield {"emosi": "confused", "teks": "Maaf, aku kelamaan mikir. Coba tanya lagi ya.",
                                   "audio": None, "ms": 0}
                        return
                    continue
                batas = time.monotonic() + 15.0
                if jenis == "putus":
                    if kalimat and (pcm or not sudah):
                        yield jadi()
                    elif not ada:
                        yield {"emosi": "dizzy", "teks": "Aduh, sambunganku putus. Coba tanya lagi ya.",
                               "audio": None, "ms": 0}
                    selesai = True
                    return
                if jenis == "aksi":
                    yield {"aksi": m}
                    continue
                if jenis == "audio":
                    if urai is not None:
                        pcm += urai.urai(m)
                        audio_terakhir = time.monotonic()
                    continue
                t = m.get("type")
                if t == "llm" and m.get("emotion"):
                    emosi = PETA_EMOSI_XZ.get(m["emotion"], "speaking")
                elif t == "tts" and m.get("state") == "sentence_start":
                    if kalimat and (pcm or not sudah):
                        ada = True
                        yield jadi()
                    kalimat, pcm, sudah = m.get("text") or "", bytearray(), False
                elif t == "tts" and m.get("state") == "stop":
                    if kalimat and (pcm or not sudah):
                        ada = True
                        yield jadi()
                    selesai = True
                    return
        finally:
            self._q = None
            print("[Otak] Waktu jawab: sambung {:.1f} dtk, kalimat pertama {}, total {:.1f} dtk".format(
                t_sambung, "{:.1f} dtk".format(pertama[0]) if pertama[0] else "-", time.monotonic() - t_mulai))
            if not selesai and self.ws is not None:
                try:
                    self.ws.kirim_teks(json.dumps({"type": "abort", "reason": "wake_word_detected"}))
                except OSError:
                    pass

    def tanya(self, teks: str, sesi: str, buku: Optional[dict] = None) -> List[dict]:
        """Semua kalimat sekaligus tanpa suara (dipakai saat cerita buku diminta)."""
        return [s for s in self.tanya_stream(teks, sesi, buku, layar="baca", suara=False) if s.get("teks")]

    def kabar_status(self, status: dict) -> None:
        pass

    def tutup(self) -> None:
        self._jalan = False
        self._putus()
