#!/usr/bin/env bash
set -euo pipefail

source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=docker/swarm-node/base-copy.sh
source "$source_dir/base-copy.sh"
repository="${copy_repository#ghcr.io/}"
registry="https://ghcr.io/v2/$repository"
manifest_type=application/vnd.oci.image.manifest.v1+json
empty="$(printf '{}' | sha256sum | cut -c1-64)"
locked="$(jq -ers '[.[0].tools[].sha256, .[1].artifact.sha256] | map(select(.)) | unique | .[]' \
    "$source_dir/versions.lock" "$source_dir/herdr.json")"
tag="tools-$(sha256sum <<< "$locked" | cut -c1-64)"
mapfile -t digests <<< "$locked"

authorized() {
    local token="$1"
    shift
    printf 'header = "Authorization: Bearer %s"\n' "$token" | curl -fsS --retry 3 -K - "$@"
}
readable() {
    local digest token
    token="$(curl -fsS --retry 3 "https://ghcr.io/token?scope=repository:$repository:pull" | jq -er .token)" || return 1
    authorized "$token" -I -o /dev/null -H "Accept: $manifest_type" "$registry/manifests/$tag" || return 1
    for digest in "${digests[@]}"; do
        authorized "$token" -I -o /dev/null "$registry/blobs/sha256:$digest" || return 1
    done
}
upload() {
    local location
    location="$(authorized "$writer" -X POST -o /dev/null -D - "$registry/blobs/uploads/" | tr -d '\r' | sed -n 's/^[Ll]ocation: //p')"
    if [[ "$location" == /* ]]; then location="https://ghcr.io$location"; fi
    if [[ "$location" != https://ghcr.io/* ]]; then
        printf 'the registry named no upload address of its own: %s\n' "$location" >&2
        return 1
    fi
    if [[ "$location" == *\?* ]]; then location+='&'; else location+='?'; fi
    authorized "$writer" -o /dev/null -H 'Content-Type: application/octet-stream' -T "$1" "${location}digest=sha256:${1##*/}"
}

if readable; then
    printf 'The registry copy already holds the locked tools as %s\n' "$tag"
    exit 0
fi
folder="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/worker-tools.XXXXXX")"
mkdir "$folder/blobs"
python3 "$source_dir/../../scripts/swarm_v2/worker_image.py" download --lock "$source_dir/versions.lock" \
    --cache "$folder/blobs" --copies "$copy_repository"
printf '{}' > "$folder/blobs/$empty"
writer="$(printf 'user = "%s:%s"\n' "${GITHUB_ACTOR:?}" "${GITHUB_TOKEN:?the job token writes the registry copy}" \
    | curl -fsS --retry 3 -K - "https://ghcr.io/token?service=ghcr.io&scope=repository:$repository:pull,push" | jq -er .token)"
for digest in "${digests[@]}"; do
    upload "$folder/blobs/$digest"
    printf '%s %s\n' "$digest" "$(stat -c %s "$folder/blobs/$digest")"
done > "$folder/layers"
upload "$folder/blobs/$empty"
jq -nR --arg type "$manifest_type" --arg empty "sha256:$empty" '{
    schemaVersion: 2,
    mediaType: $type,
    config: {mediaType: "application/vnd.oci.empty.v1+json", digest: $empty, size: 2},
    layers: [inputs | split(" ") | {mediaType: "application/octet-stream", digest: "sha256:\(.[0])", size: (.[1] | tonumber)}]
}' "$folder/layers" > "$folder/manifest.json"
authorized "$writer" -X PUT -o /dev/null -H "Content-Type: $manifest_type" --data-binary "@$folder/manifest.json" \
    "$registry/manifests/$tag"
if ! readable; then
    printf 'anonymous reads cannot open the locked tools at %s:%s; make the package public\n' "$copy_repository" "$tag" >&2
    exit 1
fi
printf 'The registry copy holds the locked tools as %s\n' "$tag"
