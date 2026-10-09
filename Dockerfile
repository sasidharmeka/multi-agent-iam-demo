FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN PYTHONTZPATH="" python -c "from zoneinfo import ZoneInfo; [ZoneInfo(z) for z in ('Asia/Kolkata', 'Asia/Calcutta', 'UTC', 'America/New_York')]"

COPY . .

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT}"]

