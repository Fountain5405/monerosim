"""Smoke tests for agents.agent_discovery.

Covers the constructor, registry-file loading semantics (missing/malformed
JSON) and TTL caching behavior on get_agent_registry.
"""
import json

import pytest

from agents.agent_discovery import AgentDiscovery, AgentDiscoveryError


def _write_registry(shared_dir, name, payload):
    """Write *payload* as JSON into shared_dir/<name>.json."""
    path = shared_dir / f"{name}.json"
    path.write_text(json.dumps(payload))
    return path


# ---------------------------------------------------------------------------
# Constructor
# ---------------------------------------------------------------------------

def test_constructor_does_not_raise(shared_dir):
    """Constructor stores shared_state_dir and primes the cache slot."""
    discovery = AgentDiscovery(shared_state_dir=str(shared_dir))
    assert discovery.shared_state_dir == shared_dir
    assert set(discovery._caches.keys()) == {"registry"}
    for entry in discovery._caches.values():
        assert entry["data"] is None
        assert entry["time"] == 0


def test_setup_logger_is_idempotent(shared_dir):
    """Re-constructing AgentDiscovery does not double up log handlers
    (the ``if not logger.handlers:`` guard in _setup_logger holds)."""
    d1 = AgentDiscovery(shared_state_dir=str(shared_dir))
    handlers_after_first = len(d1.logger.handlers)
    AgentDiscovery(shared_state_dir=str(shared_dir))
    # Second instance shares the same module-level logger ("AgentDiscovery").
    assert len(d1.logger.handlers) == handlers_after_first


# ---------------------------------------------------------------------------
# Missing / malformed registry files
# ---------------------------------------------------------------------------

def test_get_agent_registry_with_no_files_returns_empty_skeleton(shared_dir):
    """An empty shared dir yields a registry skeleton with no agents."""
    discovery = AgentDiscovery(shared_state_dir=str(shared_dir))
    registry = discovery.get_agent_registry()
    assert registry["agents"] == {}


def test_get_agent_registry_malformed_registry_reads_as_empty(shared_dir):
    """An agent_registry.json with invalid JSON is logged, not raised."""
    (shared_dir / "agent_registry.json").write_text("{not valid json")
    discovery = AgentDiscovery(shared_state_dir=str(shared_dir))
    assert discovery.get_agent_registry()["agents"] == {}


# ---------------------------------------------------------------------------
# TTL caching for get_agent_registry
# ---------------------------------------------------------------------------

def test_registry_cache_returns_stale_within_ttl(shared_dir, mocker):
    """Within the TTL, modifying the underlying file does NOT re-read."""
    _write_registry(shared_dir, "agent_registry",
                    {"agents": [{"id": "a1", "type": "miner"}]})
    # Pin time.time() at t=1000 for the first read; the cache TTL for
    # 'registry' is 5 seconds.
    mocker.patch("agents.agent_discovery.time.time", return_value=1000.0)

    discovery = AgentDiscovery(shared_state_dir=str(shared_dir))
    first = discovery.get_agent_registry()
    assert len(first["agents"]) == 1

    # Mutate the file on disk and read again at t=1003 (still within TTL=5s).
    _write_registry(shared_dir, "agent_registry",
                    {"agents": [{"id": "a1"}, {"id": "a2"}]})
    mocker.patch("agents.agent_discovery.time.time", return_value=1003.0)

    second = discovery.get_agent_registry()
    # Cached value is unchanged.
    assert second is first
    assert len(second["agents"]) == 1


def test_registry_cache_refreshes_after_ttl(shared_dir, mocker):
    """Bumping time past the TTL forces a re-read from disk."""
    _write_registry(shared_dir, "agent_registry",
                    {"agents": [{"id": "a1", "type": "miner"}]})
    mock_time = mocker.patch("agents.agent_discovery.time.time",
                             return_value=2000.0)

    discovery = AgentDiscovery(shared_state_dir=str(shared_dir))
    discovery.get_agent_registry()  # populate cache

    # Mutate the file and jump past the 5s TTL.
    _write_registry(shared_dir, "agent_registry",
                    {"agents": [{"id": "a1"}, {"id": "a2"}, {"id": "a3"}]})
    mock_time.return_value = 2010.0

    refreshed = discovery.get_agent_registry()
    assert len(refreshed["agents"]) == 3


def test_force_refresh_bypasses_cache(shared_dir):
    """force_refresh=True bypasses the cache check entirely."""
    _write_registry(shared_dir, "agent_registry", {"agents": [{"id": "a1"}]})
    discovery = AgentDiscovery(shared_state_dir=str(shared_dir))
    discovery.get_agent_registry()

    _write_registry(shared_dir, "agent_registry",
                    {"agents": [{"id": "a1"}, {"id": "a2"}]})
    refreshed = discovery.get_agent_registry(force_refresh=True)
    assert len(refreshed["agents"]) == 2


def test_get_agent_registry_reads_only_agent_registry_file(shared_dir, mocker):
    """AGT-14: the dir holds one JSON file per user agent; only
    agent_registry.json is opened."""
    _write_registry(shared_dir, "agent_registry", {"agents": [{"id": "a1"}]})
    for i in range(5):
        _write_registry(shared_dir, f"user{i:03d}_stats", {"x": i})
    discovery = AgentDiscovery(shared_state_dir=str(shared_dir))
    load = mocker.spy(discovery, "_load_registry_file")

    registry = discovery.get_agent_registry()

    assert registry["agents"] == [{"id": "a1"}]
    assert [c.args[0].name for c in load.call_args_list] == ["agent_registry.json"]
