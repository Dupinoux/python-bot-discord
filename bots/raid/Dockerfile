FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATA_FILE=/data/events.json

WORKDIR /app

RUN pip install --no-cache-dir -U discord.py tzdata

COPY bots/__init__.py /app/bots/__init__.py
COPY bots/shared /app/bots/shared
COPY bots/raid/__init__.py /app/bots/raid/__init__.py
COPY bots/raid/config.py /app/bots/raid/config.py
COPY bots/raid/bot.py /app/bots/raid/bot.py

RUN useradd --create-home bot && mkdir /data && chown bot:bot /data
USER bot
VOLUME /data

CMD ["python", "-m", "bots.raid.bot"]
