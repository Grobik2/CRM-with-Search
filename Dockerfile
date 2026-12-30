FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
WORKDIR /app
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements-commercial.txt \
 && python -m playwright install --with-deps chromium \
 && apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-ukr \
 && chmod -R a+rX /opt/browsers \
 && rm -rf /var/lib/apt/lists/*
COPY . .
RUN useradd --create-home cvit \
 && mkdir -p state data prices static/kp_logos \
 && chown -R cvit:cvit state data prices static/kp_logos
USER cvit
CMD ["python","-m","uvicorn","app:app","--host","0.0.0.0","--port","8000"]
