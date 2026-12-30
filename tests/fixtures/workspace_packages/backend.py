import tomllib
from pathlib import Path
from zipfile import ZipFile


def build_editable(
    wheel_directory: str,
    config_settings: dict[str, str] | None = None,
    metadata_directory: str | None = None,
) -> str:
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    name = project["name"].replace("-", "_")
    version = project["version"]
    info = f"{name}-{version}.dist-info"
    dependencies = "".join(f"Requires-Dist: {spec}\n" for spec in project.get("dependencies", []))
    entries = "\n".join(
        f"[{group}]\n" + "\n".join(f"{key} = {value}" for key, value in values.items())
        for group, values in project.get("entry-points", {}).items()
    )
    files = {
        f"{name}.pth": f"{Path.cwd()}\n",
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {project['name']}\nVersion: {version}\n{dependencies}",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{info}/entry_points.txt": entries,
    }
    filename = f"{name}-{version}-py3-none-any.whl"
    with ZipFile(Path(wheel_directory) / filename, "w") as wheel:
        for path, content in files.items():
            wheel.writestr(path, content)
        wheel.writestr(f"{info}/RECORD", "".join(f"{path},,\n" for path in [*files, f"{info}/RECORD"]))
    return filename


build_wheel = build_editable
