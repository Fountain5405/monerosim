"""binary_provenance.txt covers every executable the run names (RUN-12)."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts.run_sim_helpers import build_parser, generator_staleness

REPO = Path(__file__).resolve().parent.parent
SHIM = "#!/bin/sh\necho '%s 9.9.9'\n"


def _exe(path: Path, body: str = "#!/bin/sh\nexit 0\n") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return str(path)


def _shadow_config(path: Path, processes: dict) -> str:
    hosts = {h: {'processes': procs} for h, procs in processes.items()}
    path.write_text(yaml.safe_dump({'hosts': hosts}))
    return str(path)


def _provenance(capsys, tmp_path, cfg, extra=()):
    gen = _exe(tmp_path / 'gen' / 'monerosim', SHIM % 'monerosim')
    shadow = _exe(tmp_path / 'sh' / 'shadow', SHIM % 'shadow')
    args = build_parser().parse_args(
        ['provenance', '--shadow-config', cfg, '--generator', gen, '--shadow-bin', shadow, *extra])
    rc = args.func(args)
    cap = capsys.readouterr()
    return rc, cap.out, cap.err, gen, shadow


def test_every_executable_in_the_shadow_config_is_listed(tmp_path, capsys):
    wallet = _exe(tmp_path / 'bin' / 'monero-wallet-rpc')
    own_daemon = _exe(tmp_path / 'mybuild' / 'monerod')        # a config-named daemon
    cuprated = _exe(tmp_path / 'bin' / 'cuprated')
    wrapper = _exe(tmp_path / 'scripts' / 'monerod-quiet')      # wrapper: the binary is in args[0]
    cfg = _shadow_config(tmp_path / 'shadow_agents.yaml', {
        'a': [{'path': '/bin/bash', 'args': ['/x/scripts/agent_wrapper.sh']},
              {'path': wrapper, 'args': [own_daemon, '--data-dir=/tmp/x']},
              {'path': wallet, 'args': ['--rpc-bind-port=1']}],
        'b': [{'path': wrapper, 'args': [cuprated, '--x']},
              {'path': wallet, 'args': ['--rpc-bind-port=2']}],
    })
    rc, out, err, gen, shadow = _provenance(capsys, tmp_path, cfg)
    assert rc == 0
    for exe in ('/bin/bash', wallet, own_daemon, cuprated, gen, shadow):
        assert f'path={exe}' in out, f'{exe} not recorded:\n{out}'
    assert f'path={wrapper}' not in out, 'the wrapper is resolved to the binary it execs'
    assert out.count(f'path={wallet}') == 1, 'distinct executables only'
    assert 'monerosim 9.9.9' in out and 'shadow 9.9.9' in out   # versions recorded
    assert 'WARNING' not in out


def test_each_entry_has_a_sha256_and_a_mtime(tmp_path, capsys):
    wallet = _exe(tmp_path / 'bin' / 'monero-wallet-rpc', '#!/bin/sh\necho wallet\n')
    cfg = _shadow_config(tmp_path / 's.yaml', {'a': [{'path': wallet, 'args': []}]})
    _, out, *_ = _provenance(capsys, tmp_path, cfg)
    import hashlib
    sha = hashlib.sha256(Path(wallet).read_bytes()).hexdigest()
    assert f'monero-wallet-rpc: sha256={sha} mtime=' in out


def test_a_missing_binary_is_a_warning_line_not_a_silent_skip(tmp_path, capsys):
    gone = str(tmp_path / 'nowhere' / 'monerod')
    wrapper = _exe(tmp_path / 'scripts' / 'monerod-quiet')
    cfg = _shadow_config(tmp_path / 's.yaml', {'a': [{'path': wrapper, 'args': [gone]}]})
    rc, out, err, *_ = _provenance(capsys, tmp_path, cfg)
    assert rc == 0
    assert f'WARNING: {gone} not found' in out
    assert f'WARNING: {gone} not found' in err      # also on the terminal


def test_the_installed_sim_provenance_is_included_for_a_listed_binary(tmp_path, capsys):
    sim = _exe(tmp_path / 'bin' / 'monerod-sim')
    Path(sim + '.provenance').write_text('patch_sha256: abc\n')
    os.symlink(sim, tmp_path / 'bin' / 'monerod-hf')            # alias for the same file
    cfg = _shadow_config(tmp_path / 's.yaml', {'a': [
        {'path': str(tmp_path / 'bin' / 'monerod-hf'), 'args': []}]})
    _, out, *_ = _provenance(capsys, tmp_path, cfg)
    assert out.count('--- monerod-sim.provenance ---') == 1 and 'patch_sha256: abc' in out


def test_the_agents_interpreter_is_recorded(tmp_path, capsys):
    cfg = _shadow_config(tmp_path / 's.yaml', {'a': [{'path': '/bin/bash', 'args': []}]})
    _, out, *_ = _provenance(capsys, tmp_path, cfg)
    py = shutil.which('python3')
    assert f'path={py}' in out or f'path={os.path.realpath(py)}' in out


# ---- generator older than the source (--no-build) ----

def _git_repo(tmp_path):
    repo = tmp_path / 'repo'
    (repo / 'src').mkdir(parents=True)
    (repo / 'src' / 'main.rs').write_text('fn main() {}\n')
    (repo / 'src' / 'untracked.rs').write_text('// not in git\n')
    env = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}
    for cmd in (['init', '-q'], ['add', 'src/main.rs'], ['commit', '-q', '-m', 'x']):
        subprocess.run(['git', '-C', str(repo), *cmd], check=True, env=env, capture_output=True)
    return repo


def test_a_generator_older_than_tracked_source_is_flagged(tmp_path):
    repo = _git_repo(tmp_path)
    binary = _exe(tmp_path / 'monerosim')
    os.utime(binary, (1_000, 1_000))
    os.utime(repo / 'src' / 'main.rs', (2_000, 2_000))
    msg = generator_staleness(binary, str(repo))
    assert msg and 'src/main.rs' in msg and 'older' in msg


def test_a_current_generator_is_not_flagged_and_untracked_files_do_not_count(tmp_path):
    repo = _git_repo(tmp_path)
    binary = _exe(tmp_path / 'monerosim')
    os.utime(repo / 'src' / 'main.rs', (1_000, 1_000))
    os.utime(repo / 'src' / 'untracked.rs', (9_000, 9_000))     # untracked: ignored
    os.utime(binary, (2_000, 2_000))
    assert generator_staleness(binary, str(repo)) is None


def test_staleness_is_silent_outside_a_git_checkout(tmp_path):
    binary = _exe(tmp_path / 'monerosim')
    assert generator_staleness(binary, str(tmp_path)) is None


def test_the_stale_warning_is_in_the_file_and_on_stderr(tmp_path, capsys):
    repo = _git_repo(tmp_path)
    os.utime(repo / 'src' / 'main.rs', (2_000, 2_000))
    cfg = _shadow_config(tmp_path / 's.yaml', {'a': [{'path': '/bin/bash', 'args': []}]})
    gen = _exe(tmp_path / 'gen' / 'monerosim', SHIM % 'monerosim')
    os.utime(gen, (1_000, 1_000))
    shadow = _exe(tmp_path / 'sh' / 'shadow', SHIM % 'shadow')
    args = build_parser().parse_args(
        ['provenance', '--shadow-config', cfg, '--generator', gen, '--shadow-bin', shadow,
         '--stale-check-repo', str(repo)])
    assert args.func(args) == 0
    cap = capsys.readouterr()
    assert 'WARNING: generator' in cap.out and 'WARNING: generator' in cap.err


@pytest.mark.skipif(not (REPO / 'target' / 'release' / 'monerosim').exists(), reason='generator not built')
def test_every_executable_of_a_generated_quickstart_is_listed(tmp_path, capsys):
    """The real generator's output for the quickstart: bash, the daemon wrapper's binary, wallet-rpc."""
    out_dir = tmp_path / 'out'
    env = {**os.environ, 'MONEROSIM_SHARED_DIR': str(tmp_path / 'shared'),
           'MONEROSIM_DAEMON_DATA_DIR': str(tmp_path / 'dd')}
    subprocess.run([str(REPO / 'target/release/monerosim'), '--config',
                    str(REPO / 'tests/fixtures/quickstart.yaml'), '--output', str(out_dir)],
                   check=True, env=env, capture_output=True)
    cfg = out_dir / 'shadow_agents.yaml'
    expected = set()
    for host in yaml.safe_load(cfg.read_text())['hosts'].values():
        for p in host['processes']:
            expected.add(p['args'][0] if p['path'].endswith('-quiet') else p['path'])
    rc, out, *_ = _provenance(capsys, tmp_path, str(cfg))
    assert rc == 0 and expected
    for exe in expected:
        assert f'path={exe}' in out, f'{exe} missing from:\n{out}'
