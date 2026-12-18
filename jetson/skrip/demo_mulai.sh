#!/bin/bash
# demo_mulai.sh  (RoboBook Kelompok 114)
# Menghentikan SEMENTARA project lama lalu mengecek Jetson siap dipakai.
# Hanya "stop", BUKAN "disable": setelah sudo reboot semuanya kembali seperti semula.
PC=${PC:-192.168.50.1}

echo "== 1. Hentikan sementara service lama =="
systemctl --user stop robobook-voice.service
sudo systemctl stop robobook-kiosk.service
printf "robobook-voice : %s (enabled: %s)\n" "$(systemctl --user is-active robobook-voice.service)" "$(systemctl --user is-enabled robobook-voice.service)"
printf "robobook-kiosk : %s (enabled: %s)\n" "$(systemctl is-active robobook-kiosk.service)" "$(systemctl is-enabled robobook-kiosk.service)"
echo "   -> harus 'inactive'. 'enabled' memang tetap, artinya setelah reboot mereka jalan lagi."

echo; echo "== 2. RAM (kolom available sebaiknya > 3 Gi) =="
free -h

echo; echo "== 3. Port ESP32-P4 =="
ls /dev/ttyACM* /dev/ttyUSB* 2>/dev/null | grep . || echo "   Tidak ada. Cek kabel USB-C UART ESP32-P4."
for p in /dev/ttyACM* /dev/ttyUSB*; do [ -e "$p" ] && sudo chmod 666 "$p"; done   # izin sementara, hilang saat cabut/reboot

echo; echo "== 4. Speaker dan mic (setelan: ~/kelompok114/setelan_audio.sh) =="
echo "   Speaker (aplay -l):"
aplay -l 2>/dev/null | grep '^card' | grep -v APE || echo "   Tidak ada kartu suara. Cek kabel HDMI layar / speaker USB."
echo "   Mic USB (arecord -l):"
arecord -l 2>/dev/null | grep '^card' | grep -v APE || echo "   Tidak ada mic USB -> robot memakai mic ESP32-P4 (cadangan)."

echo; echo "== 5. Port menu 8770 =="
if ss -ltn | grep -q ':8770 '; then echo "   DIPAKAI program lain -> jalankan dengan PORT=8780"; else echo "   kosong"; fi

echo; echo "== 6. PC server ($PC) =="
for p in 1883 8100 8881 9000; do
  if timeout 3 bash -c "</dev/tcp/$PC/$p" 2>/dev/null; then echo "   port $p terbuka"; else echo "   port $p GAGAL (1883 MQTT, 8100 xiaozhi, 8881 suara baca, 9000 Whisper; cek firewall PC)"; fi
done
