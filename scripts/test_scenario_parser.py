"""Tests for scripts/scenario_parser.py (compact scenario -> expanded config).

Scope: the public expansion pipeline (parse_scenario -> expand_scenario) plus
the pure structural helpers it relies on (parse_range_pattern,
parse_stagger_value, expand_stagger). These pin structural
invariants of the expansion output so the planned expand_scenario refactor keeps
the same public behavior. No engine / Shadow / daemon.

expand_scenario prints guardrail/calibration notes to stdout; tests capture and
ignore that (capsys) - the return value is the contract, not the chatter.
"""
import io
import contextlib

import pytest

from scripts.scenario_parser import (
    parse_scenario,
    expand_scenario,
    parse_range_pattern,
    parse_stagger_value,
    expand_stagger,
)


# A deliberately small scenario mined from the shape of test_configs/*.scenario.yaml
# (topo300 / 20260511_200u_800r): 3 miners + 4 users + a script-only distributor.
# Kept tiny so expansion is fast and the arithmetic is checkable by hand.
SMALL_SCENARIO = """
general:
  stop_time: 2h
  simulation_seed: 12345
  bootstrap_end_time: auto
network:
  path: gml_processing/test.gml
  peer_mode: Dynamic
agents:
  miner-{001..003}:
    daemon: monerod
    wallet: monero-wallet-rpc
    script: agents.autonomous_miner
    start_time: 0s
    start_time_stagger: 1s
    hashrate: [40, 30, 30]
  user-{001..004}:
    daemon: monerod
    wallet: monero-wallet-rpc
    script: agents.regular_user
    start_time: 600s
    transaction_interval: 300
    activity_start_time: auto
  miner-distributor:
    script: agents.miner_distributor
    wait_time: auto
"""


