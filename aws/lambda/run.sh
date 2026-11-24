#!/bin/sh
# Startup script for the ClaimSense MCP server on AWS Lambda (ZIP package +
# AWS Lambda Web Adapter layer). Configure the function with:
#   Handler:                  run.sh
#   AWS_LAMBDA_EXEC_WRAPPER = /opt/bootstrap
# The adapter forwards each invocation as HTTP to this port (default 8080) and
# runs its readiness check (GET /; any status 100-499 is healthy).
set -eu
cd "${LAMBDA_TASK_ROOT:-$(dirname "$0")}"
exec python3 -m uvicorn mcp_server.http_app:app \
    --host 127.0.0.1 \
    --port "${AWS_LWA_PORT:-${PORT:-8080}}"
