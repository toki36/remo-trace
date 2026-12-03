# 計測専用の最小イメージ。本番の recognition/Dockerfile は変更しない。
#
# MediaPipe の Tasks バインディングは libGLESv2.so.2 を要求するため、本番
# イメージ（libgl1 と libglib2.0-0 のみ）には libgles2 / libegl1 を追加する。
# この差分は計測だけに使い、本番イメージの修正は別 issue で扱う。
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLCONFIGDIR=/tmp/matplotlib

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libglib2.0-0 libgl1 libgles2 libegl1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY recognition/pyproject.toml recognition/README.md ./
COPY recognition/src ./src
COPY recognition/models/motion_samples.json ./models/motion_samples.json
RUN pip install --no-cache-dir .

COPY recognition/scripts/download_models.py ./scripts/download_models.py
RUN python scripts/download_models.py --output-dir /app/models \
    && chmod -R a+rX /app/models

COPY scripts/measure ./scripts/measure

CMD ["python", "scripts/measure/benchmark_recognition.py", "--help"]
