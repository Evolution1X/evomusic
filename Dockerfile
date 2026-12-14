FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY backend/ /app/backend/
COPY html/ /app/html/
COPY css/ /app/css/
COPY js/ /app/js/
COPY 404.html manifest.webmanifest sw.js /app/
COPY appimages/ /app/appimages/

RUN mkdir -p /app/music /app/db /app/.evolution_avatars

EXPOSE 6769

ENV PORT=6769
ENV MUSIC_ROOT=/app/music
ENV DB_DIR=/app/db

CMD ["python3", "-m", "backend.app"]
