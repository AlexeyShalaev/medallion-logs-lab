FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY lab ./lab

# Results go to /app/data; mount a host folder there to keep them.
ENTRYPOINT ["python", "-m", "lab"]
CMD ["run"]
