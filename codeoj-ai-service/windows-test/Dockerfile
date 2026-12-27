FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/suite TIKTOKEN_CACHE_DIR=/tokenizer
WORKDIR /suite
COPY app ./app
COPY pyproject.toml alembic.ini ./
RUN python -m pip install --no-cache-dir '.[dev]' cryptography && python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')"
COPY alembic ./alembic
COPY tests ./tests
COPY evaluation ./evaluation
COPY knowledge ./knowledge
COPY windows-test/check.py ./windows-test/
