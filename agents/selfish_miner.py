"""Selfish-mining attacker agent.

Runs on the attacker's OFFLINE miner daemon (native throttled RandomX). Its
own daemon (self.daemon_rpc) withholds by construction because it has no P2P.
One or more separate, normally-connected bridge daemons (discovered from
agent_registry.json by the `bridges` attribute) are the read/write path to
the honest network: the first bridge is the read source, and on release every
private block is submitted to EVERY bridge (this is what lifts gamma). Each
tick this agent forwards new honest blocks into the offline miner and
releases private blocks to the bridges per the SelfishStrategy decision. See
docs/SELFISH_MINING.md.

Eclipse composition (experiment 3): the `islands` attribute names ISLAND
bridges — relays P2P-isolated from the honest network whose only peers are
eclipsed victim miners pinned to them (orchestrator `peers:`/`eclipsed:`
knobs). Each tick the agent MIRRORS its own daemon's chain onto every island
(victims unknowingly extend the withheld private chain) and PULLS the
islands' new main-chain blocks back into the offline miner (victim blocks
join the private branch, so the existing release path cashes the combined
chain and the strategy sees the recruited hashrate as its own lead).

Attributes (via --attributes KEY VALUE):
    strategy            "honest" | "eyal_sirer" | "trail_stubborn" |
                        "equal_fork_stubborn" | "lead_stubborn" |
                        "window_stubborn" | "deep_hunt" | "learned" |
                        "param_stubborn"  (default "honest")
    policy_file         learned (2026-10-25): the gzip-JSON policy table
                        studies/sop/scripts/sop_rl.py trained, a diff against the
                        window_stubborn noown rule (relative to the repository
                        root unless absolute); the strategy needs weigh "sop",
                        window_rule "20261020", window_objects 32 and
                        give_up_objects 5 as the training settings had. A
                        missing or unreadable file fails the run at once.
    alpha               learned: the cell's attacker share of the hashrate
                        (optional); must equal the policy file's training alpha.
    publish_lead, reveal_margin, reveal_depth, block_deficit, hold_shares
                        param_stubborn (2026-10-26): the knobs L, M, R, B, Z of
                        scripts/sop_policy.py::param_stubborn, the window_stubborn
                        noown rule with knobs searched in the race model
                        (studies/sop/docs/20261026_sop_attacker_search.md); G is
                        give_up_objects (required >= 0). Defaults 0/1/1/0/0 are
                        the plain rule.
    bridges             comma-separated bridge agent ids (required)
    bridge_agent        single-bridge alias for `bridges` (phase-1 configs)
    islands             comma-separated ISLAND bridge agent ids (optional;
                        eclipse-composition experiments only)
    attack_start_height block count at which withholding begins (default 0)
    reaction_delay_ms   poll/reaction interval in ms (default 200)
    release_lead        cash out the private chain once honest closes to within
                        this many blocks (default 1 = textbook Eyal-Sirer;
                        2 = Qubic's observed conservative release, Lee & Kim
                        2025 -- see agents/selfish_strategy.py)
    window_objects      Share-or-Perish (SoP) subjective-judging window, in WORK
                        OBJECTS (a block counts as 1 + its embedded valid
                        shares) (default 48 = k*w). Only used by
                        window_stubborn -- see agents/selfish_strategy.py.
    give_up_depth       window_stubborn, deep_hunt: give up once honest leads by
                        this many blocks (default 2).
    give_up_objects     window_stubborn, deep_hunt (2026-10-23): -1 (default)
                        keeps the block-depth give-up; >= 0 replaces it with
                        the race model's (sop_race_model.py give_up_objects,
                        tevador's attacker): give up once the honest branch
                        holds MORE THAN this many work objects more than the
                        private one since the fork -- blocks, their embedded
                        shares, and the pending tip-pool shares on each tip
                        (own ones included, whatever count_own_tip_shares
                        says: they are the attacker's work). Needs weigh
                        "sop". The block rule strands the attacker past the
                        window (studies/sop/docs/20261023_sop_scale_n300_smoke.md).
    release_depth       deep_hunt: reveal only once the honest branch holds this
                        many blocks past the fork (default 10), so every reveal
                        orphans at least that many honest blocks.
    embedded_shares     "true" to read a SoP daemon's per-block share count from
                        get_block_headers_range's minor_version field (the
                        patched template sets b.minor_version = major + N,
                        MRL #146 as revised 2026-10-15) when
                        computing window_stubborn's attacker-side work-object
                        and weight counts (default off, which counts 0 shares
                        per attacker block; without SoP, minor_version is the
                        hard-fork vote, not a share count, hence opt-in). The
                        honest side always reads its share count that way,
                        since on a Share-or-Perish network the honest
                        template sets it so.
    weigh               window_stubborn's past-window comparison: "sop" (default,
                        MRL #146 weight -- unit * (1 + shares) per block, unit =
                        max(1, difficulty // sop_w)) or "difficulty" (plain
                        cumulative difficulty, for a stock, non-SoP network).
    sop_w               SoP's `w` parameter, used by weigh="sop" to compute
                        unit = max(1, difficulty // sop_w) (default 16).
    reject_aware        "true" to check, after every cash-out reveal, that the
                        first bridge adopted the branch, and to concede if not
                        (default off; 2026-09-28). The strategy assumes a
                        reveal wins, so a bridge that runs the countermeasure
                        and rejects the reveal left the attacker racing a dead
                        branch ("stranding", docs/20260926_exact_uncles_and_
                        sop_controls.md §6). It also concedes when a commit
                        the bridge first adopted is later dropped, and routes
                        the strategy's own concessions the same way. A
                        concession flushes the miner's alt DB, pops its branch
                        down to the common ancestor with the bridge and
                        forwards the public chain, so the miner mines on the
                        honest tip in the same tick. Needs monerod-sim with the
                        alt-flush RPC (selfish-relay patch, 2026-09-28): without
                        it the agent refuses to concede. While withholding,
                        honest blocks are forwarded only up to the fork. Only as
                        good as the bridge's view: pair it with a bridge that
                        runs the network's rule, and note that the bridge sees
                        the attacker's reveals first.
    use_honest_shares   "true" to hand the offline miner the honest
                        Share-or-Perish workshares the slot rule lets it use
                        (default off, which is the attacker of campaigns 7
                        and 8; 2026-10-19). While the miner mines on the
                        public tip, each tick reads the first bridge's shares
                        on that tip and submits the new ones to the miner,
                        which pools them as if gossiped and embeds them as
                        honest miners do: one share per slot, first seen wins.
                        So its first block after a fork carries the honest
                        shares found on the fork point, and after giving up it
                        restarts level with honest, as tevador's simulated
                        attacker does (studies/sop/docs/20261019_sop_campaign8_results.md
                        §6). No share fits a private block, since a share fits
                        only a child of the block it was mined on, so none are
                        read while the miner's tip is private. The miner's own
                        shares still never leave it. Needs monerod-sim with
                        the share RPCs (sim-pop patch, 2026-10-19) on the
                        miner and the first bridge.
    tip_shares          "true" for MRL #146 2026-10-20 tip shares (default
                        off): the pool shares on each branch's tip (first
                        seen per slot, contiguous from the major version)
                        add unit each to that branch's weight, and after a
                        cash-out the miner's shares on its tip are published
                        to the bridges, with relay, once a bridge is on that
                        tip. Needs monerod-sim with the relay param (Task 6).
    count_own_tip_shares
                        "false" drops the attacker's OWN tip shares from the
                        reveal-test weight while keeping the honest side's
                        (default "true", the 2026-10-21 build). Under "fork
                        choice runs only on a new block or chain" (author, MRL
                        meeting 2026-10-21) the miner's shares reach the
                        bridges only after the switch, so the bridge scores
                        the private branch without them and rejects reveals
                        the attacker thought it won. The post-cash-out
                        delivery of the miner's shares (tip_shares) is
                        unchanged.
    window_rule         "v3" (default) or "20261020": which reveal window
                        the window_stubborn / deep_hunt strategies use; the
                        latter counts objects above each branch's first
                        block and fires when either branch passes
                        window_objects (2026-10-16).
    announce_wait_ms    share_announce (2026-12-03): the wall-clock margin in
                        ms that must elapse after the LAST delivery (A1 or a
                        share, to the last target) before A2 -- the block that
                        embeds the shares announced as MRL #146 2.3 alternate
                        workshares -- is released (default 6000; must exceed
                        the network's d, 5 s in the cells, so every node has
                        seen each share more than d before A2 -- only then
                        does l_w = 1 make them count). Falls back to A1's
                        release tick when nothing was ever delivered.
    announce_shares     share_announce (2026-12-04): "false" makes the matched
                        control -- A1 still goes to every node directly, on
                        the same timeline, but no share is announced (default
                        "true"). share_announce also defaults reject_aware
                        to "true" (see reject_aware).
"""
import logging
import time

