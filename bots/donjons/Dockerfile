FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATA_FILE=/data/events.json

WORKDIR /app

RUN pip install --no-cache-dir -U discord.py tzdata

COPY bots/__init__.py /app/bots/__init__.py
COPY bots/shared /app/bots/shared
COPY bots/donjons/__init__.py /app/bots/donjons/__init__.py
COPY bots/donjons/bot.py /app/bots/donjons/bot.py

# Utilisateur non-root + dossier de données persistant
RUN useradd --create-home bot && mkdir /data && chown bot:bot /data
USER bot
VOLUME /data

CMD ["python", "-m", "bots.donjons.bot"]
