FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY support_router/ ./support_router/
COPY projects/ ./projects/
USER 65534:65534
EXPOSE 8002
CMD ["python", "-m", "support_router", "--host", "0.0.0.0"]
