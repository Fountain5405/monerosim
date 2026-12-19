"""A script run as a file imports THIS checkout's scripts/agents/analysis packages.

The shared venv holds an editable install of the main checkout that maps
`scripts` and `agents` there. `python3 scripts/X.py` puts scripts/ at sys.path[0],
so `import scripts.foo` falls through to that finder and loads the main
checkout's module, even inside a pinned campaign worktree. Every file-run
script that imports a repo package therefore puts its own repo root at
sys.path[0] first.
"""
import ast
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO_PACKAGES = {"scripts", "agents", "analysis"}


def test_run_as_a_file_uses_its_own_checkouts_modules(tmp_path):
    """Dynamic: a copy of the repo layout, a marker in its run_dirs.py."""
    (tmp_path / "scripts").mkdir()
    for name in ("__init__.py", "run_sim_helpers.py", "run_dirs.py"):
        shutil.copy(ROOT / "scripts" / name, tmp_path / "scripts" / name)
    with open(tmp_path / "scripts" / "run_dirs.py", "a") as f:
        f.write('\nprint("RUN_DIRS_FROM_COPY", file=sys.stderr)\n')
    (tmp_path / "base").mkdir()
    (tmp_path / "tmp").mkdir()
    r = subprocess.run(
        [sys.executable, str(tmp_path / "scripts" / "run_sim_helpers.py"), "my-live-runs",
         "--archive-base", str(tmp_path / "base"), "--tmp-root", str(tmp_path / "tmp")],
        capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "RUN_DIRS_FROM_COPY" in r.stderr, "loaded run_dirs from another checkout: " + r.stderr


def _imports_a_repo_package(node):
    if isinstance(node, ast.Import):
        return any(a.name.split(".")[0] in REPO_PACKAGES for a in node.names)
    return isinstance(node, ast.ImportFrom) and node.level == 0 and \
        (node.module or "").split(".")[0] in REPO_PACKAGES


def _is_sys_path_insert_0(node):
    return (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
            and ast.unparse(node.value.func) == "sys.path.insert"
            and node.value.args and ast.unparse(node.value.args[0]) == "0")


def unguarded_file_run_scripts():
    """File-run scripts (an `if __name__ == ...` block) that import a repo
    package before putting their own repo root at sys.path[0]."""
    bad = []
    for top in ("scripts", "analysis"):
        for path in sorted((ROOT / top).rglob("*.py")):
            text = path.read_text()
            if "__name__" not in text:
                continue
            tree = ast.parse(text)
            if not any(isinstance(n, ast.If) and "__name__" in ast.unparse(n.test) for n in tree.body):
                continue
            first_import = min((n.lineno for n in ast.walk(tree) if _imports_a_repo_package(n)), default=None)
            if first_import is None:
                continue
            guards = [n.lineno for n in tree.body if _is_sys_path_insert_0(n)]
            if not guards or min(guards) > first_import:
                bad.append(str(path.relative_to(ROOT)))
    return bad


def test_every_file_run_script_puts_its_repo_root_first():
    """Static: new scripts get the guard too. Add, before the first repo import:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    """
    assert unguarded_file_run_scripts() == []
