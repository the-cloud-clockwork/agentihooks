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

{{- define "swarm.refuseRedis" -}}
{{- $redis := .Values.redis | default dict -}}
{{- $join := .Values.hive.join -}}
{{- $values := toJson .Values -}}
{{- $named := list -}}
{{- if eq (toString $redis.enabled) "true" }}{{ $named = append $named "redis.enabled" }}{{ end -}}
{{- if $redis.url }}{{ $named = append $named "redis.url" }}{{ end -}}
{{- if ($redis.existingSecret | default dict).name }}{{ $named = append $named "redis.existingSecret" }}{{ end -}}
{{- range $redis.roles }}{{ if (. | default dict).name }}{{ $named = append $named "redis.roles" }}{{ end }}{{ end -}}
{{- if $join.memberRedisUrl }}{{ $named = append $named "hive.join.memberRedisUrl" }}{{ end -}}
{{- if ($join.redisSecret | default dict).name }}{{ $named = append $named "hive.join.redisSecret" }}{{ end -}}
{{- if eq (toString (.Values.stateBusCutover | default dict).enabled) "true" }}{{ $named = append $named "stateBusCutover.enabled" }}{{ end -}}
{{- range regexFindAll "\"(AGENTIHOOKS_(SWARM|HIVE)_)?REDIS_URL\"" $values -1 }}{{ $named = append $named (trimAll "\"" .) }}{{ end -}}
{{- range regexFindAll "\"AGENTIHOOKS_SWARM_STORE\":\"[^\"]+\"" $values -1 -}}
{{- if not (hasSuffix ":\"records\"" .) }}{{ $named = append $named "AGENTIHOOKS_SWARM_STORE" }}{{ end -}}
{{- end -}}
{{- with $named | uniq -}}
{{- fail (printf "%s names a Redis, and the chart keeps the swarm's keys in NATS records only: move the keys with release 2.17.1581, the last one that carries python -m scripts.inbox.records_move, as docs/getting-started/kubernetes-quick-start.md says, then take the setting out of the values" (join ", " .)) -}}
{{- end -}}
{{- end -}}

{{- define "swarm.onDefaultStore" -}}
{{- if not (include "swarm.store" .) -}}
true
{{- end -}}
{{- end -}}

{{- define "swarm.oldVolumeClaim" -}}
{{- if and .Values.controller.oldVolumeCheck (not .Values.hiveOnly) (include "swarm.onDefaultStore" .) -}}
{{- printf "data-%s-redis-0" (include "swarm.fullname" .) -}}
{{- end -}}
{{- end -}}

{{- define "swarm.storeEnv" -}}
{{- $values := .root.Values -}}
{{- $named := include "swarm.store" .root -}}
{{- $old := printf "%s-redis" (include "swarm.fullname" .root) -}}
{{- if and (not $named) (lookup "apps/v1" "StatefulSet" .root.Release.Namespace $old) }}
{{- fail (printf "this release keeps its keys in Redis: move them with release 2.17.1581, the last one that carries python -m scripts.inbox.records_move, as docs/getting-started/kubernetes-quick-start.md says, delete the StatefulSet %s, then upgrade" $old) }}
{{- end }}
{{- if or (contains "@" (toString $values.hub.bus.url)) (regexMatch "\"AGENTIHOOKS_BUS_(URL\":\"[^\"]*@|CREDENTIALS\":\"-----BEGIN )" (toJson $values)) }}
{{- fail "a NATS login typed into the values would stand in every pod: keep it in a Secret and name that in controller.secretEnv, as AGENTIHOOKS_BUS_URL or AGENTIHOOKS_BUS_CREDENTIALS" }}
{{- end }}
{{- $plain := .plain -}}
{{- $address := "AGENTIHOOKS_BUS_URL" -}}
{{- $login := "AGENTIHOOKS_BUS_CREDENTIALS" -}}
{{- $env := $values.controller.env | default dict -}}
{{- $rows := dict -}}
{{- if and .opens (not $named) }}{{ $_ := set $rows "AGENTIHOOKS_SWARM_STORE_CREATE" "1" }}{{ end -}}
{{- if or (not $named) (not $values.envFromSecrets) -}}
{{- $_ := set $rows "AGENTIHOOKS_BUS" "nats" -}}
{{- with include "swarm.busUrl" .root }}{{ $_ := set $rows $address . }}{{ end -}}
{{- end -}}
{{- $held := dict -}}
{{- range concat ($values.secretEnv | default list) ($values.controller.secretEnv | default list) -}}
{{- if and (hasPrefix "AGENTIHOOKS_BUS" .name) (not (hasKey $env .name)) -}}
{{- $_ := set $held .name . -}}
{{- $_ := unset $rows .name -}}
{{- end -}}
{{- end -}}
{{- range $name, $value := $env -}}
{{- if or (eq $name $address) (and (hasPrefix "AGENTIHOOKS_BUS" $name) (not $plain)) }}{{ $_ := set $rows $name $value }}{{ end -}}
{{- end -}}
{{- $sets := .sets | default list -}}
{{- $own := splitList "," (include "swarm.ownNames" $sets) -}}
{{- if has $address $own -}}
{{- $mine := "" -}}
{{- range $sets }}{{ if kindIs "map" . }}{{ $mine = get . $address | default $mine }}{{ end }}{{ end -}}
{{- if or (not $mine) (ne (toString $mine) (toString (get $rows $address))) -}}
{{- $_ := unset $rows $login -}}
{{- $_ := unset $held $login -}}
{{- end -}}
{{- end -}}
{{- if not .bare }}{{ $own = concat $own (splitList "," (include "swarm.ownNames" (list $values.secretEnv))) }}{{ end -}}
{{- if not (or $named (hasKey $rows $address) (hasKey $held $address) (has $address $own)) }}
{{- fail "with no store named the swarm keeps its keys in NATS: enable nats, or set hub.bus.url to one" }}
{{- end }}
{{- if not (and $plain $named) }}
{{- if not (has "AGENTIHOOKS_SWARM_STORE" $own) }}
- name: AGENTIHOOKS_SWARM_STORE
  value: {{ $named | default "records" | quote }}
{{- end }}
{{- range $name, $value := $rows }}
{{- if not (has $name $own) }}
- name: {{ $name }}
  value: {{ $value | quote }}
{{- end }}
{{- end }}
{{- range $name, $entry := $held }}
{{- if not (or $plain (has $name $own)) }}
{{- include "swarm.secretKeyEnv" (list $entry) }}
{{- end }}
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

