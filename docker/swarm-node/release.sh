#!/usr/bin/env bash
set -euo pipefail
shopt -s inherit_errexit

repository="${1:?registry repository}"
release="${2:?the release tag is required}"
commit="${3:?tested agentihooks commit}"
version_image="$repository:${release#v}"

published() {
    local status
    if status="$(docker buildx imagetools inspect "$1" 2>&1 >/dev/null)"; then
        return 0
    elif [[ "$status" != *"not found"* ]]; then
        echo "$status" >&2
        exit 1
    fi
    return 1
}

manifest() {
    docker buildx imagetools inspect --format '{{json .Manifest}}' "$1"
}

newest_published() {
    local tags newest_first tag
    tags="$(git ls-remote --tags --refs origin)"
    newest_first="$(sed -n 's#^[0-9a-f]*\trefs/tags/\(v[0-9]*\.[0-9]*\.[0-9]*\)$#\1#p' <<<"$tags" | sort -rV)"
    while read -r -u 3 tag; do
        if published "$repository:${tag#v}"; then
            echo "$tag"
            break
        fi
    done 3<<<"$newest_first"
}

if [[ ! "$release" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "$release is not a stable release; leaving the release tag where it is"
    docker buildx imagetools create --tag "$version_image" "$repository:sha-$commit"
    exit 0
fi

newest_published >/dev/null
docker buildx imagetools create --tag "$version_image" "$repository:sha-$commit"
for ((moves = 0; moves <= 5; moves++)); do
    newest="$(newest_published)"
    wanted="$(manifest "$repository:${newest#v}")"
    held=""
    if published "$repository:release"; then
        held="$(manifest "$repository:release")"
    fi
    if [[ "$held" == "$wanted" ]]; then
        echo "the release tag holds $newest, the newest published release"
        exit 0
    elif ((moves < 5)); then
        docker buildx imagetools create --tag "$repository:release" "$repository:${newest#v}"
    fi
done
echo "$repository:release does not hold $newest after 5 moves" >&2
exit 1
