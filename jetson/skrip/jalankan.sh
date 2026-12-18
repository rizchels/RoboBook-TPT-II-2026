#!/bin/bash
# jalankan.sh  (RoboBook Kelompok 114)
# Menyalakan telinga (stt_service.py) di latar belakang + pengatur alur (robobook_main.py).
# Mode kiosk: jalankan dari Terminal DESKTOP Jetson (Ctrl+Alt+T), bukan dari SSH.
# Setelan lewat variabel, contoh:  SPEAKER=Device MODEL=base bash ~/kelompok114/jalankan.sh
#   PC=192.168.50.1  ESP=auto (cari /dev/ttyACM* sendiri)  MODEL=small  PORT=8770  MODE=kiosk|laptop
#   Setelan mic & speaker tetap ada di ~/kelompok114/setelan_audio.sh (dibaca otomatis, juga oleh nyalakan.sh)
#   MIC=usb      mic USB di Jetson, dicari dengan nama MIC_USB (lihat "arecord -l"); tidak ketemu -> pakai MIC=esp
#   MIC=esp      mic di ESP32-P4 (cadangan; firmware harus versi "mik", BAUD 2000000)
#   MIC=<nomor>  mic dengan nomor dari stt_service.py --list-devices
#   USB_GAIN=1   penguat mic USB (naikkan kalau pelan, turunkan kalau pecah)
#   VAD=3 ENERGI=2.5  mic USB: makin besar makin tegas menyaring bising (kalimat cepat selesai)
#   SPEAKER=usb  speaker USB apa saja yang terpasang (dicari otomatis). HDA,DEV=3 = layar lewat HDMI.
#                Bisa juga nama kartu dari "aplay -l" (kata setelah "card N:"); tidak ada -> cari speaker USB lain
#                kartu tidak ketemu -> otomatis kembali ke layar HDMI
#   SLOT=L       slot mic ESP32-P4. Mic bawaan board (firmware mikbawaan) ada di L (bawaan).
#                INMP441 (firmware inmp441): B = rata-rata 2 mic, R = mic L/R ke GND, L = mic L/R ke 3V3
#   GAIN=8       penguat mic ESP32-P4 (naikkan kalau suara terlalu pelan, turunkan kalau pecah)
#   PUTAR=90     menu diputar 90 (atau -90) derajat untuk monitor tegak yang gambarnya masih mendatar
#   OTAK=xiaozhi otak = server xiaozhi di PC + Whisper di GPU PC (bawaan, cepat)
#   OTAK=n8n     cara lama: Whisper di CPU Jetson + n8n lewat MQTT + VoxCPM
K="$HOME/kelompok114"
[ -f "$K/setelan_audio.sh" ] && source "$K/setelan_audio.sh"
PC=${PC:-192.168.50.1}
ESP=${ESP:-auto}
MODEL=${MODEL:-small}
PORT=${PORT:-8770}
MODE=${MODE:-kiosk}
MIC=${MIC:-esp}
OTAK=${OTAK:-xiaozhi}
UDP_MIC=5005
export HF_HOME="$K/cache/huggingface"   # model Whisper disimpan di folder kita, bukan ~/.cache
export PYTHONUNBUFFERED=1
SPEAKER=${SPEAKER:-HDA,DEV=3}
if [ "$SPEAKER" = "usb" ] || ! aplay -l 2>/dev/null | grep -q "^card [0-9]*: ${SPEAKER%%,*} "; then
  # cari speaker USB apa saja (nama kartu bisa beda, mis. Z305/Z205), selain mic USB-nya
  USB_SPK=$(aplay -l 2>/dev/null | grep "^card .*USB Audio" | grep -vi "${MIC_USB:-USB PnP}" | head -1 | sed 's/^card [0-9]*: \([^ ]*\) .*/\1/')
  if [ -n "$USB_SPK" ]; then
    [ "$SPEAKER" != "usb" ] && echo "!! Speaker '$SPEAKER' tidak ada. Pakai speaker USB yang terpasang: $USB_SPK"
    SPEAKER="$USB_SPK"
  else
    echo "!! Speaker USB tidak ada di 'aplay -l'. Pakai layar HDMI (HDA,DEV=3)."
    SPEAKER="HDA,DEV=3"
  fi
