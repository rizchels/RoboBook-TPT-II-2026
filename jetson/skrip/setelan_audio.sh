# setelan_audio.sh  (RoboBook Kelompok 114)
# Pilihan mic dan speaker robot. Dibaca otomatis oleh jalankan.sh (juga lewat nyalakan.sh).
# Ubah dengan:  nano ~/kelompok114/setelan_audio.sh   lalu nyalakan ulang robot.
# Bentuk ${X:-...} artinya: kalau X diketik di depan perintah, itu yang dipakai.

# Mic: usb = mic USB di Jetson | esp = mic bawaan ESP32-P4 (cadangan, juga dipakai otomatis kalau mic USB tidak ada)
MIC=${MIC:-usb}
# sebagian nama mic USB, persis seperti di "arecord -l"
MIC_USB=${MIC_USB:-USB PnP}
# penguat mic USB: naikkan (2, 3, ...) kalau robot susah mendengar, turunkan kalau suara pecah
USB_GAIN=${USB_GAIN:-1}
# penyaring bising mic USB: kalau kalimat selalu "audio 15.0 s", besarkan ENERGI (3, 4); kalau kalimat terpotong, kecilkan (2)
VAD=${VAD:-3}
ENERGI=${ENERGI:-2.5}

# Speaker: nama kartu dari "aplay -l" (kata setelah "card N:"). HDA,DEV=3 = speaker layar lewat HDMI.
SPEAKER=${SPEAKER:-usb}
