#!/usr/bin/env python3
"""
Scenario parser for compact monerosim configuration files.

Parses scenario.yaml (compact format) and expands to full monerosim.expanded.yaml.

Example scenario.yaml:
```yaml
general:
  stop_time: auto  # Calculated based on scenario
  simulation_seed: 12345
  bootstrap_end_time: auto
  # ... other general settings

network:
  path: gml_processing/1200_nodes_caida_with_loops.gml
  peer_mode: Dynamic

# Optional: explicit timing overrides (all fields optional)
timing:
  user_spawn_start: 14h       # When users start spawning (default: 20m batched)
  bootstrap_end_time: 20h     # When bootstrap ends (default: auto-calc)
  md_start_time: 18h          # When miner distributor starts (default: bootstrap_end)
  activity_start_time: 20h    # When users start transacting (default: md_start + 1h)

agents:
  miner-{001..005}:
    daemon: monerod
    wallet: monero-wallet-rpc
    script: agents.autonomous_miner
    start_time: 0s
    start_time_stagger: 1s
    hashrate: [30, 25, 25, 10, 10]
    can_receive_distributions: true

  user-{001..100}:
    daemon: monerod
    wallet: monero-wallet-rpc
    script: agents.regular_user
    start_time: 0s
    start_time_stagger: auto  # Uses batched for large counts
    transaction_interval: 60
    activity_start_time: auto
    can_receive_distributions: true

  miner-distributor:
    script: agents.miner_distributor
    wait_time: auto
```
"""

import re
import random
from typing import Dict, Any, List, Tuple, Optional
from collections import OrderedDict
from dataclasses import dataclass, field

try:
    import monerosim_yaml
    from generate_config import parse_duration, calculate_activity_start_times
    from calibrate import compute_stagger, disable_auto_calibration, compute_safe_interval, compute_safe_poll_interval, estimate_wall_time_s, max_safe_users
    from timing_constants import (
        MIN_BOOTSTRAP_END_TIME_S, BOOTSTRAP_BUFFER_PERCENT, FUNDING_PERIOD_S,
        DEFAULT_AUTO_THRESHOLD, DEFAULT_INITIAL_DELAY_S, DEFAULT_BATCH_INTERVAL_S,
        DEFAULT_INITIAL_BATCH_SIZE, DEFAULT_GROWTH_FACTOR, DEFAULT_MAX_BATCH_SIZE,
        DEFAULT_INTRA_BATCH_STAGGER_S, DEFAULT_UPGRADE_STAGGER_S,
        DEFAULT_DAEMON_RESTART_GAP_S, DEFAULT_WALLET_RESTART_GAP_S,
        LARGE_SIM_NATIVE_PREEMPTION_THRESHOLD,
    )
except ImportError:
    from . import monerosim_yaml
    from .generate_config import parse_duration, calculate_activity_start_times
    from .calibrate import compute_stagger, disable_auto_calibration, compute_safe_interval, compute_safe_poll_interval, estimate_wall_time_s, max_safe_users
    from .timing_constants import (
        MIN_BOOTSTRAP_END_TIME_S, BOOTSTRAP_BUFFER_PERCENT, FUNDING_PERIOD_S,
        DEFAULT_AUTO_THRESHOLD, DEFAULT_INITIAL_DELAY_S, DEFAULT_BATCH_INTERVAL_S,
        DEFAULT_INITIAL_BATCH_SIZE, DEFAULT_GROWTH_FACTOR, DEFAULT_MAX_BATCH_SIZE,
        DEFAULT_INTRA_BATCH_STAGGER_S, DEFAULT_UPGRADE_STAGGER_S,
        DEFAULT_DAEMON_RESTART_GAP_S, DEFAULT_WALLET_RESTART_GAP_S,
        LARGE_SIM_NATIVE_PREEMPTION_THRESHOLD,
    )


AGENT_TYPE_DEFAULTS = {
    "miner": {
        "daemon": True,
        "wallet": True,
        "script": True,
        "daemon_options": {"start-mining": True},
    },
    "user": {
        "daemon": True,
        "wallet": True,
        "script": True,
    },
    "relay": {
        "daemon": True,
    },
    "spy": {
        "daemon": True,
        "daemon_options": {"out-peers": 0},
    },
    "distributor": {
        "daemon": True,
        "wallet": True,
        "script": True,
    },
    "monitor": {
        "daemon": True,
        "wallet": True,
        "script": True,
    },
}


def apply_type_defaults(properties: Dict[str, Any]) -> Dict[str, Any]:
    """Apply type-based defaults to agent properties.

    If a ``type`` key is present, its value is looked up in
    :data:`AGENT_TYPE_DEFAULTS` and the defaults are deep-merged beneath
    the explicit properties (explicit always wins).  The ``type`` key is
    removed from the output so the Rust engine never sees it.

    Args:
        properties: Agent properties dict (will be mutated).

    Returns:
        The same dict with defaults merged and ``type`` removed.

    Raises:
        ValueError: If the type is not recognised.
    """
    agent_type = properties.pop("type", None)
    if agent_type is None:
        return properties

    if agent_type not in AGENT_TYPE_DEFAULTS:
        valid = ", ".join(sorted(AGENT_TYPE_DEFAULTS))
        raise ValueError(
            f"Unknown agent type '{agent_type}'. Valid types: {valid}"
        )

    defaults = AGENT_TYPE_DEFAULTS[agent_type]

    for key, default_value in defaults.items():
        if key not in properties:
            properties[key] = default_value
        elif isinstance(default_value, dict) and isinstance(properties[key], dict):
            # Deep-merge nested dicts: default keys as base, explicit wins
            merged = dict(default_value)
            merged.update(properties[key])
            properties[key] = merged

    return properties


