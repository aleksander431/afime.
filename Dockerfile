FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home app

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
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--threads", "6", "anime_tracker.wsgi:application"]
