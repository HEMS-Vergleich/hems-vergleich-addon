ARG BUILD_FROM=ghcr.io/home-assistant/base:latest
FROM $BUILD_FROM

RUN apk add --no-cache python3 py3-flask py3-requests py3-numpy py3-scipy tzdata

COPY app /app
WORKDIR /app

CMD ["python3", "/app/main.py"]
