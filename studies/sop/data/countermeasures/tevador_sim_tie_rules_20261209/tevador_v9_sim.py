# Blockchain simulation for Share or Perish: https://github.com/monero-project/research-lab/issues/146
# (c) 2025-2026 tevador
# MIT license

import random

HONEST_HR = 6
ATTACK_HR = 3

UNIQUE_SHARES = True
UNCLE_BLOCKS = False
COUNT_TIP_SHARES = True
LONGER_CHAIN_WINS_TIES = True
DETERMINISTIC_TIES = True

W = 16
K = 3
STUBBORNNESS = 10
SIM_ROUNDS = 1000000
MIN_REORG_DEPTH = 10

##########################################################################

# The simulation assumes that the attacker's hashrate is not included
# in the difficulty calculation, which closely matches the outcome.
BLOCK_DIFF = HONEST_HR * 120
SHARE_DIFF = BLOCK_DIFF / W

def get_random_hash_diff():
    # uniform random number [0,1] simulates a hash value divided by 2^256
    u = random.random()
    # difficulty = 2^256 / H = 1.0 / u
    return int(1.0 / u)

class Blockchain:
    def __init__(self, name, hr):
        self.name = name
        self.height = 0
        self.hr = hr
        self.tip_hash = 0
        self.reset()

    def reset(self):
        self.shares = set() if UNIQUE_SHARES else list()
        self.num_blocks = 0
        self.weight = 0
        self.skip_weight = 0

    def soft_reset(self):
        self.num_blocks = 0
        self.weight = 0
        self.skip_weight = 0

    def add_share(self, shr):
        if len(self.shares) >= 200:
            return
        if isinstance(self.shares, set):
            self.shares.add(shr)
        else:
            self.shares.append(shr)

    def adopt_shares(self, shares):
        self.shares.clear()
        for shr in shares:
            self.add_share(shr)

    def total_work(self):
        return self.weight + len(self.shares)

    def score(self):
        return self.total_work() if COUNT_TIP_SHARES else self.weight

    def mine(self, output, other_bc):
        for j in range(self.hr):
            h = get_random_hash_diff()
            if h >= BLOCK_DIFF:
                # found block
                wt = 1 + len(self.shares)
                self.num_blocks += 1
                self.height += 1
                self.weight += wt
                # for deterministic tie breaking
                self.tip_hash = random.randint(0, 1)
                if self.num_blocks > 1:
                    self.skip_weight += wt
                self.shares.clear()
                #output += f"{self.name} found a block: {h}, wt: {wt} !!!\n"
                # the attacker can use honest blocks as uncles
                if UNCLE_BLOCKS and other_bc and self.num_blocks == 1 and other_bc.num_blocks == 0:
                    other_bc.add_share(-1)
                    #output += f"    uncle block added\n"
            elif h >= SHARE_DIFF:
                # found share
                shr = len(self.shares)
                #output += f"{self.name} found a share #{shr}: {h}\n"
                self.add_share(shr)
                # the attacker can use honest shares
                if other_bc and self.num_blocks == 0 and other_bc.num_blocks == 0:
                    other_bc.add_share(shr)
        return output

def print_config():
    print(f"W={W}")
    print(f"STUBBORNNESS={STUBBORNNESS}")
    print(f"UNIQUE_SHARES={UNIQUE_SHARES}")
    print(f"UNCLE_BLOCKS={UNCLE_BLOCKS}")
    print(f"COUNT_TIP_SHARES={COUNT_TIP_SHARES}")
    print(f"LONGER_CHAIN_WINS_TIES={LONGER_CHAIN_WINS_TIES}")
    print(f"DETERMINISTIC_TIES={DETERMINISTIC_TIES}")

honest_bc = Blockchain("honest", HONEST_HR)
attack_bc = Blockchain("attacker", ATTACK_HR)

def print_stats(i, diff, note):
    msg = f"Round {i} {note} diff={diff}, attack_blocks={attack_bc.num_blocks}, attack_score={attack_bc.score()}, honest_blocks={honest_bc.num_blocks}, honest_score={honest_bc.score()}"
    print(msg)

print_config()

total_seconds = 0
num_attacks = 0
reorg = False

for i in range(SIM_ROUNDS):
    if reorg:
        honest_bc.reset()
        honest_bc.tip_hash = attack_bc.tip_hash
        honest_bc.height = attack_bc.height
        attack_bc.soft_reset() # keep shares
        if COUNT_TIP_SHARES:
            # attacker is publishing his shares
            honest_bc.adopt_shares(attack_bc.shares)
    else:
        honest_bc.soft_reset() # keep shares
        attack_bc.reset()
        attack_bc.tip_hash = honest_bc.tip_hash
        attack_bc.height = honest_bc.height
        attack_bc.adopt_shares(honest_bc.shares)
    output = ""
    reorg = False
    while (honest_bc.total_work() - attack_bc.total_work()) <= STUBBORNNESS:
        output = honest_bc.mine(output, attack_bc)
        output = attack_bc.mine(output, None)
        total_seconds += 1
        if (attack_bc.score() > honest_bc.score() \
                or LONGER_CHAIN_WINS_TIES and attack_bc.score() == honest_bc.score() and attack_bc.num_blocks > honest_bc.num_blocks \
                or DETERMINISTIC_TIES and attack_bc.score() == honest_bc.score() \
                    and (not LONGER_CHAIN_WINS_TIES or attack_bc.num_blocks == honest_bc.num_blocks) \
                    and (attack_bc.tip_hash ^ honest_bc.tip_hash) \
                or not DETERMINISTIC_TIES and attack_bc.score() == honest_bc.score() \
                    and (not LONGER_CHAIN_WINS_TIES or attack_bc.num_blocks >= honest_bc.num_blocks)) \
            and (attack_bc.skip_weight >= W * (K - 1) or honest_bc.skip_weight >= W * (K - 1)) \
            and honest_bc.num_blocks >= MIN_REORG_DEPTH:
            break
    diff = honest_bc.score() - attack_bc.score()
    if attack_bc.skip_weight < W * (K - 1) and honest_bc.skip_weight < W * (K - 1) \
        or honest_bc.num_blocks < MIN_REORG_DEPTH:
        #print_stats(i, diff, "FAIL")
        continue
    # deterministic tie breaking doesn't exactly match the specs, but has roughly the same distribution
    if diff < 0 \
        or diff == 0 and LONGER_CHAIN_WINS_TIES and attack_bc.num_blocks > honest_bc.num_blocks \
        or diff == 0 and (not DETERMINISTIC_TIES and (not LONGER_CHAIN_WINS_TIES or attack_bc.num_blocks >= honest_bc.num_blocks) and random.random() > 0.5) \
        or diff == 0 and (DETERMINISTIC_TIES and (not LONGER_CHAIN_WINS_TIES or attack_bc.num_blocks >= honest_bc.num_blocks) and (attack_bc.tip_hash ^ honest_bc.tip_hash)):
        print_stats(i, diff, "SUCCESS")
        num_attacks += 1
        reorg = True
        #print(output)
        #exit()
        continue
    if diff < 3:
        print_stats(i, diff, "NEAR")

days_per_attack = total_seconds / num_attacks / 86400 if num_attacks > 0 else "???"
height = attack_bc.height if reorg else honest_bc.height
time_per_block = total_seconds / height

print()
print(f"Time: {total_seconds}, height: {height}, per block: {time_per_block} s")
print(f"Attacks: {num_attacks}, {days_per_attack} days/attack")
print()
print_config()
