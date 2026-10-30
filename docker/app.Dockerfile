# Веб-приложение и бот. Образ Playwright уже содержит Chromium и его зависимости;
# версия образа совпадает с версией пакета playwright в requirements.txt.
FROM mcr.microsoft.com/playwright/python:v1.64.0-noble
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=pwuser:pwuser meetbot ./meetbot
COPY --chown=pwuser:pwuser tools ./tools
RUN mkdir -p /data /backups && chown pwuser:pwuser /data /backups
USER pwuser
ENV VM_HOST=0.0.0.0 VM_PORT=8700 VM_DATA_DIR=/data VM_MODELS_DIR=/models PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
EXPOSE 8700
CMD ["python", "-m", "meetbot.server"]
