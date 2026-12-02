# Docker-образ модуля «Конструктор отчётов» для ReportPalette.
#
# Сборка локально (из корня репозитория):
#   docker build -t constructor:dev .
# Обычно образ собирается GitHub Actions при пуше тега v* (см. .github/workflows/release.yml).

FROM python:3.12-slim

ARG MODULE_VERSION=dev
ENV MODULE_VERSION=$MODULE_VERSION \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Сначала зависимости — для кэширования слоёв
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Код модуля
COPY constructor ./constructor
COPY service ./service
COPY web ./web
COPY module.json .

EXPOSE 8200

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8200/health')" || exit 1

CMD ["uvicorn", "service.api:app", "--host", "0.0.0.0", "--port", "8200"]