fi
export ROBOBOOK_SPEAKER="plughw:CARD=$SPEAKER"   # speaker dipilih di sini, tanpa ubah setelan sistem
source "$K/venv/bin/activate"
mkdir -p "$K/log"

if [ "$MIC" = "usb" ]; then
  MIC_USB=${MIC_USB:-USB PnP}
  for i in $(seq 1 15); do   # mic USB kadang baru terbaca beberapa detik kemudian (sambung ulang USB)
    arecord -l 2>/dev/null | grep -qi "$MIC_USB" && break
    [ "$i" = 1 ] && echo "Menunggu mic USB '$MIC_USB' (maks 15 detik) ..."
    sleep 1
  done
  if arecord -l 2>/dev/null | grep -qi "$MIC_USB"; then
    MIC="$MIC_USB"
  else
    echo "!! Mic USB '$MIC_USB' tidak ada di 'arecord -l'. Pakai mic ESP32-P4 (cadangan)."
    MIC=esp
  fi
fi
if [ "$MIC" = "esp" ]; then
  MIC_STT=(--mic "udp:$UDP_MIC" --gain "${GAIN:-8}")
  MIC_MAIN=(--esp-baud 2000000 --mic-esp "$UDP_MIC" --mic-slot "${SLOT:-L}")
else
  # VAD 3 + gerbang energi: desis mic USB/speaker jangan dianggap suara (kalimat jadi selalu 15 detik)
  MIC_STT=(--mic "$MIC" --gain "${USB_GAIN:-1}" --vad "${VAD:-3}" --energi "${ENERGI:-2.5}")
  MIC_MAIN=(--esp-baud 2000000)   # firmware wajah ESP32-P4 selalu 2 Mbaud, walau mic-nya tidak dipakai
fi

if [ "$OTAK" = "xiaozhi" ]; then
  WHISPER=(--whisper-url "http://$PC:9000")      # Whisper di GPU PC, model di Jetson tidak dimuat
  OTAK_URL="ws://$PC:${XZ_PORT:-8100}/xiaozhi/v1/"
  TTS_URL=${TTS_URL:-"http://$PC:8881/tts"}       # membacakan buku: Edge TTS di PC (robobook-tts-baca)
else
  WHISPER=(--model "$MODEL")
  OTAK_URL="mqtt://$PC:1883"
  TTS_URL=${TTS_URL:-"http://$PC:8880/tts"}       # VoxCPM
fi

echo "Menyalakan telinga (STT, otak $OTAK, mic $MIC, speaker $SPEAKER). Pantau: tail -f $K/log/stt.log"
python3 "$K/stt/stt_service.py" --broker "$PC" --nama jetson "${WHISPER[@]}" "${MIC_STT[@]}" \
  --log "$K/log/stt.csv" > "$K/log/stt.log" 2>&1 &
STT_PID=$!
trap 'kill $STT_PID 2>/dev/null; echo "Telinga dimatikan."' EXIT

cd "$K/robobook_face" || exit 1
UMUM=(--esp "$ESP" "${MIC_MAIN[@]}" --stt "mqtt://$PC:1883" --otak "$OTAK_URL" --tts "$TTS_URL" --port "$PORT")
# kotak ketik ucapan (uji tanpa mic) hanya di mode laptop, atau kalau UJI=1
if [ "$MODE" = "laptop" ] || [ "${UJI:-0}" = "1" ]; then UMUM+=(--uji); fi
# menu tegak: PUTAR=90 atau -90 kalau monitor dipasang tegak tapi gambarnya masih mendatar (atur di setelan_audio.sh)
if [ -n "${PUTAR:-}" ]; then UMUM+=(--putar "$PUTAR"); fi
if [ "$MODE" = "laptop" ]; then
  echo "Mode laptop: buka http://$(hostname -I | awk '{print $1}'):$PORT/?uji=1 di browser laptop"
  python3 robobook_main.py "${UMUM[@]}" --host 0.0.0.0 --tanpa-browser
else
  python3 robobook_main.py "${UMUM[@]}" --kiosk
fi
