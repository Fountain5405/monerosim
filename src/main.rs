use clap::Parser;
use color_eyre::eyre::WrapErr;
use color_eyre::Result;
use env_logger::Env;
use log::{info, warn};
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

// Use modules from the library instead of redeclaring them
use monerosim::config_loader;
use monerosim::orchestrator::generate_agent_shadow_config;

/// Refuse to touch a directory we don't own. Shared multi-user boxes may
/// have another user's directory sitting at a path we'd otherwise default
/// to (e.g. a stale `/tmp/monerosim_shared`); chmod'ing or rm -rf'ing it
/// out from under them would be a disaster, and normal permissions won't
/// always stop us (e.g. a world-writable sticky-bit tmp dir they created).
fn check_owned_by_us(path: &Path) -> std::io::Result<()> {
    check_owned_by(path, unsafe { libc::getuid() })
}

/// `check_owned_by_us` with the expected uid passed in, so a test can use a
/// uid that is not the owner without needing a directory of another user.
fn check_owned_by(path: &Path, our_uid: u32) -> std::io::Result<()> {
    use std::os::unix::fs::MetadataExt;
    let meta = fs::metadata(path)?;
    let owner_uid = meta.uid();
    if owner_uid != our_uid {
        return Err(std::io::Error::new(
            std::io::ErrorKind::PermissionDenied,
            format!(
                "refusing to modify or delete '{}': owned by uid {}, not us (uid {})",
                path.display(),
                owner_uid,
                our_uid
            ),
        ));
    }
    Ok(())
}

/// Recursively fix permissions on a directory tree to allow deletion.
/// This handles cases where monero-wallet-rpc creates directories with
/// restrictive permissions (d---------) that prevent normal rm -rf.
fn fix_permissions_recursive(path: &Path, our_uid: u32) -> std::io::Result<()> {
    if path.is_dir() {
        check_owned_by(path, our_uid)?;

        // First, ensure we can read and traverse this directory
        let mut perms = fs::metadata(path)?.permissions();
        perms.set_mode(0o755);
        fs::set_permissions(path, perms)?;

        // Then recursively fix children
        for entry in fs::read_dir(path)? {
            let entry = entry?;
            fix_permissions_recursive(&entry.path(), our_uid)?;
        }
    }
    Ok(())
}

/// Remove a directory tree, first fixing permissions if needed. Skips
/// silently if the path doesn't exist; refuses (PermissionDenied) if it
/// exists but isn't owned by us.
fn remove_dir_with_permissions(path: &Path) -> std::io::Result<()> {
    remove_dir_with_permissions_as(path, unsafe { libc::getuid() })
}

