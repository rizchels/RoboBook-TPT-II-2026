#!/bin/bash
# kiosk_kita.sh  (RoboBook Kelompok 114)
# Layar menu kita di layar Jetson TANPA desktop (Jetson ini tidak punya desktop, kiosk lama pakai startx).
# Cara pakai: di layar Jetson tekan Ctrl+Alt+F2, login, lalu ketik:  startx ~/kelompok114/kiosk_kita.sh
# Berhenti (dari SSH):  pkill -f robobook_main.py   -> layar kembali ke teks
# Log robot:            tail -f ~/kelompok114/log/kiosk.log
K="$HOME/kelompok114"
mkdir -p "$K/log"
xset s off -dpms s noblank 2>/dev/null          # layar jangan mati sendiri
RES=$(xrandr 2>/dev/null | awk '/\*/{print $1; exit}')
[ -n "$RES" ] && export ROBOBOOK_BROWSER_FLAGS="--window-position=0,0 --window-size=${RES/x/,}"
# masukan dari "sleep infinity" supaya robot tidak langsung keluar (di sini tidak ada terminal untuk mengetik q)
PORT=${PORT:-8780} SLOT=${SLOT:-L} GAIN=${GAIN:-8} MODE=kiosk bash "$K/jalankan.sh" \
  < <(sleep infinity) > "$K/log/kiosk.log" 2>&1
pkill -P $$ sleep 2>/dev/null
