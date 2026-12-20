"""
Miner selection helpers for MinerDistributorAgent.

Free functions implementing the per-strategy miner picks. The
``MinerDistributorAgent._select_miner_excluding`` method on the agent
class is responsible for filtering eligible miners and dispatching to the
right strategy here.
"""

import logging
import random
from typing import Any, Dict, List, Optional

from ..monero_rpc import WalletRPC


def select_miner_by_weight(
    miners: List[Dict[str, Any]],
    logger: logging.Logger,
) -> Optional[Dict[str, Any]]:
    """Select a miner based on hashrate weight"""
    # Extract weights
    weights = [miner.get("weight", 0) for miner in miners]
    total_weight = sum(weights)

    if total_weight == 0:
        logger.warning("Total weight is zero, falling back to random selection")
        return random.choice(miners)

    # Use cumulative weights for selection
    cumulative_weights = []
    cumulative_sum = 0
    for weight in weights:
        cumulative_sum += weight
        cumulative_weights.append(cumulative_sum)

    random_value = random.uniform(0, total_weight)
    winner_index = 0
    for i, cumulative_weight in enumerate(cumulative_weights):
        if random_value <= cumulative_weight:
            winner_index = i
            break

    winner = miners[winner_index]
    logger.info(f"Selected miner {winner.get('agent_id')} with weight {winner.get('weight')}")
    return winner


def select_miner_by_balance(
    miners: List[Dict[str, Any]],
    logger: logging.Logger,
) -> Optional[Dict[str, Any]]:
    """Select the miner with the most unlocked balance; ties go to the lowest agent id.

    A miner whose balance cannot be read ranks below every miner that answered
    (and keeps its place by agent id if none answers).
    """
    best, best_unlocked = None, -1
    for miner in sorted(miners, key=lambda m: m.get("agent_id", "")):
        try:
            rpc = WalletRPC(host=miner["ip_addr"], port=miner["wallet_rpc_port"])
            unlocked = int((rpc.get_balance() or {}).get("unlocked_balance", 0))
        except Exception as e:
            logger.warning(f"Could not read balance of miner {miner.get('agent_id')}: {e}")
            unlocked = -1
        if best is None or unlocked > best_unlocked:
            best, best_unlocked = miner, unlocked
    if best is not None:
        logger.info(f"Selected miner {best.get('agent_id')} with {best_unlocked} atomic units unlocked")
    return best
