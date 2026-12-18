#!/bin/bash
# nyalakan.sh  (RoboBook Kelompok 114)
# SATU perintah untuk menyalakan robot kita di layar Jetson (boleh dari SSH):
#   bash ~/kelompok114/nyalakan.sh
# Urutannya otomatis benar: matikan sisa robot kita -> stop sementara layanan lama -> buka menu kita (startx).
# Layanan lama hanya di-stop, tidak di-disable, dan filenya tidak disentuh.
K="$HOME/kelompok114"
PORT=${PORT:-8780}

echo "== 1. Matikan sisa robot kita (kalau ada) =="
pkill -f "$K/kiosk_kita.sh" 2>/dev/null
pkill -f robobook_main.py 2>/dev/null
pkill -f "$K/stt/stt_service.py" 2>/dev/null
sleep 2

echo; bash "$K/demo_mulai.sh"

if systemctl is-active --quiet robobook-kiosk.service || systemctl --user is-active --quiet robobook-voice.service; then
  echo; echo "!! Layanan lama masih jalan, robot tidak dinyalakan. Coba jalankan lagi: bash $K/nyalakan.sh"
  exit 1
fi
if ! ls /dev/ttyACM* /dev/ttyUSB* 2>/dev/null | grep -q .; then   # ls gagal kalau salah satu pola kosong
  echo; echo "!! ESP32-P4 tidak terdeteksi. Cek kabel USB ESP, lalu jalankan lagi."
  exit 1
fi

echo; echo "== 7. Buka menu kita di layar Jetson =="
sudo openvt -s -- su - jetson -c "startx $K/kiosk_kita.sh -- -nocursor"

for i in $(seq 1 30); do
  sleep 1
  if ss -ltn | grep -q ":$PORT "; then
    echo; echo "BERHASIL: robot menyala (menu di port $PORT). Panggil \"Vision\"!"
    echo "Matikan robot   : bash $K/matikan.sh"
    echo "Layanan lama   : bash $K/demo_selesai.sh tanpa-reboot"
    echo "Lihat log robot : tail -f $K/log/kiosk.log"
    exit 0
  fi
done
echo; echo "!! Menu belum menyala setelah 30 detik. Kirim 20 baris log ini:"
tail -20 "$K/log/kiosk.log" 2>/dev/null
exit 1
