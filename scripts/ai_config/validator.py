"""
Validator for monerosim YAML configurations.

Analyzes a config and produces a structured report describing what the
simulation will do. This report is used for:
1. Validating the config matches user intent
2. Providing feedback to the LLM for corrections
"""

import re
import sys
from pathlib import Path

try:
    from .. import monerosim_yaml
except ImportError:  # run as a script: python scripts/ai_config/validator.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import monerosim_yaml
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any, Tuple


_TIME_TOKEN_RE = re.compile(r'(\d+(?:\.\d+)?)(h|m|s)')


def parse_time_to_seconds(time_str: str) -> int:
    """Parse a time string to seconds.

    Accepts:
      - bare digit strings, interpreted as seconds ('18000' -> 18000)
      - a single unit, with optional decimal: '3h', '2.5h', '30m', '45s'
      - compound forms (units concatenated, no separators): '3h30s',
        '1h30m', '6h6m'

    Unit letters are case-insensitive ('2H' == '2h'), matching
    config_generation/timeline.py:parse_duration so the two sibling parsers
    stay in agreement (a scenario author shouldn't be tripped by '2H').

    Raises ValueError if the string cannot be parsed (e.g. unknown unit,
    garbage characters, or an empty string) instead of silently guessing.
    """
    if isinstance(time_str, (int, float)):
        return int(time_str)

    original = time_str
    time_str = str(time_str).strip().lower()

    if not time_str:
        raise ValueError(f"Empty time value: {original!r}")

    # Pure number (assume seconds)
    if time_str.isdigit():
        return int(time_str)

    total = 0.0
    pos = 0
    for match in _TIME_TOKEN_RE.finditer(time_str):
        if match.start() != pos:
            # Gap between tokens (or before the first token) -> garbage input.
            break
        value = float(match.group(1))
        unit = match.group(2)
        total += value * {'h': 3600, 'm': 60, 's': 1}[unit]
        pos = match.end()

    if pos != len(time_str):
        raise ValueError(
            f"Invalid time value: {original!r} "
            "(expected forms like '3h', '2.5h', '30m', '1h30m', or plain seconds like '18000')"
        )

    return int(total)


def seconds_to_human(seconds: int) -> str:
    """Convert seconds to human readable format like '3h 30m 45s'."""
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60

    parts = []
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if secs or not parts:
        parts.append(f"{secs}s")

    return " ".join(parts)


@dataclass
class AgentInfo:
    """Information about a single agent."""
    agent_id: str
    agent_type: str  # miner, user, spy, distributor, monitor, unknown
    daemon: Optional[str] = None
    wallet: Optional[str] = None
    script: Optional[str] = None
    start_time_s: int = 0
    hashrate: Optional[float] = None
    transaction_interval: Optional[int] = None
    activity_start_time_s: Optional[int] = None

    # Daemon phase info
    has_phases: bool = False
    daemon_0: Optional[str] = None
    daemon_0_start_s: Optional[int] = None
    daemon_0_stop_s: Optional[int] = None
    daemon_1: Optional[str] = None
    daemon_1_start_s: Optional[int] = None
    phase_gap_s: Optional[int] = None

    # Spy node info
    out_peers: Optional[int] = None
    in_peers: Optional[int] = None


@dataclass
class UpgradeInfo:
    """Information about upgrade scenario."""
    enabled: bool = False
    agents_with_phases: int = 0
    total_agents: int = 0
    v1_binary: Optional[str] = None
    v2_binary: Optional[str] = None
    upgrade_start_s: Optional[int] = None
    upgrade_end_s: Optional[int] = None
    min_stagger_s: Optional[int] = None
    max_stagger_s: Optional[int] = None
    avg_stagger_s: Optional[float] = None
    min_gap_s: Optional[int] = None
    agents_with_invalid_gap: List[str] = field(default_factory=list)


