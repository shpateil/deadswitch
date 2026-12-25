FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ENV DS_NO_SCHEDULER=0 PORT=8150

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY deadswitch ./deadswitch
COPY run.py .

EXPOSE 8150
CMD ["gunicorn", "-b", "0.0.0.0:8150", "-w", "1", "--threads", "8", "deadswitch.wsgi:app"]
