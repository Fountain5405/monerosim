//! Configuration data model, defaults, and validation.
//!
//! This module is split across several files for separation of concerns:
//!
//! - `types`: top-level configuration data structures (`Config`,
//!   `GeneralConfig`, `Network`, peer/topology/distribution enums,
//!   `DaemonConfig`, `AgentDefinitions`, etc.)
//! - `agent_config`: per-agent configuration (`AgentConfig`, `OptionValue`)
//!   plus its custom `Deserialize` impl and the flat-phase-field parser.
//! - `phases`: `DaemonPhase`, `WalletPhase`, and `MIN_PHASE_GAP_SECONDS`.
//! - `defaults`: serde `default = "..."` value functions.
//! - `validation`: phase-validation logic (`validate_daemon_phases`).
//! - `validate`: the one validation pass after load (`validate_config`).
//! - `errors`: `PhaseValidationError` and `ValidationError`.
//!
//! All previously-public items are re-exported below so callers can keep
//! using `use crate::config::SomeType;` unchanged.

mod agent_config;
mod defaults;
mod errors;
mod phases;
mod types;
mod validate;
mod validation;

pub use agent_config::{AgentConfig, OptionValue};
pub use errors::{PhaseValidationError, ValidationError};
pub use phases::{DaemonPhase, WalletPhase, MIN_PHASE_GAP_SECONDS};
pub use types::{
    AgentDefinitions, Config, DaemonConfig, DaemonSelectionStrategy, DaemonStdout, Distribution,
    DistributionStrategy, EmissionConfig, EmissionHeight, EmissionMode, FallbackSeedsMode,
    GeneralConfig, MiningConfig, MiningMode, Network, PeerMode, PerformanceConfig,
    PrefixSharingConfig, RegionWeights, Topology, TurnoverConfig,
    LARGE_SIM_NATIVE_PREEMPTION_THRESHOLD,
};
pub use validate::validate_config;
pub use validation::validate_daemon_phases;
