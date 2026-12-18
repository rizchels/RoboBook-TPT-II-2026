# Whisper lokal (faster-whisper + GPU) untuk server xiaozhi RoboBook
FROM nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pip && \
    rm -rf /var/lib/apt/lists/*
RUN pip3 install --no-cache-dir ctranslate2==4.5.0 faster-whisper==1.1.1 fastapi==0.115.6 "uvicorn[standard]==0.34.0" python-multipart==0.0.20 requests
WORKDIR /app
COPY server.py .
ENV HF_HOME=/models PYTHONUNBUFFERED=1
EXPOSE 9000
CMD ["python3", "-m", "uvicorn", "server:app", "--host", "0.0.0.0", "--port", "9000"]
