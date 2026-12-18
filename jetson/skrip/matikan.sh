#!/bin/bash
# matikan.sh  (RoboBook Kelompok 114)
# Mematikan robot kita saja (layar kembali ke teks). Layanan lama TIDAK dinyalakan lagi dan TIDAK reboot.
#   bash ~/kelompok114/matikan.sh
# Kembalikan ke layanan lama (tanpa reboot): bash ~/kelompok114/demo_selesai.sh tanpa-reboot
K="$HOME/kelompok114"
pkill -f "$K/kiosk_kita.sh" 2>/dev/null
pkill -f robobook_main.py 2>/dev/null
pkill -f "$K/stt/stt_service.py" 2>/dev/null
echo "Robot kita dimatikan. Nyalakan lagi: bash $K/nyalakan.sh"