@dataclass
class ValidationReport:
    """Complete validation report for a monerosim config."""

    # Basic validity
    is_valid: bool = True
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    # Hard fork scenario: general.daemon_defaults carries fakechain-hard-forks
    has_hardfork_schedule: bool = False

    # Native mining scenario: general.mining.mode == 'native'
    has_native_mining: bool = False

    # General settings
    stop_time_s: int = 0
    bootstrap_end_time_s: int = 0
    simulation_seed: Optional[int] = None

    # Network
    network_type: Optional[str] = None
    peer_mode: Optional[str] = None

    # Agent counts
    total_agents: int = 0
    miner_count: int = 0
    user_count: int = 0
    spy_count: int = 0
    relay_count: int = 0
    has_distributor: bool = False
    has_monitor: bool = False

    # Miner stats
    total_hashrate: float = 0
    hashrate_distribution: Dict[str, float] = field(default_factory=dict)

    # User stats
    user_start_time_range: Tuple[int, int] = (0, 0)
    activity_start_time_range: Tuple[int, int] = (0, 0)

    # Spy node stats
    spy_connections: Dict[str, Tuple[int, int]] = field(default_factory=dict)  # agent_id -> (out, in)

    # Upgrade info
    upgrade: UpgradeInfo = field(default_factory=UpgradeInfo)

    # All agents
    agents: List[AgentInfo] = field(default_factory=list)

    def to_summary(self) -> str:
        """Generate a natural language summary of the config."""
        lines = []

        lines.append("## Configuration Summary\n")

        # Duration
        lines.append(f"**Duration:** {seconds_to_human(self.stop_time_s)}")
        lines.append(f"**Bootstrap period:** {seconds_to_human(self.bootstrap_end_time_s)}")
        if self.simulation_seed:
            lines.append(f"**Seed:** {self.simulation_seed}")
        lines.append("")

        # Network
        lines.append(f"**Network:** {self.network_type or 'default'}, {self.peer_mode or 'Dynamic'} peer mode")
        lines.append("")

        # Agents
        lines.append(f"**Total agents:** {self.total_agents}")
        lines.append(f"  - Miners: {self.miner_count} (total hashrate: {self.total_hashrate})")
        lines.append(f"  - Users: {self.user_count}")
        if self.spy_count:
            lines.append(f"  - Spy nodes: {self.spy_count}")
        if self.relay_count:
            lines.append(f"  - Relay nodes: {self.relay_count}")
        lines.append(f"  - Distributor: {'Yes' if self.has_distributor else 'NO (missing!)'}")
        lines.append(f"  - Monitor: {'Yes' if self.has_monitor else 'No'}")
        lines.append("")

        # Hashrate distribution
        if self.hashrate_distribution:
            lines.append("**Hashrate distribution:**")
            for agent_id, hr in sorted(self.hashrate_distribution.items()):
                lines.append(f"  - {agent_id}: {hr}")
            lines.append("")

        # User timing
        if self.user_count > 0:
            start_min, start_max = self.user_start_time_range
            act_min, act_max = self.activity_start_time_range
            lines.append(f"**User timing:**")
            lines.append(f"  - Start time: {seconds_to_human(start_min)} to {seconds_to_human(start_max)}")
            lines.append(f"  - Activity start: {seconds_to_human(act_min)} to {seconds_to_human(act_max)}")
            lines.append("")

        # Spy nodes
        if self.spy_connections:
            lines.append("**Spy nodes:**")
            for agent_id, (out_p, in_p) in self.spy_connections.items():
                lines.append(f"  - {agent_id}: {out_p} out-peers, {in_p} in-peers")
            lines.append("")

        # Upgrade scenario
        if self.upgrade.enabled:
            lines.append("**Upgrade scenario:**")
            lines.append(f"  - Agents with phases: {self.upgrade.agents_with_phases}/{self.upgrade.total_agents}")
            lines.append(f"  - Binary v1: {self.upgrade.v1_binary}")
            lines.append(f"  - Binary v2: {self.upgrade.v2_binary}")
            if self.upgrade.upgrade_start_s is not None:
                lines.append(f"  - Upgrade window: {seconds_to_human(self.upgrade.upgrade_start_s)} to {seconds_to_human(self.upgrade.upgrade_end_s or 0)}")
            if self.upgrade.avg_stagger_s is not None:
                lines.append(f"  - Stagger: {self.upgrade.avg_stagger_s:.1f}s avg (min: {self.upgrade.min_stagger_s}s, max: {self.upgrade.max_stagger_s}s)")
            if self.upgrade.min_gap_s is not None:
                lines.append(f"  - Phase gap: {self.upgrade.min_gap_s}s minimum")
            if self.upgrade.agents_with_invalid_gap:
                lines.append(f"  - WARNING: {len(self.upgrade.agents_with_invalid_gap)} agents have gap < 30s")
            lines.append("")

        # Errors and warnings
        if self.errors:
            lines.append("**ERRORS:**")
            for err in self.errors:
                lines.append(f"  - {err}")
            lines.append("")

        if self.warnings:
            lines.append("**Warnings:**")
            for warn in self.warnings:
                lines.append(f"  - {warn}")
            lines.append("")

        return "\n".join(lines)

    def to_checklist(self, user_request: str) -> str:
        """Generate a checklist comparing config to user request."""
        lines = []
        lines.append("## Validation Checklist\n")
        lines.append(f"**User request:** {user_request}\n")
        lines.append("**Generated config:**")
        lines.append(f"  - {self.miner_count} miners")
        lines.append(f"  - {self.user_count} users")
        lines.append(f"  - {self.spy_count} spy nodes")
        if self.relay_count:
            lines.append(f"  - {self.relay_count} relay nodes")
        lines.append(f"  - Duration: {seconds_to_human(self.stop_time_s)}")
        lines.append(f"  - Total hashrate: {self.total_hashrate}")
        lines.append(f"  - Has distributor: {self.has_distributor}")
        lines.append(f"  - Has monitor: {self.has_monitor}")
        if self.upgrade.enabled:
            lines.append(f"  - Upgrade: {self.upgrade.v1_binary} -> {self.upgrade.v2_binary}")
            lines.append(f"  - Upgrade stagger: {self.upgrade.avg_stagger_s:.1f}s avg")
        lines.append("")

        if self.errors:
            lines.append("**Issues to fix:**")
            for err in self.errors:
                lines.append(f"  - {err}")

        return "\n".join(lines)


