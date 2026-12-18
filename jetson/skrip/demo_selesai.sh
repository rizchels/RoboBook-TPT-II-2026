#!/bin/bash
# demo_selesai.sh  (RoboBook Kelompok 114)
# Mengembalikan Jetson ke project lama. Cara paling aman: reboot.
#   bash demo_selesai.sh          -> reboot (disarankan)
#   bash demo_selesai.sh tanpa-reboot
pkill -f "$HOME/kelompok114/stt/stt_service.py" 2>/dev/null
pkill -f "robobook_main.py" 2>/dev/null
if [ "${1:-}" = "tanpa-reboot" ]; then
  sudo systemctl isolate multi-user.target
  sudo systemctl start robobook-kiosk.service
  systemctl --user start robobook-voice.service
  printf "robobook-voice : %s\nrobobook-kiosk : %s\n" "$(systemctl --user is-active robobook-voice.service)" "$(systemctl is-active robobook-kiosk.service)"
else
  echo "Reboot dalam 3 detik ... (Ctrl+C untuk batal)"; sleep 3
  sudo reboot
fi
