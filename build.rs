//! Embed the git commit in the binary so `monerosim --version` identifies
//! exactly what a `git pull` user is running (GitHub issue #5: version
//! numbers alone can't distinguish builds between releases).

use std::path::Path;
use std::process::Command;

fn main() {
    let hash = git(&["rev-parse", "--short=8", "HEAD"])
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "unknown".to_string());
    // Without the flag, status may rewrite the index this script watches.
    let dirty =
        git(&["--no-optional-locks", "status", "--porcelain"]).is_some_and(|s| !s.is_empty());
    println!(
        "cargo:rustc-env=MONEROSIM_GIT_HASH={}{}",
        hash,
        if dirty { "-dirty" } else { "" }
    );
    // Rebuild when HEAD moves so the embedded hash stays truthful. Git names
    // the files: in a worktree ".git" is a file, and a path that does not
    // exist makes cargo rebuild every time. With no path at all, cargo would
    // watch the whole directory, hence build.rs.
    println!("cargo:rerun-if-changed=build.rs");
    for name in ["HEAD", "index"] {
        if let Some(path) = git(&["rev-parse", "--git-path", name]) {
            if Path::new(&path).exists() {
                println!("cargo:rerun-if-changed={path}");
            }
        }
    }
}

/// Trimmed stdout of a git command that succeeded.
fn git(args: &[&str]) -> Option<String> {
    Command::new("git")
        .args(args)
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
}
