# agents/selfish_strategy.py
"""Selfish-mining decision state machines (no RPC, no I/O).

Heights are block COUNTS (monerod get_info 'height' = top index + 1). `fork`
is the count of blocks common to both chains; the attacker's divergent block
indexes are fork..priv_height-1. `release_to` in the returned decision is a
block INDEX (the highest divergent index to submit to the bridge), or None.

`honest` is the neutral baseline and `eyal_sirer` the textbook Eyal-Sirer state
machine. The phase-2 stubborn variants (`trail_stubborn`, `equal_fork_stubborn`,
`lead_stubborn`) layer on top of eyal_sirer (§4.2 of the phase-2 design). The
`release_lead` knob (default 1 = textbook) parametrizes when eyal_sirer's
cash-out fires: `release_lead: 2` is the conservative release-at-lead-2 policy
Qubic actually ran on Monero in 2025 (Lee & Kim 2025, arXiv:2512.01437) --
release the private chain while still two clear rather than waiting for honest
to close to one. This apparatus runs at gamma~0: a released equal-height tie
block does not propagate (a reactive attacker publishing through its own
bridges is always second), so the attacker loses every tie and the
tie-exploiting variants realize at or below eyal_sirer -- they are built to pay
off at gamma>0. See studies/sop/docs/20260912_selfish_mining_results.md and the specs under
docs/superpowers/specs/2026-09-12-selfish-mining-apparatus-design.md (+ -phase2-design.md).

`window_stubborn` attacks Share-or-Perish (SoP): SoP judges a fork subjectively
(and rejects withheld/late blocks) only while the alt branch holds fewer than
`window_objects` WORK OBJECTS (a block counts as 1 + its embedded valid
shares); at or past the window every lateness factor is 1 and honest nodes
compare MRL #146's share-counted WEIGHT, not a block count or plain
cumulative difficulty -- each recent block weighs
`unit * (1 + its valid embedded shares)`, `unit = max(1, difficulty // w)`.
`window_objects = 0` is "no window", for the stock cells (stock monerod has
none): the attacker then reveals as soon as it is heavier. The attacker withholds while its branch is still inside the
window or its weight does not exceed honest's, reveals once BOTH the window
and the weight conditions hold, and gives up once honest leads by
`give_up_depth` blocks -- or, with `give_up_objects >= 0` (2026-10-23), once
the honest branch holds MORE THAN that many work objects more than the
private one, counted since the fork and including each side's pending
tip-pool shares (tevador's simulator attacker and sop_race_model.py's
`give_up_objects`; the block-depth rule is then not applied). The block
rule can strand the attacker: past the window and behind by weight it can
never reveal, yet its block count keeps pace with honest's (the same
difficulty, a hashrate ratio of 0.45:0.55), so the honest lead rarely
reaches 5 blocks -- 17-27 h of each 72 h v4 run at alpha 0.45 were spent
that way (studies/sop/docs/20261023_sop_scale_n300_smoke.md). Past the window there is no "withhold while
comfortably ahead" arm (unlike eyal_sirer/lead_stubborn): waiting for honest
to close in only risks losing the weight lead the attacker already has, and
the spec's own analysis models revealing at the first opportunity once past
the window.

`deep_hunt` (2026-10-19) wants a deep reorg, not revenue: the Qubic-style
10+ block tip pop. It is window_stubborn (same give-up rule, window and
weight test) that never reveals before the honest branch holds
`release_depth` blocks past the fork (default 10), so every reveal orphans
at least that many honest blocks; until then it withholds even while
ahead. tevador's MRL #146 simulator attacker is the same idea with a
give-up of 5 work objects instead of whole blocks.

`share_announce` (2026-12-03) tests whether MRL #146's subjective window
actually binds: it makes the shares withheld on a private branch count
INSIDE the window by announcing them as the issue's 2.3 "alternate
workshares" in the d-second gap between releasing the fork block A1 and
releasing the block A2 that embeds them. The strategy decides the block
timeline; the share fan-out itself is the agent's (selfish_miner.py
_start_share_announce/_pump_share_announce), because a 2.3 share is
accepted but never relayed, so only the attacker can deliver it to each
node. See _share_announce_decision.
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional


@dataclass
class ReleaseDecision:
    release_to: Optional[int] = None   # highest divergent block INDEX to release, or None
    adopt_public: bool = False         # attacker abandoned its private branch this step
    release_from: int = 0              # lowest divergent block INDEX to release (the fork
                                       # BEFORE this step mutated it; the caller must use this,
                                       # not the post-update .fork, or the reveal submits nothing)
    forward_to: Optional[int] = None   # cap on how far honest blocks may be forwarded into the
                                       # offline miner (index-exclusive bound), or None = uncapped


class SelfishStrategy:
    def __init__(self, name: str, start_height: int, trail_depth: int = 1,
                 release_lead: int = 1, window_objects: int = 48,
                 give_up_depth: int = 2, release_depth: int = 10,
                 window_rule: str = "v3", give_up_objects: int = -1,
                 policy_file: Optional[str] = None, alpha: Optional[float] = None,
                 publish_lead: int = 0, reveal_margin: int = 1, reveal_depth: int = 1,
                 block_deficit: int = 0, hold_shares: int = 0,
                 announce_wait_ms: int = 6000):
        if name not in (
            "honest",
            "eyal_sirer",
            "trail_stubborn",
            "equal_fork_stubborn",
            "lead_stubborn",
            "window_stubborn",
            "deep_hunt",
            "learned",
            "param_stubborn",
            "share_announce",
        ):
            raise ValueError(f"unknown strategy: {name}")
        self.name = name
        self.start_height = int(start_height)
        self.fork = int(start_height)
        self.trail_depth = int(trail_depth)
        self.release_lead = int(release_lead)
        if self.release_lead < 1:
            raise ValueError(f"release_lead must be >= 1, got {release_lead}")
        self.window_objects = int(window_objects)
        if self.window_objects < 0:     # 0 = no window (stock)
            raise ValueError(f"window_objects must be >= 0, got {window_objects}")
        self.give_up_depth = int(give_up_depth)
        if self.give_up_depth < 1:
            raise ValueError(f"give_up_depth must be >= 1, got {give_up_depth}")
        self.give_up_objects = int(give_up_objects)   # window_stubborn, deep_hunt: -1 = block rule
        self.release_depth = int(release_depth)   # deep_hunt only
        if self.release_depth < 1:
            raise ValueError(f"release_depth must be >= 1, got {release_depth}")
        if window_rule not in ("v3", "20261020"):
            raise ValueError(f"unknown window_rule: {window_rule}")
        self.window_rule = window_rule
        self._was_tie = False   # equal_fork_stubborn: set on a tie contest (a == h >= 1)
        self.last_weights = None   # window_stubborn: last branch_weights() result seen
        # learned (2026-10-25, studies/sop/scripts/sop_rl.py): a policy table over the exact-MDP
        # observation, loaded at construction so a bad file fails the run at once
        self.policy = None
        self.policy_meta = None
        self.alpha = alpha
        self.learned_decisions = self.fallback_decisions = self.clipped_decisions = 0
        self.suppressed_reveals = 0
        self.last_learned = None   # (obs, key, action, stored) of the last learned decision
        # param_stubborn (2026-10-26, studies/sop/scripts/sop_attacker_search.py): the sim's window_stubborn
        # noown rule with knobs (scripts/sop_policy.py::param_stubborn; G = give_up_objects), run
        # through the learned decision path (same observation, reveal gate and counters)
        self.publish_lead, self.reveal_margin = int(publish_lead), int(reveal_margin)
        self.reveal_depth, self.block_deficit, self.hold_shares = int(reveal_depth), int(block_deficit), int(hold_shares)
        # share_announce (2026-12-03): the wall-clock gap between releasing
        # A1 and releasing A2. Must exceed the network's d (5 s in the cells)
        # so every node has seen each announced share more than d before A2.
        self.announce_wait_ms = int(announce_wait_ms)
        if self.announce_wait_ms < 0:
            raise ValueError(f"announce_wait_ms must be >= 0, got {announce_wait_ms}")
        self.announce_state = "armed"   # share_announce: armed | announced
        self.announced_at_ms = None     # set when A1 is released (the trigger tick's now_ms)
        self.delivered_at_ms = None     # set/updated by the agent on each successful delivery
        if name == "param_stubborn":
            if self.give_up_objects < 0:
                raise ValueError("param_stubborn needs give_up_objects >= 0 (the objects give-up G)")
            if self.reveal_margin < 1 or self.reveal_depth < 1 or \
                    min(self.publish_lead, self.block_deficit, self.hold_shares) < 0:
                raise ValueError("param_stubborn: reveal_margin and reveal_depth >= 1; "
                                 "publish_lead, block_deficit and hold_shares >= 0")
        if name == "learned":
            if not policy_file:
                raise ValueError("strategy learned needs policy_file")
            path = Path(policy_file)
            if not path.is_absolute():
                path = Path(__file__).resolve().parents[1] / path
            from scripts.sop_policy import load_policy
            try:
                self.policy, self.policy_meta = load_policy(str(path))
            except (FileNotFoundError, ValueError) as e:
                raise ValueError(f"learned: cannot load policy_file {policy_file}: {e}") from e
            pa = self.policy_meta.get("alpha")
            if alpha is not None and pa is not None and abs(float(pa) - float(alpha)) > 1e-9:
                raise ValueError(f"learned: policy_file {policy_file} was trained for alpha {pa}, cell has {alpha}")
            c = self.policy_meta.get("key_clip", {})
            self._key_clip = (int(c.get("d", 128)), int(c.get("p", 48)), int(c.get("d_bin", 1)),
                              int(c.get("p_bin", 1)))

    def reset_announce(self) -> None:
        """share_announce: back to "armed" with no timestamps. The agent calls
        it when it concedes (2026-12-04), so a concession in the middle of an
        announcement cannot leave the strategy waiting to reveal an A2 against
        a fork the concession moved."""
        self.announce_state = "armed"
        self.announced_at_ms = None
        self.delivered_at_ms = None

    def mark_share_delivery(self, now_ms: int) -> None:
        """share_announce: the agent reports a successful delivery (A1 or a
        share, to any target). The reveal wait restarts from the LAST one, so
        the last node's last share keeps its full announce_wait_ms margin
        before A2 (selfishmining review 2026-12-03, bug 2: the wait was timed
        from A1's release, which the fan-out duration eats into). With no
        delivery ever reported the wait falls back to the release tick."""
        self.delivered_at_ms = now_ms

    def update(self, pub_height: int, priv_height: int,
               branch_weights: Optional[Callable[[int, int, int], Optional[tuple]]] = None,
               now_ms: Optional[int] = None) -> ReleaseDecision:
        # `old_fork` is the divergence point for THIS step's release range. Every
        # returned decision carries it as release_from, because the reveal/adopt
        # branches below move self.fork forward and a caller that read the
        # post-update .fork would compute an empty release range (see review C1).
        old_fork = self.fork

        # Honest, or any strategy during warm-up: publish everything immediately.
        if self.name == "honest" or pub_height < self.start_height:
            self.fork = pub_height
            return ReleaseDecision(
                release_from=old_fork,
                release_to=(priv_height - 1) if priv_height > 0 else None,
                adopt_public=False,
                forward_to=None,
            )

        a = priv_height - old_fork   # private branch length
        h = pub_height - old_fork    # honest branch length since fork

        if self.name == "eyal_sirer":
            return self._eyal_sirer_decision(old_fork, pub_height, priv_height, a, h)
        if self.name == "trail_stubborn":
            return self._trail_stubborn_decision(old_fork, pub_height, priv_height, a, h)
        if self.name == "equal_fork_stubborn":
            return self._equal_fork_stubborn_decision(old_fork, pub_height, priv_height, a, h)
        if self.name == "window_stubborn":
            return self._window_stubborn_decision(old_fork, pub_height, priv_height, a, h, branch_weights)
        if self.name == "deep_hunt":
            return self._deep_hunt_decision(old_fork, pub_height, priv_height, a, h, branch_weights)
        if self.name == "share_announce":
            return self._share_announce_decision(old_fork, pub_height, priv_height, a, h, now_ms)
        if self.name in ("learned", "param_stubborn"):
            return self._learned_decision(old_fork, pub_height, priv_height, a, h, branch_weights)
        return self._lead_stubborn_decision(old_fork, pub_height, priv_height, a, h)

    @staticmethod
    def observation(a: int, h: int, weights, window: Optional[int] = None) -> tuple:
        """The exact-MDP state (studies/sop/scripts/sop_mdp.py: a, D, xa, pa, h, xh, ph) from
        the 8-tuple _branch_weights() returns: D = attacker objects - honest
        objects (blocks + embedded shares, in OBJECTS, not weight units;
        honest pending excluded), x = objects past each branch's first block
        capped at the window (32 by default: (K - 1) * w) and both collapsed
        to it once either passes, pa = weights[5] - weights[0], ph =
        weights[6] - weights[7]."""
        from scripts.sop_policy import WINDOW
        W = WINDOW if window is None else int(window)
        xa, xh = min(int(weights[3]), W), min(int(weights[4]), W)
        if xa >= W or xh >= W:
            xa = xh = W
        return (int(a), int(weights[0]) - int(weights[7]), xa, int(weights[5]) - int(weights[0]),
                int(h), xh, int(weights[6]) - int(weights[7]))

    def _learned_decision(self, old_fork: int, pub_height: int, priv_height: int,
                          a: int, h: int,
                          branch_weights: Optional["Callable[[int, int, int], Optional[tuple]]"]
                          ) -> ReleaseDecision:
        """Look the observation up in the policy table; sim_stubborn (the
        window_stubborn noown rule) in unseen states. publish (only with no
        honest block) releases without a weight test, there is no competing
        branch; reveal is only released if the strategy's own acceptance test
        passes (past the window and ahead by weight, as window_stubborn), else
        it becomes a hold and is counted as suppressed."""
        from scripts.sop_policy import (GIVE_UP, HOLD, PUBLISH, REVEAL, ACTION_NAMES, key_of, param_stubborn,
                                        sim_stubborn)
        give_up = ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=True, forward_to=None)
        hold = ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=False, forward_to=old_fork)
        if a == 0 and h == 0:
            return hold
        weights = branch_weights(old_fork, priv_height, pub_height) if branch_weights else None
        self.last_weights = weights
        if weights is None or len(weights) < 8:
            return hold
        obs = self.observation(a, h, weights, self.window_objects)
        if self.name == "param_stubborn":
            key, stored = obs, True
            action = param_stubborn(obs, G=self.give_up_objects, L=self.publish_lead, M=self.reveal_margin,
                                    R=self.reveal_depth, B=self.block_deficit, Z=self.hold_shares,
                                    W=self.window_objects)
            self.learned_decisions += 1
        else:
            key = key_of(obs, *self._key_clip)
            action = self.policy.get(key)
            stored = action is not None
            if stored:
                self.learned_decisions += 1
            else:
                action = sim_stubborn(obs)
                self.fallback_decisions += 1
            if key != obs:
                self.clipped_decisions += 1
        self.last_learned = (obs, key, ACTION_NAMES[action], stored)
        if action == GIVE_UP:
            self.fork = pub_height
            return give_up
        if action == PUBLISH:
            if h != 0 or a < 1:
                return hold
            self.fork = priv_height
            return ReleaseDecision(release_from=old_fork, release_to=priv_height - 1, adopt_public=False, forward_to=None)
        if action == REVEAL:
            past = max(weights[3], weights[4]) >= self.window_objects
            if a < 1 or h < 1 or not past or weights[1] <= weights[2]:
                self.suppressed_reveals += 1
                return hold
            self.fork = priv_height
            return ReleaseDecision(release_from=old_fork, release_to=priv_height - 1, adopt_public=False, forward_to=None)
        return hold

    def _eyal_sirer_decision(self, old_fork: int, pub_height: int, priv_height: int, a: int, h: int) -> ReleaseDecision:
        """Textbook Eyal-Sirer decision body, parametrized by `self.release_lead`
        (1 = textbook). Shared by the `eyal_sirer` strategy itself and by the
        stubborn variants' `a >= h` / fallthrough arms (§4.2: each stubborn
        variant is "like eyal_sirer except ...", so they inherit the knob)."""
        # Honest overtook (or attacker has nothing on the branch): adopt public.
        if a < h or (h > 0 and a == 0):
            self.fork = pub_height
            return ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=True, forward_to=None)

        # Honest has not moved since the fork: keep withholding.
        if h == 0:
            return ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=False, forward_to=None)

        # a >= h >= 1 from here.
        if a == h:
            # Tie/race: submit the whole private branch. At gamma=0 the
            # equal-height tip does not propagate; the attacker only wins if it
            # later extends (handled next tick as a-h==1). Fork is NOT moved.
            return ReleaseDecision(release_from=old_fork, release_to=priv_height - 1, adopt_public=False, forward_to=None)

        if 0 < a - h <= self.release_lead:
            # Honest closed to within `release_lead`: reveal all -> strictly
            # longer -> win. eyal_sirer is release_lead=1 (wait until honest is
            # exactly one behind, maximising honest waste). release_lead=2 is
            # Qubic's observed conservative policy (Lee & Kim 2025): cash out
            # while still two clear, trading one honest block of waste per run
            # for safety from the tie races a slow reveal loses at gamma~0.
            self.fork = priv_height
            return ReleaseDecision(release_from=old_fork, release_to=priv_height - 1, adopt_public=False, forward_to=None)

        # a - h > release_lead: still comfortably ahead; withhold.
        return ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=False, forward_to=None)

    def _trail_stubborn_decision(self, old_fork: int, pub_height: int, priv_height: int, a: int, h: int) -> ReleaseDecision:
        """trail_stubborn(j): like eyal_sirer, but refuses to concede while
        trailing by at most `trail_depth` (j), hoping to catch back up."""
        # Behind by more than j, or nothing to trail with at all: concede.
        if (a == 0 and h > 0) or (h - a > self.trail_depth):
            self.fork = pub_height
            return ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=True, forward_to=None)

        # Trailing within tolerance: hold. Withhold the honest blocks past the
        # fork from the miner too, so it keeps mining the private branch.
        if 0 < h - a <= self.trail_depth:
            return ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=False, forward_to=old_fork)

        # a >= h: eyal_sirer rules.
        return self._eyal_sirer_decision(old_fork, pub_height, priv_height, a, h)

    def _equal_fork_stubborn_decision(self, old_fork: int, pub_height: int, priv_height: int, a: int, h: int) -> ReleaseDecision:
        """like eyal_sirer, but never concedes straight out of a tie: once it has
        contested a tie, if honest only breaks the tie by one it holds one more
        round instead of adopting, hoping to re-level."""
        if a < h:
            if self._was_tie and h - a == 1:
                # Just fell out of a tie by one: hold instead of conceding.
                return ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=False, forward_to=old_fork)
            self._was_tie = False
            self.fork = pub_height
            return ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=True, forward_to=None)

        # a >= h: eyal_sirer rules; track whether this step is the tie contest
        # itself so the next step knows whether a one-block honest lead is "out
        # of a tie" (hold) or a plain overtake (adopt).
        decision = self._eyal_sirer_decision(old_fork, pub_height, priv_height, a, h)
        self._was_tie = a == h and a >= 1
        return decision

    def _lead_stubborn_decision(self, old_fork: int, pub_height: int, priv_height: int, a: int, h: int) -> ReleaseDecision:
        """like eyal_sirer, but it holds its top block back at the overtake
        threshold. When honest catches to within one (h > 0, a - h == 1) -- where
        eyal_sirer would reveal the whole branch and win by one -- lead_stubborn
        instead reveals all BUT the top private block (a tie that bets on gamma)
        and keeps the top hidden, fork unmoved. It cashes the moment it is >= 2
        ahead of an *active* honest chain (h > 0, a - h >= 2): it reveals
        everything and commits the strictly-longer overtake (fork = priv_height,
        a real win).

        The a-h>=2 cash is the winning commit path and is load-bearing: without
        it lead_stubborn only ever advances `fork` by conceding, so it can never
        place a block on the canonical chain (realized share 0.000, attacker
        orphan 1.000 -- the 2026-09-13 bug, see studies/sop/docs/20260912_selfish_mining_results.md).
        The cash requires h > 0: while honest has not moved (h == 0) the attacker
        must keep withholding its secret lead, not reveal it. At gamma~0 the held
        tie never propagates, so lead_stubborn realizes at or below eyal_sirer;
        the one-round hold only pays at gamma>0. (In the a-h==1 arm
        priv_height == pub_height + 1, so release_to = priv_height - 2 ==
        pub_height - 1: the same tie as before, only with the missing commit
        restored via the a-h>=2 arm.)"""
        if h > 0 and a - h == 1:
            # Hold the top: reveal all but the top private block (a tie at gamma=0).
            return ReleaseDecision(release_from=old_fork, release_to=priv_height - 2, adopt_public=False, forward_to=None)

        if h > 0 and a - h >= 2:
            # Cash the lead: reveal the whole branch -> strictly longer -> win.
            self.fork = priv_height
            return ReleaseDecision(release_from=old_fork, release_to=priv_height - 1, adopt_public=False, forward_to=None)

        # h == 0 (withhold), a == h (tie), a < h (adopt): eyal_sirer rules.
        return self._eyal_sirer_decision(old_fork, pub_height, priv_height, a, h)

    def _window_stubborn_decision(self, old_fork: int, pub_height: int, priv_height: int,
                                   a: int, h: int,
                                   branch_weights: Optional["Callable[[int, int, int], Optional[tuple]]"]
                                   ) -> ReleaseDecision:
        """Attacks Share-or-Perish (SoP): SoP judges a fork subjectively (and
        rejects withheld/late blocks) only while the alt branch holds fewer
        than `window_objects` WORK OBJECTS. At or past the window every
        lateness factor is 1, but the comparison is still MRL #146's
        share-counted WEIGHT (unit * (1 + shares) per recent block), not a
        block count or plain cumulative difficulty. Give up once honest leads by
        `give_up_depth` blocks. An attack only starts from a private lead, so
        a == 0 adopts as in eyal_sirer. Withhold entirely while honest hasn't
        moved (h == 0). Otherwise reveal only once BOTH the branch is past
        `window_objects` objects AND its weight exceeds honest's; hold
        (never withhold-while-comfortably-ahead, unlike eyal_sirer) in every
        other case -- past the window, waiting for honest to close in only
        risks losing the weight lead already held, and the spec's own
        analysis models revealing at the first opportunity.

        `give_up_objects >= 0` replaces the block-depth give-up with the
        race model's: give up once honest's work objects since the fork
        (blocks + embedded shares + pending tip-pool shares, weights[6])
        exceed the attacker's (weights[5]) by MORE THAN give_up_objects.
        That needs the 7-element branch_weights tuple; a shorter one (the
        "difficulty" weigh) or None holds, as a failed read does."""
        give_up = ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=True, forward_to=None)
        hold = ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=False, forward_to=old_fork)
        if (a == 0 and h > 0) or (self.give_up_objects < 0 and h - a >= self.give_up_depth):
            self.fork = pub_height
            return give_up

        if h == 0:
            return hold

        weights = branch_weights(old_fork, priv_height, pub_height) if branch_weights \
            else (a, a, h, max(a - 1, 0), max(h - 1, 0), a, h)
        self.last_weights = weights
        if weights is None:
            return hold
        if self.give_up_objects >= 0:
            if len(weights) < 7:
                return hold
            if weights[6] - weights[5] > self.give_up_objects:
                self.fork = pub_height
                return give_up
        att_objects, att_weight, hon_weight = weights[:3]
        if self.window_rule == "20261020" and len(weights) >= 5:
            # MRL #146 2026-10-16: objective once EITHER branch holds (k-1)*w
            # objects above its first block (window_objects = 32 in the specs).
            past = max(weights[3], weights[4]) >= self.window_objects
        else:
            # v3, or a weights tuple without the per-branch window counts (the
            # "difficulty" weigh on a stock network returns 3 values). Before
            # 2026-10-25 the 20261020 branch made `past` False for a 3-tuple,
            # so a stock attacker with window_rule 20261020 never revealed
            # (sop_v4_o5_stock_72h: 0 reveals in 6 x 72 h, every block orphaned).
            past = att_objects >= self.window_objects
        if not past or att_weight <= hon_weight:
            # Inside the window, or not ahead by weight: hold.
            return ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=False, forward_to=old_fork)

        # Past the window and ahead by weight: reveal the whole branch and win.
        self.fork = priv_height
        return ReleaseDecision(release_from=old_fork, release_to=priv_height - 1, adopt_public=False, forward_to=None)

    def _deep_hunt_decision(self, old_fork: int, pub_height: int, priv_height: int,
                            a: int, h: int,
                            branch_weights: Optional["Callable[[int, int, int], Optional[tuple]]"]
                            ) -> ReleaseDecision:
        """window_stubborn that waits for depth: give up exactly as
        window_stubborn does, and once the honest branch holds
        `release_depth` blocks past the fork, decide exactly as it does
        (window, then weight). Before that, hold -- even while ahead, and
        while honest hasn't moved -- so a reveal always orphans at least
        `release_depth` honest blocks."""
        if (a == 0 and h > 0) or (h - a >= self.give_up_depth) or h >= self.release_depth:
            return self._window_stubborn_decision(old_fork, pub_height, priv_height, a, h, branch_weights)
        return ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=False, forward_to=old_fork)

    def _share_announce_decision(self, old_fork: int, pub_height: int, priv_height: int,
                                 a: int, h: int, now_ms: Optional[int]) -> ReleaseDecision:
        """The MRL #146 2.3 share-announcement attack (2026-12-03): make the
        shares withheld on a private branch count INSIDE the subjective window
        by announcing them as alternate workshares in the d-second gap between
        releasing the fork block A1 and releasing the block A2 that embeds
        them.

        Timeline (d = the network's propagation-delay parameter, 5 s in the
        cells; announce_wait_ms must exceed it):
          1. withhold: mine A1, then shares s1..sn on A1, then A2 (which
             embeds s1..sn at slots major..major+n-1) privately -- the plain
             hold below; the daemon pools the miner's own shares locally, and
             the patched template embeds every share pooled on the block's
             (prev, height), so A2 carries them with no attacker effort.
          2. on the first honest block at the fork height (h >= 1): release
             A1 ONLY, within d of the honest block so every node scores it
             on time (l_b = 1). The agent (selfish_miner.py) detects this
             partial release and fans s1..sn out to every honest node as
             ALTERNATE workshares: sim_submit_workshare with relay off, so
             each node stamps its own first-seen time and -- 2.3 -- nobody
             relays them onward.
          3. wait announce_wait_ms of wall clock (the agent passes now_ms;
             without a clock the wait is skipped, so height-driven tests stay
             deterministic). Every node has now seen each share more than d
             before A2 exists.
          4. release A2 and everything above it. At A2's height no honest
             block has been seen, so main_seen falls back to A2's own seen
             time (conformance convention 5, ref null) and every announced
             share counts (l_w = 1): A2 weighs unit * (1 + n) IN-WINDOW,
             which the window was supposed to prevent.

        A share arriving at a node before its parent A1 is dropped BEFORE a
        first-seen time is stamped, so the agent submits A1 directly to each
        target node ahead of its shares. Shares mined after the announcement
        began but still embedded in A2 can be seen less than d before A2 at
        some node; those keep l_w = 0 there and merely do not count."""
        give_up = ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=True, forward_to=None)
        hold = ReleaseDecision(release_from=old_fork, release_to=None, adopt_public=False, forward_to=old_fork)

        if (a == 0 and h > 0) or a < 0:
            # a < 0 (2026-12-04): the miner's chain is below the fork, i.e. the
            # strategy moved its fork on a reveal the network did not take
            # and the miner has since been popped or reorged. There is no A1
            # to release: concede and resync (the agent's reject_aware path
            # pops to the common ancestor; a conceded winner pops nothing).
            self.reset_announce()
            self.fork = pub_height
            return give_up

        if self.announce_state == "announced":
            if h - a >= self.give_up_depth:
                # honest pulled too far ahead while we waited out d: concede
                self.announce_state = "armed"
                self.announced_at_ms = None
                self.delivered_at_ms = None
                self.fork = pub_height
                return give_up
            # The wait counts from the LAST delivery the agent reported
            # (mark_share_delivery), falling back to A1's release tick when
            # nothing was ever delivered (e.g. no shares were mined).
            base_ms = self.delivered_at_ms if self.delivered_at_ms is not None else self.announced_at_ms
            waited = now_ms is None or base_ms is None or now_ms - base_ms >= self.announce_wait_ms
            if a >= 2 and waited:
                # d has elapsed since the fan-out and A2 exists: release it
                # and everything above; the fork advances to the tip.
                self.announce_state = "armed"
                self.announced_at_ms = None
                self.delivered_at_ms = None
                self.fork = priv_height
                return ReleaseDecision(release_from=old_fork, release_to=priv_height - 1,
                                       adopt_public=False, forward_to=None)
            return hold

        if h < 1:
            # honest quiet (h == 0), or a transient bridge read still below the
            # fork after a reveal (h < 0, mid-reorg): keep withholding either way
            return hold

        # h >= 1 and armed: the honest network published at the fork height.
        # Release A1 only (the agent reacts within one tick, well inside d)
        # and let it announce the withheld shares; the miner keeps building
        # privately (forward_to holds the honest feed at the fork).
        self.announce_state = "announced"
        self.announced_at_ms = now_ms
        self.delivered_at_ms = None
        return ReleaseDecision(release_from=old_fork, release_to=old_fork,
                               adopt_public=False, forward_to=old_fork)
