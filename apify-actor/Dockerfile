FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ACTOR_WEB_SERVER_PORT=4321 \
    ATS_DELTA_DB=/app/data/ats_delta.sqlite3

WORKDIR /app

COPY ats_delta_engine.py server.py ./
COPY .actor ./.actor

RUN mkdir -p /app/data && chmod 777 /app/data

EXPOSE 4321

CMD ["python3", "server.py"]
