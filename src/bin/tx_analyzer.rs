//! Transaction routing analysis CLI for MoneroSim simulations.
//!
//! Analyzes transaction propagation patterns, spy node vulnerabilities,
//! and network resilience from simulation logs.

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};

use clap::{Parser, Subcommand};
use color_eyre::eyre::{Context, Result};

use monerosim::analysis::{
    self,
    types::{
        AnalysisAgentInfo, AnalysisMetadata, BlockInfo, FullAnalysisReport, NodeLogData,
        Transaction,
    },
};

#[derive(Parser)]
#[command(name = "tx-analyzer")]
#[command(about = "Transaction routing analysis for MoneroSim simulations")]
#[command(version)]
struct Cli {
    #[command(subcommand)]
    command: Commands,

    /// Path to shadow.data directory (for shadow_agents.yaml and other metadata).
    /// Default: <run-dir>/shadow.data when --run-dir is given, else ./shadow.data.
    /// Without --run-dir, the run is the one this directory sits in (its parent
    /// must hold shadow_output/ or transaction_registry/).
    #[arg(short, long)]
    data_dir: Option<PathBuf>,

    /// Path to daemon log directory (contains monero-<agent>/ dirs with bitmonero.log).
    /// Defaults to the resolved run's daemon data dir (see --run-dir).
    /// Falls back to shadow.data/hosts/ (legacy) if not specified and that dir has no logs.
    #[arg(short, long)]
    log_dir: Option<PathBuf>,

    /// Path to shared data directory (agent_registry.json, transactions/, etc).
    /// Defaults to the resolved run's shared dir (see --run-dir).
    #[arg(short, long)]
    shared_dir: Option<PathBuf>,

    /// Run directory to resolve --shared-dir / the daemon log dir from, per
    /// the run-dir contract (docs/20260904_per_run_directories.md):
    /// this path's shadow_output/run_env.sh breadcrumb. Defaults to
    /// $MONEROSIM_RUN_DIR, then the newest archived_runs/<run_id>.
    #[arg(long)]
    run_dir: Option<PathBuf>,

    /// Output directory for reports
    #[arg(short, long, default_value = "analysis_output")]
    output: PathBuf,

    /// Log level (trace, debug, info, warn, error)
    #[arg(long, default_value = "info")]
    log_level: String,

    /// Number of parallel workers (0 = auto-detect)
    #[arg(short = 'j', long, default_value = "0")]
    threads: usize,

    /// Disable parsed log cache (force re-parse from raw logs)
    #[arg(long)]
    no_cache: bool,
}

#[derive(Subcommand)]
enum Commands {
    /// Run full analysis (spy node + propagation + resilience)
    Full {
        /// Skip spy node analysis
        #[arg(long)]
        no_spy: bool,

        /// Skip propagation analysis
        #[arg(long)]
        no_propagation: bool,

        /// Skip resilience analysis
        #[arg(long)]
        no_resilience: bool,
    },

    /// Analyze spy node vulnerability only
    SpyNode {
        /// Minimum confidence threshold for reporting
        #[arg(long, default_value = "0.5")]
        min_confidence: f64,
    },

    /// Analyze propagation timing only
    Propagation {
        /// Include per-transaction details in output
        #[arg(long)]
        detailed: bool,
    },

    /// Analyze network resilience only
    Resilience {
        /// Export network graph for visualization
        #[arg(long)]
        export_graph: bool,
    },

    /// Show summary statistics
    Summary,

    /// Analyze TX relay v2 protocol behavior (PR #9933)
    TxRelayV2 {
        /// Path to second simulation data directory for comparison
        #[arg(long)]
        compare_with: Option<PathBuf>,

        /// Path to second shared data directory for comparison
        #[arg(long)]
        compare_shared: Option<PathBuf>,
    },

    /// Analyze Dandelion++ stem paths and privacy
    Dandelion {
        /// Show full path details for each transaction
        #[arg(long)]
        detailed: bool,

        /// Only show transactions with stem length <= N (privacy concerns)
        #[arg(long)]
        short_stems: Option<usize>,
    },

    /// Analyze network P2P topology and connection patterns
    NetworkGraph {
        /// Export GraphViz DOT file for visualization
        #[arg(long)]
        dot: bool,

        /// Expected max outbound connections per node. Default: the run's
        /// `out-peers` (general.daemon_defaults in its input_config.yaml),
        /// else 12 (monerod's default).
        #[arg(long)]
        expected_outbound: Option<usize>,
    },

    /// Analyze upgrade impact by comparing metrics across time windows
    UpgradeAnalysis {
        /// Size of each time window in seconds
        #[arg(long, default_value = "60")]
        window_size: u64,

        /// Path to upgrade manifest JSON (optional)
        #[arg(long)]
        manifest: Option<PathBuf>,

        /// Manual override: end of pre-upgrade period (simulation time in seconds)
        #[arg(long)]
        pre_upgrade_end: Option<f64>,

        /// Manual override: start of post-upgrade period (simulation time in seconds)
        #[arg(long)]
        post_upgrade_start: Option<f64>,
    },

    /// Analyze bandwidth and data usage
    Bandwidth {
        /// Show per-node breakdown
        #[arg(long)]
        per_node: bool,

        /// Show per-category breakdown
        #[arg(long)]
        by_category: bool,

        /// Show bandwidth over time (window size in seconds)
        #[arg(long)]
        time_series: Option<u64>,

        /// Show top N nodes by bandwidth
        #[arg(long, default_value = "10")]
        top: usize,
    },
}

