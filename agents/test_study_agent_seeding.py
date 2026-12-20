"""AGT-12: eclipse_fakepeer, eclipse_injector and spy_proxy draw their peer ids,
record samples and dial order from a per-agent RNG seeded from SIMULATION_SEED +
agent id, so a run repeats. No sockets, no Shadow: each agent's _setup_agent is
run with its server/poll threads stubbed out."""
import sys

import pytest

from agents import base_agent, eclipse_fakepeer, eclipse_injector, spy_proxy


class _NoThread:
    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


def _setup(monkeypatch, tmp_path, module, agent_id):
    """Run module.main() up to _setup_agent and return the agent."""
    monkeypatch.setattr(sys, "argv", ["x", "--id", agent_id, "--shared-dir", str(tmp_path)])
    monkeypatch.setattr(module.threading, "Thread", _NoThread)
    got = []
    monkeypatch.setattr(base_agent.BaseAgent, "run", lambda self: got.append(self))
    module.main()
    agent = got[0]
    if module is spy_proxy:
        def fake_resolve(self):
            self._backends, self._fleet = [], ["10.0.0.%d" % i for i in range(1, 40)]
            self._honest_peers = [("10.1.0.%d" % i, 18080) for i in range(1, 80)]
        monkeypatch.setattr(type(agent), "_resolve_backends", fake_resolve)
        monkeypatch.setattr(type(agent), "_poll_backend", lambda self: None)
    agent._setup_agent()
    return agent


def _draws(monkeypatch, tmp_path, module, agent_id):
    a = _setup(monkeypatch, tmp_path, module, agent_id)
    out = [a._cfg.peer_id]
    if module is eclipse_injector:
        out += a._attacker_records()
    elif module is spy_proxy:
        out += [a._cfg.ping_peer_id] + a._records()
        t = list(a._honest_peers)
        a._rng.shuffle(t)
        out += t
    else:
        out += a._rng.sample(range(1000), 20)
    out.append(repr(eclipse_injector._peerlist_arr(a._cfg)))
    return out


MODULES = [eclipse_fakepeer, eclipse_injector, spy_proxy]


@pytest.mark.parametrize("module", MODULES)
def test_same_id_and_seed_repeat(monkeypatch, tmp_path, module):
    monkeypatch.setenv("SIMULATION_SEED", "7")
    a = _draws(monkeypatch, tmp_path, module, "agent-001")
    b = _draws(monkeypatch, tmp_path, module, "agent-001")
    assert a == b


@pytest.mark.parametrize("module", MODULES)
def test_different_id_or_seed_differs(monkeypatch, tmp_path, module):
    monkeypatch.setenv("SIMULATION_SEED", "7")
    a = _draws(monkeypatch, tmp_path, module, "agent-001")
    assert a != _draws(monkeypatch, tmp_path, module, "agent-002")
    monkeypatch.setenv("SIMULATION_SEED", "8")
    assert a != _draws(monkeypatch, tmp_path, module, "agent-001")


def test_peerlist_arr_uses_cfg_rng(monkeypatch):
    import random as _r
    monkeypatch.setattr(eclipse_injector.time, "time", lambda: 1000.0)
    recs = [("10.0.0.%d" % i, 18080) for i in range(1, 100)]

    def run(seed):
        cfg = eclipse_injector.InjectorConfig(
            network_id=b"\x00" * 16, peer_id=1, my_port=18080,
            records_fn=lambda: recs, max_records=20, rng=_r.Random(seed))
        return repr(eclipse_injector._peerlist_arr(cfg))

    assert run(1) == run(1)
    assert run(1) != run(2)


def test_mix_records_rng_is_reproducible():
    import random as _r
    fleet = [("1.1.1.%d" % i, 1) for i in range(60)]
    honest = [("2.2.2.%d" % i, 1) for i in range(60)]
    a = spy_proxy.mix_records(fleet, honest, 50, 0.5, _r.Random(3))
    assert a == spy_proxy.mix_records(fleet, honest, 50, 0.5, _r.Random(3))
    assert a != spy_proxy.mix_records(fleet, honest, 50, 0.5, _r.Random(4))
