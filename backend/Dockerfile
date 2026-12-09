# Backend image, three stages; the last one is the default target.
#
#   builder  runtime dependencies from requirements.lock, hashes required
#   test     runtime + dev dependencies + tests/: primer.yaml test.target
#   runtime  what runs on a box: no tests, no dev tools, no documents
#
# PRIMER_RELEASE and PRIMER_COMMIT are build arguments the machine passes to
# every build (contract 3 rule 19); /health and every log line carry them.
# A build without either stops at the first RUN of `base` with its name.

FROM python:3.12-slim@sha256:a0f57064cbdcd6285fa45f51237ab0b35ea8ebaed06a1f5973e89e19dfb86704 AS builder
WORKDIR /build
COPY requirements.lock ./
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir --require-hashes -r requirements.lock

FROM python:3.12-slim@sha256:a0f57064cbdcd6285fa45f51237ab0b35ea8ebaed06a1f5973e89e19dfb86704 AS base
ARG PRIMER_RELEASE
ARG PRIMER_COMMIT
RUN : "${PRIMER_RELEASE:?PRIMER_RELEASE build argument is not set}" \
 && : "${PRIMER_COMMIT:?PRIMER_COMMIT build argument is not set}"
RUN groupadd --gid 1000 velpay && useradd --uid 1000 --gid velpay --shell /bin/sh velpay
WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY alembic.ini logging.json ./
COPY migrations/ ./migrations/
# primer_report/ -- a copy of primer-blank@754f856:backend/primer_report,
# byte for byte (par0 12); a change of it goes to Primer, not here.
COPY primer_report/ ./primer_report/
COPY app/ ./app/
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH="/app" \
    PYTHONDONTWRITEBYTECODE=1 \
    PRIMER_RELEASE="${PRIMER_RELEASE}" \
    PRIMER_COMMIT="${PRIMER_COMMIT}"

FROM base AS test
COPY requirements-dev.lock pyproject.toml ./
RUN pip install --no-cache-dir --require-hashes -r requirements-dev.lock
COPY tests/ ./tests/
USER velpay

FROM base AS runtime
USER velpay
EXPOSE 8000
# One process, said, not left to uvicorn's default: --workers would otherwise
# come from WEB_CONCURRENCY. The state of the agents' connections lives in this
# process's memory (app/agents/boundary.py); two processes would see two.
# No headers of a proxy, said too: uvicorn's default is on, trusting the
# addresses of FORWARDED_ALLOW_IPS. velpay reads no client address and no
# scheme of a request; the wall of the feed reads X-Real-IP and
# X-Forwarded-For raw, itself (app/feed.py, DM-270; DM-277).
CMD ["uvicorn", "--factory", "app.main:create_app", \
     "--host", "0.0.0.0", "--port", "8000", "--workers", "1", \
     "--log-config", "logging.json", "--no-proxy-headers"]
