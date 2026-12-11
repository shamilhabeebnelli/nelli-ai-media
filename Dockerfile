FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg aria2 ca-certificates gcc python3-dev tesseract-ocr tesseract-ocr-eng tesseract-ocr-mal && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /app/fonts && python -c "import urllib.request;urllib.request.urlretrieve('https://raw.githubusercontent.com/googlefonts/noto-fonts/main/hinted/ttf/NotoSansMalayalam/NotoSansMalayalam-Regular.ttf','/app/fonts/NotoSansMalayalam-Regular.ttf')"
WORKDIR /app
COPY requirements.txt .
COPY pygram ./pygram
RUN pip install --no-cache-dir -r requirements.txt && apt-get purge -y gcc python3-dev && apt-get autoremove -y
COPY . .
ENV PORT=10000
CMD ["python", "-u", "server.py"]
