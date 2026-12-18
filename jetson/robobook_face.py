"""
robobook_face.py  (RoboBook, Kelompok 114 TPT ITB)
=================================================
Jembatan antara program utama RoboBook dan wajah robot.

Program utama TIDAK memilih ekspresi secara langsung. Program utama cukup
mengirim EVENT ("wake", "listen", "not_understood", ...). Tabel EVENTS di
bawah yang menentukan ekspresi, durasi, dan prioritasnya. Dengan begitu alur
ekspresi ada di satu tempat dan mudah diubah tanpa membongkar main program.

Dua jenis keluaran (bisa dipakai bersamaan):
  * WebBackend    : server HTTP lokal + Server-Sent Events -> face.html di
                    browser mode kiosk (monitor HDMI di Raspi / Jetson Nano).
  * SerialBackend : baris teks ke ESP32-S3 (layar TFT) lewat USB serial.

Hanya pakai library standar Python. pyserial hanya perlu kalau SerialBackend
dipakai (pip install pyserial). numpy tidak wajib.

Cara uji cepat (tanpa main program):
    python robobook_face.py               # buka http://127.0.0.1:8765
    python robobook_face.py --kiosk       # sekalian buka browser layar penuh
    python robobook_face.py --serial COM5 # sekalian kirim ke ESP32
Lalu ketik nama event di terminal, misalnya: wake, listen, think, answer.
"""

import io
import json
import math
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import wave
from array import array
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from pathlib import Path
from typing import Callable, Dict, List, Optional

HERE = Path(__file__).resolve().parent


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    """Sama dengan http.server.ThreadingHTTPServer (Python 3.7+), ditulis ulang supaya jalan di Python 3.6 (Jetson Nano)."""
    daemon_threads = True

EXPRESSIONS = [
    "idle", "happy", "listening", "thinking", "speaking", "reading",
    "confused", "sad", "surprised", "excited", "sleepy", "dizzy",
]

# ---------------------------------------------------------------------------
# TABEL ALUR EKSPRESI
#   kind = "state"    : ekspresi dasar yang bertahan sampai state berikutnya
#   kind = "reaction" : reaksi sesaat (ms), lalu kembali ke state dasar
#   kind = "error"    : terkunci sampai event "recovered"
# ---------------------------------------------------------------------------
EVENTS: Dict[str, dict] = {
    # state dasar
    "idle":           {"kind": "state",    "expr": "idle"},
    "listen":         {"kind": "state",    "expr": "listening"},
    "think":          {"kind": "state",    "expr": "thinking"},
    "answer":         {"kind": "state",    "expr": "speaking"},
    "reading":        {"kind": "state",    "expr": "reading"},
    "sleep":          {"kind": "state",    "expr": "sleepy"},
    # reaksi sesaat
    "wake":           {"kind": "reaction", "expr": "surprised", "ms": 700},
    "greet":          {"kind": "reaction", "expr": "happy",     "ms": 1600},
    "touch":          {"kind": "reaction", "expr": "happy",     "ms": 1200},
    "not_understood": {"kind": "reaction", "expr": "confused",  "ms": 2200},
    "book_found":     {"kind": "reaction", "expr": "happy",     "ms": 1400},
    "book_not_found": {"kind": "reaction", "expr": "sad",       "ms": 2400},
    "empathy":        {"kind": "reaction", "expr": "sad",       "ms": 2600},
    "reading_done":   {"kind": "reaction", "expr": "excited",   "ms": 2200},
    "quiz_correct":   {"kind": "reaction", "expr": "excited",   "ms": 2200},
    # Jawaban kuis salah sengaja TIDAK sedih: robot tetap menyemangati.
    "quiz_wrong":     {"kind": "reaction", "expr": "happy",     "ms": 1400},
    # error
    "error":          {"kind": "error",    "expr": "dizzy"},
    "recovered":      {"kind": "state",    "expr": "idle"},
}

MIN_STATE_HOLD_S = 0.45   # cegah wajah berkedip-kedip saat state berganti sangat cepat
# Ekspresi perasaan (senang, sedih, ...) ditahan lebih lama supaya anak sempat "merasakannya".
# Ubah tanpa mengedit kode: ROBOBOOK_TAHAN_WAJAH=4 bash jalankan.sh
try:
    TAHAN_EKSPRESI_S = float(os.environ.get("ROBOBOOK_TAHAN_WAJAH", "3.0"))
