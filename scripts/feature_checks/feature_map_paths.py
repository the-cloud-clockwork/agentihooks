import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def holds() -> bool:
    from scripts import feature_map

    with TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "tests").mkdir()
        name = "tests/test_planted.py"
        (root / name).write_text('@pytest.mark.feature("planted")\ndef test_planted():\n    pass\n')
        (root / "feature-map.json").write_text(
            json.dumps({"features": [{"id": "planted", "tests": [f"{name}::test_planted"]}]})
        )
        paths = [name, f"./{name}", "tests/../tests/test_planted.py", str(root / name)]
        output = io.StringIO()
        try:
            with patch("sys.argv", ["feature-map", "--root", str(root), "--files", *paths]):
                with redirect_stdout(output):
                    feature_map.main()
        except (ValueError, OSError):
            return False
        return output.getvalue().strip() == "Feature markers: 1 tests in 1 test files match the feature map"
