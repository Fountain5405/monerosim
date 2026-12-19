//! The `exec python3 ...` line and Python environment shared by every
//! generated Python wrapper (agents, miner distributor, simulation monitor,
//! DNS server, pure scripts).

use crate::utils::options::shell_quote_args;
use std::path::{Path, PathBuf};

/// `--name value` as two argv words.
pub fn flag(name: &str, value: impl std::fmt::Display) -> [String; 2] {
    [name.to_string(), value.to_string()]
}

/// Resolve a `python_venv` directory to an absolute path and check that
/// `<dir>/bin/python3` exists and is executable. A relative `dir` resolves
/// against `base_dir`, the directory monerosim runs from (the repo root, where
/// agents run as `python3 -m agents.<name>`). `key` names the setting in the
/// error (`general.python_venv`, `agents.<id>.python_venv`). The path is not
/// canonicalized: `bin/python3` of a virtualenv is a symlink, and following it
/// would run the system interpreter without the environment.
pub fn resolve_python_venv(
    dir: &str,
    base_dir: &str,
    key: &str,
) -> color_eyre::eyre::Result<String> {
    let abs: PathBuf = Path::new(base_dir).join(dir).components().collect();
    let python = abs.join("bin").join("python3");
    let usable = std::fs::metadata(&python)
        .map(|m| {
            use std::os::unix::fs::PermissionsExt;
            m.is_file() && m.permissions().mode() & 0o111 != 0
        })
        .unwrap_or(false);
    if !usable {
        return Err(color_eyre::eyre::eyre!(
            "{key}: '{dir}' is not a usable virtualenv: {} does not exist or is not executable",
            python.display()
        ));
    }
    Ok(abs.to_string_lossy().into_owned())
}

/// The environment one agent's Python wrapper uses: the agent's own
/// `python_venv` if set, else `general.python_venv`, else none (the repo's
/// default wrapper). Returns the resolved absolute directory.
pub fn effective_python_venv(
    general: Option<&str>,
    agent: Option<&str>,
    agent_id: &str,
    base_dir: &str,
) -> color_eyre::eyre::Result<Option<String>> {
    match (agent, general) {
        (Some(dir), _) => {
            resolve_python_venv(dir, base_dir, &format!("agents.{agent_id}.python_venv")).map(Some)
        }
        (None, Some(dir)) => resolve_python_venv(dir, base_dir, "general.python_venv").map(Some),
        (None, None) => Ok(None),
    }
}

/// Value of the wrapper's `export PYTHONPATH=`. Default: the repo dir, then the
/// repo venv's site-packages (so pip-installed deps such as `requests` are
/// found). With a custom venv: the repo dir only, because the repo venv's
/// site-packages would shadow the custom environment's own packages.
pub fn python_path(current_dir: &str, venv_site_packages: &str, venv: Option<&str>) -> String {
    match venv {
        None => format!("{}:{}", current_dir, venv_site_packages),
        Some(_) => current_dir.to_string(),
    }
}

