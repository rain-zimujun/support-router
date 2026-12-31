FROM python:3.12-slim AS gateway-base
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt ./
COPY integrations/hivemall/requirements-gateway.txt integrations/hivemall/
RUN pip install --no-cache-dir -r integrations/hivemall/requirements-gateway.txt
COPY integrations/__init__.py integrations/
COPY integrations/hivemall/__init__.py integrations/hivemall/support_gateway.py integrations/hivemall/
COPY integrations/hivemall/voice_protocol.py integrations/hivemall/

FROM gateway-base AS agent
ENV AGENT_REQUIRE_KEY=1
COPY support_router/ support_router/
COPY integrations/hivemall/requirements.txt integrations/hivemall/
COPY integrations/hivemall/faq_selection.py integrations/hivemall/
RUN pip install --no-cache-dir -r integrations/hivemall/requirements.txt
COPY integrations/hivemall/agent/ integrations/hivemall/agent/
COPY integrations/hivemall/tools/ integrations/hivemall/tools/
COPY integrations/hivemall/rag/ integrations/hivemall/rag/
COPY integrations/hivemall/main.py integrations/hivemall/
COPY projects/hivemall.json projects/
USER 65534:65534
EXPOSE 8001
CMD ["python", "-m", "uvicorn", "integrations.hivemall.main:app", "--host", "0.0.0.0", "--port", "8001", "--no-access-log"]

FROM gateway-base AS voice
COPY support_voice/requirements.txt support_voice/
RUN pip install --no-cache-dir -r support_voice/requirements.txt
COPY support_voice/ support_voice/
COPY support_router/ support_router/
COPY projects/hivemall.json projects/
COPY integrations/hivemall/voice.py integrations/hivemall/voice_admin.py integrations/hivemall/voice_client.py integrations/hivemall/faq_selection.py integrations/hivemall/
RUN mkdir -p /app/private && chown 65534:65534 /app/private && chmod 700 /app/private
USER 65534:65534
EXPOSE 8004
CMD ["python", "-m", "uvicorn", "integrations.hivemall.voice:app", "--host", "0.0.0.0", "--port", "8004", "--no-access-log"]

FROM gateway-base AS gateway
USER 65534:65534
EXPOSE 8003
CMD ["python", "-m", "uvicorn", "integrations.hivemall.support_gateway:app", "--host", "0.0.0.0", "--port", "8003", "--no-access-log"]
