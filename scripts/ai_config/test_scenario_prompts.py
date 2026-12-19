"""The scenario prompt describes network.seed_nodes the way the generator reads it."""

from scripts.ai_config.scenario_prompts import SCENARIO_SYSTEM_PROMPT


def test_prompt_describes_seed_nodes_as_agent_ids_that_hardcoded_rejects():
    # Review N-7: it used to call seed_nodes the Hardcoded peer list.
    assert "explicit peer-discovery list for Hardcoded" not in SCENARIO_SYSTEM_PROMPT
    row = next(l for l in SCENARIO_SYSTEM_PROMPT.splitlines()
               if l.startswith("| `fallback_seeds`"))
    assert "agent ids" in row
    assert "Dynamic and Hybrid" in row
    assert "Hardcoded rejects" in row
