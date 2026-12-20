"""
Mining-event detection from raw monerod log content.

Factored out of agents/simulation_monitor.py: the line-walking logic for
"what blocks were produced by this daemon in this chunk of log" is
completely free of agent state. The agent still owns the per-file position
tracking and the de-duplication / accounting (those touch many self.*
attributes), but the lexical pattern matching lives here.

Attribution rule: the thread tag of the "BLOCK SUCCESSFULLY ADDED" line.
  [RPC<n>]    a generateblocks RPC added it (produced locally)
  [miner <n>] the daemon's own miner thread added it (native mining)
  [P2P<n>]    received from a peer
This holds at every log level. The previous rule (a "generateblocks" call
within 5 lines before the ADDED line) never matched at log-level 1, where
PERF lines put the call 7-8 lines earlier.
"""

import re
from typing import List, Optional, Tuple


# The thread tag is the second tab-separated field of a monerod log line:
#   2000-01-01 00:16:38.877\t[RPC0]\tINFO\tblockchain\t...\t+++++ BLOCK SUCCESSFULLY ADDED
_BLOCK_ADDED_PATTERN = re.compile(
    r'^\S+ \S+\s+\[([^\]]*)\]\s.*\+{5,}\s*BLOCK SUCCESSFULLY ADDED',
    re.IGNORECASE
)

# "HEIGHT 7, difficulty:\t5" follows the ADDED line (id, PoW, then HEIGHT).
_HEIGHT_PATTERN = re.compile(
    r'HEIGHT\s+(\d+)',
    re.IGNORECASE
)

# "id:\t<hash>" follows the ADDED line (the block's own hash).
_ID_PATTERN = re.compile(r'\bid:\s*<([0-9a-fA-F]{64})>')

# How many lines after ADDED the HEIGHT line may be.
_HEIGHT_LOOKAHEAD = 10

_LOCAL_THREAD = re.compile(r'^(RPC\d*|miner \d+)$')


def is_local_block_thread(thread: str) -> bool:
    """True when the thread tag of a "BLOCK SUCCESSFULLY ADDED" line (without
    its brackets) means the node produced the block itself: a generateblocks or
    submit_block RPC ("RPC0") or the daemon's own miner thread ("miner 0",
    native mining). A "P2P<n>" tag means the block was received. One rule for
    every tool that credits blocks to miners."""
    return bool(_LOCAL_THREAD.match(thread))


def parse_local_blocks(content: str) -> List[Tuple[int, Optional[str]]]:
    """
    Scan a chunk of monerod log content and return (height, block hash) of
    every block added by a local producer thread (see module docstring), in the
    order encountered. Genesis (height 0) is excluded. The hash is None when no
    "id:" line follows the ADDED line.

    Does NOT deduplicate against previous calls or across agents -- the
    caller (SimulationMonitorAgent._record_block_mined) handles that.
    """
    blocks: List[Tuple[int, Optional[str]]] = []
    lines = content.split('\n')
    for i, line in enumerate(lines):
        m = _BLOCK_ADDED_PATTERN.search(line)
        if not m or not _LOCAL_THREAD.match(m.group(1)):
            continue
        block_hash = None
        for check_line in lines[i:i + _HEIGHT_LOOKAHEAD]:
            if block_hash is None:
                im = _ID_PATTERN.search(check_line)
                if im:
                    block_hash = im.group(1).lower()
            hm = _HEIGHT_PATTERN.search(check_line)
            if hm:
                if int(hm.group(1)) > 0:
                    blocks.append((int(hm.group(1)), block_hash))
                break
    return blocks


def parse_mining_events(content: str) -> List[int]:
    """Heights of the blocks parse_local_blocks finds, in the order encountered."""
    return [height for height, _ in parse_local_blocks(content)]


def consumable_length(data: bytes) -> int:
    """
    How many leading bytes of a freshly read log chunk are safe to consume.

    A poll can land mid-line, or between a "BLOCK SUCCESSFULLY ADDED" line and
    its "HEIGHT" line (3 lines later). Stop at the last newline, and back up to
    the start of any trailing ADDED line whose HEIGHT line has not arrived, so
    the next poll re-reads it whole.
    """
    end = data.rfind(b'\n') + 1
    if end == 0:
        return 0
    raw = data[:end].split(b'\n')[:-1]
    lines = [r.decode('latin-1') for r in raw]
    # Only the trailing lines can hold an unfinished block record.
    for back in range(1, min(_HEIGHT_LOOKAHEAD, len(lines)) + 1):
        idx = len(lines) - back
        if _BLOCK_ADDED_PATTERN.search(lines[idx]):
            if not any(_HEIGHT_PATTERN.search(l) for l in lines[idx:]):
                return sum(len(r) + 1 for r in raw[:idx])
            break
    return end
