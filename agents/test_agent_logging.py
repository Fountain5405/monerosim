"""AGT-8: one line per log record, honouring --log-level."""
import logging

import pytest
from _pytest.logging import LogCaptureHandler

from agents.base_agent import BaseAgent


class _Agent(BaseAgent):
    def _setup_agent(self):  # pragma: no cover
        pass

    def run_iteration(self):  # pragma: no cover
        return 1.0


@pytest.fixture
def bare_root(monkeypatch, tmp_path):
    """A root logger as in a fresh agent process: WARNING level, urllib3
    unset. Handlers are cleared in _make (pytest adds its capture handlers
    to root after fixtures run)."""
    root = logging.getLogger()
    monkeypatch.setattr(root, "level", logging.WARNING)
    monkeypatch.setattr(logging.getLogger("urllib3"), "level", logging.NOTSET)
    yield tmp_path
    # drop the handler configure_root_logging added; keep pytest's own
    root.handlers[:] = [h for h in root.handlers if isinstance(h, LogCaptureHandler)]


def _make(capsys, agent_id, tmp, **kw):
    """Construct an agent and drop the lines its constructor logged."""
    logging.getLogger().handlers[:] = []
    agent = _Agent(agent_id=agent_id, shared_dir=tmp, **kw)
    capsys.readouterr()
    return agent


def _lines(capsys):
    out = capsys.readouterr()
    return [l for l in (out.out + out.err).splitlines() if l.strip()]


def test_one_line_per_record(bare_root, capsys):
    agent = _make(capsys, "t1", bare_root, log_level="INFO")
    agent.logger.info("hello once")
    lines = _lines(capsys)
    assert len(lines) == 1
    assert lines[0].endswith("t1 - _Agent[t1] - INFO - hello once")


def test_constructing_twice_does_not_duplicate(bare_root, capsys):
    _make(capsys, "t2", bare_root)
    agent = _make(capsys, "t2", bare_root)
    agent.logger.info("again")
    assert len(_lines(capsys)) == 1


def test_module_logger_appears_once(bare_root, capsys):
    _make(capsys, "t3", bare_root)
    logging.getLogger("MoneroRPC").info("from a helper")
    lines = _lines(capsys)
    assert len(lines) == 1
    assert lines[0].endswith("MoneroRPC - INFO - from a helper")


def test_info_level_suppresses_debug_and_urllib3(bare_root, capsys):
    agent = _make(capsys, "t4", bare_root, log_level="INFO")
    agent.logger.debug("hidden")
    logging.getLogger("MoneroRPC").debug("hidden too")
    logging.getLogger("urllib3.connectionpool").debug("GET /json_rpc")
    assert _lines(capsys) == []
    assert logging.getLogger().level == logging.INFO


def test_debug_level_shows_debug(bare_root, capsys):
    agent = _make(capsys, "t5", bare_root, log_level="DEBUG")
    agent.logger.debug("shown")
    logging.getLogger("urllib3.connectionpool").debug("GET /json_rpc")
    lines = _lines(capsys)
    assert len(lines) == 2
    assert any("GET /json_rpc" in l for l in lines)


def test_only_base_agent_configures_root_logging():
    """A main() with its own basicConfig re-adds the second (root-format) line
    and a level that ignores --log-level."""
    import pathlib
    offenders = [str(p) for p in pathlib.Path(__file__).parent.rglob("*.py")
                 if p.name not in ("base_agent.py", "test_agent_logging.py")
                 and "logging.basicConfig(" in p.read_text()
                 and "__main__" not in p.read_text()]
    assert offenders == []


def test_distributor_does_not_dump_batch_destinations():
    import pathlib
    src = (pathlib.Path(__file__).parent / "miner_distributor" / "agent.py").read_text()
    assert "json.dumps(tx_params" not in src
