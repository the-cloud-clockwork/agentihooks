import shutil
from pathlib import Path
from shutil import copytree

from scripts import install
from scripts.profiles import sidecar

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "profiles" / "package"
ROLES = PACKAGE / "roles"
SKILLS_DIR = PACKAGE / "skills"
SKILL = SKILLS_DIR / "read-docs"
FIXTURES = ROOT / "docker" / "fixtures"


def takes_the_cache_along(tmp_path: Path, root: Path, repo_root: Path, words: list[str]) -> Path:
    # ruleid: package-copy-takes-the-python-cache
    shutil.copytree(PACKAGE, tmp_path / "package")
    # ruleid: package-copy-takes-the-python-cache
    copytree(SKILL, tmp_path / "skill")
    # ruleid: package-copy-takes-the-python-cache
    shutil.copytree(src=ROLES / "expert", dst=tmp_path / "expert")
    # ruleid: package-copy-takes-the-python-cache
    shutil.copytree(sidecar.PACKAGE, tmp_path / "sidecar", symlinks=True)
    # ruleid: package-copy-takes-the-python-cache
    shutil.copytree(install.PACKAGE_FEATURES_DIR, tmp_path / "features")
    # ruleid: package-copy-takes-the-python-cache
    shutil.copytree(install.PROFILES_DIR / "_base", tmp_path / "_base")
    # ruleid: package-copy-takes-the-python-cache
    shutil.copytree(SKILLS_DIR / "read-docs", tmp_path / "skills")
    # ruleid: package-copy-takes-the-python-cache
    shutil.copytree(repo_root / "hooks", tmp_path / "hooks")
    # ruleid: package-copy-takes-the-python-cache
    shutil.copytree(ROOT / ".github/coverage", tmp_path / "coverage")
    # ruleid: package-copy-takes-the-python-cache
    shutil.copytree(Path(__file__).parents[1] / "scripts/ci_mutation", tmp_path / "mutation")
    # ruleid: package-copy-takes-the-python-cache
    shutil.copytree(root / words[1], tmp_path / "templates", dirs_exist_ok=True)
    # ruleid: package-copy-takes-the-python-cache
    shutil.copytree(PACKAGE, tmp_path / "other", ignore=shutil.ignore_patterns("*.pyc"))
    # ruleid: package-copy-takes-the-python-cache
    return Path(shutil.copytree(PACKAGE, tmp_path / "returned"))


def leaves_the_cache_out(tmp_path: Path, root: Path) -> None:
    # ok: package-copy-takes-the-python-cache
    shutil.copytree(PACKAGE, tmp_path / "package", ignore=shutil.ignore_patterns("__pycache__"))
    # ok: package-copy-takes-the-python-cache
    shutil.copytree(root / "scripts", tmp_path / "scripts", ignore=shutil.ignore_patterns("*.pyc", "__pycache__"))


def copies_a_folder_without_python_or_one_of_its_own(tmp_path: Path, work: Path) -> None:
    # ok: package-copy-takes-the-python-cache
    shutil.copytree(FIXTURES, tmp_path / "fixtures")
    # ok: package-copy-takes-the-python-cache
    shutil.copytree(ROOT / ".github/workflows", tmp_path / "workflows")
    # ok: package-copy-takes-the-python-cache
    shutil.copytree(work / "tests", tmp_path / "tests")
    # ok: package-copy-takes-the-python-cache
    shutil.copytree(tmp_path / "base", tmp_path / "head")
