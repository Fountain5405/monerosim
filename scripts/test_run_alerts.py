"""Stall and disk levels of mem-sample (RUN-11): synthetic samples and fake disks."""
import os
from types import SimpleNamespace

from scripts.run_sim_helpers import (
    MEM_CSV_FIELDS,
    MEM_CSV_HEADER,
    build_parser,
    combine_status,
    disk_status,
    stall_status,
)

MIN = 60


def _rows(spec, step=30):
    """spec: [(n_samples, sim_s_start, sim_s_per_sample)] -> rows with epoch/sim_s."""
    rows, t = [], 1_000_000
    for n, sim0, per in spec:
        for i in range(n):
            rows.append({'timestamp': f't{t}', 'epoch': t, 'sim_s': sim0 + per * i})
            t += step
    return rows


def test_progressing_run_is_not_stalled():
    assert stall_status(_rows([(200, 10, 5)]), 15 * MIN)[0] == 'ok'


def test_frozen_sim_time_is_stalled_after_n_minutes_not_before():
    # 100 healthy samples, then 29 samples (14 min) frozen, then 31 (15 min)
    moving = [(100, 10, 5)]
    frozen_at = 10 + 5 * 99
    assert stall_status(_rows(moving + [(29, frozen_at, 0)]), 15 * MIN)[0] == 'ok'
    level, msg = stall_status(_rows(moving + [(32, frozen_at, 0)]), 15 * MIN)
    assert level == 'stalled'
    assert 'stuck at 00:08:25 for 16 min' in msg  # frozen_at = 505 s; 32 frozen samples + the last moving one


def test_stall_clears_when_sim_time_moves_again():
    rows = _rows([(100, 10, 5), (40, 505, 0), (3, 506, 1)])
    assert stall_status(rows, 15 * MIN)[0] == 'ok'


def test_no_progress_line_yet_is_not_a_stall():
    # sim_s -1 = no progress line in the Shadow log yet (start-up can take long)
    assert stall_status(_rows([(300, -1, 0)]), 15 * MIN)[0] == 'ok'
    assert stall_status([], 15 * MIN)[0] == 'ok'


def test_a_finished_sim_tearing_down_is_not_a_stall():
    rows = _rows([(10, 0, 5), (100, 21600, 0)])
    assert stall_status(rows, 15 * MIN, stop_s=21600)[0] == 'ok'
    assert stall_status(rows, 15 * MIN, stop_s=0)[0] == 'stalled'


def _fake_statvfs(table):
    """table: {path: (total_gb, free_gb, dev)} -> an os.statvfs stand-in."""
    def statvfs(p):
        total, free, _dev = table[p]
        gb = 1024 ** 3
        return SimpleNamespace(f_frsize=1, f_blocks=int(total * gb), f_bavail=int(free * gb))
    return statvfs


def _disk(table, **kw):
    devs = {p: d for p, (_, _, d) in table.items()}
    return disk_status(list(table), statvfs=_fake_statvfs(table),
                       st_dev=lambda p: devs[p], exists=lambda p: True, **kw)


def test_disk_under_twenty_gb_alerts_and_names_the_path():
    level, msg = _disk({'/data': (4000, 15, 1)})
    assert level == 'disk' and '/data' in msg and '15.0 GB' in msg


def test_disk_floor_is_two_percent_on_a_big_filesystem():
    # 2% of 4000 GB = 80 GB: 60 GB free is under it although over 20 GB
    assert _disk({'/data': (4000, 60, 1)})[0] == 'disk'
    assert _disk({'/data': (4000, 90, 1)})[0] == 'ok'


def test_disk_either_path_triggers_and_a_shared_filesystem_is_reported_once():
    level, msg = _disk({'/data': (4000, 500, 1), '/tmp': (100, 5, 2)})
    assert level == 'disk' and '/tmp' in msg and '/data' not in msg
    level, msg = _disk({'/a': (100, 5, 7), '/b': (100, 5, 7)})
    assert msg.count('GB') == 2 or msg.count('/a') + msg.count('/b') == 1


def test_a_small_filesystem_is_not_permanently_alarmed():
    # the 20 GB floor is capped at a quarter of the filesystem
    assert _disk({'/tmp': (16, 10, 1)})[0] == 'ok'
    assert _disk({'/tmp': (16, 3, 1)})[0] == 'disk'


def test_disk_walks_up_to_an_existing_directory(tmp_path):
    # Shadow creates shadow.data itself; before that the path does not exist
    level, _ = disk_status([str(tmp_path / 'not' / 'there' / 'yet')], min_free_gb=0, min_free_frac=0)
    assert level == 'ok'


def test_combined_status_keeps_every_message_and_the_worst_level():
    level, msg = combine_status([('warn', 'RAM low'), ('stalled', 'stuck'), ('ok', '')])
    assert level == 'stalled' and 'RAM low' in msg and 'stuck' in msg
    assert combine_status([('stalled', 'stuck'), ('disk', 'full')])[0] == 'disk'
    assert combine_status([('critical', 'oom'), ('stalled', 'stuck')])[0] == 'critical'
    assert combine_status([('ok', ''), ('ok', '')]) == ('ok', '')


