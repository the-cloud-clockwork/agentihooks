from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import master_login_profiles as profiles


def checked() -> bool:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        data = root / "Chrome"
        pairs = {"Default": "one@example.com", "Profile 1": "two@example.com", "Profile 6": "three@example.com"}
        cache = {directory: {"user_name": email, "name": directory} for directory, email in pairs.items()}
        for directory in pairs:
            (data / directory).mkdir(parents=True)
        (data / "Local State").write_text(json.dumps({"profile": {"info_cache": cache}}))
        with (
            patch.object(profiles.hooks_config, "AGENTIHOOKS_HOME", root / "state"),
            patch.object(profiles.profile_chain, "read_state", return_value={}),
            patch.object(profiles, "_locations", return_value=[(data, "/synthetic/chrome")]),
            patch.object(profiles.subprocess, "Popen") as opened,
        ):
            try:
                for number, (directory, account) in enumerate(pairs.items(), 1):
                    selected = profiles.select(number, account, {}, directory)
                    profiles.completed(number, selected, account, {})
                    bound = profiles.bound(number, account, {})
                    profiles.open_url(bound, "https://example.com/", {})
                    if opened.call_args.args[0][-2:] != [f"--profile-directory={directory}", "https://example.com/"]:
                        return False
                before = profiles.rows()
                try:
                    profiles.completed(1, profiles.bound(1, "one@example.com", {}), "wrong@example.com", {})
                except profiles.ProfileRefused:
                    pass
                else:
                    return False
                if profiles.rows() != before or len(before) != 3:
                    return False
                cache["Default"]["user_name"] = "wrong@example.com"
                (data / "Local State").write_text(json.dumps({"profile": {"info_cache": cache}}))
                return profiles.for_account("one@example.com", {}) is None
            except (profiles.ProfileRefused, OSError, ValueError):
                return False


if __name__ == "__main__":
    raise SystemExit(0 if checked() else 1)
