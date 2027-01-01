FROM ghcr.io/the-cloud-clockwork/arc-runner:dev

COPY .github/scripts/base-only-deps.sh /opt/ci-lab/base-only-deps.sh
COPY .github/ci-tools/browser-crypto.lock .github/ci-tools/lint-tools.lock .github/ci-tools/parser.lock /opt/ci-lab/.github/ci-tools/

ADD --checksum=sha256:4c806978ffce1cec70853302a56d70ac6da4f19bae7adca4e1a8ab00633dd91d https://github.com/cli/cli/releases/download/v2.103.3/gh_2.103.3_linux_amd64.tar.gz /opt/ci-lab/gh.tar.gz

USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends bubblewrap tini \
    && SUDO_FORCE_REMOVE=yes apt-get purge -y sudo \
    && gpasswd -d runner sudo \
    && tar -xzf /opt/ci-lab/gh.tar.gz -C /usr/local/bin --strip-components=2 --no-same-owner gh_2.103.3_linux_amd64/bin/gh \
    && rm /opt/ci-lab/gh.tar.gz \
    && mkdir -p /opt/ci-lab/brain-cache \
    && chown runner:runner /opt/ci-lab/brain-cache \
    && rm -rf /etc/sudoers /etc/sudoers.d /var/lib/apt/lists/* \
    && printf '[global]\nno-index = true\nfind-links = /opt/ci-tools-wheels\n' > /etc/pip.conf \
    && install -d -o runner /opt/ci-tools-wheels

USER runner
RUN --mount=type=bind,source=.,target=/mnt/agentihooks \
    set -e; \
    cp -r /mnt/agentihooks /tmp/agentihooks; \
    mkdir /tmp/agentihooks-wheel; \
    cd /tmp/agentihooks; \
    SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AGENTIHOOKS=0.0.0 /opt/agentihooks-venv/bin/python \
      -c 'import sys; from setuptools import build_meta; build_meta.build_wheel(sys.argv[1])' /tmp/agentihooks-wheel; \
    /home/runner/.local/bin/uv pip install --no-cache --python /opt/agentihooks-venv/bin/python \
      --find-links /opt/wheelhouse --constraint .github/test-requirements.lock --excludes .github/test-excludes.txt \
      "agentihooks[dev,all] @ file://$(ls /tmp/agentihooks-wheel/agentihooks-*.whl)"; \
    /opt/agentihooks-venv/bin/uv pip install --cache-dir /opt/ci-lab/brain-cache --python /opt/agentihooks-venv/bin/python --reinstall-package agentibrain --no-deps --require-hashes -r scripts/packaging/brain.lock; \
    bash scripts/ci_lab/brain_image.sh; \
    /opt/agentihooks-venv/bin/python -m compileall -q -j 0 /opt/agentihooks-venv/lib; \
    cat .github/test-requirements.lock .github/test-excludes.txt | sha256sum | cut -d ' ' -f 1 > /opt/agentihooks-venv/lockfile.sha256; \
    /opt/agentihooks-venv/bin/python -m venv /tmp/ci-tools; \
    PIP_CONFIG_FILE=/dev/null /tmp/ci-tools/bin/python -m pip download --quiet --no-cache-dir --only-binary :all: \
      --dest /opt/ci-tools-wheels --constraint .github/ci-tools/browser-crypto.lock \
      -r .github/ci-tools/parser.lock -r .github/ci-tools/lint-tools.lock cryptography; \
    rm -rf /tmp/agentihooks /tmp/agentihooks-wheel /tmp/ci-tools

ENV PATH=/opt/agentihooks-venv/bin:$PATH
ENTRYPOINT ["/usr/bin/tini", "--", "agentihooks", "ci-lab-worker"]
