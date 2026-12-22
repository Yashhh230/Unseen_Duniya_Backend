FROM python:3.14-slim

# Debian's FFmpeg has libass; fonts-noto-core has the Devanagari glyphs for Hindi captions.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-noto-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY assets assets

# STORAGE_DIR must sit on a Railway volume mounted at /data, or files vanish on redeploy.
ENV STORAGE_DIR=/data/storage \
    FFMPEG_PATH=/usr/bin/ffmpeg \
    CAPTION_FONT_FILE=/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf \
    CAPTION_FONT_NAME="Noto Sans Devanagari" \
    PRESENTER_IMAGE=/app/assets/presenter.jpg

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers"]
