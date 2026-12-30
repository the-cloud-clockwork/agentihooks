{{- define "swarm.backupStorageBytes" -}}
{{- $size := toString . -}}
{{- if not (regexMatch "^[0-9]+(\\.[0-9]+)?([KMGTPE]i?|m)?$" $size) -}}
{{- fail "backup storage quantities must use a number with a standard decimal or binary suffix" -}}
{{- end -}}
{{- $unit := regexFind "[A-Za-z]+$" $size -}}
{{- $scales := dict "" 1 "m" 0.001 "K" 1000 "M" 1000000 "G" 1000000000 "T" 1000000000000 "P" 1000000000000000 "E" 1000000000000000000 "Ki" 1024 "Mi" 1048576 "Gi" 1073741824 "Ti" 1099511627776 "Pi" 1125899906842624 "Ei" 1152921504606846976 -}}
{{- mulf (float64 (trimSuffix $unit $size)) (index $scales $unit) | int64 -}}
{{- end -}}