/// `exec <interpreter> [-m] <script> <argv...>` with every word shell-quoted,
/// so an argument with a space, `;`, `$(...)` or a quote reaches the agent as
/// one literal argv word and runs nothing. Plain words (letters, digits and
/// `-_./:=,@%+`) stay unquoted. A dotted script name with no path separator
/// is a module (`-m`), anything else a file. The interpreter is `python3`, or
/// `<venv>/bin/python3` for a resolved custom venv.
///
/// `exec` replaces bash with the interpreter, so Shadow's SIGTERM at shutdown
/// goes straight to the agent (which has its own handler in base_agent.py)
/// instead of an idle bash parent.
pub fn python_exec_line(venv: Option<&str>, script: &str, argv: &[String]) -> String {
    let mut words = vec![match venv {
        None => "python3".to_string(),
        Some(dir) => format!("{}/bin/python3", dir.trim_end_matches('/')),
    }];
    if script.contains('.') && !script.contains('/') && !script.contains('\\') {
        words.push("-m".to_string());
    }
    words.push(script.to_string());
    words.extend(argv.iter().cloned());
    format!("exec {}", shell_quote_args(&words))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A directory with an executable `bin/python3`.
    fn fake_venv(root: &Path, name: &str) -> String {
        use std::os::unix::fs::PermissionsExt;
        let bin = root.join(name).join("bin");
        std::fs::create_dir_all(&bin).unwrap();
        let py = bin.join("python3");
        std::fs::write(&py, "#!/bin/sh\n").unwrap();
        std::fs::set_permissions(&py, std::fs::Permissions::from_mode(0o755)).unwrap();
        root.join(name).to_string_lossy().into_owned()
    }

    #[test]
    fn exec_line_unset_is_python3() {
        let argv = vec!["--id".to_string(), "a".to_string()];
        assert_eq!(
            python_exec_line(None, "agents.x", &argv),
            "exec python3 -m agents.x --id a"
        );
        assert_eq!(
            python_exec_line(None, "agents/x.py", &argv),
            "exec python3 agents/x.py --id a"
        );
    }

    #[test]
    fn exec_line_with_venv_uses_its_interpreter() {
        assert_eq!(
            python_exec_line(Some("/opt/v/"), "agents.x", &[]),
            "exec /opt/v/bin/python3 -m agents.x"
        );
        assert_eq!(
            python_exec_line(Some("/opt/my env"), "agents.x", &[]),
            "exec '/opt/my env/bin/python3' -m agents.x"
        );
    }

    #[test]
    fn pythonpath_drops_the_repo_venv_for_a_custom_one() {
        assert_eq!(
            python_path("/repo", "/repo/venv/sp", None),
            "/repo:/repo/venv/sp"
        );
        assert_eq!(python_path("/repo", "/repo/venv/sp", Some("/v")), "/repo");
    }

    #[test]
    fn resolve_checks_the_interpreter_and_makes_paths_absolute() {
        let tmp = tempfile::tempdir().unwrap();
        let base = tmp.path().to_string_lossy().into_owned();
        let v = fake_venv(tmp.path(), "envs/a");
        assert_eq!(resolve_python_venv(&v, "/elsewhere", "k").unwrap(), v);
        // relative: resolved against the base dir; trailing slash dropped
        assert_eq!(resolve_python_venv("envs/a/", &base, "k").unwrap(), v);

        let e = resolve_python_venv("nope", &base, "general.python_venv").unwrap_err();
        let msg = e.to_string();
        assert!(msg.starts_with("general.python_venv: 'nope'"), "{msg}");
        assert!(msg.contains("bin/python3"), "{msg}");

        // present but not executable
        let bin = tmp.path().join("envs/b/bin");
        std::fs::create_dir_all(&bin).unwrap();
        std::fs::write(bin.join("python3"), "").unwrap();
        assert!(resolve_python_venv("envs/b", &base, "k").is_err());
    }

    #[test]
    fn agent_venv_overrides_general_and_errors_name_the_agent() {
        let tmp = tempfile::tempdir().unwrap();
        let base = tmp.path().to_string_lossy().into_owned();
        let g = fake_venv(tmp.path(), "g");
        let a = fake_venv(tmp.path(), "a");
        assert_eq!(effective_python_venv(None, None, "x", &base).unwrap(), None);
        assert_eq!(
            effective_python_venv(Some("g"), None, "x", &base).unwrap(),
            Some(g.clone())
        );
        assert_eq!(
            effective_python_venv(Some("g"), Some("a"), "x", &base).unwrap(),
            Some(a)
        );
        let e = effective_python_venv(Some("g"), Some("missing"), "x", &base).unwrap_err();
        assert!(e.to_string().starts_with("agents.x.python_venv: 'missing'"));
    }
}
