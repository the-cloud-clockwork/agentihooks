ARG HIVE_IMAGE
FROM ${HIVE_IMAGE} AS hive
USER 0
RUN rm -f /usr/local/bin/claude \
    && git init --quiet --initial-branch dev /tmp/scratch \
    && git -C /tmp/scratch -c user.name=cycle -c user.email=cycle@example.com commit --quiet --allow-empty --message scratch \
    && git clone --quiet --bare /tmp/scratch /srv/scratch.git \
    && chown -R 10001:10001 /srv/scratch.git
COPY --chmod=0755 claude /usr/local/bin/claude
COPY --chmod=0755 gh-signed-in /usr/local/bin/gh
USER 10001:10001

FROM ${HIVE_IMAGE} AS workstation
USER 0
COPY --chmod=0755 gh /usr/local/bin/gh
COPY hive-template.yaml /srv/hive-template.yaml
USER 10001:10001
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["sleep", "infinity"]
