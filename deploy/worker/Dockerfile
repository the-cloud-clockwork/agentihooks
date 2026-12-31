ARG WORKER_IMAGE=ghcr.io/the-cloud-clockwork/agentihooks-worker:dev
ARG AGENTIHOOKS_SOURCE=git
FROM mirror.gcr.io/library/node:22.20.0-bookworm-slim AS node
FROM ghcr.io/astral-sh/uv:0.10.9 AS uv
FROM mirror.gcr.io/library/python:3.12-slim-bookworm AS build-env
COPY pyproject.toml /build-env/
RUN python -c "import tomllib; print(*tomllib.load(open('/build-env/pyproject.toml', 'rb'))['build-system']['requires'], sep='\\n')" > /build-env/requires.txt \
    && python -c "import tomllib; dev = tomllib.load(open('/build-env/pyproject.toml', 'rb'))['project']['optional-dependencies']['dev']; print(*[r for r in dev if r.startswith('ruff==')])" > /build-env/tools.txt \
    && pip install --no-cache-dir -r /build-env/requires.txt \
    && python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r /build-env/tools.txt

FROM build-env AS source-git
ARG AGENTIHOOKS_REF=dev
ADD https://github.com/the-cloud-clockwork/agentihooks.git#${AGENTIHOOKS_REF} /build

FROM build-env AS source-local
COPY pyproject.toml README.md /build/
COPY hooks /build/hooks
COPY scripts /build/scripts
COPY profiles /build/profiles

FROM source-${AGENTIHOOKS_SOURCE} AS wheel
ARG AGENTIHOOKS_VERSION=0.0.0
WORKDIR /build
RUN python -c "import tomllib; print(*tomllib.load(open('pyproject.toml', 'rb'))['build-system']['requires'], sep='\\n')" > /build-env/source-requires.txt \
    && pip install --no-cache-dir -r /build-env/source-requires.txt \
    && SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AGENTIHOOKS="$AGENTIHOOKS_VERSION" pip wheel --no-deps --no-build-isolation --wheel-dir /wheels . \
    && pip wheel --no-cache-dir --no-deps --require-hashes --wheel-dir /wheels -r scripts/packaging/brain.lock \
    && python -c "import tomllib; dev = tomllib.load(open('pyproject.toml', 'rb'))['project']['optional-dependencies']['dev']; print(*[r for r in dev if r.startswith('ruff==')])" > /wheels/tools.txt

FROM mirror.gcr.io/library/python:3.12-slim-bookworm AS gh
ADD --checksum=sha256:4c806978ffce1cec70853302a56d70ac6da4f19bae7adca4e1a8ab00633dd91d https://github.com/cli/cli/releases/download/v2.103.3/gh_2.103.3_linux_amd64.tar.gz /gh.tar.gz
RUN tar -xzf /gh.tar.gz -C /usr/bin --strip-components=2 --no-same-owner gh_2.103.3_linux_amd64/bin/gh \
    && /usr/bin/gh api --help | grep -q -- --allow-escape-sequences

FROM mirror.gcr.io/library/python:3.12-slim-bookworm AS gws
ADD --checksum=sha256:4db473dde4b1ab872e4ff35d769b0d4af1f1a6441a605e79d5cf8ada9c87e920 https://github.com/googleworkspace/cli/releases/download/v0.22.5/google-workspace-cli-x86_64-unknown-linux-musl.tar.gz /gws.tar.gz
RUN tar -xzf /gws.tar.gz -C /usr/local/bin ./gws

FROM mirror.gcr.io/library/python:3.12-slim-bookworm AS browser-libs
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN dpkg-query -W -f='${Package}\n' | sort > /base-packages \
    && apt-get update \
    && apt-get install -y --no-install-recommends libasound2 libatk-bridge2.0-0 libatk1.0-0 libatspi2.0-0 libcairo2 libcups2 \
        libdbus-1-3 libdrm2 libgbm1 libglib2.0-0 libnspr4 libnss3 libpango-1.0-0 libx11-6 libxcb1 libxcomposite1 \
        libxdamage1 libxext6 libxfixes3 libxkbcommon0 libxrandr2 fonts-liberation \
    && mkdir /browser-libs \
    && dpkg-query -W -f='${Package}\n' | sort | comm -13 /base-packages - | xargs dpkg -L \
        | while read -r path; do if [ ! -d "$path" ] && { [ -f "$path" ] || [ -L "$path" ]; }; then \
            printf '%s/%s\n' "$(readlink -f "$(dirname "$path")")" "$(basename "$path")"; fi; done \
        | sort -u | tar -cf - --no-recursion -T - | tar -xf - -C /browser-libs

FROM build-env AS overlay
COPY --from=wheel /wheels /wheels
WORKDIR /opt/venv
RUN bin/pip install --no-cache-dir --no-deps /wheels/*.whl -r /wheels/tools.txt \
    && rm -rf bin/python* bin/pip* bin/activate* bin/Activate.ps1 pyvenv.cfg include lib64 lib/python3.12/site-packages/pip lib/python3.12/site-packages/pip-*.dist-info \
    && helper=lib/python3.12/site-packages/profiles/package/skills/worktree/scripts/wt.sh \
    && chmod 0755 "$helper" \
    && mkdir /links \
    && ln -s "/opt/venv/$helper" /links/wt.sh \
    && ln -s ../lib/node_modules/npm/bin/npm-cli.js /links/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /links/npx
ARG AGENTIHOOKS_REF=dev
RUN cd lib/python3.12/site-packages/agentihooks-*.dist-info && echo "$AGENTIHOOKS_REF" > commit

FROM ${WORKER_IMAGE}
COPY --link=true --from=browser-libs /browser-libs/ /
COPY --link=true --from=node /usr/local/bin/node /usr/local/bin/node
COPY --link=true --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
COPY --link=true --from=uv /uv /uvx /usr/local/bin/
COPY --link=true --from=gh /usr/bin/gh /usr/bin/gh
COPY --link=true --chown=0:0 --chmod=0711 --from=gws /usr/local/bin/gws /usr/local/libexec/gws
COPY --link=true --from=overlay /links/ /usr/local/bin/
COPY --link=true --from=overlay /opt/venv/ /opt/venv/
ENV NPM_CONFIG_PREFIX=/home/worker/.local \
    GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND=file \
    PATH=/opt/venv/bin:/home/worker/.local/bin:$PATH
COPY --link=true --chmod=0755 deploy/worker/start.sh /opt/worker-hive/start.sh
COPY --link=true --chmod=0755 deploy/worker/gh /usr/local/bin/gh
COPY --link=true --chmod=0755 deploy/worker/gws /usr/local/bin/gws
USER 10001:10001
ENTRYPOINT ["/usr/bin/tini", "--", "/opt/worker-hive/start.sh"]
CMD []
