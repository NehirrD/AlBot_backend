# One image for both the API (backend) and the agent_worker service.
# The default command starts the API; docker-compose.yml overrides it per service.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    # Install straight into the image's Python; a venv inside a container adds nothing.
    POETRY_VIRTUALENVS_CREATE=false \
    POETRY_NO_INTERACTION=1

WORKDIR /app

RUN pip install --no-cache-dir "poetry==2.5.2"

# Dependencies first, so this layer is cached until pyproject.toml / poetry.lock change.
# --no-root: the code is not installed as a package; it runs from /app/src (PYTHONPATH).
COPY pyproject.toml poetry.lock ./
RUN poetry install --only main --no-root && rm -rf /root/.cache

COPY alembic.ini ./
COPY migrations ./migrations
COPY src ./src

EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