fn main() -> Result<()> {
    color_eyre::install()?;
    let cli = Cli::parse();

    // Initialize logging
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or(&cli.log_level))
        .init();

    // Set thread pool size
    if cli.threads > 0 {
        rayon::ThreadPoolBuilder::new()
            .num_threads(cli.threads)
            .build_global()
            .context("Failed to configure thread pool")?;
    }

    // Which run directory the contract resolves (only relevant when at least
    // one default is actually in play; explicit --shared-dir + --log-dir
    // together never need it). An explicit --data-dir without --run-dir names
    // its own run: the "newest run" fallback is refused (RUN-1).
    let needs_run = cli.shared_dir.is_none() || cli.log_dir.is_none();
    let run_dir_arg = if needs_run {
        run_dir_for(
            cli.run_dir.as_deref(),
            cli.data_dir.as_deref(),
            std::env::var_os(monerosim::run_dir::RUN_DIR_ENV).is_some_and(|v| !v.is_empty()),
        )
        .map_err(|e| color_eyre::eyre::eyre!(e))?
    } else {
        cli.run_dir.clone()
    };
    // An explicit run (--run-dir, or the one an explicit --data-dir sits in)
    // that does not resolve is an error: falling back to $MONEROSIM_RUN_DIR or
    // the newest run would analyse a run the caller did not name (B2-1). Only
    // with no run named does the contract's env/newest fallback apply.
    let resolved_run_dir = if needs_run || run_dir_arg.is_some() {
        match monerosim::run_dir::resolve_run_dir(run_dir_arg.as_deref()) {
            Ok(run_dir) => {
                log::info!("Run-dir contract resolved run: {}", run_dir.display());
                Some(run_dir)
            }
            Err(e) if run_dir_arg.is_some() => {
                return Err(color_eyre::eyre::eyre!(
                    "cannot resolve the run directory {}: {e}",
                    run_dir_arg.as_deref().map(Path::display).unwrap()
                ));
            }
            Err(e) => {
                log::warn!("Run-dir contract could not resolve a run: {e}");
                None
            }
        }
    } else {
        None
    };
    let data_dir: PathBuf = cli.data_dir.clone().unwrap_or_else(|| {
        resolved_run_dir
            .as_ref()
            .filter(|_| cli.run_dir.is_some())
            .map(|r| r.join("shadow.data"))
            .filter(|d| d.is_dir())
            .unwrap_or_else(|| PathBuf::from("shadow.data"))
    });

    // Resolve --shared-dir per the run-dir contract (docs/20260904_per_run_directories.md):
    // explicit flag > run-dir's archived transaction_registry/ (survives
    // run_sim.sh's archiving) > the live run_env.sh breadcrumb (only if that
    // /tmp path still exists — a finished run has had it rm -rf'd). Never
    // falls back to a freshly generated /tmp namespace.
    let shared_dir = monerosim::run_dir::resolve_data_dir(
        cli.shared_dir.clone(),
        resolved_run_dir.as_deref(),
        "transaction_registry",
        "MONEROSIM_SHARED_DIR",
    )
    .map_err(|e| color_eyre::eyre::eyre!("could not resolve --shared-dir: {e}"))?;

    // Load data sources
    log::info!("Loading data from {}...", shared_dir.display());
    let all_agents = load_agent_registry(&shared_dir)?;
    // The network's nodes are the agents that run a daemon; script-only agents
    // (miner-distributor, simulation-monitor) are not nodes.
    let agents: Vec<AnalysisAgentInfo> = all_agents
        .iter()
        .filter(|a| a.has_daemon)
        .cloned()
        .collect();
    let transactions = load_transactions(&shared_dir)?;
    let blocks = load_blocks(&shared_dir)?;

    log::info!(
        "Loaded {} agents ({} with a daemon), {} transactions, {} blocks",
        all_agents.len(),
        agents.len(),
        transactions.len(),
        blocks.len()
    );

    // Determine log directory: --log-dir flag, or auto-detect from the
    // run's daemon data dir (resolved the same way as --shared-dir above:
    // archived daemon_logs/ preferred, live breadcrumb only if it still
    // exists), or fall back to legacy shadow.data/hosts.
    let log_dir = if let Some(ref dir) = cli.log_dir {
        dir.clone()
    } else {
        match monerosim::run_dir::resolve_data_dir(
            None,
            resolved_run_dir.as_deref(),
            "daemon_logs",
            "MONEROSIM_DAEMON_DATA_DIR",
        ) {
            Ok(tmp_dir) => {
                // Any bitmonero.log* counts (live, rotated, compressed): a
                // compressed archive must reach the parser, which reports it,
                // not fall through to the legacy host directory.
                let has_tmp_logs = agents.iter().any(|a| {
                    fs::read_dir(tmp_dir.join(format!("monero-{}", a.id)))
                        .into_iter()
                        .flatten()
                        .flatten()
                        .any(|e| e.file_name().to_string_lossy().starts_with("bitmonero.log"))
                });
                if has_tmp_logs {
                    log::info!("Auto-detected daemon logs in {}", tmp_dir.display());
                    tmp_dir
                } else {
                    log::info!(
                        "No daemon logs in {}, falling back to shadow.data/hosts",
                        tmp_dir.display()
                    );
                    data_dir.join("hosts")
                }
            }
            Err(e) => {
                log::info!(
                    "Could not resolve daemon data dir ({e}), falling back to shadow.data/hosts"
                );
                data_dir.join("hosts")
            }
        }
    };

    // Parse logs (with caching)
    // v3: the file starts with the key of the logs it was parsed from (run,
    // agents, each log file's size and mtime); a cache whose key differs is
    // never used (P-4). v2 had only an mtime check and no key.
    // The cache lives with the run that was analysed: --data-dir if given,
    // else the run's shadow.data (or the run dir itself), else ./shadow.data.
    let cache_dir: PathBuf = match (&cli.data_dir, &resolved_run_dir) {
        (Some(d), _) => d.clone(),
        (None, Some(r)) if r.join("shadow.data").is_dir() => r.join("shadow.data"),
        (None, Some(r)) => r.clone(),
        (None, None) => data_dir.clone(),
    };
    let cache_path = cache_dir.join("parsed_logs.v3.bincode");
    let cache_key = cache_key(&log_dir, &agents);
    let start = std::time::Instant::now();

    let log_data = if !cli.no_cache {
        if let Some(cached) = try_load_cache(&cache_path, &cache_key) {
            log::info!(
                "Loaded parsed logs from cache in {:.1}s",
                start.elapsed().as_secs_f64()
            );
            cached
        } else {
            log::info!("Parsing logs from {}...", log_dir.display());
            let data = analysis::parse_all_logs(&log_dir, &agents)?;
            log::info!("Parsed logs in {:.1}s", start.elapsed().as_secs_f64());
            if let Err(e) = save_cache(&cache_path, &cache_key, &data) {
                log::warn!("Failed to write cache: {}", e);
            }
            data
        }
    } else {
        log::info!(
            "Parsing logs from {} (cache disabled)...",
            log_dir.display()
        );
        let data = analysis::parse_all_logs(&log_dir, &agents)?;
        log::info!(
            "Parsed logs in {:.1}s (cache disabled)",
            start.elapsed().as_secs_f64()
        );
        data
    };

    if log_data.is_empty() {
        color_eyre::eyre::bail!(
            "no daemon logs were parsed from {}: nothing to analyse",
            log_dir.display()
        );
    }

    // Create output directory
    fs::create_dir_all(&cli.output).with_context(|| {
        format!(
            "Failed to create output directory: {}",
            cli.output.display()
        )
    })?;

    // Run requested analysis
    match cli.command {
        Commands::Full {
            no_spy,
            no_propagation,
            no_resilience,
        } => {
            run_full_analysis(
                &cli.output,
                &data_dir,
                &transactions,
                &blocks,
                &log_data,
                &agents,
                !no_spy,
                !no_propagation,
                !no_resilience,
            )?;
        }
        Commands::SpyNode { min_confidence } => {
            let spy_report = analysis::analyze_spy_vulnerability(&transactions, &log_data, &agents);

            // Filter by confidence if requested
            let filtered_report = if min_confidence > 0.0 {
                let mut report = spy_report;
                report
                    .per_tx_analysis
                    .retain(|a| a.correlation_confidence >= min_confidence);
                report
            } else {
                spy_report
            };

            let report = FullAnalysisReport {
                metadata: create_metadata(&data_dir, &agents, &transactions, &blocks),
                spy_node_analysis: Some(filtered_report),
                propagation_analysis: None,
                resilience_analysis: None,
            };

            analysis::generate_json_report(&report, &cli.output.join("spy_node_report.json"))?;
            analysis::generate_text_report(&report, &cli.output.join("spy_node_report.txt"))?;
            analysis::report::print_summary(&report);
        }
        Commands::Propagation { detailed } => {
            let mut prop_report = analysis::analyze_propagation(
                &transactions,
                &blocks,
                &log_data,
                nodes_with_logs(&agents, &log_data),
            );

            if !detailed {
                prop_report.per_tx_analysis.clear();
            }

            let report = FullAnalysisReport {
                metadata: create_metadata(&data_dir, &agents, &transactions, &blocks),
                spy_node_analysis: None,
                propagation_analysis: Some(prop_report),
                resilience_analysis: None,
            };

            analysis::generate_json_report(&report, &cli.output.join("propagation_report.json"))?;
            analysis::generate_text_report(&report, &cli.output.join("propagation_report.txt"))?;
            analysis::report::print_summary(&report);
        }
        Commands::Resilience { export_graph } => {
            let resilience_report = analysis::analyze_resilience(&log_data, &agents);

            if export_graph {
                // Export connection graph
                let graph_path = cli.output.join("network_graph.json");
                let graph_data: std::collections::HashMap<String, Vec<String>> = log_data
                    .iter()
                    .map(|(node_id, data)| {
                        let peers: Vec<String> = data
                            .connection_events
                            .iter()
                            .filter(|e| e.is_open)
                            .map(|e| e.peer_ip.clone())
                            .collect();
                        (node_id.clone(), peers)
                    })
                    .collect();

                let json = serde_json::to_string_pretty(&graph_data)?;
                fs::write(&graph_path, json)?;
                log::info!("Network graph exported to {}", graph_path.display());
            }

            let report = FullAnalysisReport {
                metadata: create_metadata(&data_dir, &agents, &transactions, &blocks),
                spy_node_analysis: None,
                propagation_analysis: None,
                resilience_analysis: Some(resilience_report),
            };

            analysis::generate_json_report(&report, &cli.output.join("resilience_report.json"))?;
            analysis::generate_text_report(&report, &cli.output.join("resilience_report.txt"))?;
            analysis::report::print_summary(&report);
        }
        Commands::Summary => {
            // Quick summary without full analysis
            println!("\n=== MONEROSIM DATA SUMMARY ===\n");
            println!("Data directory: {}", data_dir.display());
            println!("Shared directory: {}", shared_dir.display());
            println!();
            println!("Agents: {}", all_agents.len());
            println!("  Daemon nodes: {}", agents.len());
            println!(
                "  Miners: {}",
                all_agents.iter().filter(|a| a.is_miner).count()
            );
            println!(
                "  Users: {}",
                all_agents
                    .iter()
                    .filter(|a| a.script_type.contains("user"))
                    .count()
            );
            println!();
            println!("Transactions: {}", transactions.len());
            println!("Blocks with transactions: {}", blocks.len());
            if let Some(height) = chain_height(&log_data) {
                println!("Chain height: {}", height);
            }
            println!();
            println!("Log data parsed: {} nodes", log_data.len());
            let total_tx_obs: usize = log_data.values().map(|d| d.tx_observations.len()).sum();
            let total_conn_events: usize =
                log_data.values().map(|d| d.connection_events.len()).sum();
            let total_v2_announcements: usize = log_data
                .values()
                .map(|d| d.tx_hash_announcements.len())
                .sum();
            let total_v2_requests: usize = log_data.values().map(|d| d.tx_requests.len()).sum();
            let total_drops: usize = log_data.values().map(|d| d.connection_drops.len()).sum();
            println!("  TX observations (v1): {}", total_tx_obs);
            println!("  TX hash announcements (v2): {}", total_v2_announcements);
            println!("  TX requests (v2): {}", total_v2_requests);
            println!("  Connection events: {}", total_conn_events);
            println!("  Connection drops: {}", total_drops);
            println!();
        }
        Commands::TxRelayV2 {
            compare_with,
            compare_shared,
        } => {
            log::info!("Analyzing TX relay v2 protocol behavior...");

            // Run v2 analysis on primary data
            let v2_report = analysis::analyze_tx_relay_v2(&transactions, &log_data, &agents);

            // Print primary report
            print_v2_report(&v2_report);

            // Save primary report
            let json = serde_json::to_string_pretty(&v2_report)?;
            fs::write(cli.output.join("tx_relay_v2_report.json"), &json)?;
            log::info!(
                "V2 report written to {}",
                cli.output.join("tx_relay_v2_report.json").display()
            );

            // If comparison requested, load and analyze second dataset
            if let (Some(compare_dir), Some(compare_shared_dir)) = (compare_with, compare_shared) {
                log::info!(
                    "Loading comparison data from {}...",
                    compare_shared_dir.display()
                );

                let compare_agents = load_agent_registry(&compare_shared_dir)?;
                let compare_transactions = load_transactions(&compare_shared_dir)?;

                // For comparison, try daemon_logs/ first, then shadow.data/hosts/
                let compare_log_dir = {
                    let daemon_logs = compare_dir.join("daemon_logs");
                    if daemon_logs.exists() {
                        daemon_logs
                    } else {
                        compare_dir.join("hosts")
                    }
                };
                let compare_log_data = analysis::parse_all_logs(&compare_log_dir, &compare_agents)?;

                let compare_report = analysis::analyze_tx_relay_v2(
                    &compare_transactions,
                    &compare_log_data,
                    &compare_agents,
                );

                // Print comparison
                println!("\n");
                let comparison = analysis::tx_relay::compare_runs(&v2_report, &compare_report);
                for line in &comparison {
                    println!("{}", line);
                }

                // Save comparison report
                let compare_json = serde_json::to_string_pretty(&compare_report)?;
                fs::write(
                    cli.output.join("tx_relay_v2_comparison_report.json"),
                    &compare_json,
                )?;

                // Save comparison summary
                let comparison_text = comparison.join("\n");
                fs::write(cli.output.join("tx_relay_comparison.txt"), &comparison_text)?;
                log::info!(
                    "Comparison written to {}",
                    cli.output.join("tx_relay_comparison.txt").display()
                );
            }
        }
        Commands::Dandelion {
            detailed,
            short_stems,
        } => {
            log::info!("Analyzing Dandelion++ stem paths...");

            let dandelion_report = analysis::analyze_dandelion(&transactions, &log_data, &agents);

            // Print report
            print_dandelion_report(&dandelion_report, detailed, short_stems);

            // Save JSON report
            let json = serde_json::to_string_pretty(&dandelion_report)?;
            fs::write(cli.output.join("dandelion_report.json"), &json)?;
            log::info!(
                "Dandelion report written to {}",
                cli.output.join("dandelion_report.json").display()
            );
        }
        Commands::NetworkGraph {
            dot,
            expected_outbound,
        } => {
            log::info!("Analyzing network P2P topology...");

            let expected_outbound = expected_outbound
                .or_else(|| {
                    resolved_run_dir
                        .as_deref()
                        .and_then(|d| run_out_peers(&d.join("input_config.yaml")))
                })
                .unwrap_or(DEFAULT_OUT_PEERS);
            let graph_report =
                analysis::analyze_network_graph(&log_data, &agents, None, expected_outbound);

            // Print report
            print_network_graph_report(&graph_report);

            // Save JSON report
            let json = serde_json::to_string_pretty(&graph_report)?;
            fs::write(cli.output.join("network_graph_report.json"), &json)?;
            log::info!(
                "Network graph report written to {}",
                cli.output.join("network_graph_report.json").display()
            );

            // Export DOT if requested
            if dot {
                let dot_content =
                    analysis::network_graph::generate_dot(&graph_report.final_state, &agents);
                fs::write(cli.output.join("network_graph.dot"), &dot_content)?;
                log::info!(
                    "GraphViz DOT file written to {}",
                    cli.output.join("network_graph.dot").display()
                );
                println!("\nTo visualize: dot -Tpng network_graph.dot -o network_graph.png");
            }
        }
        Commands::UpgradeAnalysis {
            window_size,
            manifest,
            pre_upgrade_end,
            post_upgrade_start,
        } => {
            log::info!(
                "Analyzing upgrade impact with {}s time windows...",
                window_size
            );

            let config = analysis::upgrade_analysis::UpgradeAnalysisConfig {
                window_size_sec: window_size as f64,
                manifest_path: manifest.map(|p| p.to_string_lossy().to_string()),
                pre_upgrade_end,
                post_upgrade_start,
            };

            let upgrade_report = analysis::analyze_upgrade_impact(
                &transactions,
                &log_data,
                &agents,
                &blocks,
                &config,
                &data_dir.to_string_lossy(),
            )?;

            // Generate text report
            let text_report = format_upgrade_report(&upgrade_report);
            print!("{}", text_report);

            // Save text report
            let txt_path = cli.output.join("upgrade_analysis_report.txt");
            fs::write(&txt_path, &text_report)?;
            log::info!(
                "Upgrade analysis text report written to {}",
                txt_path.display()
            );

            // Save JSON report
            let json = serde_json::to_string_pretty(&upgrade_report)?;
            fs::write(cli.output.join("upgrade_analysis.json"), &json)?;
            log::info!(
                "Upgrade analysis written to {}",
                cli.output.join("upgrade_analysis.json").display()
            );
        }

        Commands::Bandwidth {
            per_node,
            by_category,
            time_series,
            top,
        } => {
            log::info!("Analyzing bandwidth usage...");

            // Analyze bandwidth
            let mut report = analysis::analyze_bandwidth(&log_data, 10);

            // Calculate time series if requested
            if let Some(window_size) = time_series {
                report.bandwidth_over_time =
                    analysis::bandwidth_time_series(&log_data, window_size as f64);
            }

            // Print report
            print_bandwidth_report(&report, per_node, by_category, top);

            // Save JSON report
            let json = serde_json::to_string_pretty(&report)?;
            fs::write(cli.output.join("bandwidth_report.json"), &json)?;
            log::info!(
                "Bandwidth report written to {}",
                cli.output.join("bandwidth_report.json").display()
            );
        }
    }

    Ok(())
}