@dataclass
class AgentGroup:
    """Parsed agent group from scenario."""
    id_pattern: str           # e.g., "miner-{001..005}"
    id_prefix: str            # e.g., "miner-"
    id_format: str            # e.g., "{:03d}"
    start_index: int          # e.g., 1
    end_index: int            # e.g., 5
    count: int                # e.g., 5
    properties: Dict[str, Any]

    # Stagger tracking (filled during expansion)
    stagger_fields: Dict[str, Any] = field(default_factory=dict)

    def agent_ids(self) -> List[str]:
        """Generate list of agent IDs."""
        return [f"{self.id_prefix}{self.id_format.format(i)}"
                for i in range(self.start_index, self.end_index + 1)]


@dataclass
class TimingOverrides:
    """Explicit timing overrides from scenario file."""
    user_spawn_start: Optional[str] = None      # When users start spawning (e.g., "14h")
    bootstrap_end_time: Optional[str] = None    # When bootstrap ends (e.g., "20h")
    md_start_time: Optional[str] = None         # When miner distributor starts (e.g., "18h")
    activity_start_time: Optional[str] = None   # When users start transacting (e.g., "20h")


@dataclass
class ScenarioConfig:
    """Parsed scenario configuration."""
    general: Dict[str, Any]
    network: Dict[str, Any]
    agent_groups: List[AgentGroup]
    singleton_agents: Dict[str, Dict[str, Any]]
    timing_overrides: TimingOverrides = field(default_factory=TimingOverrides)
    # Optional `performance:` stanza — passes through verbatim to the
    # expanded config and is consumed by the Rust orchestrator.
    performance: Dict[str, Any] = field(default_factory=dict)

    # Calculated during expansion
    timing: Dict[str, int] = field(default_factory=dict)


def parse_range_pattern(pattern: str) -> Optional[Tuple[str, str, int, int]]:
    """
    Parse agent ID pattern with range syntax.

    Examples:
        "miner-{001..005}" -> ("miner-", "{:03d}", 1, 5)
        "user-{1..100}"    -> ("user-", "{}", 1, 100)
        "spy-{01..10}"     -> ("spy-", "{:02d}", 1, 10)

    Returns:
        (prefix, format_str, start, end) or None if not a range pattern
    """
    match = re.match(r'^(.+?)\{(\d+)\.\.(\d+)\}$', pattern)
    if not match:
        # Also handle single-value braces: "relay-{001}" -> same as "relay-{001..001}"
        single = re.match(r'^(.+?)\{(\d+)\}$', pattern)
        if not single:
            return None
        prefix = single.group(1)
        start_str = end_str = single.group(2)
    else:
        prefix = match.group(1)
        start_str = match.group(2)
        end_str = match.group(3)

    start = int(start_str)
    end = int(end_str)

    # Determine format based on zero-padding
    if start_str.startswith('0') and len(start_str) > 1:
        width = len(start_str)
        format_str = f"{{:0{width}d}}"
    else:
        format_str = "{}"

    return (prefix, format_str, start, end)


def parse_stagger_value(value: Any, count: int, seed: int) -> Tuple[str, Any]:
    """
    Parse stagger field value.

    Returns:
        (stagger_type, stagger_config)

    Stagger types:
        - "none": No stagger, all same value
        - "linear": Linear stagger (base + i * interval)
        - "batched": Batched spawning for large groups
        - "list": Explicit per-agent values
        - "random": Random value in range per agent
    """
    if value == "auto":
        if count >= DEFAULT_AUTO_THRESHOLD:
            return ("batched", {"auto": True})
        else:
            return ("linear", {"interval": DEFAULT_INTRA_BATCH_STAGGER_S})

    if value == "batched":
        return ("batched", {"auto": True})

    if isinstance(value, list):
        if len(value) == count:
            return ("list", value)
        else:
            raise ValueError(f"List length {len(value)} doesn't match agent count {count}")

    if isinstance(value, dict):
        if "range" in value:
            # Random range: {range: [10, 30]}
            return ("random", {"min": value["range"][0], "max": value["range"][1], "seed": seed})
        if "batch_sizes" in value:
            return ("batched", value)

    if isinstance(value, str):
        # Parse duration string like "5s", "1m"
        return ("linear", {"interval": parse_duration(value)})

    if isinstance(value, (int, float)):
        return ("linear", {"interval": int(value)})

    return ("none", value)


_SCENARIO_KEYS = {'general', 'network', 'agents', 'timing', 'performance'}
_TIMING_KEYS = {'user_spawn_start', 'bootstrap_end_time', 'md_start_time', 'activity_start_time'}


