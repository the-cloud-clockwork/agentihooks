{{- define "swarm.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}
{{- .Release.Name | trunc 50 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 50 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "swarm.podLabels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "swarm.labels" -}}
{{ include "swarm.podLabels" . }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "swarm.selector" -}}
app.kubernetes.io/name: {{ .root.Chart.Name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "swarm.image" -}}
{{- $tag := toString .Values.image.tag -}}
{{- $floating := regexReplaceAll "@sha256:[0-9a-f]{64}$" $tag "" -}}
{{- if or (contains "@" .Values.image.repository) (eq $floating "") (contains "@" $floating) (contains "sha256" $floating) (regexMatch "^[0-9a-f]{40}$" $floating) -}}
{{- fail "image.tag must be a floating tag such as dev, never a digest or commit hash; only the image updater appends @sha256 to it" -}}
{{- end -}}
{{- printf "%s:%s" .Values.image.repository $tag -}}
{{- end -}}

{{- define "swarm.hiveImage" -}}
{{- $dev := toString (.root.Values.workers.devImage | default "") -}}
{{- $image := .image -}}
{{- if $dev -}}
{{- if ne (toString .root.Chart.AppVersion) "dev" -}}
{{- fail "workers.devImage belongs to a dev hive chart, which carries it; a release chart runs workers.image.tag" -}}
{{- end -}}
{{- $image = merge (dict "tag" $dev) $image -}}
{{- end -}}
{{- include "swarm.image" (dict "Values" (dict "image" $image)) -}}
{{- end -}}

{{- define "swarm.ledgerUrl" -}}
{{- printf "%s://%s-ledger:%v" (ternary "https" "http" (not (empty .Values.ledger.tls.secretName))) (include "swarm.fullname" .) .Values.ledger.port -}}
{{- end -}}

{{- define "swarm.busUrl" -}}
{{- if .Values.hub.bus.url -}}
{{- .Values.hub.bus.url -}}
{{- else if .Values.nats.enabled -}}
{{- $name := default "nats" .Values.nats.nameOverride -}}
{{- $service := ternary .Release.Name (printf "%s-%s" .Release.Name $name) (contains $name .Release.Name) -}}
{{- printf "nats://%s:4222" (default $service .Values.nats.fullnameOverride | trunc 63 | trimSuffix "-") -}}
{{- end -}}
{{- end -}}

{{- define "swarm.ledgerCa" -}}
{{- with .Values.ledger.tls.secretName }}
- name: LEDGER_CA_PEM
  valueFrom:
    secretKeyRef:
      name: {{ . | quote }}
      key: ca.crt
{{- end }}
{{- end -}}

{{- define "swarm.redisEnv" -}}
{{- $roles := .Values.redis.roles | default dict -}}
{{- $named := list -}}
{{- range $role := list "ledger" "controller" "worker" }}
{{- if (get $roles $role | default dict).name }}
{{- $named = append $named $role -}}
{{- end }}
{{- end }}
{{- if and $named (ne (len $named) 3) }}
{{- fail "redis.roles sets every role or none: ledger, controller and worker each name their own Secret" }}
{{- end }}
{{- if and $named (ne (toString .role) "hive-join") }}
{{- $ref := get $roles (required "swarm.redisEnv needs a role when redis.roles is set" .role) }}
{{- if eq $ref.name .Values.redis.existingSecret.name }}
{{- fail (printf "redis.roles.%s must not name the administrator Redis Secret %s" .role $ref.name) }}
{{- end }}
- name: AGENTIHOOKS_SWARM_REDIS_URL
  valueFrom:
    secretKeyRef:
      name: {{ $ref.name }}
      key: {{ required (printf "redis.roles.%s.key names the key holding the Redis URL" .role) $ref.key }}
{{- else if .Values.redis.existingSecret.name }}
- name: AGENTIHOOKS_SWARM_REDIS_URL
  valueFrom:
    secretKeyRef:
      name: {{ .Values.redis.existingSecret.name }}
      key: {{ required "redis.existingSecret.key names the key holding the Redis URL" .Values.redis.existingSecret.key }}
{{- else if .Values.redis.url }}
{{- if contains "@" .Values.redis.url }}
{{- fail "redis.url must not carry credentials; put a credentialed URL in a Secret and set redis.existingSecret" }}
{{- end }}
- name: AGENTIHOOKS_SWARM_REDIS_URL
  value: {{ .Values.redis.url | quote }}
{{- else if .Values.redis.enabled }}
{{- fail "redis.enabled asks for a Redis the chart no longer starts; unset it to keep the keys in NATS records, or set redis.url or redis.existingSecret" }}
{{- else if not (include "swarm.store" .) }}
{{- include "swarm.recordsEnv" . }}
{{- else if ne (include "swarm.store" .) "records" }}
{{- fail "set redis.url or redis.existingSecret, or leave AGENTIHOOKS_SWARM_STORE unset to keep the keys in NATS records" }}
{{- end }}
{{- end -}}

{{- define "swarm.redisNamed" -}}
{{- $redis := .Values.redis -}}
{{- $roles := $redis.roles | default dict -}}
{{- if or $redis.url $redis.existingSecret.name ($roles.controller | default dict).name -}}
true
{{- end -}}
{{- end -}}

{{- define "swarm.onDefaultStore" -}}
{{- if not (or (include "swarm.store" .) (include "swarm.redisNamed" .)) -}}
true
{{- end -}}
{{- end -}}

{{- define "swarm.recordsEnv" -}}
{{- $old := printf "%s-redis" (include "swarm.fullname" .) -}}
{{- if lookup "apps/v1" "StatefulSet" .Release.Namespace $old }}
{{- fail (printf "this release keeps its keys in Redis: move them with python -m scripts.inbox.records_move, delete the StatefulSet %s, then upgrade" $old) }}
{{- end }}
{{- $own := splitList "," (include "swarm.ownNames" (append (.sets | default list) .Values.secretEnv)) -}}
{{- $url := (.Values.controller.env | default dict).AGENTIHOOKS_BUS_URL | default (include "swarm.busUrl" .) -}}
{{- $url = required "with no store and no Redis named the swarm keeps its keys in NATS: enable nats, or set hub.bus.url to one" $url -}}
{{- $defaults := dict "AGENTIHOOKS_SWARM_STORE" "records" "AGENTIHOOKS_SWARM_STORE_CREATE" "1" -}}
{{- $defaults = merge $defaults (dict "AGENTIHOOKS_BUS" "nats" "AGENTIHOOKS_BUS_URL" $url) -}}
{{- range $name, $value := $defaults }}
{{- if not (has $name $own) }}
- name: {{ $name }}
  value: {{ $value | quote }}
{{- end }}
{{- end }}
{{- end -}}

{{- define "swarm.ownNames" -}}
{{- $names := list -}}
{{- range . -}}
{{- if kindIs "map" . -}}
{{- $names = concat $names (keys .) -}}
{{- else -}}
{{- range . -}}
{{- $names = append $names .name -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- join "," $names -}}
{{- end -}}

{{- define "swarm.store" -}}
{{- get (.Values.controller.env | default dict) "AGENTIHOOKS_SWARM_STORE" -}}
{{- end -}}

{{- define "swarm.controllerStoreEnv" -}}
{{- with include "swarm.store" . }}
- name: AGENTIHOOKS_SWARM_STORE
  value: {{ . | quote }}
{{- range $name, $value := $.Values.controller.env }}
{{- if hasPrefix "AGENTIHOOKS_BUS" $name }}
- name: {{ $name }}
  value: {{ $value | quote }}
{{- end }}
{{- end }}
{{- range $.Values.controller.secretEnv }}
{{- if hasPrefix "AGENTIHOOKS_BUS" .name }}
{{- include "swarm.secretKeyEnv" (list .) }}
{{- end }}
{{- end }}
{{- end }}
{{- end -}}

{{- define "swarm.stateBusBuckets" -}}
{{- $cutover := .Values.stateBusCutover | default dict -}}
{{- range $name := splitList "," (.Values.hiveWriteBoth | default "") -}}
{{- if and (trim $name) (not (has (trim $name) (list "hives" "hive-credentials"))) -}}
{{- fail (printf "hiveWriteBoth cannot list %s; known: hives, hive-credentials" (trim $name)) -}}
{{- end -}}
{{- end -}}
{{- $lead := .Values.hiveWriteLead | default "" -}}
{{- if and $lead (ne $lead "nats") -}}
{{- fail (printf "hiveWriteLead cannot be %s; it is empty for Redis, or nats" $lead) -}}
{{- end -}}
{{- if $lead -}}
{{- if not (trim (.Values.hiveWriteBoth | default "")) -}}
{{- fail "hiveWriteLead needs hiveWriteBoth: with one store written there is none to follow" -}}
{{- end -}}
{{- $read := list -}}
{{- $added := ternary ($cutover.buckets | default "") "" (and (eq (toString $cutover.enabled) "true") (not .Values.hiveOnly)) -}}
{{- range $name := splitList "," (printf "%s,%s" (.Values.stateBusBuckets | default "") $added) -}}
{{- $read = append $read (trim $name) -}}
{{- end -}}
{{- range $name := splitList "," .Values.hiveWriteBoth -}}
{{- if and (trim $name) (not (has (trim $name) $read)) -}}
{{- fail (printf "hiveWriteLead nats needs the readers of %s on NATS: list it in stateBusBuckets or stateBusCutover.buckets first" (trim $name)) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- range $name := splitList "," (printf "%s,%s" (.Values.stateBusBuckets | default "") ($cutover.buckets | default "")) -}}
{{- if has (trim $name) (list "fencing" "counters") -}}
{{- fail (printf "stateBusBuckets and stateBusCutover.buckets cannot list %s; it stays on Redis" (trim $name)) -}}
{{- end -}}
{{- end -}}
{{- if and $cutover.enabled (not .Values.hiveOnly) -}}
{{- $listed := list -}}
{{- range $source := (list (.Values.stateBusBuckets | default "") ($cutover.buckets | default "")) -}}
{{- range $name := splitList "," $source -}}
{{- $name = trim $name -}}
{{- if and $name (not (has $name $listed)) -}}
{{- $listed = append $listed $name -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- join "," $listed -}}
{{- else -}}
{{- .Values.stateBusBuckets | default "" -}}
{{- end -}}
{{- end -}}

{{- define "swarm.env" -}}
{{- $role := .role -}}
{{- $sets := .sets -}}
{{- with .root -}}
- name: AGENTIHOOKS_DEPLOYMENT
  value: {{ .Values.deployment | quote }}
- name: LEDGER_URL
  value: {{ include "swarm.ledgerUrl" . | quote }}
{{ include "swarm.ledgerCa" . }}
- name: SWARM_HIVE_ID
  value: {{ .Values.hive.id | default (include "swarm.fullname" .) | quote }}
- name: AGENTIHOOKS_STATE_BUS_BUCKETS
  value: {{ include "swarm.stateBusBuckets" . | quote }}
{{- with .Values.hiveWriteBoth }}
- name: AGENTIHOOKS_HIVE_WRITE_BOTH
  value: {{ . | quote }}
{{- end }}
{{- with .Values.hiveWriteLead }}
- name: AGENTIHOOKS_HIVE_WRITE_LEAD
  value: {{ . | quote }}
{{- end }}
{{ include "swarm.redisEnv" (dict "Values" .Values "Chart" .Chart "Release" .Release "role" $role "sets" $sets) }}
{{- range .Values.secretEnv }}
- name: {{ .name }}
  valueFrom:
    secretKeyRef:
      name: {{ .secretName }}
      key: {{ .key }}
{{- end }}
{{- end }}
{{- end -}}

{{- define "swarm.secretKeyEnv" -}}
{{- range . }}
- name: {{ .name }}
  valueFrom:
    secretKeyRef:
      name: {{ .secretName }}
      key: {{ .key }}
      {{- if .optional }}
      optional: true
      {{- end }}
{{- end }}
{{- end -}}

{{- define "swarm.extraEnv" -}}
{{- range $name, $value := . }}
- name: {{ $name }}
  value: {{ $value | quote }}
{{- end }}
{{- end -}}

{{- define "swarm.envFrom" -}}
{{- with .Values.envFromSecrets }}
envFrom:
{{- range . }}
  - secretRef:
      name: {{ . }}
{{- end }}
{{- end }}
{{- end -}}

{{- define "swarm.podSecurity" -}}
automountServiceAccountToken: false
{{ include "swarm.podSecurityContext" . }}
{{- end -}}

{{- define "swarm.podSecurityContext" -}}
securityContext:
  runAsNonRoot: true
  runAsUser: 10001
  runAsGroup: 10001
  fsGroup: 10001
  seccompProfile:
    type: RuntimeDefault
{{- end -}}

{{- define "swarm.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  capabilities:
    drop: [ALL]
{{- end -}}

{{- define "swarm.healthzFor" -}}
httpGet:
  path: /healthz
  port: http
  scheme: {{ if .tls }}HTTPS{{ else }}HTTP{{ end }}
  httpHeaders:
    - name: Host
      value: {{ printf "127.0.0.1:%v" .port | quote }}
{{- end -}}

{{- define "swarm.healthz" -}}
{{- include "swarm.healthzFor" (dict "port" .Values.ledger.port "tls" (not (empty .Values.ledger.tls.secretName))) -}}
{{- end -}}

{{- define "swarm.databaseEnv" -}}
{{- $root := .root -}}
{{- $env := .env | default dict -}}
{{- $secretEnv := .secretEnv | default list -}}
{{- $skip := .skip | default false -}}
{{- if not $skip -}}
{{- $ownNames := list -}}
{{- range $secretEnv }}{{ $ownNames = append $ownNames .name }}{{ end -}}
{{- if and (not (hasKey $env "AGENTIHOOKS_SWARM_DATABASE_URL")) (not (has "AGENTIHOOKS_SWARM_DATABASE_URL" $ownNames)) -}}
{{- $ledgerEnv := $root.Values.ledger.env | default dict -}}
{{- $ledgerSecret := dict -}}
{{- range $root.Values.ledger.secretEnv }}{{ if eq .name "AGENTIHOOKS_SWARM_DATABASE_URL" }}{{ $ledgerSecret = . }}{{ end }}{{ end -}}
{{- if $ledgerSecret.name -}}
- name: AGENTIHOOKS_SWARM_DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ $ledgerSecret.secretName }}
      key: {{ $ledgerSecret.key }}
      {{- if $ledgerSecret.optional }}
      optional: true
      {{- end }}
{{- else if hasKey $ledgerEnv "AGENTIHOOKS_SWARM_DATABASE_URL" -}}
- name: AGENTIHOOKS_SWARM_DATABASE_URL
  value: {{ get $ledgerEnv "AGENTIHOOKS_SWARM_DATABASE_URL" | quote }}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "swarm.homeSource" -}}
{{- if .hostPath -}}
hostPath:{{ .hostPath.path }}
{{- else if .persistentVolumeClaim -}}
claim:{{ .persistentVolumeClaim.claimName }}
{{- else -}}
{{ toJson . }}
{{- end -}}
{{- end }}

{{- define "swarm.workerProgressDeadlineSeconds" -}}
600
{{- end }}

{{- define "swarm.hiveMembers" -}}
{{- $members := toString (ternary 1 .members (kindIs "invalid" .members)) -}}
{{- if not (has $members (list "1" "2")) -}}
{{- fail (printf "workers.members must be 1 or 2, not %s" $members) -}}
{{- end -}}
{{- $members -}}
{{- end }}

{{- define "swarm.hiveKinds" -}}
{{- if eq (include "swarm.hiveMembers" .) "1" -}}
Deployment
{{- else -}}
{{- $first := toString (.firstMember | default 0) -}}
{{- if not (has $first (list "0" "1")) -}}
{{- fail (printf "workers.firstMember must be 0 or 1, not %s" $first) -}}
{{- end -}}
{{- if not .keepDeployment -}}
StatefulSet
{{- else if eq $first "1" -}}
Deployment,StatefulSet
{{- else -}}
{{- fail "workers.keepDeployment needs workers.firstMember 1: a hive never runs three pods" -}}
{{- end -}}
{{- end -}}
{{- end }}

{{- define "swarm.cpuShare" -}}
{{- $cpu := toString .cpu -}}
{{- if not (regexMatch "^([0-9]+m|[0-9]+([.][0-9]+)?)$" $cpu) -}}
{{- fail (printf "workers.resources cpu %s must be a CPU quantity such as 4500m or 14" $cpu) -}}
{{- end -}}
{{- $milli := ternary (trimSuffix "m" $cpu | int) (round (mulf (float64 $cpu) 1000.0) 0 | int) (hasSuffix "m" $cpu) -}}
{{- $each := div $milli .share -}}
{{- if mod $each 1000 -}}
{{- printf "%dm" $each -}}
{{- else -}}
{{- div $each 1000 -}}
{{- end -}}
{{- end }}

{{- define "swarm.hivePlacement" -}}
{{- $workers := .workers -}}
{{- $selector := deepCopy ($workers.nodeSelector | default dict) -}}
{{- with toString ($workers.node | default "") -}}
{{- $selector = merge (dict "kubernetes.io/hostname" .) $selector -}}
{{- end -}}
{{- $affinity := $workers.affinity | default dict -}}
{{- if .nodeOnly -}}
{{- $affinity = pick $affinity "nodeAffinity" -}}
{{- end -}}
{{- with $selector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with $affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with $workers.tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end }}