def _expand(text, seed=12345):
    """parse+expand, swallowing the guardrail prints."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        scenario = parse_scenario(text)
        config = expand_scenario(scenario, seed=seed)
    return config


def _plain(obj):
    """Recursively convert OrderedDicts to plain dicts for comparison."""
    if hasattr(obj, "items"):
        return {k: _plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_plain(i) for i in obj]
    return obj


# ---------------------------------------------------------------------------
# parse_range_pattern
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("pattern, expected", [
    ("miner-{001..005}", ("miner-", "{:03d}", 1, 5)),   # zero-padded width
    ("user-{1..100}", ("user-", "{}", 1, 100)),         # unpadded
    ("spy-{01..10}", ("spy-", "{:02d}", 1, 10)),
    ("relay-{001}", ("relay-", "{:03d}", 1, 1)),        # single-value brace
])
def test_parse_range_pattern(pattern, expected):
    assert parse_range_pattern(pattern) == expected


@pytest.mark.parametrize("pattern", ["miner-distributor", "simulation-monitor", "plain"])
def test_parse_range_pattern_non_range_returns_none(pattern):
    assert parse_range_pattern(pattern) is None


# ---------------------------------------------------------------------------
# parse_stagger_value + expand_stagger (the stagger arithmetic primitives)
# ---------------------------------------------------------------------------
def test_parse_stagger_value_linear_from_duration_string():
    assert parse_stagger_value("5s", 3, 1) == ("linear", {"interval": 5})


def test_parse_stagger_value_random_range():
    stype, cfg = parse_stagger_value({"range": [10, 30]}, 4, 999)
    assert stype == "random"
    assert cfg == {"min": 10, "max": 30, "seed": 999}


def test_parse_stagger_value_list_length_mismatch_raises():
    with pytest.raises(ValueError, match="doesn't match agent count"):
        parse_stagger_value([1, 2, 3], 4, 1)


def test_expand_stagger_linear_arithmetic():
    # base 100s + i*5, three agents.
    assert expand_stagger(100, "linear", {"interval": 5}, 3, 0, 1) == [100, 105, 110]


def test_expand_stagger_random_is_seed_deterministic():
    stype, cfg = parse_stagger_value({"range": [10, 30]}, 4, 999)
    a = expand_stagger(0, stype, cfg, 4, 0, 999)
    b = expand_stagger(0, stype, cfg, 4, 0, 999)
    assert a == b
    assert len(a) == 4
    assert all(10 <= v <= 30 for v in a)


# ---------------------------------------------------------------------------
# expand_scenario: structural invariants on the small fixture.
# ---------------------------------------------------------------------------
def test_expand_scenario_agent_counts_and_ids():
    config = _expand(SMALL_SCENARIO)
    assert list(config.keys()) == ["general", "network", "agents"]
    agents = config["agents"]
    # 3 miners + 4 users + 1 distributor singleton, then the 6 fallback seeds
    # that auto mode writes last.
    assert len(agents) == 14
    assert list(agents.keys()) == [
        "miner-001", "miner-002", "miner-003",
        "user-001", "user-002", "user-003", "user-004",
        "miner-distributor",
    ] + SEED_IDS


def test_expand_scenario_miner_start_time_stagger_arithmetic():
    agents = _expand(SMALL_SCENARIO)["agents"]
    # start_time stagger of 1s across the miner group: 0s, 1s, 2s.
    assert agents["miner-001"]["start_time"] == "0s"
    assert agents["miner-002"]["start_time"] == "1s"
    assert agents["miner-003"]["start_time"] == "2s"


def test_expand_scenario_hashrate_list_distributed_per_agent():
    agents = _expand(SMALL_SCENARIO)["agents"]
    assert agents["miner-001"]["hashrate"] == 40
    assert agents["miner-002"]["hashrate"] == 30
    assert agents["miner-003"]["hashrate"] == 30


def test_expand_scenario_u32_time_fields_are_plain_ints():
    # Rust parser wants these as u32 (plain int seconds), while start_time et al.
    # stay as "Ns" duration strings. Pin that type split ("u32 clamping").
    agents = _expand(SMALL_SCENARIO)["agents"]
    u = agents["user-001"]
    assert isinstance(u["transaction_interval"], int)
    assert isinstance(u["activity_start_time"], int)   # resolved from 'auto'
    assert u["activity_start_time"] != "auto"
    assert isinstance(u["start_time"], str) and u["start_time"].endswith("s")
    # singleton distributor: wait_time 'auto' -> int seconds.
    assert isinstance(agents["miner-distributor"]["wait_time"], int)


def test_expand_scenario_user_activity_times_are_staggered_and_ordered():
    agents = _expand(SMALL_SCENARIO)["agents"]
    times = [agents[f"user-{i:03d}"]["activity_start_time"] for i in range(1, 5)]
    # Non-decreasing stagger across the user group (first is the base).
    assert times == sorted(times)


def test_expand_scenario_is_deterministic_given_a_seed():
    a = _plain(_expand(SMALL_SCENARIO, seed=777))
    b = _plain(_expand(SMALL_SCENARIO, seed=777))
    assert a == b


def test_expand_scenario_passes_through_network_and_general():
    config = _expand(SMALL_SCENARIO)
    assert config["network"] == {"path": "gml_processing/test.gml", "peer_mode": "Dynamic"}
    # bootstrap_end_time: auto is resolved to a concrete duration string.
    assert config["general"]["bootstrap_end_time"] != "auto"
    assert config["general"]["simulation_seed"] == 12345


def test_expand_scenario_relay_group_daemon_only():
    # A daemon-only relay group (no wallet/script) still expands with staggered
    # start times and no wallet key. Seeds off: this test is about the group.
    scenario = """
general:
  stop_time: 1h
  bootstrap_end_time: auto
  fallback_seeds: "off"
network:
  path: g.gml
  peer_mode: Dynamic
agents:
  relay-{001..003}:
    daemon: monerod
    start_time: 0s
    start_time_stagger: 5s
"""
    agents = _expand(scenario)["agents"]
    assert len(agents) == 3
    assert agents["relay-001"]["start_time"] == "0s"
    assert agents["relay-002"]["start_time"] == "5s"
    assert agents["relay-003"]["start_time"] == "10s"
    assert "wallet" not in agents["relay-001"]


def test_expand_scenario_turnover_key_is_passed_through_verbatim():
    # Gap G2: `turnover` is an unrecognized per-group scalar to the parser
    # (not a time field, not a `_stagger` field) -> copied verbatim to every
    # agent in the group, same as any other pass-through key. Seeds off: this
    # test is about the group.
    scenario = """
