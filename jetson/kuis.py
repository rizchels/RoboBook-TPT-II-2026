"""
kuis.py  (RoboBook, Kelompok 114 TPT ITB)
=========================================
Bantuan fitur Main Kuis: mengenali jawaban anak (suara) dan soal cadangan kalau AI di PC tidak menjawab.
Soal utama dibuat AI di PC (tts-baca POST /kuis) dari isi buku.
Hanya library standar Python.
"""

import random
import re
from typing import List, Optional

HURUF = "ABC"
_KATA_PILIHAN = (
    ({"a", "aa", "satu", "pertama", "1"}, 0),
    ({"b", "be", "bee", "beh", "dua", "kedua", "2"}, 1),
    ({"c", "ce", "se", "ceh", "cee", "tiga", "ketiga", "3"}, 2),
)
_UMUM = {"yang", "dan", "itu", "ini", "adalah", "jawabannya", "jawaban", "aku", "kayaknya", "mungkin", "dong", "deh"}


def _kata(teks: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", (teks or "").lower())


def cocok_jawaban(teks: str, pilihan: List[str]) -> Optional[int]:
    """Ucapan anak -> nomor pilihan (0..2), atau None kalau tidak jelas.
    Diterima: "A" / "B" / "C", "yang pertama", "dua", atau menyebut isi jawabannya."""
    kata = _kata(teks)
    if not kata:
        return None
    if len(kata) <= 3:                                   # jawaban pendek: huruf / nomor
        for himpunan, i in _KATA_PILIHAN:
            if any(k in himpunan for k in kata):
                return i
    skor = []
    for i, p in enumerate(pilihan):
        kp = [k for k in _kata(p) if len(k) >= 3 and k not in _UMUM]
        skor.append(sum(1 for k in kp if k in kata) / max(1, len(kp)))
    terbaik = max(skor)
    if terbaik > 0 and skor.count(terbaik) == 1:
        return skor.index(terbaik)
    for himpunan, i in _KATA_PILIHAN:                    # "jawabannya b ya"
        if any(k in himpunan - {"a", "se", "satu", "dua", "tiga", "1", "2", "3"} for k in kata):
            return i
    return None


def soal_cadangan(b: dict, daftar: List[dict]) -> List[dict]:
    """Soal sederhana dari data buku (judul, penulis, kategori) kalau AI tidak bisa dipakai."""
    lain = [x for x in daftar if x.get("id") != b.get("id")]
    random.shuffle(lain)
    soal = []

    def tambah(tanya, benar, salah, penjelasan):
        salah = [s for s in dict.fromkeys(salah) if s and s != benar][:2]
        if len(salah) < 2:
            return
        pilihan = [benar] + salah
        random.shuffle(pilihan)
        soal.append({"tanya": tanya, "pilihan": pilihan, "benar": pilihan.index(benar), "penjelasan": penjelasan})

    tambah("Apa judul buku yang sedang kita bahas?", b["judul"], [x["judul"] for x in lain],
           "Judulnya {}.".format(b["judul"]))
    if b.get("penulis"):
        tambah("Siapa penulis buku {}?".format(b["judul"]), b["penulis"], [x.get("penulis") for x in lain],
               "Buku ini ditulis oleh {}.".format(b["penulis"]))
    if b.get("kategori"):
        tambah("Buku {} termasuk jenis buku apa?".format(b["judul"]), b["kategori"],
               [x.get("kategori") for x in lain], "Buku ini termasuk {}.".format(b["kategori"]))
    return soal


def ucapan_soal(no: int, s: dict) -> str:
    opsi = " ".join("{}, {}.".format(HURUF[i], p.rstrip(".")) for i, p in enumerate(s["pilihan"]))
    return "Soal nomor {}. {} {}".format(no, s["tanya"].rstrip(), opsi)


def bagian_soal(no: int, s: dict) -> List[str]:
    """Soal dipecah per kalimat (pertanyaan, lalu tiap pilihan): suara kalimat pertama cepat siap
    dan ada jeda alami di antara pilihan."""
    return ["Soal nomor {}. {}".format(no, s["tanya"].rstrip())] + \
        ["{}, {}.".format(HURUF[i], p.rstrip(".")) for i, p in enumerate(s["pilihan"])]


def teks_benar(s: dict) -> str:
    return ("Betul! " + (s.get("penjelasan") or "").strip()).strip()


def teks_salah(s: dict) -> str:
    b = s["benar"]
    return "Hmm, kurang tepat. Jawaban yang benar {}, {}. {}".format(
        HURUF[b], s["pilihan"][b].rstrip("."), (s.get("penjelasan") or "").strip()).strip()


def pujian(skor: int, jumlah: int) -> str:
    if skor == jumlah:
        return "Wah, semuanya benar! Kamu hebat sekali!"
    if skor * 2 >= jumlah:
        return "Bagus sekali! Kamu memperhatikan ceritanya dengan baik."
    return "Tidak apa-apa, ayo kita baca bukunya lagi lalu main kuis lagi ya!"
