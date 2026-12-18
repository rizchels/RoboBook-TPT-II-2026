# Suara membacakan buku: Edge TTS (suara sama dengan xiaozhi) -> WAV untuk Jetson (pengganti VoxCPM :8880)
FROM python:3.11-slim
RUN pip install --no-cache-dir edge-tts==7.3.1 miniaudio==1.61 pyyaml==6.0.2
WORKDIR /app
COPY server.py .
EXPOSE 8881
CMD ["python", "-u", "server.py"]
