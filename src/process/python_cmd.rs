//! The `exec python3 ...` line shared by every generated Python wrapper
//! (agents, miner distributor, simulation monitor, DNS server, pure scripts).

use crate::utils::options::shell_quote_args;

/// `--name value` as two argv words.
pub fn flag(name: &str, value: impl std::fmt::Display) -> [String; 2] {
    [name.to_string(), value.to_string()]
}

/// `exec <interpreter> [-m] <script> <argv...>` with every word shell-quoted,
/// so an argument with a space, `;`, `$(...)` or a quote reaches the agent as
/// one literal argv word and runs nothing. Plain words (letters, digits and
/// `-_./:=,@%+`) stay unquoted. A dotted script name with no path separator
/// is a module (`-m`), anything else a file.
///
/// `exec` replaces bash with the interpreter, so Shadow's SIGTERM at shutdown
/// goes straight to the agent (which has its own handler in base_agent.py)
/// instead of an idle bash parent.
pub fn python_exec_line(interpreter: &str, script: &str, argv: &[String]) -> String {
    let mut words = vec![interpreter.to_string()];
    if script.contains('.') && !script.contains('/') && !script.contains('\\') {
        words.push("-m".to_string());
    }
    words.push(script.to_string());
    words.extend(argv.iter().cloned());
    format!("exec {}", shell_quote_args(&words))
}
