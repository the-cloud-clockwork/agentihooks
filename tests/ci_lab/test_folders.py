"""The folders the CI lab writes in its bucket: the list against the code that writes them, and against expiry rules."""

import ast
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import __main__ as cli
from scripts.ci_lab import digests, folders, objects, scheduler
from scripts.feature_checks import lab_folders
from scripts.feature_checks.lab_folders import STORE_MODULE, folder, used
from scripts.swarm import fresh_proof

REPO = Path(__file__).resolve().parents[2]
KINDS = [kind for kind in digests.SCHEMAS if kind != "grade"]
BY_KIND = {
    "scripts/ci_lab/objects.py": {"lab/<kind>/", "lab/[a-z]+/"},
    "scripts/ci_lab/grade_hash.py": {"lab/<KIND>/"},
}
RULES = [
    {"ID": "a", "Status": "Enabled", "Filter": {"Prefix": "lab/test/"}, "Expiration": {"Days": 7}},
    {"ID": "b", "Status": "Enabled", "Filter": {"Prefix": "logs/"}, "Expiration": {"Days": 14}},
]


def knows_the_store(source: str) -> bool:
    """Whether a module imports the lab's object store, in any import form."""
    if "ci_lab" not in source:
        return False
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names |= {name.name for name in node.names}
        elif isinstance(node, ast.ImportFrom):
            names |= {f"{node.module}", *(f"{node.module}.{name.name}" for name in node.names)}
    return STORE_MODULE in names


def _writers() -> dict[str, set[str]]:
    """The folders each module that knows the lab's objects names."""
    lab = REPO / "scripts/ci_lab"
    sources = {path: path.read_text() for top in ("scripts", "hooks") for path in (REPO / top).rglob("*.py")}
    return {
        path.relative_to(REPO).as_posix(): used(source)
        for path, source in sources.items()
        if path != lab / "folders.py" and (path.is_relative_to(lab) or knows_the_store(source))
    }


@pytest.mark.feature("lab-folders-match-expiry")
def test_every_folder_the_code_writes_is_on_the_list_and_no_other() -> None:
    writers = _writers()
    unlisted = {name: found - set(folders.FOLDERS) for name, found in writers.items()}
    assert {name: found for name, found in unlisted.items() if found} == BY_KIND
    named = set[str]().union(*writers.values()) | {f"{objects.ROOT}{kind}/" for kind in KINDS}
    assert set(folders.FOLDERS) - named == set()


@pytest.mark.feature("lab-folders-match-expiry")
def test_the_list_holds_the_folder_of_every_path_builder() -> None:
    keys = {kind: f"{kind}-v1-{'a' * 64}" for kind in KINDS}
    paths = [objects.unit_path(kind, key, "report") for kind, key in keys.items()]
    paths += [objects.flakes_path(kind, key) for kind, key in keys.items()]
    paths += [objects.grade_prefix("1"), objects.upload_path("j", "log"), objects.failed_path("j")]
    paths += [objects.manifest_folder("a/b"), objects.record_path("n")]
    assert {folder(path) for path in paths} <= set(folders.FOLDERS)


@pytest.mark.feature("lab-folders-match-expiry")
def test_the_registered_check_fails_once_the_planted_folder_is_on_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof.CHECKS["lab-new-folder-named"] is lab_folders.named
    assert lab_folders.named()
    monkeypatch.setattr(folders, "FOLDERS", (*folders.FOLDERS, *used(lab_folders.PLANT)))
    assert not lab_folders.named()


@pytest.mark.feature("lab-folders-match-expiry")
def test_the_registered_check_fails_once_a_new_folder_goes_unseen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lab_folders, "PLANT", "")
    assert not lab_folders.named()


@pytest.mark.parametrize(
    "source",
    [
        "from scripts.ci_lab import objects",
        "from scripts.ci_lab.objects import ROOT",
        "import scripts.ci_lab.objects",
    ],
)
@pytest.mark.feature("lab-folders-match-expiry")
def test_a_module_outside_the_lab_is_read_when_it_imports_the_store(source: str) -> None:
    assert knows_the_store(source)
    assert not knows_the_store("from scripts.ci_lab import digests")


