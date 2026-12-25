ARG PYTHON_IMAGE=python:3.12-slim-bookworm
FROM node:24-bookworm-slim AS web
WORKDIR /build
COPY web/package.json web/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY web/index.html web/tsconfig.json web/vite.config.ts ./
COPY web/src/ src/
COPY web/public/ public/
RUN npm run build

FROM ${PYTHON_IMAGE} AS runtime
ENV PYTHONPATH=/app/api \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp
WORKDIR /app
COPY api/requirements.lock /tmp/requirements.lock
RUN sed '/^pytest==/d; /^ruff==/d' /tmp/requirements.lock > /tmp/runtime.lock \
    && python -m pip install --no-cache-dir --no-compile --disable-pip-version-check -r /tmp/runtime.lock \
    && python -m pip check \
    && groupadd --gid 10001 repomind \
    && useradd --uid 10001 --gid 10001 --home-dir /tmp --no-create-home --shell /usr/sbin/nologin repomind
COPY api/repomind/*.py api/repomind/
COPY --from=web /build/dist/ web/dist/
USER 10001:10001
EXPOSE 8765
CMD ["python", "-m", "uvicorn", "repomind.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8765", "--no-access-log"]