/// Print TX relay v2 report to stdout
fn print_v2_report(report: &analysis::types::TxRelayV2Report) {
    println!("\n================================================================================");
    println!("                      TX RELAY V2 PROTOCOL ANALYSIS");
    println!("================================================================================\n");

    println!("Protocol Usage:");
    println!(
        "  V1 broadcasts (NOTIFY_NEW_TRANSACTIONS): {}",
        report.protocol_usage.v1_tx_broadcasts
    );
    println!(
        "  V2 hash announcements (NOTIFY_TX_POOL_HASH): {}",
        report.protocol_usage.v2_hash_announcements
    );
    println!(
        "  V2 requests (NOTIFY_REQUEST_TX_POOL_TXS): {}",
        report.protocol_usage.v2_tx_requests
    );
    println!(
        "  V2 usage ratio: {:.1}%",
        report.protocol_usage.v2_usage_ratio * 100.0
    );
    println!();

    println!("TX Delivery:");
    println!(
        "  Transactions created: {}",
        report.delivery_analysis.total_txs_created
    );
    println!(
        "  Fully propagated: {}",
        report.delivery_analysis.txs_fully_propagated
    );
    println!(
        "  Potentially lost: {}",
        report.delivery_analysis.txs_potentially_lost.len()
    );
    println!(
        "  Average propagation coverage: {:.1}%",
        report.delivery_analysis.average_propagation_coverage * 100.0
    );
    if !report.delivery_analysis.txs_potentially_lost.is_empty() {
        println!("  Lost TX hashes:");
        for (i, tx) in report
            .delivery_analysis
            .txs_potentially_lost
            .iter()
            .take(5)
            .enumerate()
        {
            println!("    {}. {}...", i + 1, &tx[..16.min(tx.len())]);
        }
        if report.delivery_analysis.txs_potentially_lost.len() > 5 {
            println!(
                "    ... and {} more",
                report.delivery_analysis.txs_potentially_lost.len() - 5
            );
        }
    }
    println!();

    println!("Connection Stability:");
    println!("  Total drops: {}", report.connection_stability.total_drops);
    println!(
        "    TX verification failures: {}",
        report.connection_stability.drops_tx_verification
    );
    println!(
        "    Duplicate TX: {}",
        report.connection_stability.drops_duplicate_tx
    );
    println!("    Other: {}", report.connection_stability.drops_other);
    println!(
        "  Avg connection duration: {:.1}s",
        report.connection_stability.average_connection_duration_sec
    );
    println!();

    if report.protocol_usage.v2_tx_requests > 0 {
        println!("V2 Request/Response:");
        println!("  Requests sent: {}", report.request_response.requests_sent);
        println!(
            "  Requests received: {}",
            report.request_response.requests_received
        );
        println!();
    }

    println!("Assessment:");
    println!(
        "  Health score (heuristic; unvalidated weights): {}/100",
        report.assessment.health_score
    );
    println!(
        "  V2 active: {}",
        if report.assessment.v2_active {
            "YES"
        } else {
            "NO"
        }
    );
    println!(
        "  Lost TXs: {}",
        if report.assessment.has_lost_txs {
            "YES"
        } else {
            "NO"
        }
    );
    println!(
        "  Stability issues: {}",
        if report.assessment.has_stability_issues {
            "YES"
        } else {
            "NO"
        }
    );
    println!();
    println!("Findings:");
    for finding in &report.assessment.findings {
        println!("  - {}", finding);
    }
    if !report.assessment.recommendations.is_empty() {
        println!();
        println!("Recommendations:");
        for rec in &report.assessment.recommendations {
            println!("  - {}", rec);
        }
    }
    println!();
}

/// Print Dandelion++ analysis report to stdout
fn print_dandelion_report(
    report: &analysis::types::DandelionReport,
    detailed: bool,
    short_stems: Option<usize>,
) {
    println!("\n================================================================================");
    println!("                    DANDELION++ STEM PATH ANALYSIS");
    println!("================================================================================\n");

    println!("Overview:");
    println!("  Total transactions: {}", report.total_transactions);
    println!("  Paths reconstructed: {}", report.paths_reconstructed);
    println!(
        "  Originator confirmed: {} ({:.1}%)",
        report.originator_confirmed_count,
        if report.paths_reconstructed > 0 {
            (report.originator_confirmed_count as f64 / report.paths_reconstructed as f64) * 100.0
        } else {
            0.0
        }
    );
    println!();

    println!("Stem Length Statistics:");
    println!("  Average: {:.1} hops", report.avg_stem_length);
    println!("  Min: {} hops", report.min_stem_length);
    println!("  Max: {} hops", report.max_stem_length);
    println!("  Distribution:");
    let mut lengths: Vec<_> = report.stem_length_distribution.iter().collect();
    lengths.sort_by_key(|(k, _)| *k);
    for (len, count) in lengths {
        let pct = (*count as f64 / report.paths_reconstructed.max(1) as f64) * 100.0;
        println!("    {} hops: {} ({:.1}%)", len, count, pct);
    }
    println!();

    println!("Timing:");
    println!("  Avg stem duration: {:.1}ms", report.avg_stem_duration_ms);
    println!("  Avg hop delay: {:.1}ms", report.avg_hop_delay_ms);
    println!();

    if !report.frequent_fluff_nodes.is_empty() {
        println!("Frequent Fluff Points (potential privacy concern):");
        for (node, count) in &report.frequent_fluff_nodes {
            let pct = (*count as f64 / report.paths_reconstructed.max(1) as f64) * 100.0;
            println!("  {}: {} times ({:.1}%)", node, count, pct);
        }
        println!();
    }

    println!("Privacy Assessment (heuristic; unvalidated weights):");
    println!(
        "  Score (heuristic): {}/100",
        report.privacy_assessment.privacy_score
    );
    println!(
        "  Effective anonymity (heuristic verdict): {}",
        if report.privacy_assessment.effective_anonymity {
            "YES"
        } else {
            "NO"
        }
    );
    println!(
        "  Trivially deanonymizable: {:.1}%",
        report.privacy_assessment.trivially_deanonymizable_pct
    );
    println!();
    println!("Findings:");
    for finding in &report.privacy_assessment.findings {
        println!("  - {}", finding);
    }
    if !report.privacy_assessment.recommendations.is_empty() {
        println!();
        println!("Recommendations:");
        for rec in &report.privacy_assessment.recommendations {
            println!("  - {}", rec);
        }
    }
    println!();

    // Show detailed paths if requested
    if detailed || short_stems.is_some() {
        println!(
            "================================================================================"
        );
        println!("                         TRANSACTION PATHS");
        println!(
            "================================================================================\n"
        );

        let paths_to_show: Vec<_> = if let Some(max_len) = short_stems {
            report
                .paths
                .iter()
                .filter(|p| p.stem_length <= max_len)
                .collect()
        } else {
            report.paths.iter().collect()
        };

        if paths_to_show.is_empty() {
            println!("  No paths match the filter criteria.");
        } else {
            for path in paths_to_show.iter().take(50) {
                println!("TX: {}...", &path.tx_hash[..16.min(path.tx_hash.len())]);
                println!("  Originator: {}", path.originator);
                println!("  Stem length: {} hops", path.stem_length);
                println!("  Stem duration: {:.1}ms", path.stem_duration_ms);
                println!(
                    "  Fluff node: {}",
                    path.fluff_node.as_deref().unwrap_or("unknown")
                );
                println!("  Fluff recipients: {}", path.fluff_recipients);
                println!("  Path: {}", analysis::dandelion::format_stem_path(path));
                println!();
            }
            if paths_to_show.len() > 50 {
                println!(
                    "  ... and {} more paths (see JSON report for full details)",
                    paths_to_show.len() - 50
                );
            }
        }
    }
}

