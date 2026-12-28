{{- define "swarm.mastersValidate" -}}
{{- $workers := .workers }}
{{- $masters := $workers.masters }}
{{- if $workers.shareProcessNamespace }}
{{- fail "workers.masters refuses shareProcessNamespace" }}
{{- end }}
{{- if not $masters.credentialSecret.name }}
{{- fail "workers.masters needs its own credentialSecret" }}
{{- end }}
{{- $workerSecrets := concat (list $workers.credentialSecret.name $workers.caSecret.name $workers.githubAuth.secretName $workers.brainBinding.secretName) ($workers.envFromSecrets | default list) }}
{{- range $workers.brainBinding.credentials }}
{{- $workerSecrets = append $workerSecrets .secretName }}
{{- end }}
{{- $masterSecrets := concat (list $masters.credentialSecret.name $masters.caSecret.name) ($masters.envFromSecrets | default list) }}
{{- range $masterSecrets }}
{{- if and . (has . $workerSecrets) }}
{{- fail (printf "workers.masters Secret %s is also given to workers" .) }}
{{- end }}
{{- end }}
{{- range $masters.services }}
{{- if not (has . (list "openbao" "gws" "claude-login")) }}
{{- fail "workers.masters.services entries must be openbao, gws or claude-login" }}
{{- end }}
{{- end }}
{{- if or (lt (int $masters.maxAgents) 1) (lt (int $masters.baseMemoryMi) 1) }}
{{- fail "workers.masters needs positive maxAgents and a measured positive baseMemoryMi" }}
{{- end }}
{{- if or (lt (int $masters.memoryPerAgentMi.request) 850) (lt (int $masters.memoryPerAgentMi.limit) (int $masters.memoryPerAgentMi.request)) }}
{{- fail "workers.masters.memoryPerAgentMi needs at least 850 MiB per master and slave and a limit no lower than its request" }}
{{- end }}
{{- if or (hasKey ($masters.resources.requests | default dict) "memory") (hasKey ($masters.resources.limits | default dict) "memory") }}
{{- fail "set masters memory with workers.masters.memoryPerAgentMi and baseMemoryMi" }}
{{- end }}
{{- if or (lt (int $masters.drainSeconds) 0) (gt (int $masters.drainSeconds) 3600) }}
{{- fail "workers.masters.drainSeconds must be between 0 and 3600" }}
{{- end }}
{{- if and $masters.ssh.enabled (or (lt (int $masters.ssh.port) 1024) (gt (int $masters.ssh.port) 65535) (and $workers.ssh.enabled (eq (int $masters.ssh.port) (int $workers.ssh.port)))) }}
{{- fail "workers.masters.ssh.port must be unprivileged and distinct from workers.ssh.port" }}
{{- end }}
{{- if and (not $workers.node) (ne (len $masters.homeVolume) 1) }}
{{- fail "workers.masters.homeVolume needs exactly one volume source" }}
{{- end }}
{{- if and (not $workers.node) (not (hasKey $masters.homeVolume "emptyDir")) (eq (include "swarm.homeSource" $workers.homeVolume) (include "swarm.homeSource" $masters.homeVolume)) }}
{{- fail "workers.masters must have its own home volume" }}
{{- end }}
{{- if and (not $workers.node) (gt (int (include "swarm.hiveMembers" $workers)) 1) (not (hasKey $masters.homeVolume "emptyDir")) }}
{{- fail "workers.masters with two pods needs workers.node or an emptyDir homeVolume" }}
{{- end }}
{{- end -}}

