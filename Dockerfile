# Shared application dependencies; only the worker adds CV and embedding runtimes.
ARG PYTHON_IMAGE=python:3.12-slim-bookworm
FROM ${PYTHON_IMAGE} AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    HF_HOME=/home/app/.cache/huggingface

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && python -m venv /opt/venv \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home app

WORKDIR /app
COPY requirements-dev.lock ./
RUN python -m pip install --no-cache-dir -r requirements-dev.lock

FROM base AS worker-dependencies
COPY requirements-worker.lock ./
RUN --mount=type=cache,id=recallcam-worker-pip,target=/root/.cache/pip \
    python -m pip download --no-deps --only-binary=:all: \
        --dest /root/.cache/pip/wheelhouse -r requirements-worker.lock \
    && python -m pip install --no-index --no-deps \
        --find-links /root/.cache/pip/wheelhouse -r requirements-worker.lock \
    && python -m pip check

FROM base AS app
COPY pyproject.toml alembic.ini README.md .env.example ./
COPY backend/ ./backend/
COPY shared/ ./shared/
COPY worker/ ./worker/
COPY configs/ ./configs/
COPY migrations/ ./migrations/
COPY tests/ ./tests/
# Shared UI sample is validated against the Python answer contract.
COPY front/src/lib/sample-investigation.json ./front/src/lib/sample-investigation.json
COPY scripts/ ./scripts/

RUN python -m pip install --no-cache-dir --no-deps -e . \
    && mkdir -p /app/data /app/streams /home/app/.cache/huggingface \
    && chown -R app:app /app /home/app/.cache

USER app
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "recallcam_backend.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM worker-dependencies AS worker
ENV YOLO_CONFIG_DIR=/home/app/.cache/ultralytics \
    YOLO_AUTOINSTALL=false \
    YOLO_OFFLINE=true
COPY --from=app --chown=app:app /app /app
RUN python -m pip install --no-cache-dir --no-deps -e . \
    && mkdir -p /app/data /app/streams /home/app/.cache/huggingface /home/app/.cache/ultralytics \
    && chown -R app:app /app /home/app/.cache
USER app
CMD ["python", "-m", "recallcam_worker", "--media"]

# Preserve the lightweight API default for a plain docker build.
FROM app AS default