/// Print network graph analysis report to stdout
fn print_network_graph_report(report: &analysis::NetworkGraphReport) {
    println!("\n================================================================================");
    println!("                    NETWORK P2P TOPOLOGY ANALYSIS");
    println!("================================================================================\n");

    println!("Overview:");
    println!("  Daemon nodes: {}", report.total_daemon_nodes);
    println!(
        "  Unique connections observed: {}",
        report.total_unique_connections
    );
    println!(
        "  Analysis duration: {:.1}s ({:.1}h)",
        report.analysis_duration_sec,
        report.analysis_duration_sec / 3600.0
    );
    if !report.nodes_without_log.is_empty() {
        println!(
            "  No log (not analysed): {}",
            report.nodes_without_log.join(", ")
        );
    }
    println!();

    println!("Final Network State ({}):", report.final_state.time_label);
    println!(
        "  Active connections: {} ({} endpoints)",
        report.final_state.total_connections, report.final_state.active_endpoints
    );
    println!("  Avg outbound: {:.1}", report.final_state.avg_outbound);
    println!("  Avg inbound: {:.1}", report.final_state.avg_inbound);
    if !report.final_state.isolated_nodes.is_empty() {
        println!("  Isolated nodes: {:?}", report.final_state.isolated_nodes);
    }
    println!();

    println!("Degree Distribution (final state):");
    println!(
        "  Outbound: min={}, max={}, mean={:.1}, median={:.1}",
        report.degree_distribution.outbound_stats.min,
        report.degree_distribution.outbound_stats.max,
        report.degree_distribution.outbound_stats.mean,
        report.degree_distribution.outbound_stats.median
    );
    println!(
        "  Inbound:  min={}, max={}, mean={:.1}, median={:.1}",
        report.degree_distribution.inbound_stats.min,
        report.degree_distribution.inbound_stats.max,
        report.degree_distribution.inbound_stats.mean,
        report.degree_distribution.inbound_stats.median
    );
    println!();

    println!("Connection Churn (opens/closes are per endpoint):");
    println!("  Total opens: {}", report.churn_stats.total_opens);
    println!("  Total closes: {}", report.churn_stats.total_closes);
    println!(
        "  Closed connections: {} measured, avg duration {:.1}s, median {:.1}s",
        report.churn_stats.closed_measured,
        report.churn_stats.avg_duration_sec,
        report.churn_stats.median_duration_sec
    );
    println!(
        "  Still open: {} connections, avg age {:.1}s, median {:.1}s",
        report.churn_stats.long_lived_connections,
        report.churn_stats.avg_open_age_sec,
        report.churn_stats.median_open_age_sec
    );
    println!(
        "  Short-lived (<60s, closed): {}",
        report.churn_stats.short_lived_connections
    );
    println!();

    println!(
        "Validation (expected max outbound: {}):",
        report.validation.expected_max_outbound
    );
    println!(
        "  Actual max outbound: {}",
        report.validation.actual_max_outbound
    );
    println!(
        "  Within limits: {}",
        if report.validation.outbound_valid {
            "YES"
        } else {
            "NO"
        }
    );
    if !report.validation.nodes_exceeding_outbound.is_empty() {
        println!(
            "  Nodes exceeding limit: {:?}",
            report.validation.nodes_exceeding_outbound
        );
    }
    println!();

    println!("Findings:");
    for finding in &report.validation.findings {
        println!("  - {}", finding);
    }
    println!();

    // Show snapshots over time
    if report.snapshots.len() > 1 {
        println!("Network Evolution:");
        for snapshot in &report.snapshots {
            println!(
                "  {}: {} connections, {:.1} out / {:.1} in avg",
                snapshot.time_label,
                snapshot.total_connections,
                snapshot.avg_outbound,
                snapshot.avg_inbound
            );
        }
        println!();
    }

    // Show per-node details for top nodes
    println!("Per-Node Degrees (sorted by total):");
    let mut node_degrees: Vec<_> = report.final_state.node_degrees.values().collect();
    node_degrees.sort_by(|a, b| b.total.cmp(&a.total));
    for (i, degree) in node_degrees.iter().take(10).enumerate() {
        println!(
            "  {}. {}: {} out, {} in ({} total)",
            i + 1,
            degree.node_id,
            degree.outbound,
            degree.inbound,
            degree.total
        );
    }
    if node_degrees.len() > 10 {
        println!("  ... and {} more nodes", node_degrees.len() - 10);
    }
    println!();
}

