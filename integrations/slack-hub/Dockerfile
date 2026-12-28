FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin hub

WORKDIR /app
COPY sdk/python /tmp/sdk-python
COPY integrations/slack-hub/pyproject.toml /app/integrations/slack-hub/pyproject.toml
COPY integrations/slack-hub/LICENSE /app/integrations/slack-hub/LICENSE
COPY integrations/slack-hub/bench_baseline.json /app/integrations/slack-hub/bench_baseline.json
COPY integrations/slack-hub/README.md /app/integrations/slack-hub/README.md
COPY integrations/slack-hub/alembic.ini /app/integrations/slack-hub/alembic.ini
COPY integrations/slack-hub/src /app/integrations/slack-hub/src
COPY integrations/slack-hub/migrations /app/integrations/slack-hub/migrations

RUN pip install --no-cache-dir /tmp/sdk-python /app/integrations/slack-hub \
    && rm -rf /tmp/sdk-python

WORKDIR /app/integrations/slack-hub
ENV ALEMBIC_CONFIG=/app/integrations/slack-hub/alembic.ini
USER hub

EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn slack_hub.app:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --workers ${WEB_CONCURRENCY:-2}"]