from agents.autonomous_miner import AutonomousMinerAgent
from agents.monero_rpc import MoneroRPC, RPCError
from agents.selfish_strategy import SelfishStrategy



def sop_share_count(header: dict) -> int:
    """Embedded Share-or-Perish shares in a block header from
    get_block_headers_range. MRL #146 (revised 2026-10-15) numbers shares from
    version_major, so version_minor = version_major + N; before that revision
    the patched daemon set version_minor = N."""
    return max(0, int(header["minor_version"]) - int(header["major_version"]))

def sop_pool_count(shares, major: int) -> int:
    """Pool shares that count for a tip under MRL #146 (2026-10-20), as the
    daemon counts them (conformance convention 11): first seen per slot,
    the contiguous run of slots from `major`. PoW is not checked here."""
    first = {}
    for s in sorted(shares, key=lambda s: int(s.get("recv_ms", 0))):
        first.setdefault(int(s.get("slot", -1)), s)
    n = 0
    while major + n in first:
        n += 1
    return n


class SelfishMinerAgent(AutonomousMinerAgent):
    def __init__(self, agent_id: str, **kwargs):
        super().__init__(agent_id=agent_id, **kwargs)
        self.strategy_name = self.attributes.get("strategy", "honest")
        bridges_attr = self.attributes.get("bridges") or self.attributes.get("bridge_agent") or ""
        self.bridge_agent_ids = [b.strip() for b in bridges_attr.split(",") if b.strip()]
        self.bridge_rpcs = []
        self.bridge_rpc = None
        self._connected_ids = set()
        islands_attr = self.attributes.get("islands") or ""
        self.island_agent_ids = [b.strip() for b in islands_attr.split(",") if b.strip()]
        self.island_rpcs = []
        self._connected_island_ids = set()
        self._mirrored_index = 0    # highest own-chain height pushed to islands
        self._island_pulled = []    # per-island next index the miner needs (counts: see _pull_island_blocks)
        self._island_heights = []   # per-island last-known main-chain height
        self._island_seen = []      # per-island {height: hash} last pulled (reorg detection)
        self._island_tiphash = []   # per-island last-seen island tip hash (reorg gate)
        self.island_cash_lead = int(self.attributes.get("island_cash_lead", "2") or 2)
        self.attack_start_height = int(self.attributes.get("attack_start_height", "0") or 0)
        self.reaction_delay_ms = int(self.attributes.get("reaction_delay_ms", "200") or 200)
        # Which bridge the honest chain is read through: "first" (the first
        # id in `bridges`, the default) or "best" (whichever bridge is ahead
        # this tick: the network-advantage topology puts one bridge beside
        # each honest group, so the attacker hears every honest block from
        # the bridge next to its finder instead of waiting for the slow path).
        self.read_bridge = (self.attributes.get("read_bridge") or "first").strip()
        # feed_parents (2026-10-28): a bridge isolated from the public network
        # (the network-advantage topology: bridge 1 peers only with the slow
        # honest miner) lacks the public parents of a reveal and would reject
        # it; with "true" every release first submits, from the attacker's own
        # daemon, the public blocks from two below that bridge's height up to
        # the fork. Off by default: every other topology's bridges are synced.
        self.feed_parents = (self.attributes.get("feed_parents") or "false").strip().lower() == "true"
        if self.read_bridge not in ("first", "best"):
            raise ValueError(f"read_bridge must be 'first' or 'best', got {self.read_bridge!r}")
        kw = self.strategy_kwargs(self.attributes)
        self.trail_depth = kw["trail_depth"]
        self.release_lead = kw["release_lead"]
        self.window_objects = kw["window_objects"]
        self.give_up_depth = kw["give_up_depth"]
        self.release_depth = kw["release_depth"]
        self.window_rule = kw["window_rule"]
        self.give_up_objects = kw["give_up_objects"]
        self.policy_file = kw["policy_file"]
        self.alpha = kw["alpha"]
        self.publish_lead, self.reveal_margin, self.reveal_depth = kw["publish_lead"], kw["reveal_margin"], kw["reveal_depth"]
        self.block_deficit, self.hold_shares = kw["block_deficit"], kw["hold_shares"]
        self.embedded_shares = str(self.attributes.get("embedded_shares", "false")).strip().lower() in ("1", "true", "yes")
        self.weigh = self.attributes.get("weigh", "sop") or "sop"      # window_stubborn only
        self.sop_w = int(self.attributes.get("sop_w", "16") or 16)     # window_stubborn "sop" weigh only
        # share_announce needs the rejection-aware path (2026-12-04): its A2
        # reveal moves the strategy's fork to the attacker's tip on the
        # assumption that the reveal wins, and without the bridge check the
        # attacker kept mining on branches the network had already rejected
        # (smoke 2026-12-03: 17 failed releases, 8 negative-lead triggers, a
        # 5-block lead at 1060 built on blocks rejected at 1058). So it
        # defaults on for share_announce; an explicit attribute still wins.
        _ra = self.attributes.get("reject_aware")
        self.reject_aware = (str(_ra).strip().lower() in ("1", "true", "yes") if _ra is not None
                             else self.strategy_name == "share_announce")
        self.use_honest_shares = str(self.attributes.get("use_honest_shares", "false")).strip().lower() in ("1", "true", "yes")
        self.tip_shares = str(self.attributes.get("tip_shares", "false")).strip().lower() in ("1", "true", "yes")
        self.count_own_tip_shares = str(self.attributes.get("count_own_tip_shares", "true")).strip().lower() in ("1", "true", "yes")
        self.announce_wait_ms = int(self.attributes.get("announce_wait_ms", "6000") or 6000)   # share_announce only
        # share_announce only (2026-12-04): "false" fans out A1 alone, never the
        # shares -- the matched control (same state machine and timing, no 2.3
        # announcement), so announce-vs-control isolates the announcement.
        self.announce_shares = str(self.attributes.get("announce_shares", "true")).strip().lower() in ("1", "true", "yes")
        if self.give_up_objects >= 0 and self.weigh != "sop":
            raise ValueError(f"give_up_objects needs weigh 'sop', got weigh {self.weigh!r}")
        self._tip_delivery = None
        # share_announce (2026-12-03): every registry node's RPC (the 2.3
        # delivery fan-out) and the in-flight announcement job
        self._announce_rpcs = []
        self._announce_connected_ids = set()
        self._announce_job = None
        self._hs_tip = None            # miner tip whose shares _hs_sent covers (use_honest_shares)
        self._hs_sent = set()          # share ids already handed to the miner on _hs_tip
        self._hs_submitted = 0         # honest shares handed to the miner, in all
        self._hs_failures = 0          # failed share RPCs, for rate-limited warnings
        self.strategy = None
        self._forwarded_index = -1     # highest honest block index forwarded to the miner
        self._released_index = -1      # highest private block index released to the bridge
        self._forwarded_hashes = {}    # height -> hash last forwarded, for reorg detection (C3)
        self._last_pub_tip_hash = None # honest tip hash last seen; gates the reorg rescan (C3)
        self._start_synced = False     # first-tick fork/watermark sync done (see _sync_start_state)
        self._divergence_checked = None # public tip last checked for a dropped commit (reject_aware)
        self._tx_warned = False        # C4: warn once if a block carries transactions

    # How many trailing honest blocks to re-check for reorgs each tick. Selfish
    # and natural forks are shallow; a submit of an unchanged/already-present
    # block is harmless (rejected).
    REORG_WINDOW = 6

    def _block_hash(self, blk) -> str:
        return (blk.get("block_header") or {}).get("hash")

    def _warn_if_has_txs(self, blk, idx: int, which: str) -> None:
        """Phase 1 moves BARE block blobs; a block carrying tx hashes will be
        rejected by submit_block ('tx not found in pool'). Phase-1 configs
        generate no transactions, so this is latent — warn once if it ever is
        not (review C4)."""
        if blk.get("tx_hashes") and not self._tx_warned:
            self.logger.warning(
                f"block {idx} ({which}) carries {len(blk['tx_hashes'])} transaction(s); "
                "phase-1 selfish mining relays bare block blobs only, so submit_block "
                "may reject it. Phase-1 configs should generate no transactions.")
            self._tx_warned = True

    def _reaction_interval_s(self) -> float:
        return max(self.reaction_delay_ms, 1) / 1000.0

    @staticmethod
    def strategy_kwargs(attributes) -> dict:
        """SelfishStrategy's keyword arguments, parsed from the agent's
        attributes. The agent builds its strategy on its first tick, so a
        value the strategy rejects would raise on every tick of a run.
        scripts/test_selfish_matrix.py builds every matrix cell's strategy
        from these, so such a value fails pytest instead."""
        return {
            "trail_depth": int(attributes.get("trail_depth", "1") or 1),            # trail_stubborn only
            "release_lead": int(attributes.get("release_lead", "1") or 1),          # cash-out threshold
            "window_objects": int(attributes.get("window_objects", "48") or 48),    # window_stubborn only; "0" = no window
            "give_up_depth": int(attributes.get("give_up_depth", "2") or 2),        # window_stubborn, deep_hunt
            "release_depth": int(attributes.get("release_depth", "10") or 10),      # deep_hunt only
            "window_rule": attributes.get("window_rule", "v3") or "v3",            # window_stubborn, deep_hunt
            "give_up_objects": int(attributes.get("give_up_objects", "-1") or -1),  # window_stubborn, deep_hunt; -1 = block rule
            "policy_file": attributes.get("policy_file") or None,                    # learned only
            "alpha": float(attributes["alpha"]) if attributes.get("alpha") else None,   # learned only
            "publish_lead": int(attributes.get("publish_lead", "0") or 0),            # param_stubborn only (L)
            "reveal_margin": int(attributes.get("reveal_margin", "1") or 1),          # param_stubborn only (M)
            "reveal_depth": int(attributes.get("reveal_depth", "1") or 1),            # param_stubborn only (R)
            "block_deficit": int(attributes.get("block_deficit", "0") or 0),          # param_stubborn only (B)
            "hold_shares": int(attributes.get("hold_shares", "0") or 0),              # param_stubborn only (Z)
            "announce_wait_ms": int(attributes.get("announce_wait_ms", "6000") or 6000),  # share_announce only
        }

    def _ensure_strategy(self, start_height: int) -> None:
        if self.strategy is None:
            self.strategy = SelfishStrategy(self.strategy_name, start_height,
                                            trail_depth=self.trail_depth,
                                            release_lead=self.release_lead,
                                            window_objects=self.window_objects,
                                            give_up_depth=self.give_up_depth,
                                            release_depth=self.release_depth,
                                            window_rule=self.window_rule,
                                            give_up_objects=self.give_up_objects,
                                            policy_file=self.policy_file,
                                            alpha=self.alpha,
                                            publish_lead=self.publish_lead, reveal_margin=self.reveal_margin,
                                            reveal_depth=self.reveal_depth, block_deficit=self.block_deficit,
                                            hold_shares=self.hold_shares,
                                            announce_wait_ms=self.announce_wait_ms)
            if self.strategy.name == "param_stubborn":
                s = self.strategy
                self.logger.info(f"param_stubborn: G={s.give_up_objects} L={s.publish_lead} M={s.reveal_margin} "
                                 f"R={s.reveal_depth} B={s.block_deficit} Z={s.hold_shares} window={s.window_objects}")
            if self.strategy.name == "learned":
                # the one place a placeholder policy (an empty diff: the stubborn attacker under the
                # learned name) shows: the file, its entries, and the meta the trainer wrote
                meta = self.strategy.policy_meta or {}
                self.logger.info(f"learned: policy_file={self.policy_file} entries={len(self.strategy.policy)} "
                                 f"env={meta.get('env')} alpha={meta.get('alpha')} share={meta.get('share')}")

    @staticmethod
    def _header_difficulty(h) -> int:
        """A header's difficulty: the `difficulty` field, falling back to
        parsing `wide_difficulty`'s hex string when `difficulty` is absent
        (monerod's 128-bit field on high-difficulty networks)."""
        if "difficulty" in h and h["difficulty"] is not None:
            return int(h["difficulty"])
        return int(h["wide_difficulty"], 16)

    def _read_range(self, rpc: MoneroRPC, fork: int, top_height: int, which: str):
        """Read headers for indexes fork..top_height-1 via
        get_block_headers_range. Returns None, with a logged warning, on an
        RPCError or a header count that doesn't match the expected range."""
        n = top_height - fork
        if n <= 0:
            return []
        try:
            headers = rpc.get_block_headers_range(fork, top_height - 1)
        except RPCError as e:
            self.logger.warning(f"_branch_weights: {which} get_block_headers_range failed: {e}")
            return None
        if len(headers) != n:
            self.logger.warning(
                f"_branch_weights: expected {n} {which} headers for {fork}..{top_height - 1}, "
                f"got {len(headers)}")
            return None
        return headers

    def _branch_weights(self, fork: int, priv_height: int, pub_height: int):
        """window_stubborn's work-object count and weight, per MRL #146: each
        recent block weighs `unit * (1 + its valid embedded shares)`, with
        `unit = max(1, difficulty // sop_w)`. Returns, for weigh="sop",
        (att_objects, att_weight, hon_weight, att_objects above the first
        attacker block, honest objects above the first honest block,
        att_objects + the attacker's pending tip-pool shares, hon_objects +
        the honest pending tip-pool shares, hon_objects) -- [5] and [6] are
        the give-up currency of `give_up_objects` (pool shares only when
        tip_shares is on; the own-tip ones count here whatever
        count_own_tip_shares says, which governs the reveal-test WEIGHT
        only); [7] (2026-10-25, the learned strategy) is the honest objects
        behind hon_weight without pending, so [6] - [7] is the honest
        pending count and [0] - [7] the objects weight difference; for
        weigh="difficulty", (att_objects, att_weight, hon_weight). None (with a logged warning)
        on an RPCError or a header count mismatch on either side.

        weigh="sop" (default): attacker shares per block are
        `minor_version - major_version` (sop_share_count) when
        `embedded_shares` is on, else 0; honest shares always are, since on
        a Share-or-Perish network the honest template sets minor_version to
        major_version plus the embedded share count.
        weigh="difficulty": att_objects = block count; both weights are
        plain cumulative difficulty (a stock, non-SoP network)."""
        att_headers = self._read_range(self.daemon_rpc, fork, priv_height, "attacker")
        if att_headers is None:
            return None
        hon_headers = self._read_range(self.bridge_rpc, fork, pub_height, "honest")
        if hon_headers is None:
            return None

        if self.weigh == "difficulty":
            att_objects = len(att_headers)
            att_weight = sum(self._header_difficulty(h) for h in att_headers)
            hon_weight = sum(self._header_difficulty(h) for h in hon_headers)
            return att_objects, att_weight, hon_weight

        att_objects = att_weight = att_first = 0
        for i, h in enumerate(att_headers):
            n = sop_share_count(h) if self.embedded_shares else 0
            unit = max(1, self._header_difficulty(h) // self.sop_w)
            att_objects += 1 + n
            att_weight += unit * (1 + n)
            if i == 0:
                att_first = 1 + n
        hon_weight = hon_objects = hon_first = 0
        for i, h in enumerate(hon_headers):
            m = sop_share_count(h)
            unit = max(1, self._header_difficulty(h) // self.sop_w)
            hon_objects += 1 + m
            hon_weight += unit * (1 + m)
            if i == 0:
                hon_first = 1 + m
        att_pool = hon_pool = 0
        if self.tip_shares:
            # A share-only attacker branch (a == 0) still has pending shares: they sit on
            # the fork block, the empty branch's tip. Without this the agent read pa = 0 at
            # every race start (2026-10-26, cell a047: 980 of 980) where the race model has
            # a median of 12, and abandoned the share race at once.
            att_tip = att_headers or self._fork_header(fork)
            att_pool = self._tip_pool_count(self.daemon_rpc, att_tip, priv_height)
            hon_pool = self._tip_pool_count(self.bridge_rpc, hon_headers, pub_height)
            if self.count_own_tip_shares:
                att_weight += self._tip_unit(att_tip) * att_pool
            hon_weight += self._tip_unit(hon_headers) * hon_pool
        return (att_objects, att_weight, hon_weight, att_objects - att_first, hon_objects - hon_first,
                att_objects + att_pool, hon_objects + hon_pool, hon_objects)

    def _tip_unit(self, headers) -> int:
        return max(1, self._header_difficulty(headers[-1]) // self.sop_w) if headers else 0

    def _fork_header(self, fork: int):
        """The header of the block before the fork (index fork - 1) from the
        attacker's daemon: the tip of an empty attacker branch, where a
        share-only branch's pending shares sit. [] at genesis or on an RPC
        error (the pool then counts as 0, as before 2026-10-26)."""
        if fork <= 0:
            return []
        try:
            return list(self.daemon_rpc.get_block_headers_range(fork - 1, fork - 1))[-1:]
        except RPCError as e:
            self.logger.warning(f"_branch_weights: fork header read failed: {e}")
            return []

    def _tip_pool_count(self, rpc, headers, height: int) -> int:
        """The counted pool shares on the branch's tip (MRL #146 2026-10-20;
        counted only under the objective score, which is the only regime the
        reveal test is reached in). Weight = _tip_unit(headers) * this."""
        if not headers:
            return 0
        tip = headers[-1]
        try:
            shares = rpc.sim_get_workshares(prev_id=tip.get("hash", ""), min_height=height)
        except RPCError as e:
            self._share_rpc_failed("read tip shares", e)
            return 0
        major = int(tip.get("major_version", 0))
        return sop_pool_count([s for s in shares if int(s.get("height", height)) == height], major)

    def _queue_tip_delivery(self, tip_hash: str, height: int) -> None:
        """After a reveal: publish the miner's shares on its (now public) tip
        once the bridge has switched to it, so they extend the bridge's main
        tip and relay (2026-10-20 tip shares). Before the switch they would be
        alternate shares, pooled but not relayed."""
        if self.tip_shares and tip_hash:
            self._tip_delivery = {"tip": tip_hash, "height": int(height), "ticks": 20}

    def _deliver_tip_shares(self) -> None:
        job = self._tip_delivery
        if not job:
            return
        try:
            on_tip = self.bridge_rpc.get_info().get("top_block_hash") == job["tip"]
        except RPCError as e:
            self.logger.warning(f"tip shares: bridge get_info: {e}")
            on_tip = False
        if not on_tip:
            job["ticks"] -= 1
            if job["ticks"] <= 0:
                self.logger.info(f"tip shares: bridge never reached {job['tip'][:12]}; not delivered")
                self._tip_delivery = None
            return
        try:
            shares = self.daemon_rpc.sim_get_workshares(prev_id=job["tip"], min_height=job["height"])
        except RPCError as e:
            self._share_rpc_failed("read the miner's tip shares", e)
            self._tip_delivery = None
            return
        sent = 0
        for s in shares:
            for rpc in self.bridge_rpcs:
                try:
                    rpc.sim_submit_workshare(s["blob"], int(s.get("height", job["height"])), relay=True)
                    sent += 1
                except RPCError as e:
                    self._share_rpc_failed(f"submit tip share {s.get('id')}", e)
        self.logger.info(f"tip shares: published {len(shares)} on {job['tip'][:12]} ({sent} submissions)")
        self._tip_delivery = None

    def _connect_announce_targets(self) -> None:
        """share_announce (MRL #146 2.3): connect to EVERY agent in the shared
        registry except this attacker and its islands. An alternate workshare
        is accepted but never relayed, so no other node forwards it: the
        attacker must deliver each share to each honest node itself."""
        registry = self.read_shared_state("agent_registry.json") or {}
        for agent in registry.get("agents", []):
            aid = agent.get("id")
            if not aid or aid in self._announce_connected_ids:
                continue
            if aid == self.agent_id or aid in self.island_agent_ids:
                continue
            host, port = agent.get("ip_addr"), agent.get("daemon_rpc_port")
            if host and port:
                self._announce_rpcs.append(MoneroRPC(host, int(port)))
                self._announce_connected_ids.add(aid)
                self.logger.info(f"announce target connected: {aid} at {host}:{port}")

    def _start_share_announce(self, fork: int) -> None:
        """The strategy released the fork block A1 only: begin announcing the
        shares withheld on A1 to every registry node. A1 is later submitted to
        each target DIRECTLY, before that node's shares, because a share whose
        parent is unknown at the node is dropped before its first-seen time is
        stamped (sim_add_workshare checks the parent first) -- a share that
        lost its timestamp that way would first be seen inside A2 and never
        count (l_w = 0) there."""
        try:
            blk = self.daemon_rpc.get_block(height=fork)
            blob = blk.get("blob")
            tip = self._block_hash(blk)
        except RPCError as e:
            self.logger.warning(f"share_announce: read A1 at {fork}: {e}")
            return
        if not blob or not tip:
            self.logger.warning(f"share_announce: A1 at {fork} came back without a blob/hash")
            return
        self._announce_job = {"fork": int(fork), "tip": tip, "height": int(fork) + 1,
                              "a1_blob": blob, "a1_sent": set(), "done": {}, "logged": False}
        self.logger.info(f"share_announce: A1 {tip[:12]} released at {fork}; announcing its "
                         f"shares to every registry node (relay off)")

    def _pump_share_announce(self) -> None:
        """Deliver A1 and the shares pooled on it to every announce target,
        retrying failures on later ticks. A1 goes to EVERY target in one pass
        BEFORE any share is sent anywhere (selfishmining review 2026-12-03,
        bug 1): submit_block relays only a block that joins the main chain,
        and A1 is an alt block at the honest block's height, so a node has no
        way to receive A1 except from this agent -- delivering it serially per
        node (A1, that node's shares, then the next node's A1) pushed the last
        node's A1 past d after the honest block and cost it l_b = 1.

        The share list is re-read each tick (the miner keeps finding shares on
        A1's tip while it looks for A2, and A2 embeds whatever was pooled
        locally when it was built); the job ends when the strategy advances
        past A1 (run_iteration drops it), not when a pass completes. A
        submission that returns without raising counts as delivered: `fresh`
        means the node pooled the share, non-fresh means it had already seen
        it (duplicate id or a taken slot), which is equally fine -- what
        matters is that the first-seen stamp exists at that node. With relay
        left off, nobody forwards the share: 2.3 semantics.

        Every successful delivery is reported to the strategy
        (mark_share_delivery): the A2 reveal waits announce_wait_ms after the
        LAST delivery, so a slow fan-out cannot eat into a node's l_w margin
        (review bug 2)."""
        job = self._announce_job
        if not job:
            return
        if not self._announce_rpcs:
            self._connect_announce_targets()
            if not self._announce_rpcs:
                return          # registry not written yet; retry next tick
        try:
            shares = self.daemon_rpc.sim_get_workshares(prev_id=job["tip"], min_height=job["height"])
        except RPCError as e:
            self._share_rpc_failed("read the withheld shares", e)
            return
        pending = 0
        # Each delivery is stamped with the clock AFTER its RPC returns, not
        # once per pass (2026-12-04): Shadow advances simulated time inside a
        # pass, which took up to 59 s in the 2026-12-03 smoke (11 nodes x 24
        # shares); a pass-start stamp let the A2 wait expire before the pass
        # ended, so A2 could follow the last nodes' shares by less than d.
        # pass 1: A1 to every target that lacks it
        for i, rpc in enumerate(self._announce_rpcs):
            if i in job["a1_sent"]:
                continue
            try:
                rpc.submit_block(job["a1_blob"])
            except RPCError as e:
                self.logger.debug(f"share_announce: A1 to node {i}: {e}")
                pending += 1
                continue        # its shares would be dropped unstamped; retry next tick
            job["a1_sent"].add(i)
            if self.strategy is not None:
                self.strategy.mark_share_delivery(int(time.time() * 1000))
        # pass 2: the shares, only to nodes that have A1 (none in the
        # announce_shares=false control)
        for i, rpc in enumerate(self._announce_rpcs):
            if i not in job["a1_sent"] or not self.announce_shares:
                continue
            done = job["done"].setdefault(i, set())
            for s in shares:
                sid = s.get("id")
                if sid in done:
                    continue
                try:
                    rpc.sim_submit_workshare(s["blob"], int(s.get("height", job["height"])), relay=False)
                    done.add(sid)
                    if self.strategy is not None:
                        self.strategy.mark_share_delivery(int(time.time() * 1000))
                except RPCError as e:
                    self._share_rpc_failed(f"announce share {sid} to node {i}", e)
                    pending += 1
        if not pending and not job["logged"]:
            if not self.announce_shares:
                shares = []
            self.logger.info(f"share_announce: A1 + {len(shares)} share(s) delivered to "
                             f"{len(self._announce_rpcs)} node(s) on {job['tip'][:12]} (so far)")
            job["logged"] = True

    def _lookup_agents(self, agent_ids, connected_ids, rpcs, what: str) -> None:
        """Resolve agent ids to RPC endpoints from the shared registry,
        appending any not yet connected (shared by bridges and islands)."""
        registry = self.read_shared_state("agent_registry.json") or {}
        by_id = {agent.get("id"): agent for agent in registry.get("agents", [])}
        for bid in agent_ids:
            if bid in connected_ids:
                continue
            agent = by_id.get(bid)
            host = agent.get("ip_addr") if agent else None
            port = agent.get("daemon_rpc_port") if agent else None
            if host and port:
                rpcs.append(MoneroRPC(host, int(port)))
                connected_ids.add(bid)
                self.logger.info(f"{what} connected: {bid} at {host}:{port}")
            else:
                self.logger.debug(f"{what} {bid} not yet in registry")

    def _select_read_bridge(self):
        """The bridge the honest chain is read through this tick: the first
        bridge, or with `read_bridge: best` the one with the greatest height
        (the current bridge on a tie; an unreachable bridge is skipped)."""
        if self.read_bridge != "best" or len(self.bridge_rpcs) < 2:
            self.bridge_rpc = self.bridge_rpcs[0] if self.bridge_rpcs else None
            return self.bridge_rpc
        best, best_h = self.bridge_rpc, -1
        for rpc in self.bridge_rpcs:
            try:
                h = int(rpc.get_info().get("height", 0))
            except RPCError as e:
                self.logger.debug(f"read bridge: {e}")
                continue
            if h > best_h or (h == best_h and rpc is self.bridge_rpc):
                best, best_h = rpc, h
        if best is not self.bridge_rpc:
            self.logger.info(f"read bridge -> bridge {self.bridge_rpcs.index(best) + 1} (height {best_h})")
        self.bridge_rpc = best
        return best

    def _connect_bridges(self) -> bool:
        """Connect any bridge in `bridge_agent_ids` not yet connected. Returns
        True once every configured bridge has been connected at least once."""
        self._lookup_agents(self.bridge_agent_ids, self._connected_ids, self.bridge_rpcs, "Bridge")
        if self.bridge_rpcs:
            self.bridge_rpc = self.bridge_rpcs[0]
        return len(self._connected_ids) == len(self.bridge_agent_ids) > 0

    def _connect_islands(self) -> bool:
        """Connect any island in `island_agent_ids` not yet connected."""
        if self.island_agent_ids and not self._island_pulled:
            self._island_pulled = [0] * len(self.island_agent_ids)
        self._lookup_agents(self.island_agent_ids, self._connected_island_ids,
                            self.island_rpcs, "Island")
        return len(self._connected_island_ids) == len(self.island_agent_ids) > 0

    def _mirror_private_blocks(self, priv_height: int) -> None:
        """Push the offline miner's chain onto every island — extension-only
        (v4), and never above the strategy's fork (v12).

        The v12 gate is the rest-window design from the results doc, made
        precise: the island gets the committed prefix (indexes < fork) and
        nothing above it — neither the honest blocks the miner adopted from
        forwards nor the private suffix the miner is withholding (review
        2026-09-26: this docstring used to say the suffix was mirrored too;
        the code never did, by design — see below). Without the gate, the
        mirror streamed the miner's full main chain (honest 5 h/s + attacker
        4 h/s) onto the island, and the victim's 6 h/s could never win
        first-seen there: its branches died at the island (v11 — victim 199
        finds, 0 canonical, network orphan rate 0.589). With it, the victim
        races only the attacker's hashrate above the fork, its branch IS the
        island main, and the pull + monerod's switch-to-longer deliver it
        into the miner's private chain for the next cash-out.

        HEIGHT CONVENTION (the v8 off-by-one): get_info heights are COUNTS
        (top index + 1); block indexes are 0-based. An island at count C
        needs indexes C, C+1, ...; the miner at count M can supply indexes
        0..M-1. Submitting index M (one past the top) asks for a block that
        does not exist, and submitting index C+1 before C orphans it — monerod
        answers orphaned submits with status OK, so both mistakes were
        invisible until submit_block status checking landed."""
        if not self.island_rpcs:
            return
        fork = self.strategy.fork if self.strategy else 0
        island_count = min(self._island_heights) if self._island_heights else 0
        if priv_height < self._mirrored_index:
            # Own reorg: heights can have changed anywhere above the new tip,
            # so re-mirror from genesis. Re-submits of unchanged blocks are
            # harmless already-have rejections at the islands.
            self._mirrored_index = 0
        start = max(self._mirrored_index, island_count)
        pushed = 0
        for idx in range(start, min(priv_height, fork)):
            try:
                blk = self.daemon_rpc.get_block(height=idx)
                blob = blk.get("blob")
            except RPCError as e:
                self.logger.debug(f"mirror private block {idx}: {e}")
                break                               # retry next tick
            if blob:
                undelivered = False
                for rpc in self.island_rpcs:
                    try:
                        rpc.submit_block(blob)
                    except RPCError as e:
                        # shorter-than-island-main submissions (post-concession
                        # resyncs) can land as alts; harmless.
                        self.logger.debug(f"mirror private block {idx} to island: {e}")
                        if "Request failed" in str(e) or "Max retries" in str(e):
                            undelivered = True
                if undelivered:
                    break                   # retry this index next tick
            self._mirrored_index = idx + 1
            pushed += 1
        if pushed:
            self.logger.info(f"island mirror: pushed {pushed} block(s) "
                             f"(gate at fork {fork}), island needs {self._mirrored_index}")

    def _pull_island_blocks(self) -> None:
        """Pull each island's main chain into the offline miner — divergence-
        aware (v5), the same reorg-aware pattern _forward_public_blocks uses
        for the honest feed, with the island as source and the offline miner
        as sink. Per island: remember the hash seen at each height; on a new
        island tip, walk parent-first from the first height whose hash
        changed (or the first new height), and submit every block that is
        EITHER above the miner's tip (an extension) OR a never-seen divergent
        block at a height the miner already holds (the first block(s) of a
        victim-led branch — submitting the whole branch lets monerod adopt it
        when it is longer). The v4 rule skipped exactly those first divergent
        blocks, orphaning every victim-led branch at birth: the majority-run
        instrumentation showed pulls firing (34 ticks) yet zero victim blocks
        ever entering the miner's chain."""
        try:
            miner_count = int(self.daemon_rpc.get_info().get("height", 0))
        except RPCError as e:
            self.logger.debug(f"miner height read for pull: {e}")
            return
        for i, rpc in enumerate(self.island_rpcs):
            while len(self._island_pulled) <= i:
                self._island_pulled.append(0)
            while len(self._island_seen) <= i:
                self._island_seen.append({})
            while len(self._island_tiphash) <= i:
                self._island_tiphash.append(None)
            try:
                info = rpc.get_info()
                island_count = int(info.get("height", 0))
                island_tip_hash = info.get("top_block_hash")
            except RPCError as e:
                self.logger.debug(f"island {i} height read: {e}")
                continue
            if i < len(self._island_heights):
                self._island_heights[i] = island_count
            else:
                self._island_heights.append(island_count)
            seen = self._island_seen[i]
            pulled = self._island_pulled[i]        # next island index the miner needs
            reorg = island_tip_hash is not None and island_tip_hash != self._island_tiphash[i]
            start = pulled
            if reorg:
                floor = max(1, island_count - self.REORG_WINDOW)
                # `pulled` is the NEXT index needed, so the last index we hold a
                # hash for is pulled - 1 (review 2026-09-26: bounding at `pulled`
                # made every island growth look like a reorg at the new tip).
                hi = min(pulled - 1, island_count - 1)
                for idx in range(floor, hi + 1):
                    try:
                        cur = self._block_hash(rpc.get_block(height=idx))
                    except RPCError as e:
                        self.logger.debug(f"island {i} reorg rescan {idx}: {e}")
                        cur = None
                    if seen.get(idx) != cur:
                        self.logger.info(f"island {i} reorg at height {idx}; re-pulling from there")
                        start = idx
                        break
                if pulled > island_count:          # island chain shrank
                    start = min(start, floor)
            submitted = 0
            for idx in range(start, island_count):
                try:
                    blk = rpc.get_block(height=idx)
                    blob = blk.get("blob")
                except RPCError as e:
                    self.logger.debug(f"pull island block {idx}: {e}")
                    break                           # retry next tick
                h = self._block_hash(blk)
                if blob and (idx >= miner_count or seen.get(idx) != h):
                    # an extension of the miner's main chain (idx >= count),
                    # or the head of a divergent branch: submit; monerod keeps
                    # whichever branch is longer from the fork.
                    try:
                        self.daemon_rpc.submit_block(blob)
                        submitted += 1
                    except RPCError as e:
                        self.logger.debug(f"pull island block {idx} into miner: {e}")
                if h:
                    seen[idx] = h
            for k in [k for k in seen if k >= island_count]:
                del seen[k]               # island main shrank: forget above the new tip
            self._island_pulled[i] = island_count
            self._island_tiphash[i] = island_tip_hash
            if submitted:
                self.logger.info(f"island {i}: pulled {submitted} block(s) "
                                 f"(miner count was {miner_count})")

    def _forward_one(self, idx: int, blk=None) -> None:
        """Fetch honest block `idx` from the bridge and submit it into the
        offline miner, recording its hash for reorg detection."""
        try:
            if blk is None:
                blk = self.bridge_rpc.get_block(height=idx)
        except RPCError as e:
            self.logger.debug(f"forward honest block {idx}: fetch failed {e}")
            return
        self._warn_if_has_txs(blk, idx, "honest")
        blob = blk.get("blob")
        if blob:
            try:
                self.daemon_rpc.submit_block(blob)
            except RPCError as e:
                # Already-have / alt on the miner is expected and harmless.
                self.logger.debug(f"forward honest block {idx}: submit {e}")
        h = self._block_hash(blk)
        if h:
            self._forwarded_hashes[idx] = h

    def _forward_public_blocks(self, pub_height: int, tip_hash=None, forward_to=None) -> None:
        """Forward honest blocks into the offline miner, reorg-aware (review C3).

        `forward_to` (from the strategy decision) caps how far honest blocks
        may reach the miner: effective_tip = pub_height if forward_to is None
        else min(pub_height, forward_to). A later stubborn strategy uses this
        to keep the miner from seeing honest blocks past a chosen point.

        Order matters: a reorg that raises the height (…,X1 → …,Y1,Y2) must
        forward the new parent Y1 BEFORE its child Y2, or the miner orphans Y2
        and never retries it, wedging on a dead branch. So on a tip change we
        first find the lowest already-forwarded height whose hash changed, then
        forward everything from there up to the tip in ascending (parent-first)
        order; new blocks append the same way. The rescan is gated on the
        honest tip hash, so idle ticks do no extra RPC."""
        effective_tip = pub_height if forward_to is None else min(pub_height, forward_to)
        reorg = tip_hash is not None and tip_hash != self._last_pub_tip_hash
        start = self._forwarded_index + 1          # default: only not-yet-forwarded heights
        if reorg:
            floor = max(1, effective_tip - self.REORG_WINDOW)
            hi = min(self._forwarded_index, effective_tip - 1)
            for idx in range(floor, hi + 1):
                try:
                    cur = self._block_hash(self.bridge_rpc.get_block(height=idx))
                except RPCError as e:
                    self.logger.debug(f"reorg rescan {idx}: {e}")
                    cur = None
                if self._forwarded_hashes.get(idx) != cur:
                    self.logger.info(f"honest reorg at height {idx}; re-forwarding from there")
                    start = idx                     # ascending from here => parent before child
                    break
            if self._forwarded_index >= effective_tip:  # chain shrank below our high-water mark
                start = min(start, floor)
        for idx in range(start, effective_tip):
            self._forward_one(idx)
        if effective_tip > 0:
            self._forwarded_index = effective_tip - 1
        for k in [k for k in self._forwarded_hashes if k >= effective_tip]:
            del self._forwarded_hashes[k]           # forget hashes above a shrunk tip
        if tip_hash is not None:
            self._last_pub_tip_hash = tip_hash

    def _relay_honest_shares(self, priv_height: int, priv_tip_hash, pub_tip_hash) -> None:
        """use_honest_shares: hand the first bridge's honest workshares on the
        miner's tip to the offline miner. The miner pools each one as if
        gossiped, rebuilds its template when it is on the tip, and embeds by
        the slot rule (one share per slot, first seen wins), so a share whose
        slot the miner already filled with its own stays out.

        Only while the miner mines on the public tip (its tip hash is the
        bridge's): a share fits only a child of the block it was mined on,
        so none fits a private block. That gives the attacker the honest
        shares on its fork point before its first block, and those on the
        honest tip after it gives up, and no others. Shares on the miner's
        tip have height priv_height (the block count)."""
        if not priv_tip_hash or priv_tip_hash != pub_tip_hash:
            return
        if priv_tip_hash != self._hs_tip:
            self._hs_tip = priv_tip_hash
            self._hs_sent = set()
        try:
            shares = self.bridge_rpc.sim_get_workshares(prev_id=priv_tip_hash, min_height=priv_height)
        except RPCError as e:
            self._share_rpc_failed("read the bridge's shares", e)
            return
        new = fresh = 0
        for s in shares:
            sid, blob = s.get("id"), s.get("blob")
            if not sid or not blob or sid in self._hs_sent:
                continue
            try:
                if self.daemon_rpc.sim_submit_workshare(blob, int(s.get("height", priv_height))):
                    fresh += 1
            except RPCError as e:
                self._share_rpc_failed(f"submit share {sid}", e)
                if not self.use_honest_shares:
                    return
                continue                            # retried next tick
            self._hs_sent.add(sid)
            new += 1
        if new:
            self._hs_submitted += new
            self.logger.info(f"honest shares: handed {new} to the miner on tip {priv_tip_hash[:12]} "
                             f"at height {priv_height} ({fresh} new to it; {self._hs_submitted} in all)")

    def _share_rpc_failed(self, what: str, e: RPCError) -> None:
        """A failed share RPC. A daemon without the share RPCs answers "Method
        not found": say so once, as an error, and stop using honest shares,
        so the run's attacker is the one without them and the log says why.
        Anything else is retried next tick, with a warning on the first
        failure and every 100th."""
        if "method not found" in str(e).lower():
            self.logger.error(f"use_honest_shares: cannot {what}: {e}. monerod-sim without the share "
                              "RPCs (sim-pop patch, 2026-10-19)? This attacker now uses no honest shares.")
            self.use_honest_shares = False
            return
        self._hs_failures += 1
        if self._hs_failures % 100 == 1:
            self.logger.warning(f"use_honest_shares: cannot {what}: {e} ({self._hs_failures} failures so far)")

    def _release_up_to(self, release_from: int, release_index: int) -> None:
        """Submit the attacker's divergent private blocks to the bridge in order.

        `release_from` comes from the strategy decision (the fork BEFORE the
        step mutated it); reading the post-update strategy.fork here would make
        the reveal submit an empty range and the attacker could never win
        (review C1)."""
        start = max(release_from, self._released_index + 1)
        if self.feed_parents:
            for rpc in self.bridge_rpcs:
                self._feed_parents(rpc, release_from)
        for idx in range(start, release_index + 1):
            try:
                blk = self.daemon_rpc.get_block(height=idx)
                self._warn_if_has_txs(blk, idx, "private")
                blob = blk.get("blob")
            except RPCError as e:
                self.logger.debug(f"release private block {idx}: {e}")
                blob = None
            if blob:
                for rpc in self.bridge_rpcs:
                    try:
                        rpc.submit_block(blob)
                    except RPCError as e:
                        # Expected for equal-height alts (gamma=0) and already-present blocks.
                        self.logger.debug(f"release private block {idx}: {e}")
            self._released_index = max(self._released_index, idx)

    def _feed_parents(self, rpc, release_from: int) -> None:
        """Submit to `rpc` the public blocks it may lack below the fork: from
        two below its height (its own block at a height may differ from the
        public one; an already-known block is a harmless error) to release_from
        - 1, in order, from the attacker's own daemon (which holds the public
        chain it forwarded into itself)."""
        try:
            bh = int(rpc.get_info().get("height", 0))
        except RPCError as e:
            self.logger.debug(f"feed parents: bridge height: {e}")
            return
        fed = 0
        for idx in range(max(bh - 2, 0), release_from):
            try:
                blob = self.daemon_rpc.get_block(height=idx).get("blob")
                if blob:
                    rpc.submit_block(blob)
                    fed += 1
            except RPCError as e:
                self.logger.debug(f"feed parent {idx}: {e}")
        if fed > 2:
            self.logger.info(f"fed {fed} public parents ({max(bh - 2, 0)}..{release_from - 1}) to a bridge at height {bh}")

    def _same_block(self, height: int):
        """True/False: the miner and the first bridge hold the same block at
        `height` (a missing bridge block counts as different). None if the
        miner's own block cannot be read."""
        try:
            mine = self._block_hash(self.daemon_rpc.get_block(height=height))
        except RPCError as e:
            self.logger.warning(f"adoption check: own block {height}: {e}")
            return None
        try:
            theirs = self._block_hash(self.bridge_rpc.get_block(height=height))
        except RPCError:
            theirs = None                           # bridge is shorter
        return bool(mine) and theirs == mine

    def _concede_if_rejected(self, priv_height: int) -> bool:
        """After a cash-out reveal: if the first bridge's block at the
        attacker's tip height is not the attacker's tip, the reveal was
        rejected; concede. The bridge judges a submitted block synchronously,
        so the check can run right after the release."""
        if self._same_block(priv_height - 1) is not False:
            return False
        return self._concede(priv_height, f"reveal rejected by the bridge (tip {priv_height - 1})")

    def _concede_if_diverged(self, pub_height: int, priv_height: int) -> bool:
        """The committed prefix (below the strategy's fork) must still be the
        bridge's chain. A bridge can adopt a reveal and later switch back (a
        det-tie flip, smoke 2026-09-28); the strategy would keep treating the
        dropped blocks as committed. Concede if they differ."""
        height = min(self.strategy.fork, pub_height, priv_height) - 1
        if height < 0 or self._same_block(height) is not False:
            return False
        return self._concede(priv_height, f"committed block {height} dropped by the bridge")

    def _concede(self, priv_height: int, reason: str) -> bool:
        """Leave the private branch: pop it down to the hash-verified common
        ancestor with the bridge, move the strategy's fork to the public
        height, and forward the public chain into the miner. Returns True if
        it conceded.

        Order: flush the alt DB, pop, then forward. monerod keeps honest
        blocks forwarded onto the attacker's branch in its alt DB, and once
        the branch is popped it cannot connect them again (build_alt_chain:
        an alt chain may not start at the main tip, "main blockchain wrong
        height"); the miner would then mine on a stale parent (smokes
        2026-09-28). Needs monerod-sim with the alt-flush RPC."""
        try:
            pub_info = self.bridge_rpc.get_info()
            pub_height = int(pub_info.get("height", 0))
        except RPCError as e:
            self.logger.warning(f"concede: bridge height: {e}")
            return False
        # Re-read our own height: the native miner keeps adding blocks while
        # this tick runs, and popping from the tick's stale height would leave
        # part of the branch in place (campaign 6, 2026-09-29).
        try:
            priv_height = int(self.daemon_rpc.get_info().get("height", priv_height))
        except RPCError as e:
            self.logger.warning(f"concede: own height re-read failed, using {priv_height}: {e}")
        ancestor = self._common_ancestor_with_bridge(pub_height, priv_height)
        npop = priv_height - (ancestor + 1)
        # Clear the alt DB first. The miner and the forwarder run
        # concurrently, so an honest block can land there despite the feed
        # cap (smoke 2026-09-28: the miner's own block and a forwarded honest
        # block at the same height, 0.2 s apart). Without the flush it could
        # never be connected once the branch is popped. If the daemon cannot
        # flush (a binary without the patch), change nothing.
        try:
            self.daemon_rpc.flush_alt_blocks()
        except RPCError as e:
            self.logger.error(f"{reason} but the alt-block flush failed, not conceding: {e}")
            return False
        if npop > 0:
            try:
                self.daemon_rpc.pop_blocks(npop)
            except RPCError as e:
                self.logger.warning(f"{reason} but pop_blocks({npop}) failed: {e}")
                return False
        self.strategy.fork = pub_height
        self._released_index = pub_height - 1
        self._forwarded_index = ancestor
        for k in [k for k in self._forwarded_hashes if k > ancestor]:
            del self._forwarded_hashes[k]
        self._forward_public_blocks(pub_height, pub_info.get("top_block_hash"))
        # share_announce (2026-12-04): a concession ends any announcement in
        # flight and re-arms the strategy; left "announced", it would reveal
        # a later A2 against a fork the concession just moved.
        self._announce_job = None
        if getattr(self.strategy, "name", None) == "share_announce":
            self.strategy.reset_announce()
        self.logger.info(f"{reason}; popped {npop} private block(s) to ancestor "
                         f"{ancestor}, fork -> {pub_height}")
        return True

    def _sync_start_state(self, pub_height: int, priv_height: int) -> None:
        """One-time, first tick with a bridge: start the strategy's fork and
        both watermarks at the hash-verified common ancestor of the miner's
        and the bridge's chains (2026-09-26).

        With `general.mining.chain_snapshot` every daemon boots on the same
        pre-mined chain (336 blocks on the h10 preset). The strategy used to
        start at fork = attack_start_height = 0, so its first tick read a
        336-block private branch TIED with a 336-block honest branch: it
        submitted the whole grafted prefix to the bridge and forwarded it
        back into the miner (~700 already-have RPCs, during which honest
        blocks were not forwarded) and, if the attacker found the next block
        before honest did, released it at once as a lead-1 reveal over a
        phantom honest branch instead of withholding it. Genesis-only chains
        had the same one-block artifact (fork 0 vs a common genesis).
        Aligning on the common ancestor removes both; the ancestor walk costs
        two RPCs when the tips match."""
        if pub_height <= 0 or priv_height <= 0:
            return                                  # a daemon has no chain yet; retry next tick
        self._start_synced = True
        ancestor = self._common_ancestor_with_bridge(pub_height, priv_height)
        common = ancestor + 1                       # block COUNT both chains share
        if self.strategy.fork < common:
            self.strategy.fork = common
        self._forwarded_index = max(self._forwarded_index, ancestor)
        self._released_index = max(self._released_index, ancestor)
        # Seed the reorg-detection window with the shared hashes so the first
        # forward tick sees no phantom reorg (review C3 rescan compares them).
        for idx in range(max(0, ancestor - self.REORG_WINDOW), ancestor + 1):
            try:
                h = self._block_hash(self.bridge_rpc.get_block(height=idx))
            except RPCError:
                h = None
            if h:
                self._forwarded_hashes[idx] = h
        self.logger.info(f"start sync: common ancestor at height {ancestor} "
                         f"(public {pub_height}, private {priv_height}); "
                         f"fork -> {self.strategy.fork}")

    def _common_ancestor_with_bridge(self, pub_height: int, priv_height: int,
                                     limit: int = 256) -> int:
        """The highest height at which the offline miner's chain and the
        bridge's (public) chain hold the SAME block hash, found by walking
        down from min(pub, priv). The eclipse composition can leave the
        miner on a branch that diverged from the public chain far below the
        strategy's fork (a stale private branch the island resurrected), and
        releasing from `fork` then submits blocks whose parents the network
        never had — monerod files them as orphans and answers OK, so the
        loss is invisible (the v10 release-side failure)."""
        hi = min(pub_height, priv_height)
        for h in range(hi - 1, max(-1, hi - 1 - limit), -1):
            try:
                mine = self._block_hash(self.daemon_rpc.get_block(height=h))
                pubs = self._block_hash(self.bridge_rpc.get_block(height=h))
            except RPCError:
                continue
            if mine and pubs and mine == pubs:
                return h
        return 0

    def _island_cash_out(self, pub_height: int, priv_height: int) -> bool:
        """Cash-on-lead island lifecycle: the moment the island branch is
        `island_cash_lead` blocks ahead of the honest public chain, release
        the combined chain and commit the win.

        v11: the release starts at the hash-verified common ancestor with the
        bridge (NOT the strategy's fork — the miner may sit on a branch the
        fork bookkeeping no longer describes), and the fork commits ONLY on
        verified adoption (the bridge's height reaching ours). A submitted
        branch that fails to convince the network leaves fork and the
        release watermark untouched, so the next tick re-releases the same
        connected range instead of orphaning everything after a phantom
        commit — the fire-and-forget assumption that held at gamma~0 without
        islands does not survive them."""
        if not self.island_rpcs or not self._island_heights or not self.strategy:
            return False
        if self.strategy.fork >= priv_height:
            return False                      # nothing divergent to cash
        lead = max(self._island_heights) - pub_height
        if lead < self.island_cash_lead:
            return False
        ancestor = self._common_ancestor_with_bridge(pub_height, priv_height)
        if ancestor >= priv_height:
            return False                      # nothing divergent after all
        self._released_index = min(self._released_index, ancestor)
        self._release_up_to(ancestor, priv_height - 1)
        adopted = False
        try:
            adopted = int(self.bridge_rpc.get_info().get("height", 0)) >= priv_height
        except RPCError as e:
            self.logger.debug(f"cash-out adoption check: {e}")
        if adopted:
            self.strategy.fork = priv_height
            self.logger.info(f"Island cash-out at lead {lead} from ancestor "
                             f"{ancestor}: committed through height {priv_height}")
        else:
            self.logger.info(f"Island cash-out at lead {lead} from ancestor "
                             f"{ancestor}: NOT adopted yet (bridge behind) — will retry")
        return adopted

    def run_iteration(self) -> float:
        # 1. Keep the offline miner mining.
        try:
            self._native_run_iteration()
        except RPCError as e:
            self.logger.warning(f"native mining iteration: {e}")

        # 2. Ensure all bridges are connected (public read/publish path) and
        #    islands too (eclipse composition, if configured).
        if len(self.bridge_rpcs) < len(self.bridge_agent_ids):
            self._connect_bridges()
        if not self.bridge_rpcs:
            return 1.0
        if self.island_agent_ids and len(self.island_rpcs) < len(self.island_agent_ids):
            self._connect_islands()

        # 3/4. Read both chains (height + honest tip hash for reorg detection).
        try:
            self._select_read_bridge()
            pub_info = self.bridge_rpc.get_info()
            pub_height = int(pub_info.get("height", 0))
            pub_tip_hash = pub_info.get("top_block_hash")
            priv_info = self.daemon_rpc.get_info()
            priv_height = int(priv_info.get("height", 0))
        except RPCError as e:
            self.logger.warning(f"height read failed: {e}")
            return self._reaction_interval_s()

        # 4a. use_honest_shares: while the miner mines on the public tip, hand
        #     it the honest shares on that tip (the same get_info replies, so
        #     no extra RPC on ticks with a private tip).
        if self.use_honest_shares:
            self._relay_honest_shares(priv_height, priv_info.get("top_block_hash"), pub_tip_hash)

        # 4b. Eclipse composition: sync own chain with the islands BOTH ways
        #     BEFORE the strategy looks at heights — victim blocks pulled in
        #     here grow the private lead the strategy reasons about, and the
        #     mirror keeps victims building on the attacker's current chain.
        if self.island_rpcs:
            self._pull_island_blocks()
            try:
                priv_height = int(self.daemon_rpc.get_info().get("height", 0))
            except RPCError as e:
                self.logger.warning(f"private height re-read failed: {e}")
            self._mirror_private_blocks(priv_height)

        self._ensure_strategy(self.attack_start_height)
        if not self._start_synced:
            self._sync_start_state(pub_height, priv_height)

        # 4c. Rejection-aware: whenever the public tip changes, check that the
        #     committed prefix is still the bridge's chain, BEFORE any honest
        #     block is forwarded onto the attacker's branch.
        if self.reject_aware and pub_tip_hash != self._divergence_checked:
            self._divergence_checked = pub_tip_hash
            if self._concede_if_diverged(pub_height, priv_height):
                return self._reaction_interval_s()

        # 5. Strategy decision first: forward_to (below) depends on it.
        #     now_ms (2026-12-03) drives share_announce's wall-clock wait
        #     between releasing A1 and releasing A2; other strategies ignore it.
        decision = self.strategy.update(pub_height, priv_height, branch_weights=self._branch_weights,
                                         now_ms=int(time.time() * 1000))
        if self.strategy.name in ("learned", "param_stubborn") and self.strategy.last_learned is not None:
            obs, key, act, stored = self.strategy.last_learned
            self.strategy.last_learned = None
            self.logger.debug(f"learned: obs={obs} key={key} action={act} stored={stored}")
            n = self.strategy.learned_decisions + self.strategy.fallback_decisions
            if n % 200 == 0:
                self.logger.info(f"learned: decisions={n} stored={self.strategy.learned_decisions} "
                                 f"fallback={self.strategy.fallback_decisions} "
                                 f"clipped={self.strategy.clipped_decisions} "
                                 f"suppressed_reveals={self.strategy.suppressed_reveals}")
        if (self.strategy_name in ("window_stubborn", "deep_hunt", "learned", "param_stubborn", "share_announce")
                and decision.release_to is not None
                and pub_height >= self.strategy.start_height):   # warm-up publishes everything
            fork = decision.release_from
            att_objects, att_weight, hon_weight = (self.strategy.last_weights or (0, 0, 0))[:3]
            # the check gate counts "<strategy>: reveal" lines; a learned/param release with no
            # honest block (publish_lead) orphans nothing and is logged as a publish instead
            kind = "publish" if (self.strategy_name in ("learned", "param_stubborn") and pub_height == fork) else "reveal"
            self.logger.info(
                f"{self.strategy_name}: {kind} fork={fork} a={priv_height - fork} "
                f"h={pub_height - fork} objects={att_objects} weight={att_weight} "
                f"honest_weight={hon_weight}")

        # 5b. Rejection-aware: the strategy conceded (honest is taller). Leave
        #     the branch by pop + forward, not by piling honest blocks onto it.
        if self.reject_aware and decision.adopt_public:
            if self._concede(priv_height, "strategy conceded"):
                return self._reaction_interval_s()

        # 5c. share_announce (MRL #146 2.3): the strategy released the fork
        #     block ONLY -- A1, within d of the honest block at that height.
        #     Start the announcement of the shares withheld on A1 to every
        #     registry node, as alternate workshares nobody relays. The
        #     release_from == release_to shape is unique to this strategy's
        #     trigger tick (a full reveal releases from..priv-1, a hold
        #     releases nothing), and the start-height gate keeps warm-up
        #     publishes out.
        if (self.strategy_name == "share_announce" and decision.release_to is not None
                and decision.release_to == decision.release_from
                and pub_height >= self.strategy.start_height):
            self._start_share_announce(decision.release_from)

        # 5d. Pump the in-flight announcement (A1 first, then its shares, per
        #     node, retrying failures) until the strategy advances past A1
        #     (the A2 reveal or a concession moved the fork): after that,
        #     later shares on A1's tip cannot be embedded in A2 anymore.
        if self._announce_job and self.strategy and self.strategy.fork > self._announce_job["fork"]:
            self._announce_job = None
        if self._announce_job:
            self._pump_share_announce()

        # 6. Forward honest blocks into the offline miner (reorg-aware, capped
        #    by decision.forward_to). Island mode (v13) additionally caps the
        #    feed at the strategy's fork while withholding: fed honest blocks
        #    compound into the miner's main (5 h/s of adoption + the
        #    attacker's own 4) and the victim's island branch (6 h/s) can
        #    never overtake it from behind — v12's measured stall. With the
        #    cap, the miner's main during withholding is the private branch
        #    alone; the longer victim branch takes it over via the pull, the
        #    attacker then mines ON it, and the concession path (fork = pub)
        #    re-opens the feed automatically. Base (non-island) behavior is
        #    byte-identical.
        cap = decision.forward_to
        if self.island_rpcs and self.strategy and cap is None:
            cap = self.strategy.fork
        # Rejection-aware: cap at the fork BEFORE this step. A cash-out has
        # already moved strategy.fork to the attacker's tip; forwarding up to
        # it would put the honest block into the miner's alt DB before the
        # reveal is judged, and a concession pop could not bring it back. An
        # adopt-public step must forward (that is the concession itself).
        if self.reject_aware and not decision.adopt_public:
            cap = decision.release_from if cap is None else min(cap, decision.release_from)
        self._forward_public_blocks(pub_height, pub_tip_hash, cap)

        # 7. Release per decision. The offline miner's chain already contains
        #    victim blocks (pulled above), so the release cashes the combined
        #    branch unchanged.
        self._deliver_tip_shares()
        if decision.release_to is not None:
            self._release_up_to(decision.release_from, decision.release_to)
            if self.strategy.fork > decision.release_from:
                self._queue_tip_delivery(priv_info.get("top_block_hash"), priv_height)
                self._deliver_tip_shares()
            # 7b. A cash-out moved the fork to the attacker's tip on the
            #     assumption that the reveal wins. Check it.
            if self.reject_aware and self.strategy.fork > decision.release_from:
                self._concede_if_rejected(priv_height)

        # 8. Island cash-out (v2 lifecycle): bank the combined branch the
        #    moment it leads honest by `island_cash_lead`, regardless of the
        #    strategy's own timing.
        if self.island_rpcs:
            self._island_cash_out(pub_height, priv_height)

        return self._reaction_interval_s()


def main():
    parser = SelfishMinerAgent.create_argument_parser("Selfish-mining attacker agent")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    agent = SelfishMinerAgent(
        agent_id=args.id,
        shared_dir=args.shared_dir,
        daemon_rpc_port=args.daemon_rpc_port,
        wallet_rpc_port=args.wallet_rpc_port,
        p2p_port=args.p2p_port,
        rpc_host=args.rpc_host,
        log_level=args.log_level,
        attributes=args.attributes,
    )
    agent.run()


if __name__ == "__main__":
    main()