def parse_scenario(yaml_content: str) -> ScenarioConfig:
    """Parse scenario.yaml content into ScenarioConfig."""
    data = monerosim_yaml.load(yaml_content)

    unknown = sorted(set(data) - _SCENARIO_KEYS)
    if unknown:
        raise ValueError(
            f"unknown top-level scenario key(s): {', '.join(unknown)} "
            f"(expected: {', '.join(sorted(_SCENARIO_KEYS))})"
        )
    general = data.get('general', {})
    network = data.get('network', {})
    agents_raw = data.get('agents', {})
    timing_raw = data.get('timing') or {}
    unknown = sorted(set(timing_raw) - _TIMING_KEYS)
    if unknown:
        raise ValueError(
            f"unknown timing key(s): {', '.join(unknown)} "
            f"(expected: {', '.join(sorted(_TIMING_KEYS))})"
        )

    # Parse timing overrides
    timing_overrides = TimingOverrides(
        user_spawn_start=timing_raw.get('user_spawn_start'),
        bootstrap_end_time=timing_raw.get('bootstrap_end_time'),
        md_start_time=timing_raw.get('md_start_time'),
        activity_start_time=timing_raw.get('activity_start_time'),
    )

    agent_groups = []
    singleton_agents = {}

    for agent_id, props in agents_raw.items():
        range_info = parse_range_pattern(agent_id)

        if range_info:
            prefix, format_str, start, end = range_info
            count = end - start + 1

            group = AgentGroup(
                id_pattern=agent_id,
                id_prefix=prefix,
                id_format=format_str,
                start_index=start,
                end_index=end,
                count=count,
                properties=apply_type_defaults(props.copy()),
            )
            agent_groups.append(group)
        else:
            singleton_agents[agent_id] = apply_type_defaults(props.copy())

    return ScenarioConfig(
        general=general,
        network=network,
        agent_groups=agent_groups,
        singleton_agents=singleton_agents,
        timing_overrides=timing_overrides,
        performance=data.get('performance', {}),
    )


def calculate_batched_schedule(
    count: int,
    initial_delay_s: int = DEFAULT_INITIAL_DELAY_S,
    batch_interval_s: int = DEFAULT_BATCH_INTERVAL_S,
    initial_batch_size: int = DEFAULT_INITIAL_BATCH_SIZE,
    growth_factor: float = DEFAULT_GROWTH_FACTOR,
    max_batch_size: int = DEFAULT_MAX_BATCH_SIZE,
    intra_stagger_s: int = DEFAULT_INTRA_BATCH_STAGGER_S,
) -> List[int]:
    """
    Calculate batched start times for agents.

    Returns list of start times in seconds, one per agent.
    """
    schedule = []
    user_index = 0
    batch_num = 0
    current_batch_size = initial_batch_size

    while user_index < count:
        batch_size = min(current_batch_size, max_batch_size, count - user_index)
        batch_start_time = initial_delay_s + (batch_num * batch_interval_s)

        for i in range(batch_size):
            start_time = batch_start_time + (i * intra_stagger_s)
            schedule.append(start_time)
            user_index += 1

        batch_num += 1
        current_batch_size = int(current_batch_size * growth_factor)

    return schedule


def expand_stagger(
    base_value: Any,
    stagger_type: str,
    stagger_config: Any,
    count: int,
    global_offset: int = 0,
    seed: int = 12345,
) -> List[Any]:
    """
    Expand a value with stagger into per-agent values.

    Args:
        base_value: Base value (e.g., "1200s" for start_time)
        stagger_type: Type of stagger ("linear", "batched", "list", "random", "none")
        stagger_config: Configuration for stagger
        count: Number of agents
        global_offset: Offset for continuing staggers across groups
        seed: Random seed for reproducibility

    Returns:
        List of values, one per agent
    """
    if stagger_type == "none":
        return [base_value] * count

    if stagger_type == "list":
        return stagger_config

    if stagger_type == "random":
        rng = random.Random(seed)
        min_val = stagger_config["min"]
        max_val = stagger_config["max"]
        return [rng.randint(min_val, max_val) for _ in range(count)]

    # Parse base value to seconds if it's a time
    if isinstance(base_value, str) and any(base_value.endswith(u) for u in ['s', 'm', 'h']):
        base_seconds = parse_duration(base_value)
    else:
        base_seconds = base_value if isinstance(base_value, (int, float)) else 0

    if stagger_type == "linear":
        interval = stagger_config.get("interval", 0)
        return [base_seconds + (global_offset + i) * interval for i in range(count)]

    if stagger_type == "batched":
        # Always use explicit parameters - they have sensible defaults
        # This allows overrides (like user_spawn_start) to take effect
        schedule = calculate_batched_schedule(
            count,
            initial_delay_s=stagger_config.get("initial_delay", DEFAULT_INITIAL_DELAY_S),
            batch_interval_s=stagger_config.get("batch_interval", DEFAULT_BATCH_INTERVAL_S),
            initial_batch_size=stagger_config.get("initial_batch", DEFAULT_INITIAL_BATCH_SIZE),
            growth_factor=stagger_config.get("growth_factor", DEFAULT_GROWTH_FACTOR),
            max_batch_size=stagger_config.get("max_batch", DEFAULT_MAX_BATCH_SIZE),
            intra_stagger_s=stagger_config.get("intra_stagger", DEFAULT_INTRA_BATCH_STAGGER_S),
        )
        # Add base offset
        return [base_seconds + t for t in schedule]

    return [base_value] * count


# Fallback seed slots written into the expanded config in `auto` mode. Must
# match MONERO_FALLBACK_SEED_IPS in src/lib.rs (six mainnet IPs) and the
# values build_seed_agent uses in src/agent/fallback_seeds.rs.
FALLBACK_SEED_SLOTS = 6


