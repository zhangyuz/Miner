ARG BASE_IMAGE=miner-base:latest
FROM ${BASE_IMAGE}

USER miner

COPY --chown=miner:miner release/ /miner_release/

RUN uv pip install /miner_release/Detonator /miner_release/DataMiner /miner_release/MinerMCP && \
    rm -rf /miner_release/Detonator /miner_release/DataMiner /miner_release/MinerMCP && \
    rm -rf $HOME/.cache/uv $HOME/.cache/pip

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=4).status == 200 else 1)"

# One worker: rate limits and the two-slot compute gate are per process.
CMD ["uvicorn", "minermcp:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "1", "--no-server-header"]
