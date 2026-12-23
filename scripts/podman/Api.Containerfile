FROM docker.io/library/python:3.14-slim-bookworm AS api
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PYTHON_DOWNLOADS=never
RUN pip install -q --no-cache-dir --root-user-action=ignore uv==0.13.12
WORKDIR /app/backend
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-cache
COPY . .
CMD ["sh", "-c", "uv run --no-sync python -m app.db.migrate && exec uv run --no-sync python -m uvicorn app.main:app --host 0.0.0.0 --port 8000"]

# Development only: answers come from a model server on this computer.
FROM api AS local-model
RUN uv pip install -q --no-cache langchain-openai==1.8.0
COPY --from=scripts local_model.py /app/dev/local_model.py
CMD ["sh", "-c", "uv run --no-sync python -m app.db.migrate && PYTHONPATH=/app/backend exec uv run --no-sync python /app/dev/local_model.py"]
