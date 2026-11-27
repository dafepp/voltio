FROM python:3.12-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends adb \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY server.py /app/server.py
COPY diagnostico_bateria.py /app/diagnostico_bateria.py
COPY static/ /app/static/
ENV PYTHONUNBUFFERED=1 BATTERY_HOST=127.0.0.1 BATTERY_PORT=8080 \
    BATTERY_DATA=/data BATTERY_SCRIPT=/app/diagnostico_bateria.py
EXPOSE 8080
CMD ["python3", "/app/server.py"]
