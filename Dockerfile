# Orchestrator, MCP server, tracing and evals in a container.
# Unity itself runs on the host (the editor needs a GPU and a license), so inside
# the container the default backend is the offline fake one (TD_BACKEND=fake).
FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY tdagents ./tdagents
COPY evals ./evals
COPY tests ./tests
RUN pip install --no-cache-dir ".[dev]"
ENV TD_BACKEND=fake PYTHONUNBUFFERED=1
# default: run the test suite; override to run the MCP server or an eval:
#   docker run -i tdagents python -m tdagents.mcp_server
CMD ["python", "-m", "pytest", "-q"]
