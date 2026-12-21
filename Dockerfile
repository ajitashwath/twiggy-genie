FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.18 /uv /usr/local/bin/uv
WORKDIR /app
ENV PYTHONUNBUFFERED=1 TWIGGY_DB=/data/twiggy.db PORT=8000
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project && mkdir -p /data
COPY agent.py gemini.py commerce.py main.py ./
COPY twiggy_genie_v1/*.json ./twiggy_genie_v1/
COPY web ./web
EXPOSE 8000
CMD ["sh","-c","exec .venv/bin/uvicorn main:app --host 0.0.0.0 --port \"$PORT\""]
