ARG BASE_IMAGE=public.ecr.aws/docker/library/python:3.12.12-slim-bookworm@sha256:2986c55feb36e6cae00fa1fefb454283e4b33f35e75ff8bdd123b134130be301
FROM ${BASE_IMAGE} AS python-downloads
COPY docker/swarm-node/requirements.lock /opt/swarm-node/
RUN pip download --no-cache-dir --require-hashes -d /downloads/pip -r /opt/swarm-node/requirements.lock

FROM ${BASE_IMAGE} AS tool-downloads
ARG TARGETARCH
COPY docker/swarm-node/versions.lock docker/swarm-node/requirements.lock /opt/swarm-node/
COPY scripts/swarm_v2/worker_image.py /opt/swarm-node/worker_image.py
COPY scripts/packaging/herdr.json /opt/swarm-node/herdr.json
RUN mkdir -p /downloads/tools \
    && python /opt/swarm-node/worker_image.py download --architecture "$TARGETARCH" --cache /downloads/tools \
        --copies ghcr.io/the-cloud-clockwork/agentihooks-worker-base

FROM ${BASE_IMAGE} AS worker
ARG BASE_IMAGE
ARG TARGETARCH
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DISABLE_AUTOUPDATER=1
ARG HOME=/home/worker
RUN python -m compileall -q -x /site-packages/ /usr/local/lib/python3.12
WORKDIR /build
COPY docker/swarm-node/versions.lock docker/swarm-node/requirements.lock /opt/swarm-node/
COPY scripts/swarm_v2/worker_image.py /opt/swarm-node/worker_image.py
COPY scripts/packaging/herdr.json /opt/swarm-node/herdr.json
COPY docker/swarm-node/supervisor.py docker/swarm-node/health.py docker/swarm-node/entrypoint.sh docker/swarm-node/layout.json /opt/swarm-node/
COPY docker/swarm-node/ssh/ /opt/swarm-node/ssh/
RUN python /opt/swarm-node/worker_image.py validate --architecture "$TARGETARCH" --base-image "$BASE_IMAGE" \
    && python -c 'import json; from pathlib import Path; s=json.loads(Path("/opt/swarm-node/versions.lock").read_text())["debian_snapshot"]; Path("/etc/apt/sources.list").write_text(f"deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/{s} bookworm main\ndeb [check-valid-until=no] https://snapshot.debian.org/archive/debian-security/{s} bookworm-security main\n")' \
    && rm /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=5 update \
    && apt-get -o Acquire::Retries=5 install -y --no-install-recommends $(python /opt/swarm-node/worker_image.py shell-packages) \
    && rm -r /var/lib/apt/lists/* \
    && rm -f /etc/ssh/ssh_host_*
RUN --mount=type=bind,from=python-downloads,source=/downloads/pip,target=/downloads/pip \
    --mount=type=bind,from=tool-downloads,source=/downloads/tools,target=/downloads/tools \
    python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --no-index --find-links /downloads/pip --require-hashes \
        -r /opt/swarm-node/requirements.lock \
    && python /opt/swarm-node/worker_image.py install --architecture "$TARGETARCH" --cache /downloads/tools \
    && chmod -R a-w /opt/venv
COPY pyproject.toml README.md ./
COPY hooks/ hooks/
COPY scripts/ scripts/
COPY profiles/ profiles/
RUN SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AGENTIHOOKS=0.0.0 pip install --no-cache-dir --no-deps --no-build-isolation . \
    && rm -r /opt/venv/lib/python3.12/site-packages/agentihooks-0.0.0.dist-info
COPY docs/swarm-v2/schemas/ /opt/venv/lib/python3.12/site-packages/docs/swarm-v2/schemas/
COPY profiles/ /opt/agentihooks/templates/
COPY profiles/package/roles/ /opt/agentihooks/templates/
ARG SOURCE_REVISION=unknown
LABEL org.opencontainers.image.revision=$SOURCE_REVISION
RUN python /opt/swarm-node/worker_image.py manifest --architecture "$TARGETARCH" --source-revision "$SOURCE_REVISION" \
    && chmod -R a-w /opt/agentihooks/templates /opt/swarm-node \
    && find /opt/venv \! -type l -perm /222 -exec chmod a-w {} + \
    && chmod a+x /opt/swarm-node/entrypoint.sh /opt/swarm-node/ssh/start.sh \
    && groupadd --gid 10001 worker \
    && useradd --uid 10001 --gid worker --create-home --shell /bin/bash worker \
    && chown worker:worker /home/worker \
    && groupadd --gid 10002 master \
    && useradd --uid 10002 --gid master --no-create-home --home-dir /home/master --shell /bin/bash master \
    && install -d -o master -g master -m 0700 /home/master \
    && rm -r /build
USER 10001:10001
WORKDIR /home/worker
ENTRYPOINT ["/opt/swarm-node/entrypoint.sh"]
CMD ["python", "/opt/swarm-node/worker_image.py", "report"]