except ValueError:
    TAHAN_EKSPRESI_S = 3.0
EKSPRESIF = {"happy", "excited", "sad", "surprised", "confused", "speaking", "dizzy"}
SLEEP_AFTER_S = 90.0      # idle tanpa event selama ini -> sleepy
# Jaring pengaman: state yang "lupa" ditutup oleh program utama kembali ke idle.
STATE_TIMEOUT_S = {"listening": 15.0, "thinking": 45.0}


# ---------------------------------------------------------------------------
# Utilitas audio: envelope RMS untuk lip-sync (Piper menghasilkan WAV)
# ---------------------------------------------------------------------------
def wav_duration_ms(data: Optional[bytes]) -> int:
    """Durasi audio WAV dalam ms (0 kalau bukan WAV, mis. MP3 dari Edge TTS)."""
    if not data or data[:4] != b"RIFF":
        return 0
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            return int(w.getnframes() * 1000 / max(1, w.getframerate()))
    except (wave.Error, EOFError):
        return 0


def _ascii_text(text: str) -> str:
    """Teks aman untuk serial: huruf, angka, spasi, tanda baca dasar."""
    out = []
    for ch in text:
        if ch.isascii() and (ch.isalnum() or ch in " .,!?;:'-"):
            out.append(ch)
        elif ch.isspace():
            out.append(" ")
    return " ".join("".join(out).split())


def envelope_from_wav(data: bytes, dt_ms: int = 40) -> Optional[List[float]]:
    """Hitung level mulut 0..1 tiap dt_ms dari WAV PCM. None kalau bukan WAV."""
    if not data or data[:4] != b"RIFF":
        return None
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            ch, sw, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            raw = w.readframes(n)
    except (wave.Error, EOFError):
        return None
    if sw == 2:
        samples = array("h"); samples.frombytes(raw)
        if sys.byteorder == "big":
            samples.byteswap()
        scale = 32768.0
    elif sw == 1:
        samples = array("h", (b - 128 for b in raw)); scale = 128.0
    else:
        return None
    if ch > 1:
        samples = samples[::ch]
    win = max(1, int(rate * dt_ms / 1000))
    rms = []
    for i in range(0, len(samples), win):
        chunk = samples[i:i + win]
        if not chunk:
            break
        rms.append(math.sqrt(sum(s * s for s in chunk) / len(chunk)) / scale)
    if not rms:
        return None
    ref = sorted(rms)[int(len(rms) * 0.95) - 1 if len(rms) > 1 else 0] or 1e-6
    gate = ref * 0.12
    return [round(min(1.0, math.sqrt(max(0.0, (r - gate)) / ref)), 3) for r in rms]


# ---------------------------------------------------------------------------
# Backend
# ---------------------------------------------------------------------------
class Backend:
    def send(self, msg: dict) -> None: ...
    def close(self) -> None: ...


class ConsoleBackend(Backend):
    def send(self, msg: dict) -> None:
        if msg.get("cmd") not in ("level",):
            print("[Face]", json.dumps(msg, ensure_ascii=False))


