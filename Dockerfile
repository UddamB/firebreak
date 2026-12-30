FROM python:3.12-slim
RUN pip install --no-cache-dir uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy FIREBREAK_DATA_DIR=/data

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --all-extras --no-install-project
COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --all-extras --no-editable

RUN useradd --create-home app && mkdir /data && chown app /data
USER app
VOLUME /data
EXPOSE 8000
CMD [".venv/bin/firebreak", "serve", "--host", "0.0.0.0"]
