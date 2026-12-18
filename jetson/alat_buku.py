"""
alat_buku.py  (RoboBook, Kelompok 114 TPT ITB)
==============================================
Alat (tools MCP) yang dipasang Jetson untuk otak xiaozhi. Server xiaozhi menanyakan daftar alat
saat Jetson tersambung (tools/list), lalu LLM boleh memanggilnya (tools/call) di tengah menjawab:

  cari_buku        cari di daftar buku (judul / penulis / kategori / isi sinopsis); hasilnya dibaca LLM
  buka_buku        tampilkan halaman detail buku di layar menu
  bacakan_buku     bacakan isi buku (mulai setelah jawaban robot selesai diucapkan)
  kembali_ke_menu  hentikan bacaan, kembali ke menu utama
  main_kuis        mulai Main Kuis (soal pilihan ganda tentang satu buku)
  isi_buku         potongan isi halaman buku yang paling nyambung dengan pertanyaan anak (bahas isi buku)

Daftar buku = daftar yang sedang tampil di menu (data/buku.json, atau dari database lewat MQTT).
isi_buku mencari lewat vektor (n8n workflow "Robobook Cari Isi Buku", qwen3-embedding); kalau n8n tidak
menjawab, pakai cara lama (cocok kata). Hanya library standar Python.
"""

import json
import re
import urllib.request
from difflib import SequenceMatcher
from typing import List, Optional, Tuple

