FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1
WORKDIR /srv/gearapp

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV DB_PATH=/data/gears.db \
    SEED_SAMPLE=1 \
    PORT=8000

EXPOSE 8000
VOLUME ["/data"]

CMD ["python", "run.py"]
