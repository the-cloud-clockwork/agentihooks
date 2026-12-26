"""The saved log of a throwaway cluster shows what went wrong and none of the keys it names."""

import pytest

from scripts.cluster_log import hidden

pytestmark = pytest.mark.unit
PLANTED = "planted" + "0123456789abcdef"
BLOCK = "-----{} EC PRIVATE" + " KEY-----"


@pytest.mark.feature("hive-proof-keeps-cluster-log")
@pytest.mark.parametrize(
    "line",
    [
        f"kubeadm join 172.18.0.2:6443 --token {PLANTED}",
        f"kubeadm join 172.18.0.2:6443 --certificate-key={PLANTED}",
        f"certificateKey: {PLANTED}",
        f"[upload-certs] Using certificate key:\n{PLANTED}",
        f"kubeadm join 172.18.0.2:6443 --discovery-token {PLANTED}",
        f'registry login --password "{PLANTED}"',
        f'{{"token-id":"plantd","token-secret":"{PLANTED}"}}',
        f"    client-key-data: {PLANTED}",
        f"token: {PLANTED}",
        f'Authorization: "Bearer {PLANTED}"',
        f"node[1]: {BLOCK.format('BEGIN')}\nnode[1]: {PLANTED}\nnode[1]: {BLOCK.format('END')}",
        f"{BLOCK.format('BEGIN')}\n{PLANTED}",
        "bootstrap plantd." + "0123456789abcdef",
    ],
)
def test_a_planted_key_is_hidden_and_the_line_before_it_stays(line: str) -> None:
    clean = hidden(f"the API server did not answer in time\n{line}\n")
    assert clean.startswith("the API server did not answer in time\n")
    assert "[REDACTED:" in clean
    assert "0123456789abcdef" not in clean


@pytest.mark.feature("hive-proof-keeps-cluster-log")
def test_a_log_without_a_key_is_kept_word_for_word() -> None:
    log = "kubelet.service: Failed with result 'exit-code'\nimage sha256:" + "0a" * 32 + "\n[certs] apiserver key\n"
    assert hidden(log) == log