def expand_scenario(scenario: ScenarioConfig, seed: int = 12345,
                    respect_safe_tx_interval: bool = True) -> Dict[str, Any]:
    """
    Expand scenario config into full monerosim expanded config structure.

    Returns:
        Full configuration dict ready for YAML output
    """
    config = OrderedDict()

    # Extract timing overrides
    overrides = scenario.timing_overrides
    user_spawn_start_s = parse_duration(overrides.user_spawn_start) if overrides.user_spawn_start else None

    # Phase pipeline (see the _* helpers below). Each phase owns one natural
    # section of the original monolithic expand_scenario; the orchestrator just
    # threads the shared state between them.
    total_nodes = _count_total_nodes(scenario)
    agents, bootstrap_participant_start_times = _expand_agent_groups(
        scenario, total_nodes, user_spawn_start_s, seed
    )
    _add_singleton_agents(scenario, agents)
    bootstrap_end_s, md_start_s, activity_start_s = _resolve_timing(
        scenario, overrides, bootstrap_participant_start_times, user_spawn_start_s
    )
    general = _resolve_general_section(scenario, total_nodes, bootstrap_end_s)
    _resolve_auto_agent_values(
        scenario, agents, total_nodes, activity_start_s, md_start_s,
        respect_safe_tx_interval
    )
    _add_fallback_seeds(general, agents)

    # Build final config
    config['general'] = general
    config['network'] = scenario.network
    if scenario.performance:
        config['performance'] = scenario.performance
    config['agents'] = agents

    return config


def _add_fallback_seeds(general: Dict[str, Any], agents) -> None:
    """Append the monero-seed-NNN slots the scenario did not declare (auto mode).

    Runs last so seeds never enter node-count calibration. The values match the
    Rust injector, so the generated Shadow config is unchanged; the expanded
    file just lists every host. `custom`, "off" and False (PyYAML's reading of
    an unquoted `off`) add nothing.
    """
    mode = general.get('fallback_seeds')
    if mode is None:
        mode = 'auto'
    if mode != 'auto':
        return
    for i in range(FALLBACK_SEED_SLOTS):
        agent_id = f"monero-seed-{i + 1:03d}"
        if agent_id not in agents:
            agents[agent_id] = OrderedDict(
                [('daemon', 'monerod'), ('start_time', f"{i}s")]
            )


def _count_total_nodes(scenario: ScenarioConfig) -> int:
    """Count agents that actually run monerod (scale-aware calibration input).

    Only daemon-running agents are tx-propagation targets; script-only
    singletons like miner-distributor / simulation-monitor must not inflate
    the node count used by compute_stagger / compute_safe_interval.
    """
    def _runs_daemon(props: Dict[str, Any]) -> bool:
        return any(k in props for k in ('daemon', 'daemon_0', 'daemon_1'))

    return (
        sum(g.count for g in scenario.agent_groups if _runs_daemon(g.properties))
        + sum(1 for p in scenario.singleton_agents.values() if _runs_daemon(p))
    )


