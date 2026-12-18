"""
Server kecil untuk membacakan buku RoboBook (dipakai Jetson).

POST /tts     {"text": "...", "emosi": "happy", "suara": "hewan-kecil:0"}   ->  audio/wav (24 kHz, mono, 16-bit)
              emosi (opsional, nama ekspresi wajah) mengatur nada & kecepatan Edge TTS supaya terdengar bercerita.
              suara (opsional, dari /cerita) = jenis suara tokoh:varian, supaya tiap tokoh terdengar beda.
POST /cerita  {"judul": "...", "halaman": ["teks hal 1", ...], "sebelumnya": "kalimat terakhir"}
              ->  {"lewati": false, "segmen": [{"emosi": "happy", "teks": "...", "tokoh": "Kancil", "suara": "hewan-kecil:0"}],
                   "sumber": "llm"|"asli"}     (tokoh/suara hanya ada pada kalimat yang diucapkan tokoh)
              Mengubah teks halaman jadi narasi ala pendongeng (AI lokal qwen3.5:9b di Ollama),
              melewati halaman bukan cerita (aturan membaca, penokohan, penerbit, ...).
POST /kuis    {"judul": "...", "isi": "teks buku", "jumlah": 4}
              ->  {"soal": [{"tanya": "...", "pilihan": ["..", "..", ".."], "benar": 1, "penjelasan": "..."}]}
              Soal pilihan ganda (3 pilihan) tentang isi buku untuk fitur Main Kuis. Gagal -> {"soal": []}.
POST /v1/chat/completions   (LLM "Otomatis" untuk xiaozhi, API mirip OpenAI, boleh stream + tools)
              Langsung ke AI lokal di Ollama (LLM_LOKAL, default qwen3.5:9b, "berpikir" dimatikan). Tanpa Groq.
GET  /llm     nama model AI lokal yang dipakai
GET  /panaskan  siapkan Edge TTS + muat AI lokal (Ollama) ke GPU sekarang, balas lama tiap langkah (detik).
              Dijalankan otomatis PANASKAN_TUNDA detik setelah server menyala (supaya Whisper dimuat dulu).
              PANASKAN_LOKAL=0 -> AI lokal tidak dimuat lebih dulu (dimuat saat pertanyaan pertama).
GET  /health

Yang keluar ke internet hanya TEKS kalimat ke Edge TTS; AI (LLM) jalan di PC ini. Suara anak tidak lewat sini.
"""
import asyncio
import io
import random
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import edge_tts
import miniaudio

SUARA = os.environ.get("TTS_SUARA", "id-ID-GadisNeural")
KECEPATAN = os.environ.get("TTS_KECEPATAN", "-5%")     # sedikit lebih pelan supaya enak didengar anak
RATE = 24000
# suara narator bisa diganti tanpa mengubah file:  GET /narator?pilih=ava   (kembali: ?pilih=biasa)
# Suara "Multilingual" Edge lebih ekspresif dan bisa berbahasa Indonesia (logat bisa sedikit asing).
NARATOR_PILIHAN = {
    "biasa": SUARA,
    "ava": "en-US-AvaMultilingualNeural", "emma": "en-US-EmmaMultilingualNeural",
    "seraphina": "de-DE-SeraphinaMultilingualNeural", "vivienne": "fr-FR-VivienneMultilingualNeural",
}
FILE_NARATOR = os.environ.get("FILE_NARATOR", "/app/narator.txt")   # pilihan tetap tersimpan setelah restart


def _muat_narator() -> str:
    try:
        with open(FILE_NARATOR, encoding="utf-8") as f:
            return f.read().strip() or "biasa"
    except OSError:
        return "biasa"


narator = _muat_narator()

# gaya dongeng sebelum tidur (hanya untuk bacaan buku = kalimat yang punya emosi):
TEMPO_DONGENG = int(os.environ.get("TEMPO_DONGENG", "-8"))       # % lebih pelan dari biasa
NADA_DONGENG = int(os.environ.get("NADA_DONGENG", "-2"))          # Hz, sedikit lebih rendah = lebih hangat
JEDA_KALIMAT_MS = int(os.environ.get("JEDA_KALIMAT_MS", "450"))   # tarikan napas antarkalimat

# nada per emosi: (kecepatan, nada) untuk Edge TTS
# dibuat halus: lompatan nada besar antar kalimat terdengar kaku
PROSODI = {
    "reading": ("-5%", "+0Hz"), "speaking": ("-5%", "+0Hz"),
    "happy": ("+0%", "+4Hz"), "excited": ("+4%", "+7Hz"), "surprised": ("+2%", "+8Hz"),
    "sad": ("-10%", "-5Hz"), "confused": ("-5%", "+2Hz"), "sleepy": ("-12%", "-4Hz"),
}
# kalimat berbahasa Inggris (buku Inggris yang tidak sempat diterjemahkan) dibacakan suara Inggris
SUARA_INGGRIS = {"id-ID-GadisNeural": os.environ.get("TTS_SUARA_EN", "en-US-JennyNeural"),
                 "id-ID-ArdiNeural": os.environ.get("TTS_SUARA_EN_PRIA", "en-US-GuyNeural")}