class WebBackend(Backend):
    """Server HTTP lokal. GET / -> face.html, GET /events -> SSE, POST /touch."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8765,
                 html_path: Optional[Path] = None, on_touch: Optional[Callable[[], None]] = None):
        self.host, self.port = host, port
        self.html_path = Path(html_path) if html_path else HERE / "web" / "face.html"
        self.on_touch = on_touch
        self._clients: List[queue.Queue] = []
        self._lock = threading.Lock()
        self._last: Dict[str, dict] = {}   # status terakhir per cmd, diputar ulang ke klien baru
        backend = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # senyapkan log akses
                pass

            def do_GET(self):
                if self.path.split("?")[0] in ("/", "/face.html"):
                    try:
                        body = backend.html_path.read_bytes()
                    except OSError:
                        self.send_error(404, "face.html tidak ditemukan")
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.startswith("/events"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    q: queue.Queue = queue.Queue()
                    with backend._lock:
                        backend._clients.append(q)
                        replay = list(backend._last.values())
                    try:
                        for m in replay:
                            self._write(m)
                        while True:
                            try:
                                m = q.get(timeout=15)
                                self._write(m)
                            except queue.Empty:
                                self.wfile.write(b": ping\n\n"); self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        with backend._lock:
                            if q in backend._clients:
                                backend._clients.remove(q)
                elif self.path == "/health":
                    self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
                else:
                    self.send_error(404)

            def do_POST(self):
                if self.path == "/touch":
                    self.send_response(204); self.end_headers()
                    if backend.on_touch:
                        threading.Thread(target=backend.on_touch, daemon=True).start()
                else:
                    self.send_error(404)

            def _write(self, m: dict):
                self.wfile.write(("data: " + json.dumps(m, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        print(f"[Face] Wajah tersedia di http://{host}:{port}")

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    def send(self, msg: dict) -> None:
        cmd = msg.get("cmd")
        with self._lock:
            if cmd in ("expr", "caption", "talk", "theme", "look"):
                self._last[cmd] = msg
            for q in list(self._clients):
                q.put(msg)

    def close(self) -> None:
        self._server.shutdown()


class SerialBackend(Backend):
    """Kirim protokol baris ke ESP32-S3 (RoboBookFace.ino).
       E <nama> | T 0/1 | M 0..100 | L x y (-100..100) | L | B
    """

    # Paket suara mic dari ESP32-P4 (lihat esp32p4/RoboBookFaceP4/mik.h):
    #   A5 5A <seq:2> <len:2> <len byte PCM int16 LE, 16 kHz mono>
    PENANDA_SUARA = b"\xa5\x5a"
    MAKS_SUARA = 4096

    def __init__(self, port: str, baud: int = 115200, on_touch: Optional[Callable[[], None]] = None,
                 on_audio: Optional[Callable[[bytes], None]] = None, mic_slot: str = ""):
        try:
            import serial  # type: ignore
        except ImportError as e:
            raise RuntimeError("pyserial belum terpasang: pip install pyserial") from e
        self._serial = serial
        self._port_minta, self._baud = port, baud
        port = self._cari_port(port)
        self._ser = serial.Serial(port, baud, timeout=0.05)
        self.port = port
        self._lock = threading.Lock()
        self._env_stop = threading.Event()
        self.on_touch = on_touch
        self.on_audio = on_audio      # diisi -> minta ESP32 mengirim suara mic ("A 1")
        # slot mic: "" = bawaan firmware, B = rata-rata 2 mic (stereo), L/R = satu slot saja, O = otomatis
        self._perintah_mik = ("A 1 " + mic_slot.strip().upper()).strip()
        self.fps: Optional[int] = None
        self.paket_suara = 0
        self._running = True
        self._mik_siap = threading.Event()
        threading.Thread(target=self._reader, daemon=True).start()
        if on_audio:
            # ESP32-P4: membuka port di Linux bisa me-reset board setengah jalan, dan mic kadang gagal
            # menyala setelah itu ("ERR A 1"). Reset bersih lewat RTS (sama seperti esptool), lalu tunggu
            # "OK mik ..." dari setup() sebelum minta suara.
            try:
                self._ser.dtr = False
                self._ser.rts = True
                time.sleep(0.3)
                self._ser.rts = False
            except Exception:
                pass                     # port tanpa jalur RTS (mis. port tiruan): lewati reset
            if not self._mik_siap.wait(8):
                print("[Face] ESP32 belum melapor 'OK mik' setelah reset; tetap dicoba.")
        else:
            time.sleep(1.5)  # beberapa board reset saat port dibuka
        threading.Thread(target=self._heartbeat, daemon=True).start()
        print(f"[Face] ESP32 tersambung di {port} @ {baud}")
        if on_audio:
            self._line("")       # buang sisa byte acak dari reset, supaya "A 1" tidak terbaca "?A 1" (ERR A 1)
            self._line(self._perintah_mik)

    def _heartbeat(self) -> None:
        """Ping tiap 5 dtk supaya ESP32 tahu komputer masih tersambung (mode demo & reaksi lokal tidak aktif).
        Kalau mic dipakai, "A 1" ikut diulang supaya stream tetap jalan walau ESP32 sempat reset."""
        while self._running:
            time.sleep(5)
            self._line(self._perintah_mik if self.on_audio else "P")

    @staticmethod
    def _cari_port(port: str) -> str:
        """'auto' atau port yang hilang (USB sempat putus, Linux memberi nama baru ttyACM1, ...) -> port ESP32 yang ada."""
        import glob
        import os
        if port != "auto" and (os.path.exists(port) or not port.startswith("/dev/")):
            return port
        ada = sorted(glob.glob("/dev/ttyACM*")) + sorted(glob.glob("/dev/ttyUSB*"))
        if not ada:
            raise RuntimeError("ESP32 tidak terdeteksi (tidak ada /dev/ttyACM* atau /dev/ttyUSB*)")
        return ada[0]

    def _sambung_ulang(self) -> None:
        """USB ESP32 putus (Jetson kadang mencabut perangkat USB): tutup, tunggu muncul lagi, buka ulang."""
        try:
            self._ser.close()
        except Exception:
            pass
        print("[Face] Sambungan ESP32 putus, menunggu tersambung lagi ...")
        pesan_izin = False
        while self._running:
            time.sleep(1)
            try:
                port = self._cari_port(self._port_minta)
                ser = self._serial.Serial(port, self._baud, timeout=0.05)
            except PermissionError:
                continue
            except Exception as e:
                if "ermission" in str(e) and not pesan_izin:
                    print(f"[Face] Tidak boleh membuka port ESP32. Jalankan: sudo chmod 666 /dev/ttyACM*")
                    pesan_izin = True
                continue
            with self._lock:
                self._ser, self.port = ser, port
            print(f"[Face] ESP32 tersambung lagi di {port}")
            if self.on_audio:
                self._line(self._perintah_mik)
            return

    def _reader(self) -> None:
        """Baca dari ESP32: baris teks 'TOUCH x y', 'FPS n', 'OK ...', 'ERR ...', dan paket suara mic."""
        buf = b""
        teks = b""
        while self._running:
            try:
                chunk = self._ser.read(self._ser.in_waiting or 1)
            except Exception:
                if not self._running:
                    break
                self._sambung_ulang()
                buf = teks = b""
                continue
            if not chunk:
                continue
            buf += chunk
            # pisahkan paket suara dari teks (teks ESP32 selalu ASCII, jadi 0xA5 hanya muncul di paket)
            while True:
                i = buf.find(b"\xa5")
                if i < 0:
                    teks += buf
                    buf = b""
                    break
                teks += buf[:i]
                buf = buf[i:]
                if len(buf) < 6:
                    break
                n = buf[4] | (buf[5] << 8)
                if buf[1:2] != b"\x5a" or n > self.MAKS_SUARA or n % 2:
                    buf = buf[1:]          # bukan paket (sisa boot log, dsb.): buang satu byte
                    continue
                if len(buf) < 6 + n:
                    break
                pcm, buf = buf[6:6 + n], buf[6 + n:]
                self.paket_suara += 1
                if self.on_audio:
                    try:
                        self.on_audio(pcm)
                    except Exception as e:
                        print(f"[Face] Gagal meneruskan suara: {e}")
            while b"\n" in teks:
                line, teks = teks.split(b"\n", 1)
                text = line.decode("ascii", "ignore").strip()
                if text.startswith("TOUCH"):
                    if self.on_touch:
                        threading.Thread(target=self.on_touch, daemon=True).start()
                elif text.startswith("FPS"):
                    try:
                        self.fps = int(text.split()[1])
                    except (IndexError, ValueError):
                        pass
                elif text.startswith(("OK mik", "OK RoboBookFace")):
                    print(f"[Face] ESP32: {text}")
                    if text.startswith("OK mik"):
                        self._mik_siap.set()
                elif text.startswith("ERR"):
                    print(f"[Face] ESP32: {text}")

    def _line(self, s: str) -> None:
        with self._lock:
            try:
                self._ser.write((s + "\n").encode("ascii", "ignore"))
            except Exception as e:
                print(f"[Face] Serial error: {e}")

    def send(self, msg: dict) -> None:
        cmd = msg.get("cmd")
        if cmd == "expr":
            self._line(f"E {msg['name']}")
        elif cmd == "talk":
            if not msg.get("on"):
                self._env_stop.set()
            self._line(f"T {1 if msg.get('on') else 0}")
        elif cmd == "level":
            self._line(f"M {int(round(float(msg['v']) * 100))}")
        elif cmd == "look":
            if msg.get("x") is None:
                self._line("L")
            else:
                self._line(f"L {int(msg['x'] * 100)} {int((msg.get('y') or 0) * 100)}")
        elif cmd == "blink":
            self._line("B")
        elif cmd == "clip":
            name = msg.get("name")
            self._line(f"G {name} ulang" if name and msg.get("loop") else (f"G {name}" if name else "G"))
        elif cmd == "speech":
            # S <durasi_ms> <teks>. Teks dipotong 200 huruf, durasi ikut dipotong sebanding.
            full = _ascii_text(msg.get("text") or "")
            if full:
                part = full[:200]
                ms = int(msg.get("ms") or 0)
                if ms and len(full) > len(part):
                    ms = int(ms * len(part) / len(full))
                self._line(f"S {ms} {part}")
        elif cmd == "env":
            # ESP32 tidak menyimpan envelope; kirim level per langkah dari thread terpisah
            self._env_stop.clear()
            values, dt = list(msg.get("values") or []), (msg.get("dt") or 40) / 1000.0

            def run():
                t0 = time.perf_counter()
                for i, v in enumerate(values):
                    if self._env_stop.is_set():
                        break
                    self._line(f"M {int(v * 100)}")
                    delay = t0 + (i + 1) * dt - time.perf_counter()
                    if delay > 0:
                        time.sleep(delay)
            threading.Thread(target=run, daemon=True).start()
        # caption & theme tidak dipakai di ESP32

    def close(self) -> None:
        if self.on_audio:
            self._line("A 0")
        self._running = False
        try:
            self._ser.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------
class FaceController:
    def __init__(self, backends: Optional[List[Backend]] = None,
                 min_state_hold_s: float = MIN_STATE_HOLD_S, sleep_after_s: float = SLEEP_AFTER_S):
        self.backends: List[Backend] = backends or [ConsoleBackend()]
        self.min_hold = min_state_hold_s
        self.sleep_after = sleep_after_s
        self._lock = threading.RLock()
        self._base = "idle"            # state dasar yang sedang tampil
        self._pending_base: Optional[str] = None
        self._base_since = 0.0
        self._reaction: Optional[str] = None
        self._reaction_until = 0.0
        self._error = False
        self._shown: Optional[str] = None
        self._last_event = time.monotonic()
        self._caption_timer: Optional[threading.Timer] = None
        self.on_touch: Optional[Callable[[], None]] = None
        self._running = True
        threading.Thread(target=self._tick, daemon=True).start()
        self._apply()

    # ---- pembuatan cepat ----
    @classmethod
    def start(cls, web: bool = True, port: int = 8765, serial_port: Optional[str] = None,
              console: bool = False, kiosk: bool = False, html_path: Optional[Path] = None) -> "FaceController":
        backends: List[Backend] = []
        ctrl_holder: Dict[str, FaceController] = {}

        def touched():
            c = ctrl_holder.get("c")
            if c:
                c.event("touch")
                if c.on_touch:
                    c.on_touch()
        if web:
            try:
                backends.append(WebBackend(port=port, html_path=html_path, on_touch=touched))
            except OSError as e:
                print(f"[Face] Port {port} dipakai, WebBackend dilewati: {e}")
        if serial_port:
            try:
                backends.append(SerialBackend(serial_port, on_touch=touched))
            except Exception as e:
                print(f"[Face] Serial gagal: {e}")
        if console or not backends:
            backends.append(ConsoleBackend())
        c = cls(backends)
        ctrl_holder["c"] = c
        if kiosk and web:
            open_kiosk(f"http://127.0.0.1:{port}/")
        return c

    # ---- API untuk program utama ----
    def event(self, name: str) -> None:
        """Kirim event semantik (lihat tabel EVENTS)."""
        spec = EVENTS.get(name)
        if not spec:
            print(f"[Face] Event tidak dikenal: {name}")
            return
        with self._lock:
            self._last_event = time.monotonic()
            kind = spec["kind"]
            if kind == "error":
                self._error = True
                self._reaction = None
                self._set_base_now(spec["expr"])
            elif name == "recovered":
                self._error = False
                self._set_base_now("idle")
            elif self._error:
                return  # selama error, event lain diabaikan
            elif kind == "state":
                self._request_base(spec["expr"])
            elif kind == "reaction":
                self._reaction = spec["expr"]
                self._reaction_until = time.monotonic() + spec["ms"] / 1000.0
            self._apply()

    def set_expression(self, expr: str) -> None:
        """Paksa ekspresi dasar tertentu (dipakai per kalimat saat bicara). Ekspresi yang sama tidak diulang,
        jadi waktu tahannya tetap dihitung dari kemunculan pertama."""
        if expr in EXPRESSIONS:
            with self._lock:
                self._last_event = time.monotonic()
                if expr != self._base:
                    self._set_base_now(expr)
                else:
                    self._pending_base = None
                self._apply()

    def talk(self, on: bool) -> None:
        self._send({"cmd": "talk", "on": bool(on)})

    def level(self, v: float) -> None:
        self._send({"cmd": "level", "v": max(0.0, min(1.0, float(v)))})

    def play_clip(self, name: Optional[str], loop: bool = False) -> None:
        """Putar klip animasi di ESP32-P4 (dibuat dengan tools/png_ke_klip.py). name=None: berhenti.
        Setelah klip selesai, ESP32 kembali sendiri ke ekspresi wajah yang sedang aktif."""
        self._send({"cmd": "clip", "name": name, "loop": bool(loop)})

    def speech(self, text: str, ms: int = 0) -> None:
        """Gerak mulut mengikuti teks (bukan kata per kata), direntangkan sepanjang ms. ms=0: perkiraan."""
        self._send({"cmd": "speech", "text": text or "", "ms": int(ms or 0)})

    def envelope(self, values: List[float], dt_ms: int = 40) -> None:
        self._send({"cmd": "env", "values": values, "dt": dt_ms})

    def look(self, x: Optional[float], y: float = 0.0) -> None:
        """Arah pandang -1..1. Cocok untuk sudut dari SSL/TDOA: x = sin(sudut)."""
        if x is None:
            self._send({"cmd": "look", "x": None})
        else:
            self._send({"cmd": "look", "x": max(-1.0, min(1.0, x)), "y": max(-1.0, min(1.0, y))})

    def look_at_angle(self, deg: Optional[float]) -> None:
        """Sudut sumber suara dalam derajat (0 = depan, + = kanan robot)."""
        self.look(None if deg is None else math.sin(math.radians(max(-90, min(90, deg)))) , 0.0)

    def caption(self, text: str, clear_after_s: Optional[float] = None) -> None:
        if self._caption_timer:
            self._caption_timer.cancel()
        self._send({"cmd": "caption", "text": text or ""})
        if text and clear_after_s:
            self._caption_timer = threading.Timer(clear_after_s, lambda: self._send({"cmd": "caption", "text": ""}))
            self._caption_timer.daemon = True
            self._caption_timer.start()

    def theme(self, name: str) -> None:
        self._send({"cmd": "theme", "name": name})

    @contextmanager
    def speaking(self, text: str = "", audio: Optional[bytes] = None, mode: Optional[str] = "answer",
                 caption_hold_s: float = 1.5, speech_text: Optional[str] = None, ms: Optional[int] = None):
        """Bungkus pemutaran TTS:
            with face.speaking(teks, audio_bytes):
                putar_audio(audio_bytes)
        mode = "answer" (Berbicara) atau "reading" (Bercerita). mode=None: ekspresi yang sedang tampil
               dipertahankan (dipakai saat membacakan cerita dengan emosi per kalimat).
        text = live caption ; speech_text = teks lengkap untuk lip-sync (default = text).
        ms   = durasi bicara kalau audio tidak ada (mis. TTS tiruan). Default: dihitung dari WAV.
        """
        if mode:
            self.event(mode)
        if text:
            self.caption(text)
        lip = speech_text if speech_text is not None else text
        if lip:
            self.speech(lip, wav_duration_ms(audio) or int(ms or 0))
        env = envelope_from_wav(audio) if audio else None
        if env:
            self.envelope(env, 40)
        self.talk(True)
        try:
            yield
        finally:
            self.talk(False)
            if text:
                self.caption("", None) if caption_hold_s <= 0 else self.caption(text, caption_hold_s)
            # Selesai bicara -> Netral. Kalau program lanjut mendengar, event "listen" akan datang sendiri.
            if mode and self.base in ("speaking", "reading"):
                self.event("idle")   # mode=None: pemanggil yang mengatur ekspresi berikutnya

    @property
    def current(self) -> Optional[str]:
        """Ekspresi yang sedang tampil (termasuk reaksi sesaat)."""
        return self._shown

    @property
    def base(self) -> str:
        """State dasar (tanpa reaksi sesaat)."""
        with self._lock:
            return self._pending_base or self._base

    def close(self) -> None:
        self._running = False
        for b in self.backends:
            try:
                b.close()
            except Exception:
                pass

    # ---- internal ----
    def _hold(self) -> float:
        return max(self.min_hold, TAHAN_EKSPRESI_S) if self._base in EKSPRESIF else self.min_hold

    def _request_base(self, expr: str) -> None:
        if expr == self._base:
            self._pending_base = None
            return
        if time.monotonic() - self._base_since >= self._hold():
            self._set_base_now(expr)
        else:
            self._pending_base = expr

    def _set_base_now(self, expr: str) -> None:
        self._base = expr
        self._pending_base = None
        self._base_since = time.monotonic()

    def _apply(self) -> None:
        now = time.monotonic()
        if self._reaction and now >= self._reaction_until:
            self._reaction = None
        want = self._reaction or self._base
        if want != self._shown:
            self._shown = want
            self._send({"cmd": "expr", "name": want})

    def _tick(self) -> None:
        while self._running:
            time.sleep(0.05)
            with self._lock:
                now = time.monotonic()
                if self._pending_base and now - self._base_since >= self._hold():
                    self._set_base_now(self._pending_base)
                limit = STATE_TIMEOUT_S.get(self._base)
                if limit and not self._error and now - self._base_since > limit:
                    self._set_base_now("idle")
                if (not self._error and self._base == "idle" and not self._reaction
                        and now - self._last_event > self.sleep_after):
                    self._set_base_now("sleepy")
                self._apply()

    def _send(self, msg: dict) -> None:
        for b in self.backends:
            try:
                b.send(msg)
            except Exception as e:
                print(f"[Face] Backend error: {e}")


# ---------------------------------------------------------------------------
# Buka browser layar penuh
# ---------------------------------------------------------------------------
def open_kiosk(url: str) -> Optional[subprocess.Popen]:
    flags = ["--kiosk", "--noerrdialogs", "--disable-infobars", "--no-first-run",
             "--disable-session-crashed-bubble", "--check-for-update-interval=31536000",
             "--autoplay-policy=no-user-gesture-required"]
    flags += os.environ.get("ROBOBOOK_BROWSER_FLAGS", "").split()   # mis. ukuran jendela dari kiosk_kita.sh
    candidates = ["chromium-browser", "chromium", "google-chrome", "microsoft-edge"]
    if sys.platform.startswith("win"):
        candidates = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                      r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                      r"C:\Program Files\Google\Chrome\Application\chrome.exe"] + candidates
    for c in candidates:
        exe = c if os.path.isfile(c) else shutil.which(c)
        if exe:
            try:
                return subprocess.Popen([exe] + flags + [url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                continue
    print(f"[Face] Browser tidak ditemukan. Buka manual: {url}")
    return None


# ---------------------------------------------------------------------------
# Mode uji mandiri
# ---------------------------------------------------------------------------
def _cli() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="Server wajah RoboBook")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--serial", help="port ESP32, mis. COM5 atau /dev/ttyACM0")
    ap.add_argument("--kiosk", action="store_true", help="buka browser layar penuh")
    ap.add_argument("--no-web", action="store_true")
    a = ap.parse_args()
    face = FaceController.start(web=not a.no_web, port=a.port, serial_port=a.serial, console=True, kiosk=a.kiosk)
    face.on_touch = lambda: print("[Face] Layar disentuh")
    print("Ketik event lalu Enter. Event:", ", ".join(EVENTS))
    print("Perintah lain: expr <nama>, talk on|off, say <teks>, look <derajat>|off, caption <teks>, theme light|dark, "
          "klip <nama> [ulang] | klip, q")
    try:
        for line in sys.stdin:
            parts = line.strip().split(maxsplit=1)
            if not parts:
                continue
            cmd, arg = parts[0], (parts[1] if len(parts) > 1 else "")
            if cmd == "q":
                break
            elif cmd in EVENTS:
                face.event(cmd)
            elif cmd == "expr":
                face.set_expression(arg)
            elif cmd == "talk":
                face.talk(arg == "on")
            elif cmd == "say":
                def _say(txt=arg):
                    with face.speaking(txt):
                        time.sleep(max(1.5, len(txt) * 0.06))
                threading.Thread(target=_say, daemon=True).start()
            elif cmd == "look":
                face.look_at_angle(None if arg in ("", "off") else float(arg))
            elif cmd == "caption":
                face.caption(arg)
            elif cmd == "theme":
                face.theme(arg)
            elif cmd == "klip":
                parts2 = arg.split()
                face.play_clip(parts2[0] if parts2 else None, len(parts2) > 1 and parts2[1] == "ulang")
            else:
                print("Tidak dikenal:", cmd)
    except KeyboardInterrupt:
        pass
    face.close()


if __name__ == "__main__":
    _cli()