def _expand_agent_groups(scenario: ScenarioConfig, total_nodes: int,
                         user_spawn_start_s, seed: int):
    """First pass: expand every agent group into individual agent entries.

    Returns ``(agents, bootstrap_participant_start_times)``.
    """
    # Track global stagger offsets for upgrade phases (continue across groups).
    # Daemon and wallet upgrades may happen at different times, so each tracks
    # its own offset.
    upgrade_stagger_offset = 0
    wallet_upgrade_stagger_offset = 0

    # Track timing for auto calculations
    # Only track start times of "bootstrap participants" - agents with activity_start_time: auto
    # Late-joining agents (with explicit activity_start_time) don't need to sync from genesis
    bootstrap_participant_start_times = []

    # First pass: expand agents and collect timing info
    agents = OrderedDict()

    for group in scenario.agent_groups:
        agent_ids = group.agent_ids()
        props = group.properties

        # Identify stagger fields (fields ending in _stagger)
        stagger_fields = {}
        base_fields = {}

        for key, value in list(props.items()):
            if key.endswith('_stagger'):
                base_key = key[:-8]  # Remove '_stagger'
                if base_key not in props:
                    raise ValueError(
                        f"agent group '{group.id_pattern}': '{key}' has no matching "
                        f"'{base_key}' (misspelled?)"
                    )
                stagger_fields[base_key] = value
            else:
                base_fields[key] = value

        # Add default staggers for multi-agent groups when not explicitly specified.
        # This prevents thundering herd issues (all agents spawning/upgrading simultaneously)
        # when the scenario omits _stagger fields.
        is_user_agent = 'regular_user' in str(props.get('script', ''))
        is_miner_agent = 'autonomous_miner' in str(props.get('script', ''))
        is_daemon_only = (
            ('daemon' in base_fields or 'daemon_0' in base_fields) and
            'wallet' not in base_fields and
            'script' not in base_fields
        )

        if group.count > 1:
            # Default start_time stagger: users get auto (batched/5s), miners get 1s, relay nodes get 5s
            if 'start_time' in base_fields and 'start_time' not in stagger_fields:
                if is_user_agent:
                    stagger_fields['start_time'] = 'auto'
                elif is_miner_agent:
                    stagger_fields['start_time'] = '1s'
                elif is_daemon_only:
                    stagger_fields['start_time'] = '5s'

            # Default activity_start_time stagger: prevents thundering herd when all
            # users start transacting simultaneously (wallet-rpc overload).
            # Uses calibration data if available, otherwise falls back to
            # interval/num_users (see docs/shadow-tx-stagger.md).
            # When activity_start_time is 'auto', stagger is applied during
            # auto-resolution via calculate_activity_start_times() which uses
            # compute_stagger(). Only apply stagger here for explicit values.
            if (is_user_agent and 'activity_start_time' in base_fields
                    and 'activity_start_time' not in stagger_fields
                    and base_fields.get('activity_start_time') != 'auto'):
                # transaction_interval may be a duration string ("2m", "30s")
                # in scenario YAML — compute_stagger expects integer seconds.
                # The per-agent string→int conversion happens later (line 573)
                # but that's after this stagger calculation.
                tx_interval = base_fields.get('transaction_interval', 60)
                if isinstance(tx_interval, str):
                    tx_interval = parse_duration(tx_interval)
                stagger_s = compute_stagger(group.count, tx_interval,
                                             num_nodes=total_nodes)
                stagger_fields['activity_start_time'] = f'{stagger_s}s'

            # Default upgrade stagger: 30s between each node's daemon_0_stop
            if 'daemon_0_stop' in base_fields and 'daemon_0_stop' not in stagger_fields:
                stagger_fields['daemon_0_stop'] = f'{DEFAULT_UPGRADE_STAGGER_S}s'

            # Same default for wallet phase upgrades
            if 'wallet_0_stop' in base_fields and 'wallet_0_stop' not in stagger_fields:
                stagger_fields['wallet_0_stop'] = f'{DEFAULT_UPGRADE_STAGGER_S}s'

        # Expand each field
        expanded_values = {}

        for key, value in base_fields.items():
            if key in stagger_fields:
                stagger_value = stagger_fields[key]
                stagger_type, stagger_config = parse_stagger_value(
                    stagger_value, group.count, seed
                )

                # Apply user_spawn_start override for user agent start_time
                if (key == 'start_time' and is_user_agent and user_spawn_start_s is not None):
                    if stagger_type == 'batched':
                        # Override initial_delay for batched schedule
                        if isinstance(stagger_config, dict):
                            stagger_config['initial_delay'] = user_spawn_start_s
                        else:
                            stagger_config = {'initial_delay': user_spawn_start_s}
                    elif stagger_type == 'linear':
                        # For linear stagger, set base value to user_spawn_start
                        value = f"{user_spawn_start_s}s"

                # Determine if this stagger continues across groups.
                # daemon_* and wallet_* phase fields continue (so cross-group
                # upgrades waterfall as expected); other staggers reset per-group.
                # Phase 0 _start is the agent's spawn time, so it doesn't
                # participate in upgrade stagger continuation.
                is_daemon_phase = key.startswith('daemon_') and (
                    'stop' in key or ('start' in key and '0' not in key)
                )
                is_wallet_phase = key.startswith('wallet_') and (
                    'stop' in key or ('start' in key and '0' not in key)
                )
                if is_daemon_phase:
                    offset = upgrade_stagger_offset
                elif is_wallet_phase:
                    offset = wallet_upgrade_stagger_offset
                else:
                    offset = 0

                expanded = expand_stagger(
                    value, stagger_type, stagger_config,
                    group.count, offset, seed
                )
                expanded_values[key] = expanded

                # Update global offset for phase fields
                if key.startswith('daemon_') and 'stop' in key:
                    upgrade_stagger_offset += group.count
                elif key.startswith('wallet_') and 'stop' in key:
                    wallet_upgrade_stagger_offset += group.count
            else:
                # No stagger - same value for all or list
                if isinstance(value, list) and len(value) == group.count:
                    expanded_values[key] = value
                else:
                    expanded_values[key] = [value] * group.count

        # Fields the Rust parser expects as String (accept duration syntax like "18000s")
        string_time_fields = {'start_time',
                              'daemon_0_start', 'daemon_0_stop',
                              'daemon_1_start', 'daemon_1_stop',
                              'wallet_0_start', 'wallet_0_stop',
                              'wallet_1_start', 'wallet_1_stop'}
        # Fields the Rust parser expects as u32 (plain integer seconds only)
        u32_time_fields = {'transaction_interval', 'activity_start_time', 'wait_time',
                           'poll_interval'}

        # Create individual agent entries
        for i, agent_id in enumerate(agent_ids):
            agent_config = OrderedDict()
            for key, values in expanded_values.items():
                val = values[i]
                if key in string_time_fields and isinstance(val, (int, float)):
                    agent_config[key] = f"{int(val)}s"
                elif key in u32_time_fields and isinstance(val, str) and val != 'auto':
                    # Convert duration strings like "5m" to plain integer seconds
                    agent_config[key] = parse_duration(val)
                else:
                    agent_config[key] = val

            agents[agent_id] = agent_config

            # Track start times for bootstrap timing calculation
            # Only count "bootstrap participants" - agents that need to sync from genesis
            # Late-joining agents (start_time > 1h OR explicit activity_start_time) don't affect bootstrap
            if 'start_time' in agent_config:
                st = agent_config['start_time']
                start_time_s = parse_duration(st) if isinstance(st, str) else st

                activity_st = agent_config.get('activity_start_time')
                # Bootstrap participants: start early (< 1h) AND have auto activity_start
                # OR are miners that start early (need to mine during bootstrap)
                # OR are daemon-only agents (relay nodes sync blockchain during bootstrap)
                is_early_start = start_time_s < 3600  # Within first hour
                has_auto_activity = activity_st == 'auto'
                is_early_miner = (is_early_start and
                                 agent_config.get('script') == 'agents.autonomous_miner')
                is_daemon_only_agent = (
                    ('daemon' in agent_config or 'daemon_0' in agent_config) and
                    'wallet' not in agent_config and
                    'script' not in agent_config
                )

                is_bootstrap_participant = is_early_start and (
                    has_auto_activity or is_early_miner or is_daemon_only_agent
                )

                if is_bootstrap_participant:
                    bootstrap_participant_start_times.append(start_time_s)

    return agents, bootstrap_participant_start_times


