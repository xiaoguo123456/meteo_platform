FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends libeccodes0 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
ARG QC_METEO_VERSION=
RUN if [ -n "$QC_METEO_VERSION" ]; then pip install --no-cache-dir --upgrade "qc-meteo==${QC_METEO_VERSION}"; fi
COPY app ./app
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=172.16.0.0/12,127.0.0.1", "--timeout-graceful-shutdown", "15"]