def _sample_args(tmp_path, *extra):
    return build_parser().parse_args(
        ['mem-sample', '--root-pid', str(os.getpid()),
         '--shadow-log', str(tmp_path / 'shadow.log'),
         '--csv', str(tmp_path / 'm.csv'),
         '--status-file', str(tmp_path / 'status'), *extra])


def test_mem_sample_writes_a_stalled_status_to_the_status_file(tmp_path, capsys):
    """End to end through the CLI: a CSV that shows frozen sim time -> level on stdout and in the file."""
    now = 2_000_000
    lines = [MEM_CSV_HEADER]
    for i in range(40):  # 20 min of 30 s samples, sim time stuck at 100 s
        row = dict.fromkeys(MEM_CSV_FIELDS, 0)
        row.update(timestamp='t', epoch=now - 30 * (40 - i), sim_s=100,
                   ram_total_mb=1000, avail_mb=900)
        lines.append(','.join(str(row[k]) for k in MEM_CSV_FIELDS))
    (tmp_path / 'm.csv').write_text('\n'.join(lines) + '\n')
    (tmp_path / 'shadow.log').write_text('Progress: 1% - simulated: 00:01:40.0/06:00:00\n')
    args = _sample_args(tmp_path, '--stall-minutes', '15')
    assert args.func(args) == 0
    assert capsys.readouterr().out.strip() == 'stalled'
    status = (tmp_path / 'status').read_text()
    assert status.startswith('stalled|') and '00:01:40' in status


def test_mem_sample_disk_level_from_the_command_line(tmp_path, capsys):
    (tmp_path / 'shadow.log').write_text('starting\n')
    args = _sample_args(tmp_path, '--disk-path', str(tmp_path), '--disk-min-gb', '0',
                        '--disk-min-frac', '0')
    assert args.func(args) == 0
    assert capsys.readouterr().out.strip() == 'ok'


def test_a_standing_disk_alert_does_not_hide_a_stall(tmp_path, capsys, monkeypatch):
    """Low disk and a frozen sim clock together (the full-disk hang): the status
    file has one line per active condition, most severe first, each with its
    own message, so run_sim.sh can log each when it starts."""
    import scripts.run_sim_helpers as helpers
    now = 2_000_000
    lines = [MEM_CSV_HEADER]
    for i in range(40):  # 20 min of 30 s samples, sim time stuck at 100 s
        row = dict.fromkeys(MEM_CSV_FIELDS, 0)
        row.update(timestamp='t', epoch=now - 30 * (40 - i), sim_s=100,
                   ram_total_mb=1000, avail_mb=900)
        lines.append(','.join(str(row[k]) for k in MEM_CSV_FIELDS))
    (tmp_path / 'm.csv').write_text('\n'.join(lines) + '\n')
    (tmp_path / 'shadow.log').write_text('Progress: 1% - simulated: 00:01:40.0/06:00:00\n')
    monkeypatch.setattr(helpers, 'disk_status',
                        lambda *a, **k: _disk({'/data': (4000, 15, 1)}))
    args = _sample_args(tmp_path, '--stall-minutes', '15', '--disk-path', '/data')
    assert args.func(args) == 0
    assert capsys.readouterr().out.strip() == 'disk'          # the most severe
    status = (tmp_path / 'status').read_text().splitlines()
    assert [ln.split('|')[0] for ln in status] == ['disk', 'stalled']
    assert 'DISK NEARLY FULL' in status[0] and 'stuck' not in status[0]
    assert '00:01:40' in status[1] and 'DISK' not in status[1]


def test_status_lines_one_per_condition_worst_first():
    from scripts.run_sim_helpers import status_lines
    assert status_lines([('ok', ''), ('ok', '')]) == ['ok|']
    assert status_lines([('warn', 'RAM low'), ('stalled', 'stuck'), ('disk', 'full')]) == [
        'disk|full', 'stalled|stuck', 'warn|RAM low']
    assert status_lines([('critical', 'oom'), ('stalled', 'stuck')]) == ['critical|oom', 'stalled|stuck']


# ---- "Processes:" counts only this run's tree ----

def test_proc_counts_cover_only_shadows_tree(tmp_path, capsys):
    from scripts.test_run_sim_helpers import _fake_proc
    proc = tmp_path / 'proc'
    proc.mkdir()
    _fake_proc(proc, {
        100: ('shadow', 1, 1),
        101: ('monerod', 100, 1), 102: ('monerod', 100, 1),
        103: ('monero-wallet-r', 100, 1),
        104: ('bash', 100, 1), 105: ('python3', 104, 1),
        200: ('shadow', 1, 1), 201: ('monerod', 200, 1), 202: ('monero-wallet-r', 200, 1),  # another run
    })
    args = build_parser().parse_args(['proc-counts', '--root-pid', '100', '--proc', str(proc)])
    assert args.func(args) == 0
    assert capsys.readouterr().out.strip() == '2 1 1'   # monerod, wallet-rpc, shadow