KATA_EN = set("the and of to is was were are he she it they you i in on at with for his her their this that "
              "said what when there then but not have had will would could from into one day very little".split())
KATA_ID = set("dan yang di ke dari itu ini dengan untuk tidak ada adalah aku kamu dia mereka kita sangat "
              "sudah akan pada juga berkata lalu kemudian tetapi karena saat hari".split())

# suara tokoh: (suara Edge, geser nada Hz, geser kecepatan %). Edge id-ID hanya punya 2 suara (Gadis & Ardi),
# jadi tokoh dibedakan dengan nada dan kecepatan. Narator = suara biasa.
SUARA_TOKOH = {
    "anak-perempuan": ("id-ID-GadisNeural", 18, 3), "anak-laki": ("id-ID-ArdiNeural", 20, 3),
    "perempuan": ("id-ID-GadisNeural", -5, 0), "laki": ("id-ID-ArdiNeural", 0, 0),
    "nenek": ("id-ID-GadisNeural", -10, -10), "kakek": ("id-ID-ArdiNeural", -10, -10),
    "hewan-kecil": ("id-ID-GadisNeural", 30, 6), "hewan-besar": ("id-ID-ArdiNeural", -20, -8),
}
NAMA_LAIN = {"anak-laki-laki": "anak-laki", "anak-cowok": "anak-laki", "anak-cewek": "anak-perempuan",
             "laki-laki": "laki", "pria": "laki", "ayah": "laki", "wanita": "perempuan", "ibu": "perempuan",
             "hewan": "hewan-kecil", "raksasa": "hewan-besar", "monster": "hewan-besar"}
GESER_VARIAN = [0, 7, -7, 12, -12]      # dua tokoh berjenis sama (mis. dua hewan kecil) tetap beda nada
TOKOH = {}                              # judul buku -> {nama tokoh: "jenis:varian"} (tokoh tetap bersuara sama)
_kunci_tokoh = threading.Lock()

# tag emosi dari LLM -> ekspresi wajah ESP32 (12 ekspresi firmware)
TAG_EMOSI = {
    "netral": "reading", "senang": "happy", "semangat": "excited", "sedih": "sad", "kaget": "surprised",
    "bingung": "confused", "takut": "surprised", "mengantuk": "sleepy",
}

PROMPT_CERITA = """Kamu pendongeng untuk anak SD. Kamu menerima teks beberapa halaman buku cerita (hasil pindai, bisa ada salah ketik).
Ubah menjadi narasi lisan yang hidup untuk dibacakan robot.
Aturan:
1. Lewati bagian yang BUKAN cerita: aturan atau petunjuk membaca, daftar tokoh atau penokohan, kata pengantar, identitas buku, penulis, ilustrator, penerbit, hak cipta, ISBN, glosarium, pertanyaan latihan, pesan moral di luar cerita, profil penulis.
   DAFTAR ISI (deretan judul bab atau judul cerita dengan nomor halaman, "Contents", "Table of Contents") WAJIB dilewati, jangan dibacakan sama sekali.
2. Ceritakan SEMUA kejadian dan dialog dalam cerita secara berurutan. Jangan melewatkan isi cerita dan jangan menambah kejadian baru.
3. SELURUH jawaban WAJIB berbahasa Indonesia sederhana untuk anak. Kalau teksnya berbahasa Inggris (atau campuran), terjemahkan semuanya ke bahasa Indonesia. Jangan ada kalimat bahasa Inggris, kecuali nama tokoh.
   DILARANG memakai bahasa Mandarin/China atau huruf Mandarin (汉字) sama sekali.
4. Gaya: seperti ibu yang membacakan dongeng untuk anaknya sebelum tidur. Lembut, tenang, hangat, dan penuh kasih sayang.
   Boleh menambah kata lembut kecil ("Wah", "Hmm", "Nah"), tapi tetap setia pada isi. Jangan terburu-buru dan jarang memakai tanda seru.
   Ceritakan seperti dongeng LISAN, bukan membaca teks: variasikan panjang kalimat, pakai kata sambung yang mengalir
   (lalu, nah, tiba-tiba, akhirnya), sesekali bunyi tiruan ("byur!", "krek") atau pertanyaan lembut ke anak
   ("Kira-kira apa yang terjadi, ya?"), paling banyak satu kali per halaman.
   Pilih tag emosi yang sesuai suasana setiap kalimat supaya nada narator tidak datar; [semangat] dan [kaget] hanya untuk momen yang seru.
5. Kalimat mengalir enak didengar, 8 sampai 25 kata, boleh disambung kata penghubung (lalu, kemudian, tetapi, sehingga). Hindari kalimat yang terlalu pendek dan patah-patah.
6. Jangan mengulang pembukaan kalau cerita sudah dimulai sebelumnya.
7. Ucapan tokoh (dialog) ditulis di baris sendiri, berisi HANYA kata-kata yang diucapkan tokoh, tanpa tanda kutip
   dan tanpa "kata Kancil". Siapa yang bicara diceritakan narator di baris sebelumnya, singkat saja.
   Baris dialog diberi tag kedua [Nama=jenis], jenis suara salah satu dari:
   anak-perempuan, anak-laki, perempuan, laki, nenek, kakek, hewan-kecil, hewan-besar
   (hewan-besar juga untuk raksasa/monster). Tokoh yang sama selalu memakai Nama dan jenis yang sama.
Format jawaban: satu kalimat per baris, setiap baris diawali SATU tag emosi dari daftar ini:
[netral] [senang] [semangat] [sedih] [kaget] [bingung] [takut] [mengantuk]
Contoh:
[netral] Kancil melihat Buaya di sungai.
[semangat] Kancil berseru.
[semangat][Kancil=hewan-kecil] Hai Buaya, ayo berbaris!
[bingung][Buaya=hewan-besar] Untuk apa kami berbaris?
Tanpa teks lain, tanpa nomor, tanpa markdown.
Kalau semua halaman yang diberikan bukan cerita, jawab satu baris saja: LEWATI"""


