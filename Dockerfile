FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home app

COPY --chown=app:app manage.py ./
COPY --chown=app:app anime_tracker ./anime_tracker

USER app
EXPOSE 8000
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "anime_tracker.wsgi:application"]