def _add_singleton_agents(scenario: ScenarioConfig, agents) -> None:
    """Add script-only singleton agents (miner-distributor, monitors, ...).

    Mutates ``agents`` in place, converting u32 duration-string fields to ints.
    """
    # Add singleton agents (with u32 duration conversion)
    u32_time_fields = {'transaction_interval', 'activity_start_time', 'wait_time',
                       'poll_interval'}
    for agent_id, props in scenario.singleton_agents.items():
        for key in props:
            if key.endswith('_stagger') and key[:-8] not in props:
                raise ValueError(
                    f"agent '{agent_id}': '{key}' has no matching '{key[:-8]}' (misspelled?)"
                )
        agent_config = {k: v for k, v in props.items() if not k.endswith('_stagger')}
        for key, val in agent_config.items():
            if key in u32_time_fields and isinstance(val, str) and val != 'auto':
                agent_config[key] = parse_duration(val)
        agents[agent_id] = agent_config


def _resolve_timing(scenario: ScenarioConfig, overrides,
                    bootstrap_participant_start_times, user_spawn_start_s):
    """Resolve bootstrap-end / md-start / activity-start times.

    Priority: explicit timing override > general-section value > auto-calc.
    Records the derived times on ``scenario.timing`` for the CLI summary and
    returns ``(bootstrap_end_s, md_start_s, activity_start_s)``.
    """
    # Calculate timing with override support
    # Priority: explicit override > auto-calculated
    last_bootstrap_spawn_s = max(bootstrap_participant_start_times) if bootstrap_participant_start_times else 0
    auto_bootstrap_end_s = max(MIN_BOOTSTRAP_END_TIME_S, int(last_bootstrap_spawn_s * (1 + BOOTSTRAP_BUFFER_PERCENT)))

    # 1. Bootstrap end time: use timing override, or general section value, or auto-calc
    #    The general section's bootstrap_end_time is also the Shadow-level setting,
    #    so it makes sense to use it for auto timing when no timing override exists.
    if overrides.bootstrap_end_time:
        bootstrap_end_s = parse_duration(overrides.bootstrap_end_time)
    elif scenario.general.get('bootstrap_end_time') and scenario.general.get('bootstrap_end_time') != 'auto':
        bootstrap_end_s = parse_duration(str(scenario.general['bootstrap_end_time']))
    else:
        bootstrap_end_s = auto_bootstrap_end_s

    # 2. Miner distributor start time: use override or default to bootstrap_end
    if overrides.md_start_time:
        md_start_s = parse_duration(overrides.md_start_time)
    else:
        md_start_s = bootstrap_end_s

    # 3. Activity start time: use override or default to md_start + funding period
    if overrides.activity_start_time:
        activity_start_s = parse_duration(overrides.activity_start_time)
    else:
        activity_start_s = md_start_s + FUNDING_PERIOD_S

    scenario.timing = {
        'last_bootstrap_spawn_s': last_bootstrap_spawn_s,
        'bootstrap_end_s': bootstrap_end_s,
        'md_start_s': md_start_s,
        'activity_start_s': activity_start_s,
        'user_spawn_start_s': user_spawn_start_s,
    }

    return bootstrap_end_s, md_start_s, activity_start_s


def _resolve_general_section(scenario: ScenarioConfig, total_nodes: int,
                             bootstrap_end_s: int) -> Dict[str, Any]:
    """Resolve 'auto' in the general section and auto-enable native_preemption.

    Returns a resolved copy of ``scenario.general`` (the original is not mutated).
    """
    # Resolve 'auto' values in general section
    general = scenario.general.copy()
    if general.get('bootstrap_end_time') == 'auto':
        general['bootstrap_end_time'] = f"{bootstrap_end_s // 3600}h" if bootstrap_end_s % 3600 == 0 else f"{bootstrap_end_s}s"

    # Auto-enable native_preemption for large sims to avoid monerod LMDB
    # resize stalls under cooperative scheduling. See timing_constants.py
    # for the failure mode this guards against. Caller can set
    # `general.native_preemption: false` explicitly to override.
    if total_nodes >= LARGE_SIM_NATIVE_PREEMPTION_THRESHOLD and 'native_preemption' not in general:
        print(f"Note: enabling native_preemption=true for large sim "
              f"({total_nodes} nodes >= {LARGE_SIM_NATIVE_PREEMPTION_THRESHOLD} threshold). "
              f"Set general.native_preemption: false to override.")
        general['native_preemption'] = True

    return general