ALAT = [
    {
        "name": "cari_buku",
        "description": "Cari buku di perpustakaan RoboBook berdasarkan judul, penulis, kategori, atau tema "
                       "(misalnya: hewan, dongeng, sains, petualangan). Kosongkan kata_kunci untuk melihat semua buku. "
                       "WAJIB dipakai setiap kali anak bertanya tentang buku yang ada, sebelum menyebut judul apa pun.",
        "inputSchema": {"type": "object", "properties": {
            "kata_kunci": {"type": "string", "description": "judul, penulis, kategori, atau tema yang dicari; boleh kosong"},
        }, "required": []},
    },
    {
        "name": "buka_buku",
        "description": "Tampilkan satu buku di layar (halaman detail berisi sampul dan sinopsis). "
                       "Pakai saat anak memilih, ingin melihat, atau ingin tahu tentang buku tertentu.",
        "inputSchema": {"type": "object", "properties": {
            "judul": {"type": "string", "description": "judul buku, persis seperti hasil cari_buku"},
        }, "required": ["judul"]},
    },
    {
        "name": "bacakan_buku",
        "description": "Bacakan isi buku dengan suara robot. Pakai saat anak minta dibacakan atau diceritakan isi bukunya. "
                       "judul boleh kosong kalau buku yang dimaksud sedang terbuka di layar.",
        "inputSchema": {"type": "object", "properties": {
            "judul": {"type": "string", "description": "judul buku; kosong = buku yang sedang terbuka"},
        }, "required": []},
    },
    {
        "name": "main_kuis",
        "description": "Mulai permainan Main Kuis: robot memberi beberapa soal pilihan ganda (A, B, C) tentang satu buku, "
                       "anak menjawab dengan suara atau mengetuk layar. Pakai saat anak ingin main kuis, tebak-tebakan, "
                       "atau ingin diuji tentang buku. judul boleh kosong (buku yang sedang terbuka / terakhir dibaca).",
        "inputSchema": {"type": "object", "properties": {
            "judul": {"type": "string", "description": "judul buku; kosong = buku yang sedang terbuka"},
        }, "required": []},
    },
    {
        "name": "isi_buku",
        "description": "Ambil potongan isi halaman sebuah buku perpustakaan yang paling nyambung dengan pertanyaan anak. "
                       "WAJIB dipakai sebelum menjawab pertanyaan tentang isi, tokoh, kejadian, alur, pesan, atau akhir "
                       "cerita sebuah buku, supaya jawaban sesuai isi buku dan tidak dikarang. "
                       "judul boleh kosong kalau sedang membahas buku yang terbuka / topik obrolan.",
        "inputSchema": {"type": "object", "properties": {
            "judul": {"type": "string", "description": "judul buku; kosong = buku yang sedang dibahas"},
            "pertanyaan": {"type": "string", "description": "pertanyaan anak tentang isi buku, apa adanya"},
        }, "required": ["pertanyaan"]},
    },
    {
        "name": "kembali_ke_menu",
        "description": "Hentikan bacaan atau tutup buku, lalu kembali ke menu utama di layar.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
]

KATA_UMUM = {
    "buku", "bukunya", "cerita", "ceritanya", "tentang", "yang", "apa", "ada", "aja", "saja", "dong", "judul",
    "judulnya", "mau", "ingin", "cari", "carikan", "tolong", "punya", "kamu", "aku", "dan", "atau", "untuk",
    "dengan", "ini", "itu", "the", "semua", "koleksi", "perpustakaan", "kategori", "jenis", "tema", "soal",
}
MAKS_DAFTAR = 30           # judul paling banyak yang dikirim ke LLM saat "semua buku"
MAKS_HASIL = 5             # hasil pencarian paling banyak


def _kata(teks: str) -> List[str]:
    return [k for k in re.findall(r"[a-z0-9]+", (teks or "").lower()) if len(k) >= 3 and k not in KATA_UMUM]


def _mirip(a: str, b: str) -> float:
    """1 = sama, 0.7 = satu kata mengandung kata lain, ratio difflib untuk salah dengar ASR."""
    if a == b:
        return 1.0
    if min(len(a), len(b)) >= 4 and (a in b or b in a):
        return 0.7
    r = SequenceMatcher(None, a, b).ratio()
    return r if r >= 0.8 and min(len(a), len(b)) >= 4 else 0.0


def cari(daftar: List[dict], kata_kunci: str) -> List[Tuple[float, dict]]:
    """Urutkan buku menurut kecocokan. Judul paling berbobot, lalu penulis/kategori, lalu sinopsis."""
    dicari = _kata(kata_kunci)
    if not dicari:
        return []
    hasil = []
    for b in daftar:
        bidang = ((3.0, _kata(b.get("judul", ""))), (2.0, _kata(b.get("penulis", ""))),
                  (2.0, _kata(b.get("kategori", ""))), (1.0, _kata(b.get("sinopsis", ""))))
        skor = 0.0
        for k in dicari:
            skor += max((bobot * _mirip(k, c) for bobot, kata in bidang for c in kata), default=0.0)
        if skor > 0:
            hasil.append((skor, b))
    hasil.sort(key=lambda x: -x[0])
    return hasil


def cari_judul(daftar: List[dict], judul: str) -> Optional[dict]:
    """Satu buku yang judulnya paling cocok (untuk buka/bacakan). None kalau tidak ada yang cukup mirip."""
    j = (judul or "").strip().lower()
    for b in daftar:
        if b.get("judul", "").strip().lower() == j:
            return b
    hasil = [(s, b) for s, b in cari(daftar, judul) if s >= 2.0]   # minimal satu kata judul cocok
    return hasil[0][1] if hasil else None


def _ringkas(teks: str, n: int = 140) -> str:
    teks = re.sub(r"\s+", " ", teks or "").strip()
    return teks if len(teks) <= n else teks[:n].rsplit(" ", 1)[0] + "..."


def teks_hasil_cari(daftar: List[dict], kata_kunci: str) -> str:
    """Teks untuk dibaca LLM (bukan untuk diucapkan apa adanya)."""
    if not daftar:
        return "Daftar buku perpustakaan sedang kosong. Minta maaf ke anak dan bilang bukunya belum siap."
    if not _kata(kata_kunci):
        judul = ["{} ({})".format(b["judul"], b.get("kategori") or "-") for b in daftar[:MAKS_DAFTAR]]
        return ("Ada {} buku di perpustakaan, sudah ditampilkan di layar koleksi: {}. "
                "Sebutkan paling banyak 3 judul yang menarik untuk anak, lalu tanya mau yang mana."
                ).format(len(daftar), "; ".join(judul))
    hasil = cari(daftar, kata_kunci)[:MAKS_HASIL]
    if not hasil:
        contoh = "; ".join(b["judul"] for b in daftar[:8])
        return ("Tidak ada buku tentang \"{}\". Bilang dengan jujur bukunya tidak ada, lalu tawarkan buku lain, "
                "misalnya: {}.").format(kata_kunci, contoh)
    baris = ["{}. {}{} [{}]: {}".format(i + 1, b["judul"], " oleh " + b["penulis"] if b.get("penulis") else "",
                                         b.get("kategori") or "-", _ringkas(b.get("sinopsis", "")))
             for i, (_, b) in enumerate(hasil)]
    return ("Buku yang cocok dengan \"{}\":\n{}\nSebutkan judulnya dengan singkat. Kalau anak memilih satu, "
            "panggil buka_buku.").format(kata_kunci, "\n".join(baris))


KATA_AKHIR = {"akhir", "akhirnya", "ending", "tamat", "terakhir", "penutup"}
KATA_AWAL = {"awal", "awalnya", "mulai", "pertama", "pembuka"}


def potongan_isi(b: dict, isi: str, pertanyaan: str, maks: int = 1800, per_bagian: int = 650) -> str:
    """Teks untuk LLM: bagian buku yang kata-katanya paling cocok dengan pertanyaan (cocok kata, tanpa model).
    Pertanyaan umum ("ceritanya tentang apa?") -> bagian awal + akhir."""
    bagian = [re.sub(r"\s+", " ", h).strip() for h in re.split(r"\n\s*\n", isi or "")]
    bagian = [h for h in bagian if len(h) >= 40]      # buang judul bab / nomor halaman / sisa daftar isi
    sinopsis = _ringkas(b.get("sinopsis", ""), 300)
    if not bagian:
        return ("Isi lengkap buku \"{}\" belum tersedia, hanya sinopsis: {}\nJawab dari sinopsis saja. "
                "Kalau jawabannya tidak ada, bilang jujur kamu belum tahu, jangan mengarang.").format(b.get("judul"), sinopsis or "-")
    tanya = _kata(pertanyaan)
    semua = set(re.findall(r"[a-z0-9]+", (pertanyaan or "").lower()))
    n = len(bagian)

    def skor(i: int) -> float:
        kata_h = set(_kata(bagian[i]))
        s = sum(1.0 if k in kata_h else 0.6 if any(min(len(k), len(c)) >= 4 and (k in c or c in k) for c in kata_h)
                else 0.0 for k in tanya)
        if semua & KATA_AKHIR and i >= n - 2:
            s += 3.0
        if semua & KATA_AWAL and i < 2:
            s += 3.0
        return s

    urut = sorted(range(n), key=lambda i: (-skor(i), i))
    if skor(urut[0]) == 0:
        urut = [0, n - 1] if n > 1 else [0]           # tidak ada yang cocok: awal + akhir cerita
    pilih, total = [], 0
    for i in urut:
        if total >= maks or (pilih and skor(i) == 0 and len(pilih) >= 2):
            break
        pilih.append(i)
        total += min(len(bagian[i]), per_bagian)
    potong = []
    for i in sorted(pilih):
        h = bagian[i]
        low = h.lower()
        pos = min([low.find(k) for k in tanya if low.find(k) >= 0] or [0])
        mulai = max(0, min(pos - per_bagian // 3, len(h) - per_bagian))
        potong.append("[bagian {} dari {}] {}{}{}".format(i + 1, n, "..." if mulai else "", h[mulai:mulai + per_bagian],
                                                          "..." if mulai + per_bagian < len(h) else ""))
    return ("Potongan isi buku \"{}\":\n{}\nSinopsis: {}\n"
            "Jawab pertanyaan anak HANYA dari potongan ini, 1-3 kalimat sederhana dan hangat. "
            "Kalau jawabannya tidak ada di potongan, bilang jujur belum ketemu di bukunya, jangan mengarang."
            ).format(b.get("judul"), "\n".join(potong), sinopsis or "-")


def potongan_vektor(url: str, b: dict, pertanyaan: str, maks: int = 1800, timeout: float = 4.0) -> Optional[str]:
    """Potongan buku paling nyambung menurut vektor (n8n). None kalau n8n mati / buku belum divektorisasi."""
    if not url or not pertanyaan:
        return None
    try:
        req = urllib.request.Request(url, data=json.dumps({"pertanyaan": pertanyaan, "buku_id": b.get("id"), "k": 4}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            hasil = json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError) as e:
        print("[Alat] cari-isi-buku n8n gagal ({}), pakai cocok kata".format(e))
        return None
    potong, total = [], 0
    for p in hasil.get("potongan") or []:
        teks = re.sub(r"^Buku: [^\n]*\nHalaman \d+\n", "", str(p.get("teks") or "")).strip()   # kepala potongan saat disimpan
        teks = re.sub(r"\s+", " ", teks)
        if not teks or total >= maks:
            continue
        teks = teks[:maks - total]
        total += len(teks)
        potong.append((int(p.get("halaman") or 0), teks))
    if not potong:
        return None
    return ("Potongan isi buku \"{}\" yang paling nyambung dengan pertanyaan:\n{}\nSinopsis: {}\n"
            "Jawab pertanyaan anak HANYA dari potongan ini, 1-3 kalimat sederhana dan hangat. "
            "Kalau jawabannya tidak ada di potongan, bilang jujur belum ketemu di bukunya, jangan mengarang."
            ).format(b.get("judul"), "\n".join("[halaman {}] {}".format(h, t) for h, t in sorted(potong)),
                     _ringkas(b.get("sinopsis", ""), 300) or "-")


def ucapkan(teks: str) -> str:
    """Hasil alat yang langsung diucapkan robot tanpa memanggil LLM lagi (lebih cepat)."""
    return json.dumps({"action": "RESPONSE", "response": teks}, ensure_ascii=False)


def diam() -> str:
    """Hasil alat tanpa ucapan tambahan (robot akan bicara sendiri, mis. pembuka saat membacakan)."""
    return json.dumps({"action": "NONE", "response": ""})