general:
  stop_time: 1h
  bootstrap_end_time: auto
  fallback_seeds: "off"
network:
  path: g.gml
  peer_mode: Dynamic
agents:
  relay-{001..003}:
    daemon: monerod
    start_time: 0s
    start_time_stagger: 5s
    turnover: true
"""
    agents = _expand(scenario)["agents"]
    assert len(agents) == 3
    for i in range(1, 4):
        assert agents[f"relay-{i:03d}"]["turnover"] is True


# ---------------------------------------------------------------------------
# Fallback seeds written into the expanded config (auto mode)
# ---------------------------------------------------------------------------

SEED_IDS = [f"monero-seed-{i:03d}" for i in range(1, 7)]


_expand_text = _expand


def _with_general_line(line):
    return SMALL_SCENARIO.replace("general:\n", f"general:\n  {line}\n", 1)


def _with_agent_lines(lines):
    return SMALL_SCENARIO.replace("agents:\n", "agents:\n" + lines, 1)


@pytest.mark.parametrize("line", [None, "fallback_seeds: auto"])
def test_seeds_added_in_auto_mode(line):
    cfg = _expand_text(_with_general_line(line) if line else SMALL_SCENARIO)
    assert list(cfg['agents'])[-6:] == SEED_IDS
    for i, sid in enumerate(SEED_IDS):
        assert dict(cfg['agents'][sid]) == {'daemon': 'monerod', 'start_time': f'{i}s'}


@pytest.mark.parametrize("line", [
    "fallback_seeds: custom", 'fallback_seeds: "off"', "fallback_seeds: off",
])
def test_seeds_not_added_when_off_or_custom(line):
    cfg = _expand_text(_with_general_line(line))
    assert not any(a.startswith("monero-seed-") for a in cfg['agents'])


def test_seeds_partial_declaration_fills_missing():
    cfg = _expand_text(_with_agent_lines(
        "  monero-seed-{001..003}:\n    daemon: monerod-sim\n"
        "    start_time: 0s\n    start_time_stagger: 1s\n"
        "  monero-seed-005:\n    daemon: /opt/custom/monerod\n    start_time: 9s\n"
    ))
    for sid in SEED_IDS[:3]:
        assert cfg['agents'][sid]['daemon'] == 'monerod-sim'
    assert cfg['agents']['monero-seed-005']['daemon'] == '/opt/custom/monerod'
    assert cfg['agents']['monero-seed-005']['start_time'] == '9s'
    assert dict(cfg['agents']['monero-seed-004']) == {'daemon': 'monerod', 'start_time': '3s'}
    assert dict(cfg['agents']['monero-seed-006']) == {'daemon': 'monerod', 'start_time': '5s'}
    assert sum(1 for a in cfg['agents'] if a.startswith("monero-seed-")) == 6


def test_seeds_declared_group_untouched():
    cfg = _expand_text(_with_agent_lines(
        "  monero-seed-{001..006}:\n    daemon: monerod-sim\n"
        "    start_time: 0s\n    start_time_stagger: 1s\n"
    ))
    for i, sid in enumerate(SEED_IDS):
        assert cfg['agents'][sid]['daemon'] == 'monerod-sim'
        assert cfg['agents'][sid]['start_time'] == f'{i}s'
    assert sum(1 for a in cfg['agents'] if a.startswith("monero-seed-")) == 6


def test_seed_phase_changes_nothing_else():
    with_seeds = _expand_text(SMALL_SCENARIO)
    without = _expand_text(_with_general_line('fallback_seeds: custom'))
    other = {k: v for k, v in with_seeds['agents'].items()
             if not k.startswith("monero-seed-")}
    assert other == dict(without['agents'])
    g1, g2 = dict(with_seeds['general']), dict(without['general'])
    g1.pop('fallback_seeds', None)
    g2.pop('fallback_seeds', None)
    assert g1 == g2


# ---------------------------------------------------------------------------
# GEN-5: typos in a scenario are errors, not silently dropped
# ---------------------------------------------------------------------------
def _scenario(agents_yaml, extra_top=""):
    return (
        "general:\n  stop_time: 2h\nnetwork:\n  path: gml_processing/test.gml\n"
        "agents:\n" + agents_yaml + extra_top
    )


def test_stagger_key_without_its_base_key_is_an_error():
    text = _scenario(
        "  relay-{001..003}:\n    daemon: monerod\n    start_time: 10m\n"
        "    start_tme_stagger: 2s\n"
    )
    with pytest.raises(ValueError, match="start_tme_stagger.*start_tme"):
        expand_scenario(parse_scenario(text))


def test_stagger_key_with_its_base_key_still_works():
    text = _scenario(
        "  relay-{001..003}:\n    daemon: monerod\n    start_time: 10m\n"
        "    start_time_stagger: 2s\n"
    )
    cfg = expand_scenario(parse_scenario(text))
    assert [cfg["agents"][f"relay-00{i}"]["start_time"] for i in (1, 2, 3)] == ["600s", "602s", "604s"]


def test_unknown_timing_key_is_an_error():
    text = _scenario("  relay-001:\n    daemon: monerod\n", "timing:\n  user_spawn_strat: 1h\n")
    with pytest.raises(ValueError, match="user_spawn_strat"):
        parse_scenario(text)


def test_known_timing_keys_still_parse():
    text = _scenario(
        "  relay-001:\n    daemon: monerod\n",
        "timing:\n  user_spawn_start: 1h\n  bootstrap_end_time: 2h\n"
        "  md_start_time: 2h\n  activity_start_time: 3h\n",
    )
    assert parse_scenario(text).timing_overrides.user_spawn_start == "1h"


def test_unknown_top_level_scenario_key_is_an_error():
    text = _scenario("  relay-001:\n    daemon: monerod\n", "netwrok:\n  path: x.gml\n")
    with pytest.raises(ValueError, match="netwrok"):
        parse_scenario(text)


# ---------------------------------------------------------------------------
# GEN-13: the scenario `type:` shorthand is gone, and so is the parser's
# native_preemption rule (the generator applies it to every config)
# ---------------------------------------------------------------------------
def test_type_shorthand_is_not_interpreted():
    import scripts.scenario_parser as sp

    assert not hasattr(sp, "AGENT_TYPE_DEFAULTS")
    assert not hasattr(sp, "apply_type_defaults")
    cfg = expand_scenario(parse_scenario(_scenario("  spy-{01..02}:\n    type: spy\n")))
    # passed through untouched; the Rust loader rejects it as an unknown key
    assert cfg["agents"]["spy-01"] == {"type": "spy"}


def test_parser_does_not_inject_native_preemption(capsys):
    text = _scenario("  relay-{001..120}:\n    daemon: monerod\n    start_time: 10m\n")
    cfg = expand_scenario(parse_scenario(text))
    assert "native_preemption" not in cfg["general"]
    assert "native_preemption" not in capsys.readouterr().out


def test_explicit_native_preemption_passes_through():
    text = _scenario("  relay-{001..120}:\n    daemon: monerod\n    start_time: 10m\n")
    text = text.replace("stop_time: 2h\n", "stop_time: 2h\n  native_preemption: false\n")
    assert expand_scenario(parse_scenario(text))["general"]["native_preemption"] is False


def test_raising_transaction_interval_to_the_calibrated_minimum_prints_a_note(capsys):
    text = _scenario(
        "  miner-001:\n    daemon: monerod\n    wallet: monero-wallet-rpc\n"
        "    script: agents.autonomous_miner\n    hashrate: 10\n    start_time: 0s\n"
        "  user-{001..400}:\n    daemon: monerod\n    wallet: monero-wallet-rpc\n"
        "    script: agents.regular_user\n    start_time: 20m\n"
        "    activity_start_time: auto\n    transaction_interval: 1\n"
    )
    expand_scenario(parse_scenario(text))
    out = capsys.readouterr().out
    assert "transaction_interval=1s is below the calibrated safe minimum" in out, out
    assert "bumping" in out