def _resolve_auto_agent_values(scenario: ScenarioConfig, agents, total_nodes: int,
                               activity_start_s: int, md_start_s: int,
                               respect_safe_tx_interval: bool) -> None:
    """Resolve auto/derived per-agent values (mutates ``agents`` in place).

    Handles transaction_interval auto-resolution and the calibrated safe-minimum
    bump, staggered activity_start_time, auto poll_interval, the wall-time/cap
    guardrail warnings, and resolution of the remaining 'auto' phase fields
    (wait_time, daemon_/wallet_ start times).
    """
    # Collect user agents with auto activity_start_time for staggering.
    # Treat transaction_interval: 'auto' as a request to use the calibrator's
    # recommended minimum for this user count.
    user_agents_with_auto_activity = []
    auto_tx_interval = 60  # Baseline if no explicit value found.
    has_auto_tx_interval = False
    for agent_id, agent_config in agents.items():
        if agent_config.get('activity_start_time') == 'auto':
            is_user = 'regular_user' in str(agent_config.get('script', ''))
            if is_user:
                user_agents_with_auto_activity.append(agent_id)
                iv = agent_config.get('transaction_interval', 60)
                if iv == 'auto':
                    has_auto_tx_interval = True
                else:
                    # Singleton agents bypass the group-expansion path that
                    # converts duration strings to ints, so a "2m" can land
                    # here unparsed. compute_safe_interval needs a number.
                    if isinstance(iv, str):
                        iv = parse_duration(iv)
                    auto_tx_interval = iv

    # Resolve 'auto' and bump explicit values below the calibrated minimum.
    # The calibrator's safety factor accounts for wallet/daemon CPU contention
    # in Shadow that the bare verify-time benchmark doesn't capture; without
    # this, larger user counts overload the wallet-rpc and most wallets hang.
    num_auto_users = len(user_agents_with_auto_activity)
    if num_auto_users > 0:
        safe_interval = compute_safe_interval(num_auto_users, auto_tx_interval,
                                              num_nodes=total_nodes)
        bumped = safe_interval > auto_tx_interval
        if has_auto_tx_interval:
            print(f"Resolved transaction_interval=auto to {safe_interval}s "
                  f"(calibrated for {num_auto_users} users × {total_nodes} nodes).")
        elif bumped and respect_safe_tx_interval:
            print(f"Warning: transaction_interval={auto_tx_interval}s is below the "
                  f"calibrated safe minimum for {num_auto_users} users × "
                  f"{total_nodes} nodes; bumping to {safe_interval}s. "
                  f"Pass --no-safe-tx-interval (or set transaction_interval "
                  f"explicitly per agent) to override.")
        elif bumped:
            print(f"Note: transaction_interval={auto_tx_interval}s is below the "
                  f"calibrated safe minimum ({safe_interval}s) for {num_auto_users} "
                  f"users × {total_nodes} nodes, but --no-safe-tx-interval was set; "
                  f"keeping the user-specified value.")
        if has_auto_tx_interval or (bumped and respect_safe_tx_interval):
            auto_tx_interval = safe_interval
            for uid in user_agents_with_auto_activity:
                agents[uid]['transaction_interval'] = safe_interval

    # Calculate staggered activity start times (see docs/shadow-tx-stagger.md)
    user_activity_times = calculate_activity_start_times(
        num_users=num_auto_users,
        base_activity_start_s=activity_start_s,
        tx_interval=auto_tx_interval,
        num_nodes=total_nodes,
    )

    # Map user agent IDs to their staggered activity times
    user_activity_map = dict(zip(user_agents_with_auto_activity, user_activity_times))

    # Resolve auto poll_interval on agents that iterate every node
    # (simulation-monitor). Generates baseline event load proportional
    # to M / interval; if too frequent for the network size, Shadow
    # stalls during bootstrap.
    safe_poll = compute_safe_poll_interval(total_nodes)
    for agent_id, agent_config in agents.items():
        if agent_config.get('poll_interval') == 'auto':
            print(f"Resolved {agent_id}.poll_interval=auto to {safe_poll}s "
                  f"(calibrated for {total_nodes} nodes).")
            agent_config['poll_interval'] = safe_poll

    # Noob guardrail: warn when the estimated wall time looks longer than
    # the simulated duration, or when N exceeds the per-machine safe cap.
    # Power users with explicit (non-auto) settings for all agents aren't
    # in "noob mode" here; we still warn but don't modify their values.
    stop_time_raw = scenario.general.get('stop_time')
    if stop_time_raw and stop_time_raw != 'auto':
        try:
            stop_s = parse_duration(str(stop_time_raw))
        except Exception:
            stop_s = 0
    else:
        stop_s = 0
    if num_auto_users > 0:
        est_wall_s = estimate_wall_time_s(num_auto_users)
        cap = max_safe_users()
        est_ratio = (stop_s / est_wall_s) if est_wall_s > 0 else 0
        print(f"Estimated wall time for N={num_auto_users} users: "
              f"~{est_wall_s // 60} min "
              f"(stop_time={stop_s // 60} min, predicted ratio ≈ {est_ratio:.2f}).")
        if stop_s > 0 and est_wall_s > stop_s:
            print(f"⚠ Warning: estimated wall time exceeds stop_time. "
                  f"Consider reducing N or increasing stop_time.")
        if num_auto_users > cap:
            print(f"⚠ Warning: N={num_auto_users} exceeds the per-machine "
                  f"safe cap (~{cap} for this hardware). Expect stalls. "
                  f"Set transaction_interval / activity_start_time "
                  f"explicitly per agent to bypass auto-config.")

    # Resolve 'auto' in agents
    for agent_id, agent_config in agents.items():
        if agent_config.get('activity_start_time') == 'auto':
            # Use staggered time for users, base time for miners/others
            if agent_id in user_activity_map:
                agent_config['activity_start_time'] = user_activity_map[agent_id]
            else:
                agent_config['activity_start_time'] = activity_start_s
        if agent_config.get('wait_time') == 'auto':
            # Miner distributor uses md_start_s, not bootstrap_end_s
            agent_config['wait_time'] = md_start_s
        if agent_config.get('daemon_0_start') == 'auto':
            agent_config['daemon_0_start'] = agent_config.get('start_time', '0s')
        if agent_config.get('daemon_1_start') == 'auto':
            # daemon_1_start = daemon_0_stop + gap
            stop_time = agent_config.get('daemon_0_stop', '0s')
            if isinstance(stop_time, str):
                stop_s = parse_duration(stop_time)
            else:
                stop_s = stop_time
            agent_config['daemon_1_start'] = f"{stop_s + DEFAULT_DAEMON_RESTART_GAP_S}s"
        if agent_config.get('wallet_0_start') == 'auto':
            agent_config['wallet_0_start'] = agent_config.get('start_time', '0s')
        if agent_config.get('wallet_1_start') == 'auto':
            # wallet_1_start = wallet_0_stop + gap
            stop_time = agent_config.get('wallet_0_stop', '0s')
            if isinstance(stop_time, str):
                stop_s = parse_duration(stop_time)
            else:
                stop_s = stop_time
            agent_config['wallet_1_start'] = f"{stop_s + DEFAULT_WALLET_RESTART_GAP_S}s"