# ---------------------------------------------------------------- suara
def _angka(x: str) -> int:
    return int(re.sub(r"[^\d-]", "", x) or 0)


def prosodi(emosi: str, suara: str) -> tuple:
    """Gabungkan nada emosi dengan suara tokoh -> (suara Edge, kecepatan, nada)."""
    kec, nada = PROSODI.get(emosi or "", (KECEPATAN, "+0Hz"))
    jenis, _, varian = (suara or "").partition(":")
    if emosi:                                     # sedang membacakan buku: pelan dan lembut
        kec = "{:+d}%".format(_angka(kec) + TEMPO_DONGENG)
        nada = "{:+d}Hz".format(_angka(nada) + NADA_DONGENG)
    if jenis not in SUARA_TOKOH:
        return SUARA, kec, nada
    nama, geser_hz, geser_kec = SUARA_TOKOH[jenis]
    geser_hz += GESER_VARIAN[_angka(varian) % len(GESER_VARIAN)] if varian else 0
    k = max(-40, min(40, _angka(kec) + geser_kec))
    n = max(-50, min(60, _angka(nada) + geser_hz))
    return nama, "{:+d}%".format(k), "{:+d}Hz".format(n)


def inggris(teks: str) -> bool:
    """Kira-kira: kalimat ini bahasa Inggris? (hitung kata umum Inggris vs Indonesia)"""
    kata = re.findall(r"[a-z']+", teks.lower())
    en, idn = sum(k in KATA_EN for k in kata), sum(k in KATA_ID for k in kata)
    return len(kata) >= 3 and en >= 2 and en > 2 * idn


async def _mp3(teks: str, emosi: str, suara: str = "", pakai_narator: bool = True) -> bytes:
    nama, kec, nada = prosodi(emosi, suara)
    if emosi and not suara:                       # narator: naik-turun nada kecil antarkalimat supaya tidak datar
        nada = "{:+d}Hz".format(_angka(nada) + (0, 3, -2, 2, -1)[sum(map(ord, teks)) % 5])
        if pakai_narator:
            nama = NARATOR_PILIHAN.get(narator, narator if "Neural" in narator else SUARA)
    if inggris(teks) and nama in SUARA_INGGRIS:   # suara Multilingual bisa bahasa Inggris sendiri
        nama = SUARA_INGGRIS[nama]
    data = bytearray()
    async for c in edge_tts.Communicate(teks, nama, rate=kec, pitch=nada).stream():
        if c["type"] == "audio":
            data += c["data"]
    return bytes(data)


def _mp3_sabar(teks: str, emosi: str, suara: str) -> bytes:
    """Edge TTS kadang macet 10+ detik (internet kampus): batasi waktunya, lalu coba sekali lagi.
    Suara narator pilihan gagal -> otomatis pakai suara biasa (Gadis)."""
    pakai = narator != "biasa"
    for batas in (7.0, 20.0):
        try:
            mp3 = asyncio.run(asyncio.wait_for(_mp3(teks, emosi, suara, pakai), batas))
            if len(mp3) > 200:
                return mp3
            raise RuntimeError("audio kosong")
        except asyncio.TimeoutError:
            print("[TTS] Edge TTS lambat (> {:.0f} dtk), coba lagi".format(batas))
        except Exception as e:
            if not pakai:
                raise
            print("[TTS] Suara narator {} gagal ({!r}), pakai suara biasa".format(narator, e))
        pakai = False
    raise RuntimeError("Edge TTS tidak menjawab")


