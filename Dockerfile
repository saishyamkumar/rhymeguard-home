FROM python:3.11-slim

WORKDIR /app

COPY app ./app
COPY static ./static
COPY run.py ./run.py

ENV HOST=0.0.0.0 \
    PORT=8080 \
    RG_DB_PATH=/app/data/rhymeguard.db

VOLUME ["/app/data"]
EXPOSE 8080

CMD ["python3", "run.py"]