def format_time(seconds: int) -> str:
    """Format seconds to human-readable time string."""
    if seconds % 3600 == 0 and seconds >= 3600:
        return f"{seconds // 3600}h"
    elif seconds % 60 == 0 and seconds >= 60:
        return f"{seconds // 60}m"
    else:
        return f"{seconds}s"


def derive_expanded_filename(input_path: str) -> str:
    """Derive the expanded output filename from an input path.

    Convention:
        ``*.scenario.yaml`` → ``*.expanded.yaml``
        Otherwise           → ``<stem>.expanded.yaml``
    """
    from pathlib import Path as _Path
    p = _Path(input_path)
    if p.name.endswith('.scenario.yaml'):
        return str(p.with_name(p.name[:-len('.scenario.yaml')] + '.expanded.yaml'))
    return str(p.with_name(p.stem + '.expanded.yaml'))


# CLI interface
if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Expand scenario.yaml to full expanded config")
    parser.add_argument("input", help="Input scenario.yaml file")
    parser.add_argument("-o", "--output", default=None, help="Output file (default: derived from input name)")
    parser.add_argument("--seed", type=int, default=12345, help="Random seed")
    parser.add_argument("--no-calibrate", action="store_true",
                        help="Skip auto-calibration even if no calibration data exists")
    parser.add_argument("--no-safe-tx-interval", action="store_true",
                        help="Don't bump explicit transaction_interval values up to the "
                             "calibrated safe minimum (lets you keep e.g. 60s on 200 users "
                             "even though calibration says it'll overload wallet-rpc).")

    args = parser.parse_args()

    if args.no_calibrate:
        disable_auto_calibration()

    if args.output is None:
        args.output = derive_expanded_filename(args.input)

    with open(args.input) as f:
        scenario = parse_scenario(f.read())

    config = expand_scenario(scenario, seed=args.seed,
                              respect_safe_tx_interval=not args.no_safe_tx_interval)

    # Convert OrderedDicts to regular dicts for clean YAML output
    def to_plain_dict(obj):
        if isinstance(obj, OrderedDict):
            return {k: to_plain_dict(v) for k, v in obj.items()}
        elif isinstance(obj, dict):
            return {k: to_plain_dict(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [to_plain_dict(i) for i in obj]
        return obj

    plain_config = to_plain_dict(config)

    # Use the shared hand-rolled emitter (same serializer generate_config uses)
    # so scenario expansion has ONE emitter regardless of entry point.
    try:
        from config_generation.yaml_emit import config_to_yaml
    except ImportError:
        from .config_generation.yaml_emit import config_to_yaml
    with open(args.output, 'w') as f:
        f.write(config_to_yaml(plain_config) + "\n")

    # Read actual values from the generated config (not auto-calc timing)
    bootstrap_end_val = config['general'].get('bootstrap_end_time', '')
    if isinstance(bootstrap_end_val, str) and any(bootstrap_end_val.endswith(u) for u in ['s', 'm', 'h']):
        bootstrap_end_s = parse_duration(bootstrap_end_val)
    else:
        bootstrap_end_s = scenario.timing['bootstrap_end_s']

    activity_start_times = []
    for agent_config in config['agents'].values():
        ast = agent_config.get('activity_start_time')
        if ast is not None:
            if isinstance(ast, str) and any(ast.endswith(u) for u in ['s', 'm', 'h']):
                activity_start_times.append(parse_duration(ast))
            elif isinstance(ast, (int, float)):
                activity_start_times.append(int(ast))
    activity_start_s = min(activity_start_times) if activity_start_times else scenario.timing['activity_start_s']

    print(f"Expanded {args.input} -> {args.output}")
    print(f"  Agents: {len(config['agents'])}")
    print(f"  Bootstrap ends: {format_time(bootstrap_end_s)}")
    print(f"  Activity starts: {format_time(activity_start_s)}")
