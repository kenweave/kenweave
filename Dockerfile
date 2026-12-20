FROM python:3.14.9-slim-trixie@sha256:35caba83af2fe6da9a5d922f9b0156f21d1246a48278c58a08bd253303ba42e8

# The release tag. Build with: docker build --build-arg VERSION=<tag> -t kenweave:<tag> .
ARG VERSION=dev
LABEL org.opencontainers.image.title="kenweave" org.opencontainers.image.version="${VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# Install the pinned packages first, so that Docker caches this layer.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY migrations ./migrations
# The wheel ships the guides of the help pages as kenweave/guides (the force-include
# in pyproject.toml), so the build needs them. Without them `pip install .` stops
# (the build of v0.51.0 on 2026-12-18).
COPY docs/guides ./docs/guides
COPY pyproject.toml .
COPY README.md .
COPY LICENSE .
# Install the package without its dependencies (they are in requirements.txt). The
# install makes the console script `kenweave`.
RUN pip install --no-cache-dir --no-deps .
# COPY keeps the file modes of the checkout. A checkout made with umask 077 has dirs
# with mode 700 and files with mode 600, and then the user below cannot read the code
# (this stopped the server on a Linux server on 2026-11-17). So set read access here.
RUN chmod -R a+rX /app/src /app/migrations
ENV KENWEAVE_MIGRATIONS_DIR=/app/migrations

# The process does not need root. It only reads the code and talks to Postgres.
RUN useradd --system --uid 10001 --no-create-home people
USER people

# 8000 is the MCP server. 8090 is the web app (start it with `--transport ui`).
EXPOSE 8000 8090
CMD ["kenweave", "--transport", "http"]
