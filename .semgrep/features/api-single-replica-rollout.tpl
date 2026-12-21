# ruleid: feature-api-single-replica-rollout
replicas: {{ $replicas }}
selector: {}

# ruleid: feature-api-single-replica-rollout
replicas: {{ $replicas }}
{{- if eq $replicas 1 }}
strategy:
  type: RollingUpdate
  rollingUpdate:
    maxSurge: {{ int .Values.api.rollout.maxSurge }}
    maxUnavailable: {{ int .Values.api.rollout.maxUnavailable }}
{{- end }}

# ruleid: feature-api-single-replica-rollout
replicas: {{ $replicas }}
strategy:
  type: RollingUpdate
  rollingUpdate:
    maxSurge: 0
    maxUnavailable: 1

# ruleid: feature-api-single-replica-rollout
replicas: {{ $replicas }}
strategy:
  type: RollingUpdate
  rollingUpdate:
    maxSurge: 1
    maxUnavailable: 0

# ruleid: feature-api-single-replica-rollout
replicas: {{ $replicas }}
strategy:
  type: RollingUpdate
  rollingUpdate:
    maxSurge: {{ int .Values.api.rollout.maxUnavailable }}
    maxUnavailable: {{ int .Values.api.rollout.maxSurge }}

# ruleid: feature-api-single-replica-rollout
replicas: {{ $replicas }}
strategy:
  type: RollingUpdate
  rollingUpdate:
    maxSurge: {{ .Values.api.rollout.maxSurge }}
    maxUnavailable: {{ .Values.api.rollout.maxUnavailable }}

# ok: feature-api-single-replica-rollout
replicas: {{ $replicas }}
strategy:
  type: RollingUpdate
  rollingUpdate:
    maxSurge: {{ int .Values.api.rollout.maxSurge }}
    maxUnavailable: {{ int .Values.api.rollout.maxUnavailable }}
selector: {}
