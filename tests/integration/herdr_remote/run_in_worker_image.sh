#!/usr/bin/env bash
set -euo pipefail

image="${1:?worker image required}"
output="${2:?output directory required}"
repo="$(git rev-parse --show-toplevel)"
mkdir -p "$output"

proof() {
    local seconds="$1" prepare="$2"
    docker run --rm --network none --entrypoint /usr/bin/tini \
        -v "$repo:$repo:ro" -w "$repo" \
        -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0="$repo" \
        "$image" -- bash -c "$prepare"'
code=0
timeout "$1" bash tests/integration/herdr_remote/run_remote_proof.sh /tmp/proof || code=$?
cat /tmp/proof/results.jsonl
exit "$code"' proof "$seconds"
}

green=0
proof 300 '' > "$output/green.log" 2>&1 || green=$?
cat "$output/green.log"
broken=0
proof 60 'printf "%s\n" "#!/usr/bin/env bash" "exec /usr/sbin/sshd -o AuthorizedKeysFile=none \"\$@\"" > /tmp/sshd
chmod 0755 /tmp/sshd
export HERDR_PROOF_SSHD=/tmp/sshd' > "$output/broken-login.log" 2>&1 || broken=$?
cat "$output/broken-login.log"

if [[ "$green" != 0 ]]; then
    echo "the remote terminal proof is red in the worker image: exit $green" >&2
    exit 1
fi
if [[ "$broken" != 1 ]] || ! grep -q "the private remote login failed: " "$output/broken-login.log"; then
    echo "a broken login did not end the proof with its message: exit $broken" >&2
    exit 1
fi
echo "the remote terminal proof is green, and a broken login ends it with its message"
