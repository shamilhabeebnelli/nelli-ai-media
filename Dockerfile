FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates gcc python3-dev tesseract-ocr tesseract-ocr-eng tesseract-ocr-mal fonts-noto-malayalam && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && apt-get purge -y gcc python3-dev && apt-get autoremove -y
COPY . .
ENV PORT=10000
CMD ["python", "-u", "server.py"]