/// Print upgrade analysis report to stdout
fn format_upgrade_report(report: &analysis::types::UpgradeAnalysisReport) -> String {
    use std::fmt::Write;
    let mut out = String::new();

    writeln!(
        out,
        "\n================================================================================"
    )
    .expect("write to String is infallible");
    writeln!(out, "                      UPGRADE IMPACT ANALYSIS")
        .expect("write to String is infallible");
    writeln!(
        out,
        "================================================================================\n"
    )
    .expect("write to String is infallible");

    // Metadata
    writeln!(
        out,
        "Simulation Duration: {:.1}s - {:.1}s ({:.1}s total)",
        report.metadata.simulation_start,
        report.metadata.simulation_end,
        report.metadata.simulation_end - report.metadata.simulation_start
    )
    .expect("write to String is infallible");
    writeln!(
        out,
        "Window Size: {}s ({} windows)",
        report.metadata.window_size_sec as u64, report.metadata.total_windows
    )
    .expect("write to String is infallible");
    writeln!(out).expect("write to String is infallible");

    // Upgrade info
    if let Some(ref upgrade_info) = report.upgrade_info {
        if let (Some(start), Some(end)) = (upgrade_info.upgrade_start, upgrade_info.upgrade_end) {
            writeln!(out, "Upgrade Period: {:.1}s - {:.1}s", start, end)
                .expect("write to String is infallible");
            writeln!(out, "Nodes Upgraded: {}", upgrade_info.node_upgrades.len())
                .expect("write to String is infallible");
            let mut version_line = String::new();
            if let Some(ref pre) = upgrade_info.pre_upgrade_version {
                write!(version_line, "  {} ", pre).expect("write to String is infallible");
            }
            write!(version_line, "->").expect("write to String is infallible");
            if let Some(ref post) = upgrade_info.post_upgrade_version {
                write!(version_line, " {}", post).expect("write to String is infallible");
            }
            writeln!(out, "{}", version_line).expect("write to String is infallible");
        }
    }

    // Period summaries
    if let (Some(ref pre), Some(ref post)) =
        (&report.pre_upgrade_summary, &report.post_upgrade_summary)
    {
        writeln!(out).expect("write to String is infallible");
        writeln!(
            out,
            "Pre-Upgrade Period: {:.1}s - {:.1}s ({} windows)",
            pre.start, pre.end, pre.window_count
        )
        .expect("write to String is infallible");
        writeln!(
            out,
            "Post-Upgrade Period: {:.1}s - {:.1}s ({} windows)",
            post.start, post.end, post.window_count
        )
        .expect("write to String is infallible");
    }
    writeln!(out).expect("write to String is infallible");

    // Metric comparison table
    if !report.changes.is_empty() {
        writeln!(
            out,
            "================================================================================"
        )
        .expect("write to String is infallible");
        writeln!(out, "                         METRIC COMPARISON")
            .expect("write to String is infallible");
        writeln!(
            out,
            "================================================================================\n"
        )
        .expect("write to String is infallible");

        writeln!(
            out,
            "{:<25} | {:>12} | {:>12} | {:>10} | {:>10}",
            "Metric", "Pre-Upgrade", "Post-Upgrade", "Change", "Significant"
        )
        .expect("write to String is infallible");
        writeln!(
            out,
            "{:-<25}-+-{:-^12}-+-{:-^12}-+-{:-^10}-+-{:-^10}",
            "", "", "", "", ""
        )
        .expect("write to String is infallible");

        for change in &report.changes {
            let sig_marker = if change.statistically_significant {
                "YES *"
            } else {
                "NO"
            };

            let (pre_str, post_str, change_str) = if change.metric_name.contains("accuracy")
                || change.metric_name.contains("coverage")
                || change.metric_name.contains("ratio")
                || change.metric_name.starts_with("Spy Acc (")
            {
                (
                    format!("{:.1}%", change.pre_value * 100.0),
                    format!("{:.1}%", change.post_value * 100.0),
                    format!("{:+.1}%", change.percent_change),
                )
            } else if change.metric_name.contains("propagation")
                || change.metric_name.contains("ms")
            {
                (
                    format!("{:.0}ms", change.pre_value),
                    format!("{:.0}ms", change.post_value),
                    format!("{:+.1}%", change.percent_change),
                )
            } else if change.metric_name.contains("gini")
                || change.metric_name.contains("coefficient")
            {
                (
                    format!("{:.3}", change.pre_value),
                    format!("{:.3}", change.post_value),
                    format!("{:+.1}%", change.percent_change),
                )
            } else if change.metric_name.contains("Bandwidth")
                || change.metric_name.contains("bandwidth")
            {
                (
                    analysis::bandwidth::format_bytes(change.pre_value as u64),
                    analysis::bandwidth::format_bytes(change.post_value as u64),
                    format!("{:+.1}%", change.percent_change),
                )
            } else {
                (
                    format!("{:.1}", change.pre_value),
                    format!("{:.1}", change.post_value),
                    format!("{:+.1}%", change.percent_change),
                )
            };

            writeln!(
                out,
                "{:<25} | {:>12} | {:>12} | {:>10} | {:>10}",
                change.metric_name, pre_str, post_str, change_str, sig_marker
            )
            .expect("write to String is infallible");
        }
        writeln!(out).expect("write to String is infallible");
        writeln!(out, "* Statistically significant at p < 0.05")
            .expect("write to String is infallible");
        writeln!(out).expect("write to String is infallible");
    }

    // Synthetic Spy Node Analysis section
    if let (Some(_), Some(_)) = (&report.pre_upgrade_summary, &report.post_upgrade_summary) {
        let spy_changes: Vec<_> = report
            .changes
            .iter()
            .filter(|c| c.metric_name.starts_with("Spy Acc ("))
            .collect();
        if !spy_changes.is_empty() {
            writeln!(
                out,
                "================================================================================"
            )
            .expect("write to String is infallible");
            writeln!(out, "                    SYNTHETIC SPY NODE ANALYSIS")
                .expect("write to String is infallible");
            writeln!(out, "================================================================================\n").expect("write to String is infallible");

            writeln!(
                out,
                "Methodology: For each visibility level, {} random trials select that fraction",
                report.metadata.spy_trials_per_level
            )
            .expect("write to String is infallible");
            writeln!(
                out,
                "of nodes as \"monitored\". The spy infers the originator of each TX from the"
            )
            .expect("write to String is infallible");
            writeln!(
                out,
                "earliest observation at a monitored node (source_ip = inferred sender).\n"
            )
            .expect("write to String is infallible");

            writeln!(
                out,
                "{:<12} | {:>17} | {:>18} | {:>9} | {:>11}",
                "Visibility", "Pre-Upgrade Acc", "Post-Upgrade Acc", "Change", "Significant"
            )
            .expect("write to String is infallible");
            writeln!(
                out,
                "{:-<12}-+-{:-^17}-+-{:-^18}-+-{:-^9}-+-{:-^11}",
                "", "", "", "", ""
            )
            .expect("write to String is infallible");

            for change in &spy_changes {
                let sig_marker = if change.statistically_significant {
                    "YES *"
                } else {
                    "NO"
                };
                // Extract the visibility label from the metric name e.g. "Spy Acc (5% vis)" -> "5%"
                let vis_label = change
                    .metric_name
                    .trim_start_matches("Spy Acc (")
                    .trim_end_matches(" vis)")
                    .to_string();

                writeln!(
                    out,
                    "{:>12} | {:>16.1}% | {:>17.1}% | {:>8.1}% | {:>11}",
                    vis_label,
                    change.pre_value * 100.0,
                    change.post_value * 100.0,
                    change.percent_change,
                    sig_marker
                )
                .expect("write to String is infallible");
            }
            writeln!(out).expect("write to String is infallible");
        }
    }

    // Stem Length by Fluff Gap Threshold section
    if let (Some(_), Some(_)) = (&report.pre_upgrade_summary, &report.post_upgrade_summary) {
        let stem_changes: Vec<_> = report
            .changes
            .iter()
            .filter(|c| c.metric_name.starts_with("Stem Len ("))
            .collect();
        if !stem_changes.is_empty() {
            writeln!(
                out,
                "================================================================================"
            )
            .expect("write to String is infallible");
            writeln!(out, "                  STEM LENGTH BY FLUFF GAP THRESHOLD")
                .expect("write to String is infallible");
            writeln!(out, "================================================================================\n").expect("write to String is infallible");

            writeln!(
                out,
                "Methodology: A fluff broadcast sends to 3+ peers in a tight time cluster."
            )
            .expect("write to String is infallible");
            writeln!(
                out,
                "The gap threshold controls how tight: smaller thresholds only detect very"
            )
            .expect("write to String is infallible");
            writeln!(
                out,
                "fast broadcasts, larger thresholds tolerate more scheduling jitter.\n"
            )
            .expect("write to String is infallible");

            writeln!(
                out,
                "{:<16} | {:>13} | {:>14} | {:>9} | {:>11}",
                "Gap Threshold", "Pre-Upgrade", "Post-Upgrade", "Change", "Significant"
            )
            .expect("write to String is infallible");
            writeln!(
                out,
                "{:-<16}-+-{:-^13}-+-{:-^14}-+-{:-^9}-+-{:-^11}",
                "", "", "", "", ""
            )
            .expect("write to String is infallible");

            for change in &stem_changes {
                let sig_marker = if change.statistically_significant {
                    "YES *"
                } else {
                    "NO"
                };
                // Extract the threshold label from the metric name e.g. "Stem Len (500ms gap)" -> "500ms"
                let threshold_label = change
                    .metric_name
                    .trim_start_matches("Stem Len (")
                    .trim_end_matches(" gap)")
                    .to_string();

                writeln!(
                    out,
                    "{:>16} | {:>13.1} | {:>14.1} | {:>8.1}% | {:>11}",
                    threshold_label,
                    change.pre_value,
                    change.post_value,
                    change.percent_change,
                    sig_marker
                )
                .expect("write to String is infallible");
            }
            writeln!(out).expect("write to String is infallible");
        }
    }

    // Interpretation
    if !report.changes.is_empty() {
        writeln!(
            out,
            "================================================================================"
        )
        .expect("write to String is infallible");
        writeln!(out, "                          INTERPRETATION")
            .expect("write to String is infallible");
        writeln!(
            out,
            "================================================================================\n"
        )
        .expect("write to String is infallible");

        let positive: Vec<_> = report
            .changes
            .iter()
            .filter(|c| c.statistically_significant && !c.interpretation.is_empty())
            .filter(|c| {
                c.interpretation.to_lowercase().contains("improved")
                    || c.interpretation.to_lowercase().contains("increased")
                    || c.interpretation.to_lowercase().contains("better")
            })
            .collect();

        let negative: Vec<_> = report
            .changes
            .iter()
            .filter(|c| c.statistically_significant && !c.interpretation.is_empty())
            .filter(|c| {
                c.interpretation.to_lowercase().contains("degraded")
                    || c.interpretation.to_lowercase().contains("decreased")
                    || c.interpretation.to_lowercase().contains("worse")
                    || c.interpretation.to_lowercase().contains("concern")
            })
            .collect();

        let neutral: Vec<_> = report
            .changes
            .iter()
            .filter(|c| {
                !c.statistically_significant
                    || (!positive.iter().any(|p| p.metric_name == c.metric_name)
                        && !negative.iter().any(|n| n.metric_name == c.metric_name))
            })
            .collect();

        if !positive.is_empty() {
            writeln!(out, "POSITIVE CHANGES:").expect("write to String is infallible");
            for change in &positive {
                writeln!(out, "  - {}: {}", change.metric_name, change.interpretation)
                    .expect("write to String is infallible");
            }
            writeln!(out).expect("write to String is infallible");
        }

        if !negative.is_empty() {
            writeln!(out, "CONCERNS:").expect("write to String is infallible");
            for change in &negative {
                writeln!(out, "  - {}: {}", change.metric_name, change.interpretation)
                    .expect("write to String is infallible");
            }
            writeln!(out).expect("write to String is infallible");
        }

        if !neutral.is_empty() && neutral.len() < 10 {
            writeln!(out, "NEUTRAL/NO CHANGE:").expect("write to String is infallible");
            for change in &neutral {
                if !change.interpretation.is_empty() {
                    writeln!(out, "  - {}: {}", change.metric_name, change.interpretation)
                        .expect("write to String is infallible");
                } else {
                    writeln!(
                        out,
                        "  - {}: No significant change detected",
                        change.metric_name
                    )
                    .expect("write to String is infallible");
                }
            }
            writeln!(out).expect("write to String is infallible");
        }
    }

    // Assessment
    writeln!(
        out,
        "================================================================================"
    )
    .expect("write to String is infallible");
    writeln!(out, "                            ASSESSMENT").expect("write to String is infallible");
    writeln!(
        out,
        "================================================================================\n"
    )
    .expect("write to String is infallible");

    let verdict_str = match report.assessment.verdict {
        analysis::types::UpgradeVerdict::Positive => "POSITIVE - Upgrade improved network behavior",
        analysis::types::UpgradeVerdict::Negative => "NEGATIVE - Upgrade degraded network behavior",
        analysis::types::UpgradeVerdict::Mixed => "MIXED - Upgrade had mixed effects",
        analysis::types::UpgradeVerdict::Neutral => "NEUTRAL - No significant changes detected",
        analysis::types::UpgradeVerdict::Inconclusive => {
            "INCONCLUSIVE - Insufficient data for assessment"
        }
    };
    writeln!(out, "Verdict: {}", verdict_str).expect("write to String is infallible");
    writeln!(out).expect("write to String is infallible");

    if !report.assessment.findings.is_empty() {
        writeln!(out, "Findings:").expect("write to String is infallible");
        for line in &report.assessment.findings {
            writeln!(out, "  - {}", line).expect("write to String is infallible");
        }
        writeln!(out).expect("write to String is infallible");
    }

    if !report.assessment.concerns.is_empty() {
        writeln!(out, "Concerns:").expect("write to String is infallible");
        for concern in &report.assessment.concerns {
            writeln!(out, "  - {}", concern).expect("write to String is infallible");
        }
        writeln!(out).expect("write to String is infallible");
    }

    if !report.assessment.recommendations.is_empty() {
        writeln!(out, "Recommendations:").expect("write to String is infallible");
        for rec in &report.assessment.recommendations {
            writeln!(out, "  - {}", rec).expect("write to String is infallible");
        }
        writeln!(out).expect("write to String is infallible");
    }

    // Time series summary
    if !report.time_series.is_empty() {
        writeln!(
            out,
            "================================================================================"
        )
        .expect("write to String is infallible");
        writeln!(out, "                       TIME SERIES SUMMARY")
            .expect("write to String is infallible");
        writeln!(
            out,
            "================================================================================\n"
        )
        .expect("write to String is infallible");

        writeln!(
            out,
            "{:<20} | {:>8} | {:>12} | {:>12} | {:>10} | {:>10}",
            "Window", "TXs", "Spy 20%", "Avg Prop", "Stem Len", "Peer Cnt"
        )
        .expect("write to String is infallible");
        writeln!(
            out,
            "{:-<20}-+-{:-^8}-+-{:-^12}-+-{:-^12}-+-{:-^10}-+-{:-^10}",
            "", "", "", "", "", ""
        )
        .expect("write to String is infallible");

        for window in &report.time_series {
            let label = window.window.label.as_deref().unwrap_or("");
            let label_display = format!(
                "{:.0}s-{:.0}s {}",
                window.window.start,
                window.window.end,
                if !label.is_empty() {
                    format!("({})", label)
                } else {
                    String::new()
                }
            );

            // Show 20% visibility level (index 2) as representative
            let spy_str = window
                .spy_accuracy_by_visibility
                .as_ref()
                .and_then(|v| v.get(2))
                .map(|v| format!("{:.1}%", v * 100.0))
                .unwrap_or_else(|| "-".to_string());
            let prop_str = window
                .avg_propagation_ms
                .map(|v| format!("{:.0}ms", v))
                .unwrap_or_else(|| "-".to_string());
            let stem_str = window
                .avg_stem_length
                .map(|v| format!("{:.1}", v))
                .unwrap_or_else(|| "-".to_string());
            let peer_str = window
                .avg_peer_count
                .map(|v| format!("{:.1}", v))
                .unwrap_or_else(|| "-".to_string());

            writeln!(
                out,
                "{:<20} | {:>8} | {:>12} | {:>12} | {:>10} | {:>10}",
                &label_display[..label_display.len().min(20)],
                window.tx_count,
                spy_str,
                prop_str,
                stem_str,
                peer_str
            )
            .expect("write to String is infallible");
        }
        writeln!(out).expect("write to String is infallible");
    }

    writeln!(out, "(See upgrade_analysis.json for full time-series data)")
        .expect("write to String is infallible");
    writeln!(out).expect("write to String is infallible");

    out
}