fn remove_dir_with_permissions_as(path: &Path, our_uid: u32) -> std::io::Result<()> {
    if path.exists() {
        check_owned_by(path, our_uid)?;
        // Try normal removal first
        if fs::remove_dir_all(path).is_err() {
            // If it fails, fix permissions and try again
            fix_permissions_recursive(path, our_uid)?;
            fs::remove_dir_all(path)?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod ownership_guard_tests {
    use super::*;

    /// A directory whose owner is not "us" is refused and left intact. The
    /// directory is our own temp dir and the "us" uid is a different one, so
    /// the test needs no other user's directory and no root.
    #[test]
    fn refuses_to_remove_a_directory_we_do_not_own() {
        let tmp = tempfile::tempdir().unwrap();
        let victim = tmp.path().join("shared");
        fs::create_dir(&victim).unwrap();
        fs::write(victim.join("keep"), b"x").unwrap();

        let not_owner = unsafe { libc::getuid() }.wrapping_add(1);
        let err = remove_dir_with_permissions_as(&victim, not_owner)
            .expect_err("must refuse to remove a directory we don't own");
        assert_eq!(err.kind(), std::io::ErrorKind::PermissionDenied);
        assert!(
            victim.join("keep").exists(),
            "directory must be untouched after the refused removal"
        );
    }

    #[test]
    fn removes_a_directory_we_own() {
        let tmp = tempfile::tempdir().unwrap();
        let victim = tmp.path().join("mine");
        fs::create_dir(&victim).unwrap();
        remove_dir_with_permissions_as(&victim, unsafe { libc::getuid() }).unwrap();
        assert!(!victim.exists());
    }
}

/// Marker the generator writes into a `general.shared_dir` it created. Only a
/// shared dir that is empty or holds this marker is ever cleared.
const SHARED_DIR_MARKER: &str = ".monerosim_shared_dir";

/// Top-level entries the generator writes into its output directory: the
/// Shadow config (named `config_name`), the wrapper `scripts/` and the
/// converted `topology.gml`.
fn generated_entries(config_name: &std::ffi::OsStr) -> [&std::ffi::OsStr; 3] {
    [
        config_name,
        std::ffi::OsStr::new("scripts"),
        std::ffi::OsStr::new("topology.gml"),
    ]
}

/// Marker the generator writes into every `--output` directory it generates
/// into. Old output is cleared only from a directory that has it (or is empty).
const OUTPUT_DIR_MARKER: &str = ".monerosim_output_dir";

/// Entries to remove from `output_dir` before generating: the ones the
/// generator itself writes. A missing or empty directory needs no cleanup. A
/// non-empty one must carry [`OUTPUT_DIR_MARKER`], proving an earlier run of
/// this generator made it; otherwise (a user's directory that happens to hold
/// a `scripts/`, or output of a version that wrote no marker) errors, touching
/// nothing. Entries of a marked directory that are not the generator's own are
/// left alone.
fn plan_output_cleanup(output_dir: &Path, config_name: &std::ffi::OsStr) -> Result<Vec<PathBuf>> {
    if !output_dir.exists() {
        return Ok(Vec::new());
    }
    let ours = generated_entries(config_name);
    let mut names = Vec::new();
    for entry in fs::read_dir(output_dir)
        .wrap_err_with(|| format!("Cannot read output directory '{}'", output_dir.display()))?
    {
        names.push(entry?.file_name());
    }
    names.sort();
    if names.is_empty() {
        return Ok(Vec::new());
    }
    if !names.iter().any(|n| n == OUTPUT_DIR_MARKER) {
        color_eyre::eyre::bail!(
            "refusing to generate into '{}': it contains '{}' but no {} marker, so this generator              did not create it (output of an older monerosim has no marker either). \
             Use a new or empty directory for --output",
            output_dir.display(),
            names[0].to_string_lossy(),
            OUTPUT_DIR_MARKER
        );
    }
    Ok(names
        .iter()
        .filter(|n| ours.contains(&n.as_os_str()))
        .map(|n| output_dir.join(n))
        .collect())
}

/// Refuse a pre-existing `general.shared_dir` that is neither empty nor marked
/// as the generator's own: removing it would delete someone's files.
fn check_shared_dir_removable(shared_dir: &Path) -> Result<()> {
    let mut entries = match fs::read_dir(shared_dir) {
        Ok(e) => e,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(e) => {
            return Err(e).wrap_err_with(|| {
                format!("Cannot read shared directory '{}'", shared_dir.display())
            })
        }
    };
    if entries.next().is_some() && !shared_dir.join(SHARED_DIR_MARKER).exists() {
        color_eyre::eyre::bail!(
            "refusing to clear shared directory '{}': it is not empty and has no {} marker, so the \
             generator did not create it. Point general.shared_dir at a new or empty directory",
            shared_dir.display(),
            SHARED_DIR_MARKER
        );
    }
    Ok(())
}

/// Configuration utility for Monero network simulations in Shadow
#[derive(Parser, Debug)]
#[command(author, about, long_about = None,
    version = concat!(env!("CARGO_PKG_VERSION"), " (", env!("MONEROSIM_GIT_HASH"), ")"))]
struct Args {
    /// Path to the simulation configuration YAML file
    #[arg(short, long)]
    config: PathBuf,

    /// Output directory for Shadow configuration and simulation files
    #[arg(short, long, default_value = "shadow_output")]
    output: PathBuf,

    /// Fraction of non-seed nodes that are reachable through the physical
    /// inbound firewall, in [0.0, 1.0]. 1.0 = all reachable (default /
    /// perfect network); lower = mainnet-like NAT majority, with the
    /// complement having their P2P port blocked (Shadow
    /// `blocked_inbound_ports`), simulating a NAT/firewall that drops
    /// unsolicited inbound connections. Overrides `general.reachable_fraction`
    /// from the config. Seeds and miners are always reachable regardless.
    #[arg(long)]
    reachable: Option<f64>,

    /// Enable/override peer turnover: mean ONLINE session length (e.g. "2h").
    /// If the config has no `[general.turnover]`, passing this enables turnover
    /// with sensible defaults (downtime 30m, all eligible relays + users).
    /// Overrides
    /// `general.turnover.mean_session`. See --turnover-downtime / --turnover-max-session.
    #[arg(long)]
    turnover_session: Option<String>,

    /// Mean OFFLINE gap between turnover sessions (e.g. "30m"). See --turnover-session.
    #[arg(long)]
    turnover_downtime: Option<String>,

    /// Hard ceiling on any single turnover session (e.g. "6h"); omit to let the
    /// exponential tail run free. See --turnover-session.
    #[arg(long)]
    turnover_max_session: Option<String>,

    /// Fast process starts, nothing else changed: clock reads keep Shadow's
    /// 10 ns charge except in a busy loop on the clock (more than 10,000 reads
    /// in a row with no other syscall), where each further read is charged
    /// 1 us. Ends monero's start-up calibration loop in ~0.2 s instead of ~16 s.
    /// Needs shadowformonero >= v0.2.5. Overrides
    /// `performance.unblocked_vdso_busy_threshold` / `unblocked_vdso_busy_latency`.
    #[arg(long, conflicts_with = "allfast")]
    bootfast: bool,

    /// Charge 1 us of simulated time for every clock read in every process
    /// for the whole run (Shadow's default: 10 ns). Overrides
    /// `performance.unblocked_vdso_latency`.
    #[arg(long)]
    allfast: bool,

    /// Keep or discard the daemons' console output. Overrides
    /// `general.daemon_stdout`.
    #[arg(long, value_parser = ["keep", "discard"])]
    daemon_stdout: Option<String>,

    /// Directory for the daemons' data dirs (`<dir>/monero-<id>`). Overrides
    /// `general.daemon_data_dir` and `$MONEROSIM_DAEMON_DATA_DIR`; run_sim.sh
    /// passes its `--ramdisk` mount here.
    #[arg(long)]
    daemon_data_dir: Option<String>,

    /// Load and validate the config, print one line of counts (agents, miners,
    /// users, relays, fallback seed hosts, parallelism, stop_time) and exit
    /// without writing anything. Command-line overrides are not applied: none
    /// of them changes these counts.
    #[arg(long)]
    summary: bool,
}

/// `--bootfast`: clock reads in a row after which the busy charge applies. In a
/// full quickstart no monerod made more than 371 in a row; monero's start-up
/// calibration loop makes 10 million (docs/20261003_startup_cost.md).
const BOOTFAST_BUSY_THRESHOLD: u64 = 10_000;

/// Clock-read charge for `--bootfast` (past the threshold) and `--allfast`.
const FAST_VDSO_LATENCY: &str = "1 us";

/// Applies `--bootfast` / `--allfast` over the config's `performance` knobs
/// (clap rejects the two together).
fn apply_clock_flags(
    performance: &mut monerosim::config::PerformanceConfig,
    bootfast: bool,
    allfast: bool,
) {
    if bootfast {
        performance.unblocked_vdso_busy_threshold = Some(BOOTFAST_BUSY_THRESHOLD);
        performance.unblocked_vdso_busy_latency = Some(FAST_VDSO_LATENCY.to_string());
        info!(
            "CLI --bootfast: clock reads past {} in a row charge {}",
            BOOTFAST_BUSY_THRESHOLD, FAST_VDSO_LATENCY
        );
    }
    if allfast {
        performance.unblocked_vdso_latency = Some(FAST_VDSO_LATENCY.to_string());
        info!(
            "CLI --allfast: every clock read charges {}",
            FAST_VDSO_LATENCY
        );
    }
}

#[cfg(test)]
mod clock_flag_tests {
    use super::*;
    use monerosim::config::PerformanceConfig;

    #[test]
    fn bootfast_sets_only_the_busy_loop_charge() {
        let mut p = PerformanceConfig::default();
        apply_clock_flags(&mut p, true, false);
        assert_eq!(p.unblocked_vdso_busy_threshold, Some(10_000));
        assert_eq!(p.unblocked_vdso_busy_latency.as_deref(), Some("1 us"));
        assert_eq!(p.unblocked_vdso_latency, None);
    }

    #[test]
    fn allfast_sets_only_the_plain_charge() {
        let mut p = PerformanceConfig::default();
        apply_clock_flags(&mut p, false, true);
        assert_eq!(p.unblocked_vdso_latency.as_deref(), Some("1 us"));
        assert_eq!(p.unblocked_vdso_busy_threshold, None);
        assert_eq!(p.unblocked_vdso_busy_latency, None);
    }

    #[test]
    fn neither_flag_keeps_the_config() {
        let mut p = PerformanceConfig::default();
        p.unblocked_vdso_latency = Some("100 ns".to_string());
        apply_clock_flags(&mut p, false, false);
        assert_eq!(p.unblocked_vdso_latency.as_deref(), Some("100 ns"));
        assert_eq!(p.unblocked_vdso_busy_threshold, None);
    }

    #[test]
    fn flags_are_mutually_exclusive() {
        let r =
            Args::try_parse_from(["monerosim", "--config", "x.yaml", "--bootfast", "--allfast"]);
        assert!(r.is_err());
    }
}

fn main() -> Result<()> {
    color_eyre::install()?;
    let args = Args::parse();
    // --summary prints one line for a script to read: keep the log quiet.
    let log_default = if args.summary { "warn" } else { "info" };
    env_logger::Builder::from_env(Env::default().default_filter_or(log_default)).init();

    info!("Starting MoneroSim configuration parser v2");
    info!("Configuration file: {:?}", args.config);
    info!("Output directory: {:?}", args.output);

    // Record the config stem before any config defaults resolve, so a bare
    // invocation (no MONEROSIM_SHARED_DIR / MONEROSIM_DAEMON_DATA_DIR) gets
    // its own /tmp/monerosim-<timestamp>_<stem>_<pid> namespace instead of
    // colliding with other users/runs on a shared /tmp.
    let config_stem = args
        .config
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("config");
    monerosim::set_run_context(config_stem);

    // Load configuration using new system
    let mut new_config = config_loader::load_config(&args.config)?;

    if args.summary {
        println!("{}", new_config.summary_line());
        return Ok(());
    }

    info!(
        "Per-run tmp namespace: {}",
        monerosim::run_namespace_source()
    );
    info!("Shared dir: {}", new_config.general.shared_dir);
    info!("Daemon data dir: {}", new_config.general.daemon_data_dir);

    // CLI override: --reachable sets the global reachable fraction, beating
    // general.reachable_fraction from the config file.
    if let Some(r) = args.reachable {
        if !(0.0..=1.0).contains(&r) {
            color_eyre::eyre::bail!("--reachable must be in [0.0, 1.0], got {}", r);
        }
        info!(
            "CLI override: reachable_fraction = {} (was {})",
            r, new_config.general.reachable_fraction
        );
        new_config.general.reachable_fraction = r;
    }

    // CLI: --turnover-* enable or override peer turnover. Any of these flags
    // switches turnover on (with defaults) when the config has no [general.turnover].
    if args.turnover_session.is_some()
        || args.turnover_downtime.is_some()
        || args.turnover_max_session.is_some()
    {
        let c =
            new_config
                .general
                .turnover
                .get_or_insert_with(|| monerosim::config::TurnoverConfig {
                    mean_session: "2h".to_string(),
                    mean_downtime: "30m".to_string(),
                    fraction: 1.0,
                    min_session: None,
                    max_session: None,
                    min_downtime: None,
                });
        if let Some(s) = args.turnover_session {
            c.mean_session = s;
        }
        if let Some(d) = args.turnover_downtime {
            c.mean_downtime = d;
        }
        if let Some(m) = args.turnover_max_session {
            c.max_session = Some(m);
        }
        info!(
            "CLI turnover: mean_session={} mean_downtime={} max_session={:?} fraction={}",
            c.mean_session, c.mean_downtime, c.max_session, c.fraction
        );
    }

    // CLI: --bootfast / --allfast set how much simulated time a clock read
    // costs (docs/20261003_startup_cost.md).
    apply_clock_flags(&mut new_config.performance, args.bootfast, args.allfast);

    // CLI: --daemon-stdout / --daemon-data-dir replace the config's values
    // (run_sim.sh used to rewrite a copy of the config to get this).
    if let Some(mode) = &args.daemon_stdout {
        new_config.general.daemon_stdout = match mode.as_str() {
            "keep" => monerosim::config::DaemonStdout::Keep,
            _ => monerosim::config::DaemonStdout::Discard,
        };
        info!("CLI override: daemon_stdout = {}", mode);
    }
    if let Some(dir) = &args.daemon_data_dir {
        info!(
            "CLI override: daemon_data_dir = {} (was {})",
            dir, new_config.general.daemon_data_dir
        );
        new_config.general.daemon_data_dir = dir.clone();
    }

    // The overrides above changed the config after load_config validated it,
    // so run the value checks again (a `--turnover-session 0s` must not slip by).
    monerosim::config::validate_config(&new_config).map_err(|e| {
        color_eyre::eyre::eyre!("Invalid configuration after command-line overrides: {}", e)
    })?;

    // Determine output directory and final config path
    let (output_dir, shadow_config_path) =
        if args.output.extension().map_or(false, |ext| ext == "yaml") {
            let parent = args.output.parent().unwrap_or_else(|| Path::new("."));
            let parent = if parent.as_os_str().is_empty() {
                Path::new(".")
            } else {
                parent
            };
            (parent.to_path_buf(), args.output.clone())
        } else {
            (args.output.clone(), args.output.join("shadow_agents.yaml"))
        };
    let config_name = shadow_config_path
        .file_name()
        .ok_or_else(|| color_eyre::eyre::eyre!("--output has no file name"))?;

    // Decide everything to delete first, so a refusal leaves the disk untouched.
    let stale_outputs = plan_output_cleanup(&output_dir, config_name)?;
    let shared_dir = Path::new(&new_config.general.shared_dir);
    check_shared_dir_removable(shared_dir)?;

    // Clean up previous simulation state
    info!("Cleaning up previous simulation state");
    if !stale_outputs.is_empty() {
        check_owned_by_us(&output_dir).wrap_err_with(|| {
            format!(
                "Failed to clean output directory '{}'",
                output_dir.display()
            )
        })?;
    }
    for path in &stale_outputs {
        let result = if fs::symlink_metadata(path)?.is_dir() {
            remove_dir_with_permissions(path)
        } else {
            fs::remove_file(path)
        };
        result.wrap_err_with(|| format!("Failed to remove '{}'", path.display()))?;
    }
    remove_dir_with_permissions(shared_dir).wrap_err("Failed to remove shared directory")?;

    // Clean up per-agent data directories from previous runs ({daemon_data_dir}/monero-{id}).
    // This replaces the per-agent `rm -rf {daemon_data_dir}/monero-{id}` that was previously
    // done inside each daemon's bash wrapper at simulation startup. Only ids of agents in
    // this config: other `monero-*` entries are not ours.
    let daemon_data_dir = Path::new(&new_config.general.daemon_data_dir);
    if let Ok(entries) = fs::read_dir(daemon_data_dir) {
        for entry in entries.flatten() {
            let name = entry.file_name();
            let name_str = name.to_string_lossy();
            if name_str
                .strip_prefix("monero-")
                .map_or(false, |id| new_config.agents.agents.contains_key(id))
            {
                info!(
                    "Removing stale daemon data directory: {}/{}",
                    daemon_data_dir.display(),
                    name_str
                );
                remove_dir_with_permissions(&entry.path()).unwrap_or_else(|e| {
                    warn!(
                        "Failed to remove {}/{}: {}",
                        daemon_data_dir.display(),
                        name_str,
                        e
                    )
                });
            }
        }
    }

    // Create fresh directories
    fs::create_dir_all(&output_dir).wrap_err_with(|| {
        format!(
            "Failed to create output directory '{}'",
            output_dir.display()
        )
    })?;
    fs::write(
        output_dir.join(OUTPUT_DIR_MARKER),
        "created by monerosim; the next generation may clear its output here\n",
    )
    .wrap_err("Failed to write output directory marker")?;
    fs::create_dir_all(shared_dir).wrap_err("Failed to create shared directory")?;
    fs::write(
        shared_dir.join(SHARED_DIR_MARKER),
        "created by monerosim; the next generation may clear this directory\n",
    )
    .wrap_err("Failed to write shared directory marker")?;

    // A bare invocation (no MONEROSIM_DAEMON_DATA_DIR, no YAML override) got
    // its own /tmp/monerosim-<ts>_<stem>_<pid> namespace above. Nothing
    // writes an .owner_pid there — this process is gone the moment the
    // config is generated — so leave a breadcrumb that lets run_sim.sh's
    // launch report and scripts/sweep_stale_runs.sh tell "generator
    // namespace" apart from "dir we know nothing about".
    if std::env::var("MONEROSIM_DAEMON_DATA_DIR").is_err()
        && new_config.general.daemon_data_dir == monerosim::default_daemon_data_dir()
    {
        let marker = daemon_data_dir.join(".generated_by");
        let note = format!(
            "monerosim {} pid {} {} config {}\n",
            env!("CARGO_PKG_VERSION"),
            std::process::id(),
            chrono::Utc::now().format("%Y-%m-%dT%H:%M:%SZ"),
            args.config.display()
        );
        if let Err(e) = fs::write(&marker, note) {
            warn!("Could not write {}: {}", marker.display(), e);
        }
    }

    // Generate agent-based Shadow configuration
    info!("Running in agent-based simulation mode");
    generate_agent_shadow_config(&new_config, &shadow_config_path)?;

    info!(
        "Generated Agent-based Shadow configuration: {:?}",
        shadow_config_path
    );

    info!(
        "Ready to run Shadow simulation with: shadow {:?}",
        shadow_config_path
    );

    info!("Configuration parsing completed successfully");
    Ok(())
}
