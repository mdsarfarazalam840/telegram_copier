FROM python:3.12-slim

WORKDIR /app
COPY . /app

RUN pip install --no-cache-dir -r service/requirements.txt

ENV PYTHONPATH=/app/appwrite/functions/webhook/src
ENV PYTHONUNBUFFERED=1

CMD ["python", "service/main.py"]