/// Print bandwidth analysis report to stdout
fn print_bandwidth_report(
    report: &analysis::types::BandwidthReport,
    show_per_node: bool,
    show_by_category: bool,
    top_n: usize,
) {
    println!("\n================================================================================");
    println!("                      BANDWIDTH ANALYSIS");
    println!("================================================================================\n");

    // Network totals
    println!("Network Totals:");
    println!(
        "  Total Data:     {} ({} sent, {} received)",
        analysis::format_bytes(report.total_bytes),
        analysis::format_bytes(report.total_bytes_sent),
        analysis::format_bytes(report.total_bytes_received)
    );
    println!("  Total Messages: {}", report.total_messages);
    println!("  Nodes:          {}", report.per_node_stats.len());
    println!();

    // Per-node summary
    println!("Per-Node Statistics:");
    println!(
        "  Average:  {}/node",
        analysis::format_bytes(report.avg_bytes_per_node as u64)
    );
    println!(
        "  Median:   {}/node",
        analysis::format_bytes(report.median_bytes_per_node as u64)
    );
    println!(
        "  Max:      {} ({})",
        analysis::format_bytes(report.max_bytes_node.1),
        report.max_bytes_node.0
    );
    println!(
        "  Min:      {} ({})",
        analysis::format_bytes(report.min_bytes_node.1),
        report.min_bytes_node.0
    );
    println!();

    // By category table
    if show_by_category && !report.bytes_by_category.is_empty() {
        println!("Bandwidth by Message Type:");
        println!(
            "{:<20} | {:>12} | {:>12} | {:>12} | {:>10}",
            "Category", "Sent", "Received", "Total", "Messages"
        );
        println!(
            "{:-<20}-+-{:-^12}-+-{:-^12}-+-{:-^12}-+-{:-^10}",
            "", "", "", "", ""
        );

        // Sort categories by total bytes
        let mut categories: Vec<_> = report.bytes_by_category.values().collect();
        categories.sort_by(|a, b| {
            let a_total = a.bytes_sent + a.bytes_received;
            let b_total = b.bytes_sent + b.bytes_received;
            b_total.cmp(&a_total)
        });

        for cat in categories {
            let total = cat.bytes_sent + cat.bytes_received;
            println!(
                "{:<20} | {:>12} | {:>12} | {:>12} | {:>10}",
                cat.category_name,
                analysis::format_bytes(cat.bytes_sent),
                analysis::format_bytes(cat.bytes_received),
                analysis::format_bytes(total),
                cat.message_count
            );
        }
        println!();
    }

    // Top nodes table
    let nodes_to_show = top_n.min(report.per_node_stats.len());
    if nodes_to_show > 0 {
        println!("Top {} Nodes by Bandwidth:", nodes_to_show);
        println!(
            "{:>4} | {:<15} | {:>12} | {:>12} | {:>12} | {:>10}",
            "Rank", "Node", "Total", "Sent", "Received", "Messages"
        );
        println!(
            "{:-^4}-+-{:-^15}-+-{:-^12}-+-{:-^12}-+-{:-^12}-+-{:-^10}",
            "", "", "", "", "", ""
        );

        for (i, stats) in report.per_node_stats.iter().take(nodes_to_show).enumerate() {
            let total_msgs = stats.message_count_sent + stats.message_count_received;
            println!(
                "{:>4} | {:<15} | {:>12} | {:>12} | {:>12} | {:>10}",
                i + 1,
                &stats.node_id[..stats.node_id.len().min(15)],
                analysis::format_bytes(stats.total_bytes),
                analysis::format_bytes(stats.total_bytes_sent),
                analysis::format_bytes(stats.total_bytes_received),
                total_msgs
            );
        }
        println!();
    }

    // Per-node detailed breakdown
    if show_per_node && !report.per_node_stats.is_empty() {
        println!("All Nodes:");
        println!(
            "{:<20} | {:>12} | {:>12} | {:>12}",
            "Node", "Total", "Sent", "Received"
        );
        println!("{:-<20}-+-{:-^12}-+-{:-^12}-+-{:-^12}", "", "", "", "");

        for stats in &report.per_node_stats {
            println!(
                "{:<20} | {:>12} | {:>12} | {:>12}",
                &stats.node_id[..stats.node_id.len().min(20)],
                analysis::format_bytes(stats.total_bytes),
                analysis::format_bytes(stats.total_bytes_sent),
                analysis::format_bytes(stats.total_bytes_received)
            );
        }
        println!();
    }

    // Time series (if available)
    if !report.bandwidth_over_time.is_empty() {
        println!("Bandwidth Over Time:");
        println!(
            "{:<15} | {:>12} | {:>12} | {:>10}",
            "Time Range", "Sent", "Received", "Messages"
        );
        println!("{:-<15}-+-{:-^12}-+-{:-^12}-+-{:-^10}", "", "", "", "");

        for window in &report.bandwidth_over_time {
            let time_range = format!(
                "{:.0}s-{:.0}s",
                window.start - 946684800.0,
                window.end - 946684800.0
            );
            println!(
                "{:<15} | {:>12} | {:>12} | {:>10}",
                time_range,
                analysis::format_bytes(window.bytes_sent),
                analysis::format_bytes(window.bytes_received),
                window.message_count
            );
        }
        println!();
    }

    println!("(See bandwidth_report.json for full data)");
    println!();
}

fn run_full_analysis(
    output_dir: &PathBuf,
    data_dir: &PathBuf,
    transactions: &[Transaction],
    blocks: &[BlockInfo],
    log_data: &std::collections::HashMap<String, analysis::types::NodeLogData>,
    agents: &[AnalysisAgentInfo],
    run_spy: bool,
    run_propagation: bool,
    run_resilience: bool,
) -> Result<()> {
    log::info!("Running full analysis...");

    let spy_report = if run_spy {
        log::info!("Analyzing spy node vulnerability...");
        Some(analysis::analyze_spy_vulnerability(
            transactions,
            log_data,
            agents,
        ))
    } else {
        None
    };

    let prop_report = if run_propagation {
        log::info!("Analyzing propagation timing...");
        Some(analysis::analyze_propagation(
            transactions,
            blocks,
            log_data,
            nodes_with_logs(agents, log_data),
        ))
    } else {
        None
    };

    let resilience_report = if run_resilience {
        log::info!("Analyzing network resilience...");
        Some(analysis::analyze_resilience(log_data, agents))
    } else {
        None
    };

    let report = FullAnalysisReport {
        metadata: create_metadata(data_dir, agents, transactions, blocks),
        spy_node_analysis: spy_report,
        propagation_analysis: prop_report,
        resilience_analysis: resilience_report,
    };

    // Generate reports
    analysis::generate_json_report(&report, &output_dir.join("full_report.json"))?;
    analysis::generate_text_report(&report, &output_dir.join("report.txt"))?;

    // Print summary
    analysis::report::print_summary(&report);

    log::info!(
        "Analysis complete. Reports written to {}",
        output_dir.display()
    );

    Ok(())
}

/// The run directory to resolve `--shared-dir` / `--log-dir` defaults from.
/// An explicit `--run-dir` wins. Otherwise an explicit `--data-dir` names its
/// run: its parent, when that is a run directory (has `shadow_output/` or
/// `transaction_registry/`). A `--data-dir` outside any run is refused unless
/// `$MONEROSIM_RUN_DIR` is set, rather than silently analysing the newest run.
/// With neither flag, `None`: the run-dir contract (env, then newest) applies.
fn run_dir_for(
    run_dir: Option<&Path>,
    data_dir: Option<&Path>,
    env_run_dir_set: bool,
) -> std::result::Result<Option<PathBuf>, String> {
    if let Some(r) = run_dir {
        return Ok(Some(r.to_path_buf()));
    }
    let Some(data_dir) = data_dir else {
        return Ok(None);
    };
    let parent = match data_dir.parent() {
        Some(p) if !p.as_os_str().is_empty() => p.to_path_buf(),
        _ => PathBuf::from("."),
    };
    if parent.join("shadow_output").is_dir() || parent.join("transaction_registry").is_dir() {
        return Ok(Some(parent));
    }
    if env_run_dir_set {
        return Ok(None);
    }
    Err(format!(
        "--data-dir {} is not inside a run directory (its parent {} has neither shadow_output/ \
         nor transaction_registry/), so the run to analyse is ambiguous: pass --run-dir <run>",
        data_dir.display(),
        parent.display()
    ))
}

/// monerod's default outbound connection count (P2P_DEFAULT_CONNECTIONS_COUNT).
const DEFAULT_OUT_PEERS: usize = 12;

/// `out-peers` the run's archived config sets for every daemon
/// (`general.daemon_defaults`), if any. Per-agent overrides are not looked at.
fn run_out_peers(config: &Path) -> Option<usize> {
    let text = fs::read_to_string(config).ok()?;
    let yaml: serde_yaml::Value = serde_yaml::from_str(&text).ok()?;
    let defaults = yaml.get("general")?.get("daemon_defaults")?;
    ["out-peers", "out_peers"]
        .iter()
        .find_map(|k| defaults.get(*k))
        .and_then(|v| v.as_u64())
        .map(|v| v as usize)
}

/// Number of daemon nodes whose log was parsed. Propagation coverage is
/// measured against these: a node without a parsed log (cuprated, an
/// unarchived log) cannot contribute an observation.
fn nodes_with_logs(
    agents: &[AnalysisAgentInfo],
    log_data: &std::collections::HashMap<String, NodeLogData>,
) -> usize {
    agents
        .iter()
        .filter(|a| log_data.contains_key(&a.id))
        .count()
}

/// Highest block height any daemon logged as added ("HEIGHT N, difficulty"),
/// if any log shows one.
fn chain_height(log_data: &std::collections::HashMap<String, NodeLogData>) -> Option<u64> {
    log_data
        .values()
        .flat_map(|d| d.block_observations.iter())
        .filter(|o| o.is_local)
        .map(|o| o.height)
        .max()
}

fn create_metadata(
    data_dir: &PathBuf,
    agents: &[AnalysisAgentInfo],
    transactions: &[Transaction],
    blocks: &[BlockInfo],
) -> AnalysisMetadata {
    AnalysisMetadata {
        analysis_timestamp: chrono::Utc::now().to_rfc3339(),
        simulation_data_dir: data_dir.display().to_string(),
        total_nodes: agents.len(),
        total_transactions: transactions.len(),
        total_blocks: blocks.len(),
    }
}

/// One registry entry -> `AnalysisAgentInfo`. A daemon is what makes an agent
/// a network node: the registry's `daemon` flag, else the presence of a
/// `daemon_rpc_port`/`rpc_port`, else (legacy registries that record neither)
/// assumed. Miners are the registry's `is_miner` attribute (a string or a
/// bool); only a registry with no attributes at all falls back to the script
/// name, never matching `miner_distributor`.
fn agent_from_registry(id: &str, value: &serde_json::Value) -> AnalysisAgentInfo {
    let text = |key: &str| value.get(key).and_then(|v| v.as_str());
    let port = value
        .get("daemon_rpc_port")
        .or_else(|| value.get("rpc_port"))
        .and_then(|v| v.as_u64());
    let script_type = text("user_script")
        .or_else(|| text("script_type"))
        .unwrap_or("")
        .to_string();
    let has_daemon = value
        .get("daemon")
        .and_then(|v| v.as_bool())
        .unwrap_or_else(|| port.is_some() || value.get("daemon").is_none());
    let is_miner = match value.get("attributes").and_then(|a| a.get("is_miner")) {
        Some(serde_json::Value::Bool(b)) => *b,
        Some(v) => v.as_str() == Some("true"),
        None => script_type.contains("miner") && !script_type.contains("distributor"),
    };
    AnalysisAgentInfo {
        id: id.to_string(),
        ip_addr: text("ip_addr").unwrap_or("").to_string(),
        rpc_port: port.unwrap_or(18081) as u16,
        script_type,
        wallet_address: text("wallet_address").map(|s| s.to_string()),
        has_daemon,
        is_miner,
    }
}

