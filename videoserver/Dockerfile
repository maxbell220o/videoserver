FROM rclone/rclone:1.73.5 AS rclone

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIDEO_DIR=/media/mediaserver \
    DATA_DIR=/data \
    RCLONE_BINARY=/usr/local/bin/rclone

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --from=rclone /usr/local/bin/rclone /usr/local/bin/rclone
COPY app.py .
COPY templates ./templates
COPY static ./static

EXPOSE 5000
CMD ["python", "app.py"]
