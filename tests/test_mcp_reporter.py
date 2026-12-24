"""Tests for scripts.mcp_reporter."""

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


class TestMcpReporter:
    """Tests for MCP surface area reporting."""

    def test_load_all_mcp_configs_empty(self, tmp_path):
        from scripts.mcp_reporter import load_all_mcp_configs

        result = load_all_mcp_configs(str(tmp_path))
        # User-scope configs may or may not exist; just verify it returns a dict
        assert isinstance(result, dict)

    def test_count_tools_per_server(self):
        from scripts.mcp_reporter import count_tools_per_server

        servers = {
            "my-server": {"source": "user", "config": {"args": ["some-server"]}},
        }
        counts = count_tools_per_server(servers)
        assert "my-server" in counts
        assert counts["my-server"] > 0

    def test_count_tools_github_heuristic(self):
        from scripts.mcp_reporter import count_tools_per_server

        servers = {
            "github": {"source": "user", "config": {"args": ["github-mcp-server"]}},
        }
        counts = count_tools_per_server(servers)
        assert counts["github"] == 40

    def test_estimate_schema_tokens(self):
        from scripts.mcp_reporter import estimate_schema_tokens

        assert estimate_schema_tokens(10, 150) == 1500
        assert estimate_schema_tokens(0, 150) == 0

    def test_generate_report_empty(self):
        from scripts.mcp_reporter import generate_report

        result = generate_report({})
        assert "No MCP servers found" in result

    def test_generate_report_with_servers(self):
        from scripts.mcp_reporter import generate_report

        servers = {
            "test-server": {"source": "user", "config": {"args": ["test"]}},
        }
        result = generate_report(servers)
        assert "MCP Surface Area Report" in result
        assert "test-server" in result

    def test_load_mcp_from_project(self, tmp_path):
        from scripts.mcp_reporter import load_all_mcp_configs

        mcp_file = tmp_path / ".mcp.json"
        mcp_file.write_text(json.dumps({"mcpServers": {"local-test": {"command": "test"}}}))

        result = load_all_mcp_configs(str(tmp_path))
        assert "local-test" in result
        assert result["local-test"]["source"] == "project"


class TestMcpReporterTargets:
    """The registry read must follow the CLI that invoked the hook."""

    def test_codex_reads_config_toml(self, tmp_path, monkeypatch):
        from scripts.mcp_reporter import load_all_mcp_configs

        (tmp_path / "config.toml").write_text('[mcp_servers.codex-only]\ncommand = "x"\n')
        monkeypatch.setenv("CODEX_HOME", str(tmp_path))
        monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")

        result = load_all_mcp_configs(str(tmp_path))
        assert list(result) == ["codex-only"]

    def test_copilot_reads_mcp_config_json(self, tmp_path, monkeypatch):
        from scripts.mcp_reporter import load_all_mcp_configs

        (tmp_path / "mcp-config.json").write_text(json.dumps({"mcpServers": {"copilot-only": {"command": "x"}}}))
        monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
        monkeypatch.setenv("AGENTIHOOKS_TARGET", "copilot")

        result = load_all_mcp_configs(str(tmp_path))
        assert list(result) == ["copilot-only"]

    def test_a_copilot_home_without_a_server_file_lists_no_servers(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from scripts.mcp_reporter import load_all_mcp_configs

        monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
        monkeypatch.setenv("AGENTIHOOKS_TARGET", "copilot")
        assert load_all_mcp_configs(str(tmp_path)) == {}

    def test_off_target_ignores_project_mcp_json(self, tmp_path, monkeypatch):
        from scripts.mcp_reporter import load_all_mcp_configs

        (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"claude-only": {"command": "x"}}}))
        monkeypatch.setenv("CODEX_HOME", str(tmp_path))
        monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")

        assert load_all_mcp_configs(str(tmp_path)) == {}