fn load_agent_registry(shared_dir: &PathBuf) -> Result<Vec<AnalysisAgentInfo>> {
    let path = shared_dir.join("agent_registry.json");
    let content = fs::read_to_string(&path)
        .with_context(|| format!("Failed to read agent registry from {}", path.display()))?;

    // Parse as generic JSON first to detect format
    let json: serde_json::Value =
        serde_json::from_str(&content).context("Failed to parse agent registry JSON")?;

    // Format with an "agents" array, else a map of agent_id -> agent_info
    if let Some(agents_array) = json.get("agents").and_then(|v| v.as_array()) {
        Ok(agents_array
            .iter()
            .map(|v| agent_from_registry(v.get("id").and_then(|v| v.as_str()).unwrap_or(""), v))
            .collect())
    } else if let Some(obj) = json.as_object() {
        Ok(obj
            .iter()
            .map(|(id, v)| agent_from_registry(id, v))
            .collect())
    } else {
        Ok(Vec::new())
    }
}

/// Sort key `(timestamp, writer_id, seq)` for per-writer JSONL records, so
/// this loader and Python's `agents/shared_records.load_records` agree on
/// global order (see the per-writer JSONL transaction log design doc).
fn transaction_sort_key(value: &serde_json::Value) -> (f64, String, u64) {
    (
        value
            .get("timestamp")
            .and_then(|v| v.as_f64())
            .unwrap_or(0.0),
        value
            .get("writer_id")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string(),
        value.get("seq").and_then(|v| v.as_u64()).unwrap_or(0),
    )
}

/// Read every `*.jsonl` file in `dir` in sorted filename order, yielding one
/// `serde_json::Value` per complete line. A final line with no trailing
/// newline is an in-flight write and is skipped; a complete line that fails
/// to parse is skipped and counted, logged once for the whole call.
fn load_jsonl_records(dir: &Path) -> Result<Vec<serde_json::Value>> {
    let mut paths: Vec<PathBuf> = fs::read_dir(dir)
        .with_context(|| format!("Failed to read directory {}", dir.display()))?
        .filter_map(|entry| entry.ok())
        .map(|entry| entry.path())
        .filter(|p| p.extension().and_then(|e| e.to_str()) == Some("jsonl"))
        .collect();
    paths.sort();

    let mut records = Vec::new();
    let mut skipped_lines = 0usize;
    let mut skipped_files: Vec<String> = Vec::new();

    for path in &paths {
        let content = fs::read_to_string(path)
            .with_context(|| format!("Failed to read {}", path.display()))?;
        if content.is_empty() {
            continue;
        }
        // Drop the trailing element from the split: either the empty string
        // after a final "\n" (every real line is complete) or an in-flight
        // last line with no trailing newline yet (a torn write, skipped per
        // the design's torn-line rule).
        let mut lines: Vec<&str> = content.split('\n').collect();
        lines.pop();

        for line in lines {
            if line.is_empty() {
                continue;
            }
            match serde_json::from_str::<serde_json::Value>(line) {
                Ok(v) => records.push(v),
                Err(_) => {
                    skipped_lines += 1;
                    if let Some(name) = path.file_name().and_then(|n| n.to_str()) {
                        if !skipped_files.iter().any(|f| f == name) {
                            skipped_files.push(name.to_string());
                        }
                    }
                }
            }
        }
    }

    if skipped_lines > 0 {
        log::warn!(
            "Skipped {} unparseable line(s) in {}",
            skipped_lines,
            skipped_files.join(", ")
        );
    }

    Ok(records)
}

