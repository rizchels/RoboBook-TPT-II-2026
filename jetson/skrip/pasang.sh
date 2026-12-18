#!/bin/bash
# pasang.sh  (RoboBook Kelompok 114)
# Memasang paket baru ke ~/kelompok114 dengan rapi. Aman dijalankan ulang.
#   - file lama dipindah ke ~/kelompok114/arsip/<tanggal>/ (tidak dihapus)
#   - venv, cache (model Whisper) dan log TIDAK disentuh
#   - modul Python yang belum ada dipasang ke venv kita sendiri
# Pakai: bash ~/kelompok114/_paket/pasang.sh   (paket baru)
#        bash ~/kelompok114/pasang.sh          (hanya cek/pasang modul Python ke venv)
K="$HOME/kelompok114"
SRC="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$K"
if [ "$SRC" != "$K" ]; then

ARSIP="$K/arsip/$(date +%Y%m%d_%H%M%S)"
echo "== 1. File lama dipindah ke $ARSIP =="
for x in "$K"/*; do
  [ -e "$x" ] || continue
  case "$(basename "$x")" in venv|cache|log|arsip|_paket) continue ;; esac
  mkdir -p "$ARSIP" && mv "$x" "$ARSIP/" && echo "   $(basename "$x")"
done

echo "== 2. Salin file baru =="
cp -r "$SRC"/. "$K"/
mkdir -p "$K/log" "$K/cache"
chmod +x "$K"/*.sh
# daftar buku dari database & sampul yang sudah pernah diunduh: ambil lagi dari arsip
if [ -d "$ARSIP/robobook_face/data" ]; then
  cp -rn "$ARSIP/robobook_face/data/." "$K/robobook_face/data/" && echo "   data buku lama dipakai lagi"
fi
rm -rf "$K/_paket"
fi

echo "== 3. venv ($K/venv) =="
[ -x "$K/venv/bin/python" ] || python3 -m venv "$K/venv"
PY="$K/venv/bin/python"
if "$PY" -c "import serial, paho.mqtt.client, numpy, faster_whisper, webrtcvad" 2>/dev/null; then
  echo "   semua modul sudah ada"
else
  echo "   memasang modul (butuh internet; lihat panduan bagian proxy kalau gagal)"
  "$PY" -m pip install --upgrade pip
  "$PY" -m pip install pyserial paho-mqtt numpy sounddevice faster-whisper webrtcvad-wheels \
    || { echo "GAGAL pip install. Nyalakan proxy di PC lalu: export HTTPS_PROXY=http://192.168.50.1:8899 lalu bash ~/kelompok114/pasang.sh"; exit 1; }
fi

echo
echo "Selesai. Isi ~/kelompok114:"
ls "$K"
