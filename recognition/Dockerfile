FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/home/app

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libglib2.0-0 libgl1 libgles2 libegl1 \
    && rm -rf /var/lib/apt/lists/*

# 実行ユーザーを非 root にする（backend / mock-ir の nonroot に合わせる）。
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --create-home --home-dir /home/app app

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY scripts ./scripts
COPY models/motion_samples.json ./models/motion_samples.json

RUN pip install --no-cache-dir .
RUN python scripts/download_models.py --output-dir /app/models
RUN chown -R app:app /app

USER app

CMD ["gesture-recognition"]