fn load_transactions(shared_dir: &PathBuf) -> Result<Vec<Transaction>> {
    let records_dir = shared_dir.join("transactions");

    let values: Vec<serde_json::Value> = if records_dir.is_dir() {
        let mut values = load_jsonl_records(&records_dir)?;
        values.sort_by(|a, b| {
            transaction_sort_key(a)
                .partial_cmp(&transaction_sort_key(b))
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        values
    } else {
        let path = shared_dir.join("transactions.json");

        if !path.exists() {
            log::warn!("No transactions.json found at {}", path.display());
            return Ok(Vec::new());
        }

        let content = fs::read_to_string(&path)
            .with_context(|| format!("Failed to read transactions from {}", path.display()))?;

        // Parse as array of generic JSON values first to handle malformed entries
        serde_json::from_str(&content).context("Failed to parse transactions JSON")?
    };

    let mut transactions = Vec::new();
    let mut skipped = 0;

    for value in values {
        // Timed-out-transfer bookkeeping entries (agents/transfer_outcome.py) are not transactions.
        if matches!(
            value.get("status").and_then(|v| v.as_str()),
            Some("unknown") | Some("not_sent")
        ) {
            continue;
        }
        let sender_id = value
            .get("sender_id")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let timestamp = value
            .get("timestamp")
            .and_then(|v| v.as_f64())
            .unwrap_or(0.0);

        if let Some(hashes) = value.get("tx_hashes").and_then(|v| v.as_array()) {
            // Current schema (issues #6/#7): one entry per logical transfer,
            // `tx_hashes` = every on-chain tx (transfer_split parts included),
            // `recipients` = [{id, amount}, ...]. Flatten to one Transaction
            // per on-chain hash: split-part→recipient attribution is not
            // reported by the wallet, so each part carries the joined
            // recipient ids and the transfer's total amount.
            let recipient_id = value
                .get("recipients")
                .and_then(|v| v.as_array())
                .map(|rs| {
                    rs.iter()
                        .filter_map(|r| r.get("id").and_then(|v| v.as_str()))
                        .collect::<Vec<_>>()
                        .join("+")
                })
                .unwrap_or_default();
            let amount = value
                .get("total_amount")
                .and_then(|v| v.as_f64())
                .unwrap_or(0.0);
            let mut any = false;
            for h in hashes.iter().filter_map(|h| h.as_str()) {
                any = true;
                transactions.push(Transaction {
                    tx_hash: h.to_string(),
                    sender_id: sender_id.clone(),
                    recipient_id: recipient_id.clone(),
                    amount,
                    timestamp,
                });
            }
            if !any {
                skipped += 1;
            }
        } else if let Some(tx_hash) = value.get("tx_hash").and_then(|v| v.as_str()) {
            // Legacy schema: one entry per (tx, recipient) pair.
            let recipient_id = value
                .get("recipient_id")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let amount = value.get("amount").and_then(|v| v.as_f64()).unwrap_or(0.0);

            transactions.push(Transaction {
                tx_hash: tx_hash.to_string(),
                sender_id,
                recipient_id,
                amount,
                timestamp,
            });
        } else {
            skipped += 1;
        }
    }

    if skipped > 0 {
        log::warn!("Skipped {} malformed transaction entries", skipped);
    }

    Ok(transactions)
}

/// What a parse cache was built from. Stored at the head of the cache file and
/// compared on load: a cache is used only for the same log directory, the same
/// agents, and log files of the same names, sizes and mtimes (P-4).
#[derive(Debug, PartialEq, serde::Serialize, serde::Deserialize)]
struct CacheKey {
    log_dir: String,
    /// (agent id, ip), sorted
    agents: Vec<(String, String)>,
    /// (path relative to log_dir, size, mtime in ns), sorted; every file one
    /// or two levels down (`monero-<id>/bitmonero.log*`, legacy `<host>/*`)
    files: Vec<(String, u64, i128)>,
}

fn cache_key(log_dir: &Path, agents: &[AnalysisAgentInfo]) -> CacheKey {
    let mut agent_keys: Vec<(String, String)> = agents
        .iter()
        .map(|a| (a.id.clone(), a.ip_addr.clone()))
        .collect();
    agent_keys.sort();
    let mut files = Vec::new();
    for dir in fs::read_dir(log_dir).into_iter().flatten().flatten() {
        let mut entries = vec![dir.path()];
        if dir.path().is_dir() {
            entries = fs::read_dir(dir.path())
                .into_iter()
                .flatten()
                .flatten()
                .map(|e| e.path())
                .collect();
        }
        for path in entries {
            let Ok(meta) = fs::metadata(&path) else { continue };
            if !meta.is_file() {
                continue;
            }
            let mtime_ns = meta
                .modified()
                .ok()
                .and_then(|m| m.duration_since(std::time::UNIX_EPOCH).ok())
                .map_or(0, |d| d.as_nanos() as i128);
            let rel = path.strip_prefix(log_dir).unwrap_or(&path);
            files.push((rel.to_string_lossy().into_owned(), meta.len(), mtime_ns));
        }
    }
    files.sort();
    CacheKey {
        log_dir: fs::canonicalize(log_dir)
            .unwrap_or_else(|_| log_dir.to_path_buf())
            .to_string_lossy()
            .into_owned(),
        agents: agent_keys,
        files,
    }
}

/// Try to load parsed log data from a bincode cache file.
/// Returns None if the cache doesn't exist, was built from other logs (its
/// key differs from `key`), or fails to deserialize.
fn try_load_cache(cache_path: &Path, key: &CacheKey) -> Option<HashMap<String, NodeLogData>> {
    let file = fs::File::open(cache_path).ok()?;
    let decoder = match zstd::Decoder::new(file) {
        Ok(d) => d,
        Err(e) => {
            log::warn!("Cache decompression failed: {}", e);
            return None;
        }
    };
    let mut reader = std::io::BufReader::new(decoder);
    match bincode::deserialize_from::<_, CacheKey>(&mut reader) {
        Ok(stored) if &stored == key => {}
        Ok(_) => {
            log::info!(
                "Cache {} was built from other logs, ignoring it",
                cache_path.display()
            );
            return None;
        }
        Err(e) => {
            log::warn!("Cache key unreadable (schema change?): {}", e);
            return None;
        }
    }
    match bincode::deserialize_from(reader) {
        Ok(data) => Some(data),
        Err(e) => {
            log::warn!("Cache deserialization failed (schema change?): {}", e);
            None
        }
    }
}

/// Save parsed log data to a zstd-compressed bincode cache file (atomic write via tmp+rename).
/// Uses streaming compression to avoid materializing the full uncompressed buffer in memory.
fn save_cache(
    cache_path: &Path,
    key: &CacheKey,
    data: &HashMap<String, NodeLogData>,
) -> Result<()> {
    let tmp_path = cache_path.with_extension("bincode.tmp");
    let file = fs::File::create(&tmp_path)
        .with_context(|| format!("Failed to create cache tmp file: {}", tmp_path.display()))?;
    // zstd level 3 is a good balance of speed and compression
    let mut encoder = zstd::Encoder::new(file, 3).context("Failed to create zstd encoder")?;
    bincode::serialize_into(&mut encoder, key).context("Failed to serialize the cache key")?;
    bincode::serialize_into(&mut encoder, data)
        .context("Failed to serialize log data to bincode+zstd")?;
    encoder
        .finish()
        .context("Failed to finish zstd compression")?;
    let compressed_size = fs::metadata(&tmp_path).map(|m| m.len()).unwrap_or(0);
    fs::rename(&tmp_path, cache_path)
        .with_context(|| format!("Failed to rename cache file to {}", cache_path.display()))?;
    log::info!(
        "Wrote cache: {} ({:.1} MB)",
        cache_path.display(),
        compressed_size as f64 / 1_048_576.0
    );
    Ok(())
}

fn load_blocks(shared_dir: &PathBuf) -> Result<Vec<BlockInfo>> {
    let path = shared_dir.join("blocks_with_transactions.json");

    if !path.exists() {
        log::warn!(
            "No blocks_with_transactions.json found at {}",
            path.display()
        );
        return Ok(Vec::new());
    }

    let content = fs::read_to_string(&path)
        .with_context(|| format!("Failed to read blocks from {}", path.display()))?;

    let blocks: Vec<BlockInfo> =
        serde_json::from_str(&content).context("Failed to parse blocks JSON")?;

    Ok(blocks)
}

#[cfg(test)]
mod load_transactions_tests {
    use super::*;
    use std::fs;

    fn write_file(path: &Path, contents: &str) {
        fs::write(path, contents).unwrap();
    }

    #[test]
    fn load_transactions_reads_per_writer_jsonl_in_order() {
        let dir = tempfile::tempdir().unwrap();
        let shared_dir = dir.path().to_path_buf();
        let tx_dir = shared_dir.join("transactions");
        fs::create_dir_all(&tx_dir).unwrap();

        // a.jsonl: two complete records, the second with two tx_hashes.
        let a = concat!(
            r#"{"tx_hashes":["h1"],"sender_id":"s1","recipients":[{"id":"r1"}],"total_amount":1.0,"timestamp":2.0,"writer_id":"a","seq":1}"#,
            "\n",
            r#"{"tx_hashes":["h2","h3"],"sender_id":"s1","recipients":[{"id":"r1"}],"total_amount":2.0,"timestamp":3.0,"writer_id":"a","seq":2}"#,
            "\n",
        );
        write_file(&tx_dir.join("a.jsonl"), a);

        // b.jsonl: one complete record with an earlier timestamp, plus a
        // torn trailing line with no newline yet -- must be skipped.
        let b = concat!(
            r#"{"tx_hashes":["h0"],"sender_id":"s2","recipients":[{"id":"r2"}],"total_amount":5.0,"timestamp":1.0,"writer_id":"b","seq":1}"#,
            "\n",
            r#"{"tx_hashes":["h9"#,
        );
        write_file(&tx_dir.join("b.jsonl"), b);

        let transactions = load_transactions(&shared_dir).unwrap();

        let hashes: Vec<&str> = transactions.iter().map(|t| t.tx_hash.as_str()).collect();
        assert_eq!(hashes, vec!["h0", "h1", "h2", "h3"]);
    }

    /// Timed-out-transfer bookkeeping: `unknown` / `not_sent` entries are not
    /// transactions; a `reconciled` entry is one.
    #[test]
    fn load_transactions_skips_unknown_and_not_sent_entries() {
        let dir = tempfile::tempdir().unwrap();
        let shared_dir = dir.path().to_path_buf();
        let tx_dir = shared_dir.join("transactions");
        fs::create_dir_all(&tx_dir).unwrap();
        let a = concat!(
            r#"{"status":"unknown","tx_hashes":[],"sender_id":"s1","recipients":[{"id":"r1"}],"timestamp":1.0,"writer_id":"a","seq":1}"#,
            "\n",
            r#"{"status":"reconciled","tx_hashes":["h1"],"sender_id":"s1","recipients":[{"id":"r1"}],"total_amount":1.0,"timestamp":2.0,"writer_id":"a","seq":2}"#,
            "\n",
            r#"{"status":"not_sent","tx_hashes":[],"sender_id":"s1","recipients":[{"id":"r2"}],"timestamp":3.0,"writer_id":"a","seq":3}"#,
            "\n",
        );
        write_file(&tx_dir.join("a.jsonl"), a);

        let transactions = load_transactions(&shared_dir).unwrap();

        let hashes: Vec<&str> = transactions.iter().map(|t| t.tx_hash.as_str()).collect();
        assert_eq!(hashes, vec!["h1"]);
    }

    #[test]
    fn load_transactions_legacy_array_fallback_unchanged() {
        let dir = tempfile::tempdir().unwrap();
        let shared_dir = dir.path().to_path_buf();

        let legacy = r#"[
            {"tx_hashes":["h1"],"sender_id":"s1","recipients":[{"id":"r1"}],"total_amount":1.0,"timestamp":2.0},
            {"tx_hash":"h0","sender_id":"s2","recipient_id":"r2","amount":5.0,"timestamp":1.0}
        ]"#;
        write_file(&shared_dir.join("transactions.json"), legacy);

        let transactions = load_transactions(&shared_dir).unwrap();

        let hashes: Vec<&str> = transactions.iter().map(|t| t.tx_hash.as_str()).collect();
        assert_eq!(hashes, vec!["h1", "h0"]);
    }

    /// MEAS-3: only agents that run a daemon are nodes; miners come from the
    /// registry's `is_miner` attribute (the distributor's script name contains
    /// "miner" but it is not one). Real registry entries from the quickstart run.
    #[test]
    fn registry_marks_daemon_nodes_and_miners() {
        let shared =
            Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/A/run/transaction_registry");
        let agents = load_agent_registry(&shared).unwrap();
        let by_id = |id: &str| agents.iter().find(|a| a.id == id).unwrap();

        assert!(by_id("miner-001").has_daemon && by_id("miner-001").is_miner);
        assert!(by_id("user-01").has_daemon && !by_id("user-01").is_miner);
        // a daemon-only host with no user script
        assert!(by_id("relay-001").has_daemon && !by_id("relay-001").is_miner);
        let distributor = by_id("miner-distributor");
        assert!(!distributor.has_daemon && !distributor.is_miner);
        assert_eq!(agents.iter().filter(|a| a.has_daemon).count(), 4);
    }

    #[test]
    fn registry_daemon_port_marks_daemon_when_no_daemon_flag() {
        let v: serde_json::Value = serde_json::from_str(
            r#"{"id":"x","ip_addr":"1.2.3.4","daemon_rpc_port":18081,"user_script":"agents.autonomous_miner"}"#,
        )
        .unwrap();
        let a = agent_from_registry("x", &v);
        assert!(a.has_daemon);
        // no attributes at all: fall back to the script name
        assert!(a.is_miner);
    }

    #[test]
    fn run_out_peers_reads_the_archived_configs_daemon_defaults() {
        let dir = tempfile::tempdir().unwrap();
        let cfg = dir.path().join("input_config.yaml");
        write_file(
            &cfg,
            "general:\n  daemon_defaults:\n    log-level: 1\n    out-peers: 24\n",
        );
        assert_eq!(run_out_peers(&cfg), Some(24));
        write_file(&cfg, "general:\n  daemon_defaults:\n    log-level: 1\n");
        assert_eq!(run_out_peers(&cfg), None);
        assert_eq!(run_out_peers(&dir.path().join("missing.yaml")), None);
    }

    #[test]
    fn run_dir_for_prefers_explicit_then_the_data_dirs_run() {
        let dir = tempfile::tempdir().unwrap();
        let run = dir.path().join("20261218_000000_x");
        fs::create_dir_all(run.join("shadow_output")).unwrap();
        let data = run.join("shadow.data");
        let other = dir.path().join("other");

        // explicit --run-dir wins over the data dir
        assert_eq!(
            run_dir_for(Some(&other), Some(&data), false),
            Ok(Some(other.clone()))
        );
        // data dir inside a run dir: that run (shadow_output/ marker)
        assert_eq!(run_dir_for(None, Some(&data), false), Ok(Some(run.clone())));
        // ... or a transaction_registry/ marker
        let run2 = dir.path().join("20261218_000001_y");
        fs::create_dir_all(run2.join("transaction_registry")).unwrap();
        assert_eq!(
            run_dir_for(None, Some(&run2.join("shadow.data")), false),
            Ok(Some(run2))
        );
        // neither flag: the run-dir contract decides
        assert_eq!(run_dir_for(None, None, false), Ok(None));
    }

    #[test]
    fn run_dir_for_refuses_a_data_dir_outside_any_run() {
        let dir = tempfile::tempdir().unwrap();
        let data = dir.path().join("elsewhere/shadow.data");
        let err = run_dir_for(None, Some(&data), false).unwrap_err();
        assert!(err.contains("--run-dir"), "{err}");
        // an exported $MONEROSIM_RUN_DIR still names the run
        assert_eq!(run_dir_for(None, Some(&data), true), Ok(None));
    }
}

#[cfg(test)]
mod cache_tests {
    use super::*;

    fn agent(id: &str) -> AnalysisAgentInfo {
        AnalysisAgentInfo {
            id: id.to_string(),
            ip_addr: "1.0.0.1".to_string(),
            rpc_port: 18081,
            script_type: String::new(),
            wallet_address: None,
            has_daemon: true,
            is_miner: false,
        }
    }

    fn logs(dir: &Path, text: &str) {
        fs::create_dir_all(dir.join("monero-a")).unwrap();
        fs::write(dir.join("monero-a/bitmonero.log"), text).unwrap();
    }

    fn data() -> HashMap<String, NodeLogData> {
        [("a".to_string(), NodeLogData::new("a".to_string()))].into()
    }

    /// P-4: a cache is used only for the logs it was built from.
    #[test]
    fn a_cache_is_not_served_for_other_logs() {
        let tmp = tempfile::tempdir().unwrap();
        let (run_a, run_b) = (tmp.path().join("a"), tmp.path().join("b"));
        logs(&run_a, "same");
        logs(&run_b, "same");
        let agents = [agent("a")];
        let key_a = cache_key(&run_a, &agents);
        let cache = tmp.path().join("parsed_logs.v3.bincode");
        save_cache(&cache, &key_a, &data()).unwrap();

        // same run, same logs: served
        assert!(try_load_cache(&cache, &cache_key(&run_a, &agents)).is_some());
        // another run with identical file names, sizes and a newer cache: not
        assert!(try_load_cache(&cache, &cache_key(&run_b, &agents)).is_none());
        // the same run after a log changed size: not
        logs(&run_a, "same, but longer");
        assert!(try_load_cache(&cache, &cache_key(&run_a, &agents)).is_none());
        // the same run with another agent set: not
        logs(&run_a, "same");
        assert!(try_load_cache(&cache, &cache_key(&run_a, &[agent("a"), agent("b")])).is_none());
    }
}