class ConfigValidator:
    """Validates monerosim YAML configurations."""

    def validate_file(self, path: str) -> ValidationReport:
        """Validate a YAML config file."""
        with open(path, 'r') as f:
            config = monerosim_yaml.load(f)
        return self.validate(config)

    def validate_yaml(self, yaml_content: str) -> ValidationReport:
        """Validate YAML content string."""
        config = monerosim_yaml.load(yaml_content)
        return self.validate(config)

    def validate(self, config: Dict[str, Any]) -> ValidationReport:
        """Validate a config dictionary."""
        report = ValidationReport()

        # Check required sections
        if not config:
            report.is_valid = False
            report.errors.append("Config is empty")
            return report

        if 'general' not in config:
            report.is_valid = False
            report.errors.append("Missing 'general' section")

        if 'agents' not in config:
            report.is_valid = False
            report.errors.append("Missing 'agents' section")
            return report

        # Parse general section
        general = config.get('general', {})
        if 'stop_time' in general:
            try:
                report.stop_time_s = parse_time_to_seconds(general['stop_time'])
            except ValueError as e:
                report.errors.append(f"Invalid 'stop_time' in general section: {e}")
        else:
            report.errors.append("Missing 'stop_time' in general section")

        try:
            report.bootstrap_end_time_s = parse_time_to_seconds(general.get('bootstrap_end_time', '4h'))
        except ValueError as e:
            report.errors.append(f"Invalid 'bootstrap_end_time' in general section: {e}")

        report.simulation_seed = general.get('simulation_seed')

        # Mining mode (docs/NATIVE_MINING.md). Absent = generateblocks
        # (historical behaviour). Computed early so later checks (hashrate
        # sum-to-100) can gate on it.
        mining_cfg = general.get('mining') or {}
        mining_mode = mining_cfg.get('mode', 'generateblocks')
        if mining_mode not in ('native', 'generateblocks'):
            report.is_valid = False
            report.errors.append(
                f"general.mining.mode must be 'native' or 'generateblocks' (got '{mining_mode}')")
        report.has_native_mining = (mining_mode == 'native')

        # Parse network section
        network = config.get('network', {})
        report.network_type = network.get('type') or network.get('path', 'default')
        report.peer_mode = network.get('peer_mode', 'Dynamic')

        # Parse agents
        agents = config.get('agents', {})
        report.total_agents = len(agents)

        miners = []
        users = []
        spies = []
        phase_agents = []

        for agent_id, agent_config in agents.items():
            if not isinstance(agent_config, dict):
                continue

            info = self._parse_agent(agent_id, agent_config, report.errors)
            report.agents.append(info)

            if info.agent_type == 'miner':
                miners.append(info)
                report.miner_count += 1
                if info.hashrate:
                    report.total_hashrate += info.hashrate
                    report.hashrate_distribution[agent_id] = info.hashrate
            elif info.agent_type == 'user':
                users.append(info)
                report.user_count += 1
            elif info.agent_type == 'spy':
                spies.append(info)
                report.spy_count += 1
                if info.out_peers or info.in_peers:
                    report.spy_connections[agent_id] = (info.out_peers or 0, info.in_peers or 0)
            elif info.agent_type == 'relay':
                report.relay_count += 1
            elif info.agent_type == 'distributor':
                report.has_distributor = True
            elif info.agent_type == 'monitor':
                report.has_monitor = True

            if info.has_phases:
                phase_agents.append(info)

        # User timing ranges
        if users:
            start_times = [u.start_time_s for u in users]
            report.user_start_time_range = (min(start_times), max(start_times))

            activity_times = [u.activity_start_time_s for u in users if u.activity_start_time_s]
            if activity_times:
                report.activity_start_time_range = (min(activity_times), max(activity_times))

        # Analyze upgrade scenario
        if phase_agents:
            report.upgrade = self._analyze_upgrade(phase_agents, report.total_agents)

        # Validation checks
        if report.user_count > 0 and not report.has_distributor:
            report.warnings.append("Users exist but no miner-distributor to fund them")

        # Sum-to-100 only makes sense in generateblocks mode; native mode
        # hashrates are literal hashes/second and are checked separately.
        if (abs(report.total_hashrate - 100) > 1e-6 and report.miner_count > 0
                and not report.has_native_mining):
            report.warnings.append(f"Total hashrate is {report.total_hashrate}, not 100")

        # Hard fork consistency — mirrors the orchestrator's preflight guards
        # so the LLM correction loop can fix these deterministically instead
        # of failing later at generation time.
        hf_default = (general.get('daemon_defaults') or {}).get('fakechain-hard-forks')
        report.has_hardfork_schedule = bool(hf_default)

        def _agent_hf(cfg):
            return (cfg.get('daemon_options') or {}).get('fakechain-hard-forks')

        agent_cfgs = {a: c for a, c in agents.items() if isinstance(c, dict)}
        hf_anywhere = bool(hf_default) or any(_agent_hf(c) for c in agent_cfgs.values())
        uses_hf_binary = any(
            c.get('daemon') == 'monerod-hf'
            or any(re.fullmatch(r'daemon_\d+', str(k)) and v == 'monerod-hf'
                   for k, v in c.items())
            for c in agent_cfgs.values()
        )
        if hf_anywhere or uses_hf_binary:
            hf_errors = []
            if not hf_default:
                hf_errors.append(
                    "Hard fork config must set fakechain-hard-forks in "
                    'general.daemon_defaults (e.g. "1:0,14:1,15:107")')
            for aid, cfg in agent_cfgs.items():
                daemon = cfg.get('daemon')
                if daemon and daemon != 'monerod-hf':
                    hf_errors.append(
                        f"Agent '{aid}': hard fork configs must use daemon: monerod-hf "
                        f"(found '{daemon}') — stock monerod cannot parse the schedule knob")
                phase_keys = [k for k in cfg if re.fullmatch(r'daemon_\d+', str(k))]
                if phase_keys:
                    hf_errors.append(
                        f"Agent '{aid}': do not combine daemon phases ('{phase_keys[0]}') with "
                        "a hard fork schedule. Non-upgrading nodes differ ONLY by "
                        'daemon_options: {fakechain-hard-forks: "1:0,14:1"} — same '
                        "monerod-hf binary, plain daemon: key, no phases")
            missing_seeds = [f"monero-seed-{n:03d}" for n in range(1, 7)
                             if f"monero-seed-{n:03d}" not in agent_cfgs]
            if missing_seeds:
                hf_errors.append(
                    f"Hard fork configs must declare {', '.join(missing_seeds)} with "
                    "daemon: monerod-hf and start_time (auto-injected seeds run stock "
                    "monerod and fail preflight)")
            if 'node_implementations' in general:
                hf_errors.append(
                    "Hard fork schedules cannot be combined with node_implementations "
                    "(cuprate cannot follow custom schedules) — remove one of them")
            for label, sched in ([('general.daemon_defaults', hf_default)]
                                 + [(aid, _agent_hf(cfg)) for aid, cfg in agent_cfgs.items()]):
                if sched and not re.fullmatch(r'1:0(,\d+:\d+)+', str(sched)):
                    hf_errors.append(
                        f"{label}: fakechain-hard-forks must be version:height pairs "
                        f'starting 1:0, e.g. "1:0,14:1,15:107" (got \'{sched}\')')
            if hf_errors:
                report.is_valid = False
                report.errors.extend(hf_errors)

        # Native mining consistency — mirrors src/utils/validation.rs and the
        # user_agents.rs guards (docs/NATIVE_MINING.md) so the LLM correction
        # loop can fix these deterministically.
        SIM_KNOBS = ('sim-hash-interval-ms', 'sim-rx-full-dataset')

        def _dict_has_sim_knob(d):
            return bool(d) and any(k in d for k in SIM_KNOBS)

        def _args_have_sim_knob(args):
            if not args:
                return False
            return any(any(knob in str(a) for knob in SIM_KNOBS) for a in args)

        native_errors = []

        # These knobs are always derived from general.mining + hashrate;
        # hand-setting them is rejected in ANY mode, not just native.
        if _dict_has_sim_knob(general.get('daemon_defaults')):
            native_errors.append(
                "general.daemon_defaults sets sim-hash-interval-ms / "
                "sim-rx-full-dataset directly. These are derived from "
                "general.mining and each miner's hashrate; remove them.")
        for aid, cfg in agent_cfgs.items():
            if _dict_has_sim_knob(cfg.get('daemon_options')) or _args_have_sim_knob(cfg.get('daemon_args')):
                native_errors.append(
                    f"Agent '{aid}': sim-hash-interval-ms / sim-rx-full-dataset is set "
                    "directly in daemon options/args. It is derived from general.mining "
                    "(mode: native) and the agent's hashrate; remove it.")

        if report.has_native_mining:
            agent_info_by_id = {a.agent_id: a for a in report.agents}
            miner_ids = [aid for aid, info in agent_info_by_id.items() if info.agent_type == 'miner']
            if not miner_ids:
                native_errors.append(
                    "general.mining.mode is native but the config has no miners "
                    "(an agent with a hashrate field)")
            for aid in miner_ids:
                hr = agent_info_by_id[aid].hashrate
                if hr is not None and not (0 < hr <= 1000):
                    native_errors.append(
                        f"Agent '{aid}': hashrate {hr} h/s is out of range (0, 1000] "
                        "for native mode (--sim-hash-interval-ms cannot go below 1 ms)")
                elif hr is not None:
                    # Mirrors src/utils/mining.rs: the interval is whole ms,
                    # so the delivered rate is 1000 / round(1000 / H).
                    ms = max(1, round(1000 / hr))
                    delivered = 1000 / ms
                    if abs(delivered - hr) / hr > 0.02:
                        native_errors.append(
                            f"Agent '{aid}': hashrate {hr} h/s needs a {ms} ms hash "
                            f"interval, which mines {delivered:.1f} h/s "
                            f"({100 * (delivered - hr) / hr:+.1f} %; limit 2 %)")
                # Matches daemon_N and any of its four suffix variants
                # (_start/_stop/_args/_env) — src/config/agent_config.rs's
                # parse_typed_phases() creates a phase entry from any one of
                # these alone (has_daemon_phases() doesn't require the bare
                # daemon_N key to also be present).
                phase_keys = [k for k in agent_cfgs.get(aid, {})
                              if re.fullmatch(r'daemon_\d+(_(start|stop|args|env))?', str(k))]
                if phase_keys:
                    native_errors.append(
                        f"Agent '{aid}': native mining does not support daemon phases on "
                        f"miners ('{phase_keys[0]}') in this release (the mining knob is "
                        "injected into the single daemon launch only)")

        if native_errors:
            report.is_valid = False
            report.errors.extend(native_errors)

        return report

    def _parse_agent(self, agent_id: str, config: Dict[str, Any], errors: List[str]) -> AgentInfo:
        """Parse a single agent configuration.

        Unparseable time fields are appended to `errors` (matching the
        error-reporting style used by `validate()`) rather than raised, so a
        single bad agent doesn't abort validation of the rest of the config.
        """
        info = AgentInfo(agent_id=agent_id, agent_type='unknown')

        # Determine agent type
        script = config.get('script', '')
        if 'miner_distributor' in script:
            info.agent_type = 'distributor'
        elif 'simulation_monitor' in script:
            info.agent_type = 'monitor'
        elif 'autonomous_miner' in script:
            info.agent_type = 'miner'
        elif 'regular_user' in script:
            # Check if it's a spy node (high peer counts)
            daemon_opts = config.get('daemon_options', {})
            out_peers = daemon_opts.get('out-peers', 0)
            in_peers = daemon_opts.get('in-peers', 0)
            if out_peers >= 100 or in_peers >= 100:
                info.agent_type = 'spy'
                info.out_peers = out_peers
                info.in_peers = in_peers
            else:
                info.agent_type = 'user'
        elif 'spy' in agent_id.lower():
            info.agent_type = 'spy'
            daemon_opts = config.get('daemon_options', {})
            info.out_peers = daemon_opts.get('out-peers', 0)
            info.in_peers = daemon_opts.get('in-peers', 0)
        elif 'miner' in agent_id.lower() and 'distributor' not in agent_id.lower():
            info.agent_type = 'miner'
        elif 'user' in agent_id.lower():
            info.agent_type = 'user'

        # Detect daemon-only relay nodes (has daemon but no wallet or script)
        has_daemon = bool(config.get('daemon') or config.get('daemon_0'))
        has_wallet = bool(config.get('wallet'))
        if has_daemon and not has_wallet and not script:
            info.agent_type = 'relay'
        elif 'relay' in agent_id.lower() and info.agent_type == 'unknown':
            info.agent_type = 'relay'

        # Basic fields
        info.daemon = config.get('daemon')
        info.wallet = config.get('wallet')
        info.script = script
        try:
            info.start_time_s = parse_time_to_seconds(config.get('start_time', '0s'))
        except ValueError as e:
            errors.append(f"Agent '{agent_id}': invalid 'start_time' - {e}")
        info.hashrate = config.get('hashrate')
        info.transaction_interval = config.get('transaction_interval')

        if 'activity_start_time' in config:
            try:
                info.activity_start_time_s = parse_time_to_seconds(config['activity_start_time'])
            except ValueError as e:
                errors.append(f"Agent '{agent_id}': invalid 'activity_start_time' - {e}")

        # Phase switching
        if 'daemon_0' in config:
            info.has_phases = True
            info.daemon_0 = config.get('daemon_0')
            info.daemon_1 = config.get('daemon_1')

            if 'daemon_0_start' in config:
                try:
                    info.daemon_0_start_s = parse_time_to_seconds(config['daemon_0_start'])
                except ValueError as e:
                    errors.append(f"Agent '{agent_id}': invalid 'daemon_0_start' - {e}")
            if 'daemon_0_stop' in config:
                try:
                    info.daemon_0_stop_s = parse_time_to_seconds(config['daemon_0_stop'])
                except ValueError as e:
                    errors.append(f"Agent '{agent_id}': invalid 'daemon_0_stop' - {e}")
            if 'daemon_1_start' in config:
                try:
                    info.daemon_1_start_s = parse_time_to_seconds(config['daemon_1_start'])
                except ValueError as e:
                    errors.append(f"Agent '{agent_id}': invalid 'daemon_1_start' - {e}")

            if info.daemon_0_stop_s is not None and info.daemon_1_start_s is not None:
                info.phase_gap_s = info.daemon_1_start_s - info.daemon_0_stop_s

        return info

    def _analyze_upgrade(self, phase_agents: List[AgentInfo], total_agents: int) -> UpgradeInfo:
        """Analyze upgrade scenario from agents with phases."""
        upgrade = UpgradeInfo()
        upgrade.enabled = True
        upgrade.agents_with_phases = len(phase_agents)
        upgrade.total_agents = total_agents

        # Get binary names
        for agent in phase_agents:
            if agent.daemon_0:
                upgrade.v1_binary = agent.daemon_0
            if agent.daemon_1:
                upgrade.v2_binary = agent.daemon_1
            if upgrade.v1_binary and upgrade.v2_binary:
                break

        # Analyze timing
        stop_times = [a.daemon_0_stop_s for a in phase_agents if a.daemon_0_stop_s is not None]
        start_times = [a.daemon_1_start_s for a in phase_agents if a.daemon_1_start_s is not None]
        gaps = [a.phase_gap_s for a in phase_agents if a.phase_gap_s is not None]

        if stop_times:
            upgrade.upgrade_start_s = min(stop_times)
        if start_times:
            upgrade.upgrade_end_s = max(start_times)

        # Calculate stagger (time between consecutive upgrades)
        if len(stop_times) > 1:
            sorted_stops = sorted(stop_times)
            staggers = [sorted_stops[i+1] - sorted_stops[i] for i in range(len(sorted_stops)-1)]
            staggers = [s for s in staggers if s > 0]  # Filter zero staggers
            if staggers:
                upgrade.min_stagger_s = min(staggers)
                upgrade.max_stagger_s = max(staggers)
                upgrade.avg_stagger_s = sum(staggers) / len(staggers)

        # Check gaps
        if gaps:
            upgrade.min_gap_s = min(gaps)
            for agent in phase_agents:
                if agent.phase_gap_s is not None and agent.phase_gap_s < 30:
                    upgrade.agents_with_invalid_gap.append(agent.agent_id)

        return upgrade


if __name__ == '__main__':
    import sys

    if len(sys.argv) < 2:
        print("Usage: python validator.py <config.yaml>")
        sys.exit(1)

    validator = ConfigValidator()
    report = validator.validate_file(sys.argv[1])
    print(report.to_summary())
