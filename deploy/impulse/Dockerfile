FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN pip install --no-cache-dir websockets==16.0 && useradd --system --uid 10001 --create-home monitor
WORKDIR /app
COPY scripts/impulse_alerts.py /app/impulse_alerts.py
RUN mkdir /data && chown monitor:monitor /data
USER monitor
VOLUME ["/data"]
CMD ["python", "/app/impulse_alerts.py", "--journal", "/data/impulse-events.jsonl"]