@pytest.mark.parametrize(
    ("source", "folder"),
    [
        ('from scripts.ci_lab.objects import ROOT\nNEW = f"{ROOT}{name}/x.json"', "lab/<name>/"),
        ('from scripts.ci_lab.objects import ROOT\nNEW = f"{ROOT}planted/{run}"', "lab/planted/"),
        ('from scripts.ci_lab.objects import ROOT as TOP\nNEW = TOP + "planted/x"', "lab/planted/"),
        ('from scripts.ci_lab import objects\nNEW = f"{objects.ROOT}planted/x"', "lab/planted/"),
        ('store.write_once(f"lab/planted/{run}.json", b"")', "lab/planted/"),
        ('store.write_once("planted/x.json", b"")', "planted/"),
        ('store.upload_url(f"planted/{run}", 9)', "planted/"),
    ],
)
@pytest.mark.feature("lab-folders-match-expiry")
def test_a_planted_writer_of_a_new_folder_is_seen(source: str, folder: str) -> None:
    assert used(source) == {folder}
    assert folder not in folders.FOLDERS


@pytest.mark.feature("lab-folders-match-expiry")
def test_a_root_of_another_kind_and_a_check_name_are_no_folder() -> None:
    assert used('ROOT = "CACHE_ROOT"\nTEXT = f"{ROOT}planted/x"\nNAMES = ("lab/", "lab-shadow/")') == set()


@pytest.mark.feature("lab-folders-match-expiry")
def test_each_rule_names_the_folders_it_expires_and_one_without_a_folder_is_named() -> None:
    whole: dict[str, Any] = {"ID": "all", "Filter": {}, "Expiration": {"Days": 1}}
    inside = {"ID": "in", "Filter": {"And": {"Prefix": "lab/heads/ab"}}, "Expiration": {"Days": 1}}
    old = {"ID": "old", "Prefix": "lab/tes"}
    off = {"ID": "off", "Status": "Disabled", "Filter": {"Prefix": "lab/test/"}}
    found = folders.matched([*RULES, whole, inside, old, off])
    assert found == [
        ("lab/test/", ("lab/test/",)),
        ("logs/", ()),
        ("", folders.FOLDERS),
        ("lab/heads/ab", ("lab/heads/",)),
        ("lab/tes", ("lab/test/",)),
    ]


class Client:
    """An S3 client that answers one read of the expiry rules and has no other request."""

    def __init__(self, rules: list[dict[str, Any]] | None, code: str = "NoSuchLifecycleConfiguration") -> None:
        self.rules = rules
        self.code = code

    def get_bucket_lifecycle_configuration(self, Bucket: str) -> dict[str, Any]:
        from botocore.exceptions import ClientError

        assert Bucket == "lab-bucket"
        if self.rules is None:
            raise ClientError({"Error": {"Code": self.code}}, "GetBucketLifecycleConfiguration")
        return {"Rules": self.rules}


def _live(monkeypatch: pytest.MonkeyPatch, client: Client) -> None:
    monkeypatch.setattr(scheduler, "storage", lambda environ: objects.S3Objects(client, "lab-bucket", ""))


@pytest.mark.feature("lab-folders-match-expiry")
def test_the_command_reads_the_live_rules_and_fails_on_one_without_a_folder(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _live(monkeypatch, Client(RULES))
    assert cli.main(["folders"], {}) == 1
    assert capsys.readouterr().out == "lab/test/: expires lab/test/\nlogs/: no folder of the lab\n"
    _live(monkeypatch, Client(RULES[:1]))
    assert cli.main(["folders"], {}) == 0
    assert capsys.readouterr().out == "lab/test/: expires lab/test/\n"


@pytest.mark.feature("lab-folders-match-expiry")
def test_a_bucket_without_rules_passes_and_any_other_refusal_is_raised(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from botocore.exceptions import ClientError

    _live(monkeypatch, Client(None))
    assert cli.main(["folders"], {}) == 0
    assert capsys.readouterr().out == "the bucket has no expiry rules\n"
    _live(monkeypatch, Client(None, "AccessDenied"))
    with pytest.raises(ClientError):
        cli.main(["folders"], {})


@pytest.mark.feature("lab-folders-match-expiry")
def test_the_command_names_a_missing_setting_and_refuses_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["folders"], {}) == 2
    assert capsys.readouterr().err == "missing setting CI_LAB_MINIO_ENDPOINT\n"
    assert cli.main(["folders", "--apply"], {}) == 2
    assert capsys.readouterr().err == "usage: python -m scripts.ci_lab folders\n"
