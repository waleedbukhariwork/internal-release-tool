# Versioned artifact: build ONCE per version, deploy the same image to every silo.
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py .
ARG APP_VERSION=dev
ENV APP_VERSION=${APP_VERSION}
# Run as a non-root user (least privilege inside the container)
RUN useradd -u 10001 app
USER 10001
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
