"""Tests for broadcast channels and brain adapter."""

import importlib
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _clean_broadcast(tmp_path):
    """Redirect the session list to tmp dir."""
    with patch("hooks.context.broadcast._sessions_path", return_value=tmp_path / "active-sessions.json"):
        yield


class TestBaseChannelsEnv:
    """AGENTIHOOKS_BASE_CHANNELS env var → hooks.config.BASE_CHANNELS."""

    def _reload_config(self):
        import hooks.config as cfg
        import hooks.context.broadcast as bcast

        importlib.reload(cfg)
        # broadcast.py imports BASE_CHANNELS at module load — reload it too
        importlib.reload(bcast)
        return cfg, bcast

    def test_parses_comma_list_and_dedupes(self, monkeypatch):
        monkeypatch.setenv("AGENTIHOOKS_BASE_CHANNELS", "alpha, beta ,alpha,gamma")
        cfg, _ = self._reload_config()
        assert cfg.BASE_CHANNELS == ("alpha", "beta", "gamma")

    def test_empty_when_unset(self, monkeypatch):
        monkeypatch.delenv("AGENTIHOOKS_BASE_CHANNELS", raising=False)
        cfg, _ = self._reload_config()
        assert cfg.BASE_CHANNELS == ()

    def test_empty_string_yields_empty_tuple(self, monkeypatch):
        monkeypatch.setenv("AGENTIHOOKS_BASE_CHANNELS", "")
        cfg, _ = self._reload_config()
        assert cfg.BASE_CHANNELS == ()

    def test_broadcast_reexports_same_value(self, monkeypatch):
        monkeypatch.setenv("AGENTIHOOKS_BASE_CHANNELS", "brain,amygdala")
        cfg, bcast = self._reload_config()
        assert bcast.BASE_CHANNELS == cfg.BASE_CHANNELS == ("brain", "amygdala")


class TestBrainAdapter:
    def test_file_brain_source_reads_files(self, tmp_path):
        from hooks.context.brain_adapter import FileBrainSource

        brain_dir = tmp_path / "brain"
        brain_dir.mkdir()
        (brain_dir / "hot-arcs.md").write_text("---\nid: hot\ntitle: Hot Arcs\npriority: 10\n---\nArc content here.")
        (brain_dir / "notes.md").write_text("---\nid: notes\ntitle: Notes\npriority: 5\n---\nSome notes.")

        source = FileBrainSource(brain_dir)
        entries = source.fetch()
        assert len(entries) == 2
        # Higher priority first
        assert entries[0].id == "hot"
        assert entries[0].priority == 10
        assert entries[1].id == "notes"
        assert "Arc content here" in entries[0].content

    def test_file_brain_source_empty_dir(self, tmp_path):
        from hooks.context.brain_adapter import FileBrainSource

        brain_dir = tmp_path / "empty_brain"
        brain_dir.mkdir()
        source = FileBrainSource(brain_dir)
        assert source.fetch() == []

    def test_file_brain_source_missing_dir(self, tmp_path):
        from hooks.context.brain_adapter import BrainSourceUnavailable, FileBrainSource

        source = FileBrainSource(tmp_path / "nonexistent")
        with pytest.raises(BrainSourceUnavailable):
            source.fetch()

    def test_frontmatter_parsing(self):
        from hooks.context.brain_adapter import _parse_frontmatter

        fm, body = _parse_frontmatter("---\nid: test\ntitle: Title\npriority: 7\n---\nBody text.")
        assert fm["id"] == "test"
        assert fm["title"] == "Title"
        assert fm["priority"] == "7"
        assert "Body text" in body

    def test_no_frontmatter(self):
        from hooks.context.brain_adapter import _parse_frontmatter

        fm, body = _parse_frontmatter("Just plain text.")
        assert fm == {}
        assert "Just plain text" in body

    def test_content_hash_changes(self):
        from hooks.context.brain_adapter import BrainEntry, _compute_hash

        e1 = [BrainEntry(id="a", title="A", content="hello", priority=5)]
        e2 = [BrainEntry(id="a", title="A", content="hello changed", priority=5)]
        assert _compute_hash(e1) != _compute_hash(e2)

    def test_content_hash_stable(self):
        from hooks.context.brain_adapter import BrainEntry, _compute_hash

        e1 = [BrainEntry(id="a", title="A", content="hello", priority=5)]
        assert _compute_hash(e1) == _compute_hash(e1)

    def test_content_hash_covers_delivery_fields(self):
        from hooks.context.brain_adapter import BrainEntry, _compute_hash

        base = BrainEntry(id="a", title="A", content="hello", priority=5)
        changed = BrainEntry(id="a", title="A", content="hello", priority=5, severity="critical")
        assert _compute_hash([base]) != _compute_hash([changed])

    def test_source_failure_keeps_the_stored_feed(self):
        from hooks.context import brain_adapter

        class FailedSource:
            def fetch(self):
                raise brain_adapter.BrainSourceUnavailable("down")

        with (
            patch("hooks.context.brain_adapter._get_source", return_value=FailedSource()),
            patch("hooks.context.project_cache.store_feed") as store,
            patch("hooks.config.reload_brain_env"),
        ):
            assert brain_adapter.force_refresh() is False
        store.assert_not_called()

    def test_get_status(self):
        with (
            patch("hooks.context.brain_adapter.BRAIN_ENABLED", True, create=True),
            patch("hooks.context.brain_adapter.BRAIN_SOURCE_TYPE", "file", create=True),
            patch("hooks.context.brain_adapter.BRAIN_SOURCE_PATH", "/tmp/brain", create=True),
            patch("hooks.context.brain_adapter.BRAIN_CHANNEL", "brain", create=True),
        ):
            # Patch the config imports inside get_status
            with patch.dict(
                "hooks.config.__dict__",
                {
                    "BRAIN_ENABLED": True,
                    "BRAIN_SOURCE_TYPE": "file",
                    "BRAIN_SOURCE_PATH": "/tmp/brain",
                    "BRAIN_CHANNEL": "brain",
                    "reload_brain_env": lambda force=False: {},
                },
            ):
                from hooks.context.brain_adapter import get_status

                status = get_status()
                assert status["enabled"] is True
                assert status["source_type"] == "file"