{{- define "swarm.stateBusBuckets" -}}
{{- range $name := splitList "," (.Values.hiveWriteBoth | default "") -}}
{{- if and (trim $name) (not (has (trim $name) (list "hives" "hive-credentials"))) -}}
{{- fail (printf "hiveWriteBoth cannot list %s; known: hives, hive-credentials" (trim $name)) -}}
{{- end -}}
{{- end -}}
{{- $lead := .Values.hiveWriteLead | default "" -}}
{{- if and $lead (ne $lead "nats") -}}
{{- fail (printf "hiveWriteLead cannot be %s; it is empty for the swarm's own store, or nats" $lead) -}}
{{- end -}}
{{- if $lead -}}
{{- if not (trim (.Values.hiveWriteBoth | default "")) -}}
{{- fail "hiveWriteLead needs hiveWriteBoth: with one store written there is none to follow" -}}
{{- end -}}
{{- $read := list -}}
{{- range $name := splitList "," (.Values.stateBusBuckets | default "") -}}
{{- $read = append $read (trim $name) -}}
{{- end -}}
{{- range $name := splitList "," .Values.hiveWriteBoth -}}
{{- if and (trim $name) (not (has (trim $name) $read)) -}}
{{- fail (printf "hiveWriteLead nats needs the readers of %s on NATS: list it in stateBusBuckets first" (trim $name)) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- range $name := splitList "," (.Values.stateBusBuckets | default "") -}}
{{- if has (trim $name) (list "fencing" "counters") -}}
{{- fail (printf "stateBusBuckets cannot list %s; it stays in the swarm's own store" (trim $name)) -}}
{{- end -}}
{{- end -}}
{{- .Values.stateBusBuckets | default "" -}}
{{- end -}}

{{- define "swarm.env" -}}
{{- $sets := .sets -}}
{{- $plain := .plain -}}
{{- $opens := .opens -}}
{{- with .root -}}
{{ include "swarm.expertEnv" . }}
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
{{- include "swarm.storeEnv" (dict "root" . "sets" $sets "plain" $plain "opens" $opens) }}
{{- range .Values.secretEnv }}
- name: {{ .name }}
  valueFrom:
    secretKeyRef:
      name: {{ .secretName }}
      key: {{ .key }}
{{- end }}
{{- end }}
{{- end -}}

{{- define "swarm.expertEnv" -}}
- name: AGENTIHOOKS_EXPERT_AGENT_CAP
  value: {{ .Values.experts.agentCap | toString | quote }}
- name: AGENTIHOOKS_EXPERT_EFFORT_MAX
  value: {{ .Values.experts.effortMax | quote }}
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