def rapikan_hening(sampel, jeda_ms: int = 150, ambang: int = 250):
    """Hening di awal/akhir diseragamkan: awal dipangkas, akhir diberi jeda tetap (tarikan napas)."""
    n = len(sampel)
    awal = next((i for i in range(n) if abs(sampel[i]) > ambang), 0)
    akhir = next((i for i in range(n - 1, -1, -1) if abs(sampel[i]) > ambang), n - 1)
    hasil = sampel[max(0, awal - RATE * 50 // 1000): min(n, akhir + RATE * 80 // 1000)]
    hasil.extend([0] * (RATE * jeda_ms // 1000))
    return hasil


def buat_wav(teks: str, emosi: str = "", suara: str = "") -> bytes:
    mp3 = _mp3_sabar(teks, emosi, suara)
    pcm = miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=RATE)
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(rapikan_hening(pcm.samples, JEDA_KALIMAT_MS if emosi else 150).tobytes())
    return b.getvalue()


# ---------------------------------------------------------------- pendongeng
def tanya_llm(pesan: list) -> str:
    """Pendongeng / kuis: AI lokal (Ollama), sekali jadi (tanpa stream)."""
    d = llm_otomatis({"messages": pesan, "temperature": 0.75, "max_tokens": 1800})
    jawab = d["choices"][0]["message"].get("content") or ""
    jawab = re.sub(r"<think>.*?</think>", "", jawab, flags=re.S)       # buang "pikiran" model penalar
    return re.sub(r"^.*?</think>", "", jawab, flags=re.S).strip()


# ---------------------------------------------------------------- LLM lokal (Ollama)
OLLAMA = os.environ.get("OLLAMA_URL", "http://ollama:11434").rstrip("/")
LLM_LOKAL = os.environ.get("LLM_LOKAL", "qwen3.5:9b")                  # muat di RTX 4070 12 GB bersama Whisper
LLM_LOKAL_CADANGAN = os.environ.get("LLM_LOKAL_CADANGAN", "qwen2.5:7b")  # kalau model di atas belum di-pull
LLM_LOKAL_CTX = int(os.environ.get("LLM_LOKAL_CTX", "8192"))            # sama untuk semua permintaan (ganti = muat ulang)
_ollama_tanpa_think = set()                                            # model yang menolak "think": false


def _ke_ollama(body: dict, model: str) -> dict:
    """Permintaan gaya OpenAI -> /api/chat Ollama (supaya "think": false bisa dikirim)."""
    nama_alat, pesan = {}, []
    for m in body.get("messages") or []:
        isi = m.get("content")
        if isinstance(isi, list):
            isi = "".join(p.get("text", "") for p in isi if isinstance(p, dict))
        o = {"role": m.get("role", "user"), "content": isi or ""}
        if m.get("tool_calls"):
            o["tool_calls"] = []
            for t in m["tool_calls"]:
                f = t.get("function") or {}
                arg = f.get("arguments")
                if isinstance(arg, str):
                    try:
                        arg = json.loads(arg or "{}")
                    except ValueError:
                        arg = {}
                o["tool_calls"].append({"function": {"name": f.get("name"), "arguments": arg or {}}})
                nama_alat[t.get("id")] = f.get("name")
        if o["role"] == "tool" and nama_alat.get(m.get("tool_call_id")):
            o["tool_name"] = nama_alat[m["tool_call_id"]]
        pesan.append(o)
    opsi = {"num_ctx": LLM_LOKAL_CTX, "temperature": float(body.get("temperature") or 0.7)}
    if body.get("max_tokens"):
        opsi["num_predict"] = int(body["max_tokens"])
    req = {"model": model, "messages": pesan, "stream": bool(body.get("stream")), "options": opsi}
    if model not in _ollama_tanpa_think:
        req["think"] = False
    if body.get("tools"):
        req["tools"] = body["tools"]
    return req


def _buka_ollama(body: dict):
    """Kembali (respons terbuka, nama model). Model utama belum ada -> cadangan."""
    for model in dict.fromkeys([LLM_LOKAL, LLM_LOKAL_CADANGAN]):
        for _ in range(2):
            req = urllib.request.Request(OLLAMA + "/api/chat", data=json.dumps(_ke_ollama(body, model)).encode(),
                                         method="POST", headers={"Content-Type": "application/json"})
            try:
                return urllib.request.urlopen(req, timeout=180), model
            except urllib.error.HTTPError as e:
                pesan = e.read().decode("utf-8", "ignore")
                if e.code == 400 and "think" in pesan and model not in _ollama_tanpa_think:
                    _ollama_tanpa_think.add(model)          # model tanpa mode berpikir: ulangi tanpa "think"
                    continue
                print("[LLM] Ollama {} HTTP {}: {}".format(model, e.code, pesan[:200]))
                break
    raise RuntimeError("AI lokal (Ollama) tidak bisa dipakai")


def _potongan(model: str, delta: dict, selesai=None) -> bytes:
    d = {"id": "chatcmpl-lokal", "object": "chat.completion.chunk", "created": int(time.time()), "model": model,
         "choices": [{"index": 0, "delta": delta, "finish_reason": selesai}]}
    return b"data: " + json.dumps(d, ensure_ascii=False).encode() + b"\n\n"


def _alat_openai(tool_calls: list, mulai: int = 0) -> list:
    return [{"index": mulai + i, "id": "call_{}".format(mulai + i), "type": "function",
             "function": {"name": (t.get("function") or {}).get("name"),
                          "arguments": json.dumps((t.get("function") or {}).get("arguments") or {}, ensure_ascii=False)}}
            for i, t in enumerate(tool_calls)]


def llm_otomatis(body: dict, tulis=None):
    """AI lokal di Ollama. tulis(bytes) diisi untuk stream (SSE gaya OpenAI);
    tanpa tulis -> kembali dict jawaban gaya OpenAI (non-stream)."""
    stream = bool(body.get("stream")) and tulis is not None
    body = dict(body, stream=stream)
    t0 = time.perf_counter()
    r, model = _buka_ollama(body)
    with r:
        if not stream:
            d = json.loads(r.read().decode("utf-8"))
            m = d.get("message") or {}
            pesan = {"role": "assistant", "content": m.get("content") or ""}
            if m.get("tool_calls"):
                pesan["tool_calls"] = _alat_openai(m["tool_calls"])
            print("[LLM] lokal {} {:.1f} dtk".format(model, time.perf_counter() - t0))
            return {"id": "chatcmpl-lokal", "object": "chat.completion", "model": model,
                    "choices": [{"index": 0, "message": pesan,
                                 "finish_reason": "tool_calls" if m.get("tool_calls") else "stop"}]}
        n_alat = 0
        tulis(_potongan(model, {"role": "assistant", "content": ""}))
        for baris in r:
            if not baris.strip():
                continue
            d = json.loads(baris)
            m = d.get("message") or {}
            if m.get("content"):
                tulis(_potongan(model, {"content": m["content"]}))
            if m.get("tool_calls"):
                tulis(_potongan(model, {"tool_calls": _alat_openai(m["tool_calls"], n_alat)}))
                n_alat += len(m["tool_calls"])
            if d.get("done"):
                break
        tulis(_potongan(model, {}, "tool_calls" if n_alat else "stop"))
        tulis(b"data: [DONE]\n\n")
    print("[LLM] lokal {} {:.1f} dtk".format(model, time.perf_counter() - t0))
    return None


PANASKAN_LOKAL = os.environ.get("PANASKAN_LOKAL", "1") != "0"
PANASKAN_TUNDA = float(os.environ.get("PANASKAN_TUNDA", "20"))


def panaskan() -> dict:
    """Langkah yang paling lambat saat pertama kali, dikerjakan sebelum anak bertanya:
    Edge TTS pertama (impor + sambungan ke Microsoft) dan memuat model Ollama ke GPU (10-40 dtk).
    num_ctx harus sama dengan permintaan /api/chat nanti; kalau beda, Ollama memuat ulang modelnya."""
    hasil = {}
    t0 = time.perf_counter()
    try:
        buat_wav("Halo.")
        hasil["edge_tts"] = round(time.perf_counter() - t0, 2)
    except Exception as e:
        hasil["edge_tts"] = "gagal: {!r}".format(e)[:120]
    if PANASKAN_LOKAL:
        for model in dict.fromkeys([LLM_LOKAL, LLM_LOKAL_CADANGAN]):
            t0 = time.perf_counter()
            isi = {"model": model, "prompt": "", "keep_alive": -1, "options": {"num_ctx": LLM_LOKAL_CTX}}
            req = urllib.request.Request(OLLAMA + "/api/generate", data=json.dumps(isi).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=240) as r:
                    r.read()
                hasil["ollama"] = "{} {:.1f}".format(model, time.perf_counter() - t0)
                break
            except Exception as e:
                hasil["ollama"] = "{} gagal: {!r}".format(model, e)[:160]   # belum di-pull -> coba cadangan
    print("[Pemanas]", json.dumps(hasil, ensure_ascii=False))
    return hasil


def jenis_suara(jenis: str) -> str:
    j = re.sub(r"[\s_]+", "-", (jenis or "").strip().lower())
    j = NAMA_LAIN.get(j, j)
    return j if j in SUARA_TOKOH else ("hewan-kecil" if "hewan" in j else "")


def suara_tokoh(judul: str, nama: str, jenis: str) -> str:
    """Suara tetap untuk satu tokoh dalam satu buku. Tokoh berjenis sama diberi varian nada berbeda."""
    kunci = re.sub(r"\s+", " ", nama.strip().lower())
    with _kunci_tokoh:
        daftar = TOKOH.setdefault(judul, {})
        if kunci not in daftar:
            jenis = jenis_suara(jenis)
            if not jenis:
                return ""
            sama = sum(1 for v in daftar.values() if v.split(":")[0] == jenis)
            daftar[kunci] = "{}:{}".format(jenis, sama)
            print("[Cerita] Tokoh {} -> suara {}".format(nama.strip(), daftar[kunci]))
        return daftar[kunci]


def tokoh_dikenal(judul: str) -> str:
    with _kunci_tokoh:
        daftar = dict(TOKOH.get(judul) or {})
    return ", ".join("{}={}".format(n.title(), v.split(":")[0]) for n, v in daftar.items())


# Huruf Mandarin/Jepang/Korea: AI lokal Qwen kadang "kabur" ke bahasa China
MANDARIN = re.compile(r"[\u2e80-\u2fdf\u3040-\u30ff\u3100-\u312f\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")
TANDA_LEBAR = str.maketrans("，。！？：；（）“”‘’、", ",.!?:;()\"\"'',")


def urai_cerita(teks: str, judul: str = "") -> list:
    segmen = []
    for baris in teks.translate(TANDA_LEBAR).splitlines():
        baris = baris.strip().strip("*-• ").strip()
        if not baris or baris.upper().startswith("LEWATI"):
            continue
        if MANDARIN.search(baris):
            print("[Cerita] Kalimat berhuruf Mandarin dibuang:", baris[:60])
            continue
        m = re.match(r"^((?:\[[^\]]*\]\s*)+)(.*)$", baris)
        tag, kalimat = (re.findall(r"\[([^\]]*)\]", m.group(1)), m.group(2)) if m else ([], baris)
        emosi, nama, jenis = "reading", "", ""
        for t in tag:
            if "=" in t:
                nama, _, jenis = t.partition("=")
            elif t.strip().lower() in TAG_EMOSI:
                emosi = TAG_EMOSI[t.strip().lower()]
        kalimat = re.sub(r"\[[^\]]*\]", "", kalimat).strip()
        if not re.search(r"\w", kalimat):
            continue
        s = {"emosi": emosi, "teks": kalimat}
        if nama.strip():
            k = kalimat.strip("\"'“”‘’ ").strip() or kalimat
            # "Boleh aku ikut? tanya Muti dengan sopan" -> "Boleh aku ikut?" (keterangan narator jangan bersuara tokoh)
            k = re.sub(r"([,.!?])[\"'”’]?\s*(tanya|jawab|kata|seru|teriak|ujar|bisik|sahut|balas)(nya)?\s+[A-Z].*$",
                       lambda m: "." if m.group(1) == "," else m.group(1), k).strip() or k
            s["teks"] = k
            suara = suara_tokoh(judul, nama, jenis)
            if suara:
                s["tokoh"], s["suara"] = nama.strip(), suara
        segmen.append(s)
    return gabung(segmen)


def gabung(segmen: list, maks: int = 160) -> list:
    """Kalimat narator berurutan dengan emosi sama digabung jadi satu potong suara:
    intonasi lebih mengalir dan jeda antarkalimat tidak patah-patah."""
    hasil = []
    for s in segmen:
        p = hasil[-1] if hasil else None
        if (p and "suara" not in p and "suara" not in s and p["emosi"] == s["emosi"]
                and len(p["teks"]) + len(s["teks"]) < maks and inggris(p["teks"]) == inggris(s["teks"])):
            p["teks"] += " " + s["teks"]
        else:
            hasil.append(dict(s))
    return hasil


BUKAN_CERITA = re.compile(r"daftar isi|table of contents|^\s*contents\b|isbn|hak cipta|copyright|diterbitkan|"
                          r"penerbit|ilustrator|kata pengantar|cetakan pertama|all rights reserved", re.I | re.M)


def daftar_isi(t: str) -> bool:
    """Halaman daftar isi / identitas buku: banyak baris berakhiran nomor halaman, atau kata kuncinya."""
    baris = [b.strip() for b in (t or "").splitlines() if b.strip()]
    bernomor = sum(bool(re.search(r"(\.{2,}|…|\s)\s*\d{1,3}$", b)) for b in baris)
    return bool(BUKAN_CERITA.search(t or "")) or (len(baris) >= 3 and bernomor >= len(baris) / 2)


def asli(halaman: list) -> list:
    """Cadangan kalau LLM gagal: teks asli per kalimat (halaman daftar isi / identitas buku dilewati)."""
    hasil = []
    for t in halaman:
        if daftar_isi(t):
            continue
        for k in re.findall(r"[^.!?]+[.!?]*", t or ""):
            k = k.strip()
            if re.search(r"\w", k):
                hasil.append({"emosi": "reading", "teks": k})
    return hasil


def buat_cerita(judul: str, halaman: list, sebelumnya: str) -> dict:
    halaman = [h for h in halaman if not daftar_isi(h)]      # daftar isi / identitas buku tidak dikirim ke LLM
    teks = "\n\n".join("[Halaman {}]\n{}".format(i + 1, h.strip()) for i, h in enumerate(halaman) if h and h.strip())
    if not teks:
        return {"lewati": True, "segmen": [], "sumber": "kosong"}
    konteks = "Judul buku: {}\n".format(judul)
    if sebelumnya:
        konteks += ("Kalimat ini SUDAH dibacakan, jangan diulang, lanjutkan dari kejadian sesudahnya: \"{}\"\n"
                    .format(sebelumnya))
    else:
        with _kunci_tokoh:
            TOKOH.pop(judul, None)          # buku dibaca dari awal: tokoh dikenali ulang
    dikenal = tokoh_dikenal(judul)
    if dikenal:
        konteks += "Tokoh yang sudah dikenal (pakai Nama=jenis yang sama): {}\n".format(dikenal)
    try:
        pesan = [{"role": "system", "content": PROMPT_CERITA}, {"role": "user", "content": konteks + "\n" + teks}]
        jawab = tanya_llm(pesan)
        if MANDARIN.search(jawab):           # sekali minta ulang dengan peringatan keras
            print("[Cerita] Jawaban LLM berbahasa Mandarin, minta ulang")
            jawab = tanya_llm(pesan[:1] + [{"role": "user", "content": pesan[1]["content"] +
                                            "\n\nPENTING: jawab HANYA dalam bahasa Indonesia, tanpa satu pun huruf Mandarin."}])
        mandarin = bool(MANDARIN.search(jawab))
        segmen = urai_cerita(jawab, judul)
        if mandarin and len(segmen) < 3:     # sebagian besar Mandarin: lebih baik teks asli buku
            raise RuntimeError("jawaban LLM tetap berbahasa Mandarin")
        sama = lambda x: re.sub(r"\W+", "", x.lower())
        while segmen and sebelumnya and sama(segmen[0]["teks"]) in (sama(sebelumnya), ""):
            segmen.pop(0)                    # LLM mengulang kalimat terakhir bagian sebelumnya
        return {"lewati": not segmen, "segmen": segmen, "sumber": "llm"}
    except Exception as e:
        print("[Cerita] LLM gagal, pakai teks asli:", repr(e))
        segmen = gabung(asli(halaman))
        return {"lewati": not segmen, "segmen": segmen, "sumber": "asli"}


# ---------------------------------------------------------------- kuis
PROMPT_KUIS = """Kamu guru SD yang ramah. Buat {n} soal kuis pilihan ganda tentang ISI CERITA berikut untuk anak usia 6-10 tahun.
Aturan:
- Tanya tentang tokoh, kejadian penting, urutan cerita, perasaan tokoh, atau pesan baik dari cerita. Jangan tanya penerbit, halaman, atau ejaan.
- Pertanyaan pendek dan jelas (paling banyak 15 kata), bahasa Indonesia sederhana.
- Tepat 3 pilihan jawaban, masing-masing pendek (1 sampai 5 kata), hanya SATU yang benar, pilihan salah tetap masuk akal.
- "penjelasan": satu kalimat ramah yang menjelaskan jawaban benar sesuai cerita.
Jawab HANYA dengan JSON, tanpa teks lain:
{{"soal":[{{"tanya":"...","pilihan":["...","...","..."],"benar":0,"penjelasan":"..."}}]}}"""


def buat_kuis(judul: str, isi: str, jumlah: int = 4) -> list:
    halaman = [h for h in re.split(r"\n\s*\n", isi or "") if h.strip() and not daftar_isi(h)]
    teks = "\n\n".join(halaman)[:6000]
    if len(teks) < 80:
        return []
    jumlah = max(2, min(6, int(jumlah or 4)))
    jawab = tanya_llm([{"role": "system", "content": PROMPT_KUIS.format(n=jumlah)},
                       {"role": "user", "content": "Judul buku: {}\n\n{}".format(judul, teks)}])
    m = re.search(r"\{.*\}", jawab, re.S)
    data = json.loads(m.group(0)) if m else {}
    hasil = []
    for q in data.get("soal") or []:
        try:
            pilihan = [str(x).strip() for x in q["pilihan"]][:3]
            benar = int(q.get("benar", 0))
            if len(pilihan) != 3 or not 0 <= benar < 3 or not str(q.get("tanya", "")).strip():
                continue
            if MANDARIN.search(json.dumps(q, ensure_ascii=False)):
                continue                             # soal berbahasa Mandarin dibuang
        except (KeyError, TypeError, ValueError):
            continue
        kunci = pilihan[benar]
        random.shuffle(pilihan)                      # LLM suka menaruh jawaban benar di A
        hasil.append({"tanya": str(q["tanya"]).strip(), "pilihan": pilihan, "benar": pilihan.index(kunci),
                      "penjelasan": str(q.get("penjelasan") or "").strip()})
    return hasil[:jumlah]


# ---------------------------------------------------------------- HTTP
class Penangan(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _balas(self, kode: int, isi: bytes, jenis: str) -> None:
        self.send_response(kode)
        self.send_header("Content-Type", jenis)
        self.send_header("Content-Length", str(len(isi)))
        self.end_headers()
        self.wfile.write(isi)

    def _json(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _chat(self):
        """LLM otomatis untuk xiaozhi (stream SSE atau sekali jadi)."""
        body = self._json()
        if not body.get("stream"):
            try:
                return self._balas(200, json.dumps(llm_otomatis(body), ensure_ascii=False).encode(), "application/json")
            except Exception as e:
                print("[LLM] Gagal:", repr(e))
                return self._balas(502, json.dumps({"error": {"message": str(e)}}).encode(), "application/json")
        sudah = []

        def tulis(b: bytes):
            if not sudah:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                sudah.append(1)
            self.wfile.write(b)
            self.wfile.flush()
        try:
            llm_otomatis(body, tulis)
        except Exception as e:
            print("[LLM] Gagal:", repr(e))
            if not sudah:
                self._balas(502, json.dumps({"error": {"message": str(e)}}).encode(), "application/json")
        self.close_connection = True

    def do_GET(self):
        global narator
        if self.path.startswith("/health"):
            self._balas(200, json.dumps({"status": "ok", "suara": SUARA, "narator": narator, "llm_cerita": LLM_LOKAL}).encode(),
                        "application/json")
        elif self.path.startswith("/llm"):
            self._balas(200, json.dumps({"groq": "tidak dipakai", "lokal": LLM_LOKAL,
                                         "cadangan": LLM_LOKAL_CADANGAN}).encode(),
                        "application/json")
        elif self.path.startswith("/panaskan"):
            self._balas(200, json.dumps(panaskan(), ensure_ascii=False).encode(), "application/json")
        elif self.path.startswith("/narator"):
            pilih = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("pilih") or [""])[0].strip()
            if pilih:
                if pilih.lower() in NARATOR_PILIHAN:
                    pilih = pilih.lower()
                elif "Neural" not in pilih:
                    return self._balas(400, json.dumps({"salah": pilih, "pilihan": list(NARATOR_PILIHAN)}).encode(),
                                       "application/json")
                narator = pilih
                try:
                    with open(FILE_NARATOR, "w", encoding="utf-8") as f:
                        f.write(narator)
                except OSError as e:
                    print("[TTS] Pilihan narator tidak tersimpan:", e)
                print("[TTS] Narator sekarang:", narator)
            self._balas(200, json.dumps({"narator": narator, "pilihan": list(NARATOR_PILIHAN)}).encode(),
                        "application/json")
        else:
            self._balas(404, b"not found", "text/plain")

    def do_POST(self):
        try:
            if self.path.rstrip("/").endswith("/chat/completions"):
                return self._chat()
            if self.path.startswith("/tts"):
                d = self._json()
                teks = str(d.get("text") or "").strip()
                if not teks:
                    return self._balas(400, b"text kosong", "text/plain")
                t0 = time.perf_counter()
                wav = buat_wav(teks, str(d.get("emosi") or ""), str(d.get("suara") or ""))
                print("[TTS] {:.2f} dtk [{}{}] {}".format(time.perf_counter() - t0, d.get("emosi") or "-",
                                                     "|" + d["suara"] if d.get("suara") else "", teks[:60]))
                return self._balas(200, wav, "audio/wav")
            if self.path.startswith("/kuis"):
                d = self._json()
                t0 = time.perf_counter()
                try:
                    soal = buat_kuis(str(d.get("judul") or ""), str(d.get("isi") or ""), d.get("jumlah") or 4)
                except Exception as e:
                    print("[Kuis] gagal:", repr(e))
                    soal = []
                print("[Kuis] {:.1f} dtk, {} soal untuk {}".format(time.perf_counter() - t0, len(soal), d.get("judul")))
                return self._balas(200, json.dumps({"soal": soal}, ensure_ascii=False).encode("utf-8"),
                                   "application/json; charset=utf-8")
            if self.path.startswith("/cerita"):
                d = self._json()
                t0 = time.perf_counter()
                hasil = buat_cerita(str(d.get("judul") or ""), list(d.get("halaman") or []), str(d.get("sebelumnya") or ""))
                print("[Cerita] {:.1f} dtk, {} halaman -> {} kalimat ({}){}".format(
                    time.perf_counter() - t0, len(d.get("halaman") or []), len(hasil["segmen"]), hasil["sumber"],
                    ", dilewati" if hasil["lewati"] else ""))
                return self._balas(200, json.dumps(hasil, ensure_ascii=False).encode("utf-8"),
                                   "application/json; charset=utf-8")
            self._balas(404, b"not found", "text/plain")
        except Exception as e:
            print("[Server] gagal:", repr(e))
            self._balas(500, str(e).encode(), "text/plain")


if __name__ == "__main__":
    print("[TTS] Edge TTS {} siap di port 8881 (/tts, /cerita, /kuis, /narator), narator: {}".format(SUARA, narator))
    threading.Timer(PANASKAN_TUNDA, panaskan).start()
    ThreadingHTTPServer(("0.0.0.0", 8881), Penangan).serve_forever()
