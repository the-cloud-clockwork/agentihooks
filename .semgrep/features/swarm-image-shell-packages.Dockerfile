FROM mirror.gcr.io/library/python:3.12.12-slim-bookworm
# ruleid: feature-swarm-image-shell-packages
RUN apt-get update && apt-get install -y --no-install-recommends $(python /opt/worker_image.py shell-packages --package git)
# ruleid: feature-swarm-image-shell-packages
RUN apt-get install -y --no-install-recommends --download-only \
        $(python /opt/swarm-node/worker_image.py shell-packages --lock /opt/swarm-node/versions.lock --package openssh-server)
# ok: feature-swarm-image-shell-packages
RUN packages=$(python /opt/worker_image.py shell-packages --package git) && apt-get install -y --no-install-recommends $packages
USER 1001
