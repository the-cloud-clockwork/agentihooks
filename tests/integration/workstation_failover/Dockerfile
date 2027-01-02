ARG SMOKE_IMAGE
FROM ${SMOKE_IMAGE}
COPY host.py services.py automation.py patience.py /opt/fixture/workstation_failover/
ENV PYTHONPATH=/opt/fixture AGENTIHOOKS_OWNED_REGISTRY_HOME=/tmp/owned-registry
