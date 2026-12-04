FROM python:3.12.3-slim

WORKDIR /workspace

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash \
    build-essential \
    graphviz \
    graphviz-dev \
    postgresql-client \
    git \
    curl \
    wget \
    tar \
    gzip \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt

RUN python -m pip install --upgrade pip setuptools wheel \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && pip check

# Bake the project sources into the image so a running experiment cannot be
# affected by source edits on the host. Results and frozen input bundles are
# mounted back out at run time (see docker-compose.yml). After editing sources, rebuild with
# `docker compose build`.
COPY . /workspace

RUN mkdir -p /workspace/results

CMD ["/bin/bash"]