{{- define "swarm.mastersContainer" -}}
{{- $root := .root }}
{{- $workers := .workers }}
{{- $masters := $workers.masters }}
{{- $resources := deepCopy $masters.resources }}
{{- range $side, $size := dict "requests" $masters.memoryPerAgentMi.request "limits" $masters.memoryPerAgentMi.limit }}
{{- $sizes := get $resources $side | default dict }}
{{- $_ := set $sizes "memory" (printf "%dMi" (add (int $masters.baseMemoryMi) (div (add (mul (int $masters.maxAgents) (int $size)) (sub (int $.share) 1)) (int $.share)))) }}
{{- if and $.pair (hasKey $sizes "cpu") }}
{{- $_ := set $sizes "cpu" (include "swarm.cpuShare" (dict "cpu" $sizes.cpu "share" $.share)) }}
{{- end }}
{{- $_ := set $resources $side $sizes }}
{{- end }}
- name: masters
  image: {{ include "swarm.hiveImage" (dict "root" $root "image" $workers.image) }}
  imagePullPolicy: {{ $workers.image.pullPolicy }}
  securityContext:
    runAsUser: 10002
    runAsGroup: 10002
    runAsNonRoot: true
    privileged: false
    allowPrivilegeEscalation: false
    capabilities:
      drop: [ALL]
  readinessProbe:
    exec:
      command: ["python3", "-m", "scripts.hive.rollout", "ready"]
    periodSeconds: 5
    timeoutSeconds: 5
  lifecycle:
    preStop:
      exec:
        command: ["sh", "-c", {{ printf "agentihooks hive drain --wait %d >>/proc/1/fd/1 2>&1" (int $masters.drainSeconds) | quote }}]
  env:
    - name: HOME
      value: /home/master
    - name: PATH
      value: /opt/venv/bin:/home/master/.local/bin:/usr/local/bin:/usr/bin:/bin
    - name: NPM_CONFIG_PREFIX
      value: /home/master/.local
    - name: AGENTIHOOKS_SERENA_ROUTER_PORT
      value: "8645"
    - name: MCP_PORT
      value: "8644"
    - name: HIVE_RUNS
      value: masters
    - name: HIVE_READY_FILE
      value: /tmp/hive-ready
    - name: SWARM_HIVE_ID
      valueFrom:
        fieldRef:
          fieldPath: metadata.name
    - name: HIVE_CPU_REQUEST_MILLICPU
      valueFrom:
        resourceFieldRef:
          containerName: masters
          resource: requests.cpu
          divisor: 1m
    - name: AGENTIHOOKS_DEPLOYMENT
      value: {{ $root.Values.deployment | quote }}
    - name: HIVE_NAME
      value: {{ printf "%s%s-masters" $root.Release.Name .suffix | quote }}
    - name: HIVE_MAX_AGENTS
      value: {{ $masters.maxAgents | quote }}
    - name: HIVE_MASTER_SERVICES
      value: {{ join " " $masters.services | quote }}
    - name: HIVE_REPOSITORIES
      value: {{ $workers.repositories | toJson | quote }}
    - name: HIVE_CREDENTIAL_FILE
      value: /run/hive-join/credential
    {{- if .pair }}
    - name: HIVE_MEMBERS
      value: {{ include "swarm.hiveMembers" $workers | quote }}
    {{- end }}
    {{- with $workers.hiveUrl }}
    - name: AGENTIHOOKS_HIVE_URL
      value: {{ . | quote }}
    {{- end }}
    {{- if $masters.caSecret.name }}
    - name: SSL_CERT_FILE
      value: /run/hive-ca/ca.pem
    {{- end }}
    {{- if $masters.ssh.enabled }}
    - name: HIVE_SSH_AUTHORIZED_KEYS_FILE
      value: /run/hive-join/ssh/authorized_keys
    - name: HIVE_SSH_HOST_KEY_FILE
      value: /run/hive-join/ssh/host_key
    - name: HIVE_SSH_PORT
      value: {{ $masters.ssh.port | quote }}
    {{- end }}
  {{- if $masters.ssh.enabled }}
  ports:
    - name: masters-ssh
      containerPort: {{ $masters.ssh.port }}
  {{- end }}
  envFrom:
    - configMapRef:
        name: {{ include "swarm.fullname" $root }}-worktrees{{ .suffix }}
    {{- range $masters.envFromSecrets }}
    - secretRef:
        name: {{ . }}
    {{- end }}
  volumeMounts:
    - name: masters-join
      mountPath: /run/hive-join
      readOnly: true
    - name: masters-home
      mountPath: /home/master
      {{- if and .pair $workers.node }}
      subPathExpr: $(SWARM_HIVE_ID)-masters
      {{- end }}
    - name: masters-tmp
      mountPath: /tmp
      {{- if and .pair .storage.tmp }}
      subPathExpr: $(SWARM_HIVE_ID)-masters
      {{- end }}
    {{- if $masters.caSecret.name }}
    - name: masters-ca
      mountPath: /run/hive-ca
      readOnly: true
    {{- end }}
  resources:
    {{- toYaml $resources | nindent 4 }}
{{- end -}}

{{- define "swarm.mastersVolumes" -}}
{{- $masters := .workers.masters }}
- name: masters-join
  secret:
    secretName: {{ $masters.credentialSecret.name }}
    defaultMode: 0444
    items:
      - key: {{ required "masters join Secret key is required" $masters.credentialSecret.key }}
        path: credential
      {{- if $masters.ssh.enabled }}
      - key: authorized_keys
        path: ssh/authorized_keys
      - key: host_key
        path: ssh/host_key
      {{- end }}
- name: masters-home
  {{- if .workers.node }}
  hostPath:
    path: {{ ternary .storage.homes (printf "%s/%s-masters" .storage.homes .folder) .pair }}
    type: Directory
  {{- else }}
  {{- toYaml $masters.homeVolume | nindent 2 }}
  {{- end }}
- name: masters-tmp
  {{- if .storage.tmp }}
  hostPath:
    path: {{ ternary .storage.tmp (printf "%s/%s-masters" .storage.tmp .folder) .pair }}
    type: Directory
  {{- else }}
  emptyDir: {}
  {{- end }}
{{- if $masters.caSecret.name }}
- name: masters-ca
  secret:
    secretName: {{ $masters.caSecret.name }}
    items:
      - key: {{ required "workers.masters.caSecret.key is required" $masters.caSecret.key }}
        path: ca.pem
{{- end }}
{{- end -}}

{{- define "swarm.mastersStorage" -}}
for folder in{{ range . }} {{ printf "%s-masters" . | quote }}{{ end }}; do
  mkdir -p "$folder"
  chown 10002:10002 "$folder"
  chmod 0700 "$folder"
done
{{- end -}}
