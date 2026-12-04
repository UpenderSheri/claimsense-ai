# ClaimSense AI runtime image (Step 5.8, ADR-032): the FastAPI agent runtime.
# Python pinned to the accepted evaluation environment (3.14.2).
# No secret is built in: the OpenAI key, JWT secret and demo credentials are
# supplied at run time (environment / mounted files); .dockerignore excludes
# .env, secrets/, logs/, reports/ and AWS evidence.
FROM python:3.14.2-slim

# The commit the image is built from. CI passes it from a verified clean
# checkout; the evaluation records it because the image has no git.
ARG SOURCE_COMMIT=""
LABEL org.opencontainers.image.source="https://github.com/UpenderSheri/claimsense-ai" \
      org.opencontainers.image.revision="${SOURCE_COMMIT}"
ENV CLAIMSENSE_SOURCE_COMMIT="${SOURCE_COMMIT}" \
    PYTHONUNBUFFERED=1

WORKDIR /app

# OS security updates (Step 5.8, ADR-032). The python:3.14.2-slim tag is no
# longer rebuilt upstream, so its Debian 13 packages are stale (ECR scan: 10
# critical, 55 high). Apply Debian stable/security updates at build time;
# Python 3.14.2 and the pinned Python dependencies are unchanged.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

# Application code, the instructor corpus and the retrieval index (chroma_db/,
# built from the public policy corpus by retrieval/ingest.py before the build).
COPY . .

EXPOSE 8000

CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
