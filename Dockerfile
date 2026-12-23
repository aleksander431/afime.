FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg mesa-va-drivers \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home app && install -d -m 700 -o app -g app /home/app/.afime /control && touch /control/.init

ADD https://registry.npmjs.org/hls.js/-/hls.js-1.7.3.tgz /tmp/hls.tgz
RUN mkdir /app/vendor \
    && tar -xzf /tmp/hls.tgz -C /app/vendor --strip-components=2 package/dist/hls.min.js \
    && tar -xzf /tmp/hls.tgz -C /app/vendor --strip-components=1 package/LICENSE \
    && rm /tmp/hls.tgz

COPY --chown=app:app manage.py ./
COPY --chown=app:app anime_tracker ./anime_tracker
RUN DJANGO_SECRET_KEY=collectstatic-only python manage.py collectstatic --noinput

USER app
EXPOSE 8000
CMD ["uvicorn", "anime_tracker.asgi:application", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--ws-max-size", "1024", "--no-access-log"]
