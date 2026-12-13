# miner-intel: native linux/arm64 (not the amd64 miner-base: local embedding models run several
# times slower under emulation on the M-series host). Build context is the repository root;
# Dockerfile.dockerignore next to this file limits it to the files used below.
FROM ghcr.io/astral-sh/uv:0.12.12 AS uv

# Pinned third-party requirements of detonator + minerworkers + intel, exported from uv.lock.
# The main stage copies only the resulting file, so its dependency layer is rebuilt only when
# the locked versions change, not on every source edit.
FROM python:3.12-slim-bookworm AS lock
COPY --from=uv /uv /usr/local/bin/
COPY . /ws
RUN cd /ws && uv export --frozen --package intel --no-emit-workspace --no-dev --no-hashes \
        --output-file /requirements.txt

FROM python:3.12-slim-bookworm

ENV AM_I_IN_DOCKER_CONTAINER=Yes \
    DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    TZ=America/Toronto

RUN apt-get update && \
    apt-get install -y --no-install-recommends ca-certificates tzdata netcat-openbsd procps && \
    rm -rf /var/lib/apt/lists/* && apt-get clean && \
    ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

COPY --from=uv /uv /uvx /usr/local/bin/

RUN useradd miner -s /bin/bash -m
USER miner
ENV HOME=/home/miner
WORKDIR /home/miner

RUN python3 -m venv /home/miner/venv
ENV VIRTUAL_ENV=/home/miner/venv \
    PATH=/home/miner/venv/bin:$PATH \
    FASTEMBED_CACHE_PATH=/home/miner/models/fastembed \
    HF_HOME=/home/miner/models/hf

# Created here so the named volumes mounted on them start owned by miner. Nothing heavy is
# downloaded at build: embedding models land in /home/miner/models (volume) on first use.
RUN mkdir -p /home/miner/intel /home/miner/models /home/miner/src

COPY --from=lock /requirements.txt /home/miner/requirements.txt
RUN uv pip install --no-cache -r /home/miner/requirements.txt

COPY --chown=miner:miner Detonator /home/miner/src/Detonator
COPY --chown=miner:miner MinerWorkers /home/miner/src/MinerWorkers
COPY --chown=miner:miner Intel /home/miner/src/Intel
RUN uv pip install --no-cache --no-deps \
        /home/miner/src/Detonator /home/miner/src/MinerWorkers /home/miner/src/Intel && \
    rm -rf /home/miner/src $HOME/.cache/uv $HOME/.cache/pip

COPY --chown=miner:miner --chmod=755 Deploy/intel/docker_entry.sh /home/miner/docker_entry.sh

ENTRYPOINT ["/home/miner/docker_entry.sh"]
