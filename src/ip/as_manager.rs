//! Autonomous System (AS) management.
//!
//! This file handles AS-aware IP allocation for GML-based network topologies,
//! ensuring agents are distributed appropriately across autonomous systems
//! according to the network topology.
//!
//! ## Why AS Numbers Are Remapped
//!
//! The GML topology uses synthetic AS numbers (0 to N-1) remapped from real Internet
//! AS numbers. Real AS numbers (e.g., Google AS 15169, Cloudflare AS 13335) range
//! from small values to 400,000+ with large gaps between them. We remap because:
//!
//! 1. **Shadow requires contiguous node IDs** - The network simulator needs sequential
//!    node IDs for efficient graph traversal and memory management.
//! 2. **Real AS numbers are sparse** - There are huge gaps between AS numbers
//!    (e.g., 3, 4, 12, 16, 24... 397695), making array indexing impractical.
//! 3. **Simplifies region mapping** - We can divide the 0-N range proportionally
//!    across geographic regions without needing external AS-to-country databases.
//!
//! ## IP Allocation Scheme
//!
//! - Each AS gets its own /24 subnet with up to 254 hosts
//! - Subnets are drawn from real RIR (Regional Internet Registry) IP ranges
//!   so that IPs look geographically realistic (e.g., ARIN ranges for North America)
//! - Each region cycles through its allocated first-octets for diversity
//! - Host addresses start at .10 to avoid reserved addresses
//!
//! ## Geographic Distribution
//!
//! Synthetic AS numbers are divided proportionally into 6 regions. The default
//! proportions roughly match real Internet AS distribution:
//!
//! | Region         | Proportion | Example (1200 nodes) |
//! |----------------|------------|----------------------|
//! | North America  | 16.67%     | AS 0-199             |
//! | Europe         | 25.00%     | AS 200-499           |
//! | Asia           | 25.00%     | AS 500-799           |
//! | South America  | 16.67%     | AS 800-999           |
//! | Africa         | 8.33%      | AS 1000-1099         |
//! | Oceania        | 8.33%      | AS 1100-1199         |

use std::collections::HashMap;

/// Region classification for AS numbers (for logging/debugging)
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum AsRegion {
    NorthAmerica,
    Europe,
    Asia,
    SouthAmerica,
    Africa,
    Oceania,
    Unknown,
}

impl AsRegion {
    /// Classify an AS number into a geographic region (simulated)
    pub fn from_as_number(as_num: u32) -> Self {
        match as_num {
            0..=199 => AsRegion::NorthAmerica,
            200..=499 => AsRegion::Europe,
            500..=799 => AsRegion::Asia,
            800..=999 => AsRegion::SouthAmerica,
            1000..=1099 => AsRegion::Africa,
            1100..=1199 => AsRegion::Oceania,
            _ => AsRegion::Unknown,
        }
    }

    pub fn name(&self) -> &'static str {
        match self {
            AsRegion::NorthAmerica => "North America",
            AsRegion::Europe => "Europe",
            AsRegion::Asia => "Asia",
            AsRegion::SouthAmerica => "South America",
            AsRegion::Africa => "Africa",
            AsRegion::Oceania => "Oceania",
            AsRegion::Unknown => "Unknown",
        }
    }

    /// Get the index of this region (0-5) for array indexing
    pub fn index(&self) -> usize {
        match self {
            AsRegion::NorthAmerica => 0,
            AsRegion::Europe => 1,
            AsRegion::Asia => 2,
            AsRegion::SouthAmerica => 3,
            AsRegion::Africa => 4,
            AsRegion::Oceania => 5,
            AsRegion::Unknown => 6,
        }
    }

    /// Get all regions in order (excluding Unknown)
    pub fn all() -> [AsRegion; 6] {
        [
            AsRegion::NorthAmerica,
            AsRegion::Europe,
            AsRegion::Asia,
            AsRegion::SouthAmerica,
            AsRegion::Africa,
            AsRegion::Oceania,
        ]
    }
}

/// Region boundary information: (region, start_node, end_node)
pub type RegionBoundary = (AsRegion, usize, usize);

/// Default proportions for each region (sum to 100.0)
/// These roughly match real Internet AS geographic distribution
pub const DEFAULT_REGION_PROPORTIONS: [(AsRegion, f64); 6] = [
    (AsRegion::NorthAmerica, 16.67),
    (AsRegion::Europe, 25.0),
    (AsRegion::Asia, 25.0),
    (AsRegion::SouthAmerica, 16.67),
    (AsRegion::Africa, 8.33),
    (AsRegion::Oceania, 8.33),
];

// -----------------------------------------------------------------------------
// Per-region first-octet tables for AS-aware /24 allocation.
//
// INVARIANT: these six tables MUST be pairwise DISJOINT (no first octet may
// appear in more than one region) AND must not share any octet with
// `registry::REGISTRY_REGION_OCTETS` (the separate dynamic/fallback IP path).
// If two systems mint the same first octet they can produce the same /24 for
// different agents, silently diverting allocations. The invariant is enforced
// by the `region_octet_tables_are_pairwise_disjoint` test below; keep it green
// when editing any table here or the registry map.
//
// Octets are drawn from real RIR (IANA) allocations so IPs look
// geographically plausible; realism is secondary to the disjointness invariant.
// -----------------------------------------------------------------------------

/// ARIN (North America). Must stay disjoint with the other region tables and
/// `registry::REGISTRY_REGION_OCTETS`.
const NA_OCTETS: [u8; 20] = [
    3, 4, 6, 7, 8, 9, 13, 15, 16, 18, 20, 23, 24, 50, 63, 64, 65, 66, 67, 68,
];
/// RIPE NCC (Europe). Must stay disjoint with the other region tables and
/// `registry::REGISTRY_REGION_OCTETS`.
const EU_OCTETS: [u8; 20] = [
    2, 5, 25, 31, 37, 46, 51, 62, 77, 78, 79, 80, 81, 82, 83, 84, 85, 86, 87, 88,
];
/// APNIC (Asia). Must stay disjoint with the other region tables and
/// `registry::REGISTRY_REGION_OCTETS`. 101/103 live here (not Oceania, which
/// is also APNIC) — Oceania was moved off them to keep the tables disjoint.
const ASIA_OCTETS: [u8; 20] = [
    1, 14, 27, 36, 39, 42, 43, 49, 58, 59, 60, 61, 101, 103, 110, 111, 112, 113, 114, 115,
];
/// LACNIC (South America). Must stay disjoint with the other region tables and
/// `registry::REGISTRY_REGION_OCTETS`.
const SA_OCTETS: [u8; 10] = [177, 179, 181, 186, 187, 189, 190, 191, 200, 201];
/// AFRINIC (Africa). Must stay disjoint with the other region tables and
/// `registry::REGISTRY_REGION_OCTETS`.
const AF_OCTETS: [u8; 6] = [41, 102, 105, 154, 196, 197];
/// APNIC/Oceania. Must stay disjoint with the other region tables and
/// `registry::REGISTRY_REGION_OCTETS`. 101/103 previously overlapped Asia
/// (both are APNIC) and were replaced with 120/123 to keep the tables disjoint.
const OC_OCTETS: [u8; 8] = [120, 123, 121, 122, 139, 144, 202, 203];

/// All six region tables, in region order. The AS >= 1200 fallback cycles
/// through this union so out-of-region ASes still draw from real, routable,
/// non-reserved RIR octets (and stay disjoint from the registry path).
const ALL_REGION_OCTET_TABLES: [&[u8]; 6] = [
    &NA_OCTETS,
    &EU_OCTETS,
    &ASIA_OCTETS,
    &SA_OCTETS,
    &AF_OCTETS,
    &OC_OCTETS,
];

/// True if `octet` is a first octet of any region table (used by the Switch
/// address pool to stay disjoint from the AS-aware tables).
pub(crate) fn is_region_octet(octet: u8) -> bool {
    ALL_REGION_OCTET_TABLES.iter().any(|t| t.contains(&octet))
}

/// First AS number that falls outside the six hardcoded region ranges.
const FALLBACK_AS_START: u32 = 1200;

/// Number of first octets available to the fallback (union of all tables).
fn fallback_octet_count() -> usize {
    ALL_REGION_OCTET_TABLES.iter().map(|t| t.len()).sum()
}

/// The `i`-th first octet of the union of all region tables (`i` must be
/// `< fallback_octet_count()`).
fn fallback_octet(mut i: usize) -> u8 {
    for table in ALL_REGION_OCTET_TABLES {
        if i < table.len() {
            return table[i];
        }
        i -= table.len();
    }
    unreachable!("fallback octet index out of range")
}

/// Calculate region boundaries proportionally for any topology size.
///
/// This function divides the node range 0..total_nodes into 6 geographic
/// regions based on the default proportions. This allows the same distribution
/// logic to work with GML topologies of any size (30, 150, 1200, etc.).
///
/// # Arguments
/// * `total_nodes` - Total number of nodes in the GML topology
///
/// # Returns
/// Array of 6 region boundaries, each containing (region, start_node, end_node),
/// both inclusive and always inside `0..total_nodes`. A topology with fewer than
/// 6 nodes leaves the trailing regions empty, written `start > end`
/// (`(region, total_nodes, total_nodes - 1)`); use [`region_is_empty`].
///
/// # Example
/// ```
/// use monerosim::ip::as_manager::calculate_region_boundaries;
/// let boundaries = calculate_region_boundaries(1200);
/// // boundaries[0] = (NorthAmerica, 0, 199)    // ~16.67% of 1200
/// // boundaries[1] = (Europe, 200, 499)        // ~25% of 1200
/// // etc.
/// ```
pub fn calculate_region_boundaries(total_nodes: usize) -> [RegionBoundary; 6] {
    let mut boundaries: [RegionBoundary; 6] = [
        (AsRegion::NorthAmerica, 0, 0),
        (AsRegion::Europe, 0, 0),
        (AsRegion::Asia, 0, 0),
        (AsRegion::SouthAmerica, 0, 0),
        (AsRegion::Africa, 0, 0),
        (AsRegion::Oceania, 0, 0),
    ];

    if total_nodes == 0 {
        return boundaries;
    }

    // Node count per region. The first five are rounded proportions; the last
    // region takes the remainder.
    let mut counts = [0i64; 6];
    if total_nodes < 6 {
        // Fewer nodes than regions: one node each for the first regions; the
        // rest are empty.
        for c in counts.iter_mut().take(total_nodes) {
            *c = 1;
        }
    } else {
        for (i, (_, proportion)) in DEFAULT_REGION_PROPORTIONS.iter().enumerate().take(5) {
            counts[i] = ((total_nodes as f64) * proportion / 100.0).round() as i64;
        }
        counts[5] = total_nodes as i64 - counts[..5].iter().sum::<i64>();
        // Rounding can leave a region with no node (or a negative remainder):
        // take one from the largest region until every region has a node.
        // Never fires for the 30/60/150/1200/5000-node GMLs.
        while let Some(needy) = counts.iter().position(|&c| c < 1) {
            let donor = (0..6).rev().fold(
                0,
                |best, i| if counts[i] >= counts[best] { i } else { best },
            );
            counts[donor] -= 1;
            counts[needy] += 1;
        }
    }

    // An empty region is (region, total_nodes, total_nodes - 1): start > end.
    let mut start = 0;
    for (i, (region, _)) in DEFAULT_REGION_PROPORTIONS.iter().enumerate() {
        let end = (start + counts[i] as usize).saturating_sub(1);
        boundaries[i] = (*region, start, end);
        start += counts[i] as usize;
    }

    boundaries
}

/// True when the boundary holds no node (`start > end`).
pub fn region_is_empty(boundary: &RegionBoundary) -> bool {
    boundary.1 > boundary.2
}

/// Get the region for a node ID given the total topology size.
/// This is the dynamic version that works with any topology size.
pub fn get_region_for_node(node_id: usize, total_nodes: usize) -> AsRegion {
    let boundaries = calculate_region_boundaries(total_nodes);
    for (region, start, end) in boundaries {
        if node_id >= start && node_id <= end {
            return region;
        }
    }
    AsRegion::Unknown
}

/// Dynamic AS-aware subnet manager for GML topologies.
///
/// Handles any AS number by mapping it to a unique, routable /24 subnet drawn
/// from the region octet tables (AS 0-1199) or their union (AS >= 1200).
#[derive(Debug)]
pub struct AsSubnetManager {
    /// Maps AS number string to next available host number (1-254)
    host_counters: HashMap<String, u8>,
    /// Statistics for logging
    assignments_per_region: HashMap<AsRegion, u32>,
}

impl AsSubnetManager {
    pub fn new() -> Self {
        AsSubnetManager {
            host_counters: HashMap::new(),
            assignments_per_region: HashMap::new(),
        }
    }

    /// Parse AS number string to u32
    fn parse_as_number(as_str: &str) -> Option<u32> {
        as_str.parse::<u32>().ok()
    }

    /// Get the /24 subnet base ("a.b.c") for an AS number in a GML of
    /// `total_nodes` nodes.
    ///
    /// Maps AS numbers to region-appropriate IP ranges (see the `*_OCTETS`
    /// tables above) to simulate a realistic global Internet with diverse IP
    /// addresses. Each region cycles through its RIR-derived first octets.
    ///
    /// - Up to 1,200 nodes: each AS gets its own /24 (legacy layout, hardcoded
    ///   AS 0..1199 region ranges).
    /// - Over 1,200 nodes: each AS gets its own /16 (`a.b.0.0/16`), with the
    ///   region taken from `calculate_region_boundaries(total_nodes)` so it
    ///   matches the region the agent distributor used. `None` when a region
    ///   has more ASes than its table has /16s (first octets x 256; the
    ///   smallest, South America, covers 2,560, i.e. GMLs up to ~15,000 nodes).
    pub fn get_subnet_base(as_number: &str, total_nodes: usize) -> Option<String> {
        if total_nodes <= FALLBACK_AS_START as usize {
            return Self::legacy_subnet_base(as_number);
        }
        let as_num = Self::parse_as_number(as_number)?;
        let as_idx = as_num as usize;
        // AS numbers are synthetic node indices 0..N-1: use the distributor's
        // regions so the address agrees with where the node was placed.
        let boundaries = calculate_region_boundaries(total_nodes);
        let Some(r) = boundaries
            .iter()
            .position(|&(_, start, end)| as_idx >= start && as_idx <= end)
        else {
            // An AS outside 0..N-1: keep the legacy out-of-range mapping.
            return Self::legacy_subnet_base(as_number);
        };
        let table = ALL_REGION_OCTET_TABLES[r];
        let offset = as_idx - boundaries[r].1;
        // One /16 per AS: (first, second) = (table[offset % len], offset / len).
        let second = offset / table.len();
        if second > 255 {
            return None; // region has more ASes than its table has /16s
        }
        Some(format!("{}.{}.0", table[offset % table.len()], second))
    }

    /// The pre-GEN-9 layout (one /24 per AS from the hardcoded 0..1199 region
    /// ranges): still used for every GML of 1,200 nodes or fewer.
    fn legacy_subnet_base(as_number: &str) -> Option<String> {
        let as_num = Self::parse_as_number(as_number)?;
        let region = AsRegion::from_as_number(as_num);

        // Calculate offset within the region for subnet variation
        let region_offset = match region {
            AsRegion::NorthAmerica => as_num,                     // 0-199
            AsRegion::Europe => as_num.saturating_sub(200),       // 0-299
            AsRegion::Asia => as_num.saturating_sub(500),         // 0-299
            AsRegion::SouthAmerica => as_num.saturating_sub(800), // 0-199
            AsRegion::Africa => as_num.saturating_sub(1000),      // 0-99
            AsRegion::Oceania => as_num.saturating_sub(1100),     // 0-99
            AsRegion::Unknown => as_num,
        };

        // Map to region-appropriate IP ranges based on real RIR allocations
        // Each region cycles through multiple first octets for diversity
        let offset = region_offset as usize; // Convert to usize for array indexing
                                             // Cycle the region's first octets; second/third octets extend capacity
                                             // beyond one /24 per region. Tables are the module-level `*_OCTETS`
                                             // consts (kept disjoint across regions — see the invariant note above).
        let subnet = match region {
            AsRegion::NorthAmerica => {
                let first = NA_OCTETS[offset % NA_OCTETS.len()];
                let second = (offset / NA_OCTETS.len()) % 256;
                let third = (offset / (NA_OCTETS.len() * 256)) % 256;
                format!("{}.{}.{}", first, second, third)
            }
            AsRegion::Europe => {
                let first = EU_OCTETS[offset % EU_OCTETS.len()];
                let second = (offset / EU_OCTETS.len()) % 256;
                let third = (offset / (EU_OCTETS.len() * 256)) % 256;
                format!("{}.{}.{}", first, second, third)
            }
            AsRegion::Asia => {
                let first = ASIA_OCTETS[offset % ASIA_OCTETS.len()];
                let second = (offset / ASIA_OCTETS.len()) % 256;
                let third = (offset / (ASIA_OCTETS.len() * 256)) % 256;
                format!("{}.{}.{}", first, second, third)
            }
            AsRegion::SouthAmerica => {
                let first = SA_OCTETS[offset % SA_OCTETS.len()];
                let second = (offset / SA_OCTETS.len()) % 256;
                let third = (offset / (SA_OCTETS.len() * 256)) % 256;
                format!("{}.{}.{}", first, second, third)
            }
            AsRegion::Africa => {
                let first = AF_OCTETS[offset % AF_OCTETS.len()];
                let second = (offset / AF_OCTETS.len()) % 256;
                let third = (offset / (AF_OCTETS.len() * 256)) % 256;
                format!("{}.{}.{}", first, second, third)
            }
            AsRegion::Oceania => {
                let first = OC_OCTETS[offset % OC_OCTETS.len()];
                let second = (offset / OC_OCTETS.len()) % 256;
                let third = (offset / (OC_OCTETS.len() * 256)) % 256;
                format!("{}.{}.{}", first, second, third)
            }
            AsRegion::Unknown => {
                // AS >= 1200 (GMLs larger than the hardcoded region ranges).
                // Cycle the union of every region table so the first octet is
                // always a routable RIR octet — never 127/8, 100.64/10 or any
                // other reserved block — and pin the third octet to >= 1 so
                // these /24s can never collide with the in-region /24s above,
                // whose third octet is 0 for every AS below 1200. Each distinct
                // AS still gets its own /24 (84 * 256 * 255 of them).
                let n = fallback_octet_count();
                let offset = as_num.saturating_sub(FALLBACK_AS_START) as usize;
                let first = fallback_octet(offset % n);
                let second = (offset / n) % 256;
                let third = 1 + (offset / (n * 256)) % 255;
                format!("{}.{}.{}", first, second, third)
            }
        };

        Some(subnet)
    }

    /// Assign an IP address based on AS number.
    ///
    /// Returns a unique IP within the AS's subnet (see [`Self::get_subnet_base`]
    /// for the layout at `total_nodes`).
    /// Host addresses start at 10 to avoid reserved addresses (0, 1 for gateway, etc.)
    pub fn assign_as_aware_ip(&mut self, as_number: &str, total_nodes: usize) -> Option<String> {
        let subnet_base = Self::get_subnet_base(as_number, total_nodes)?;

        // Get or initialize the host counter for this AS (start at 10)
        let counter = self
            .host_counters
            .entry(as_number.to_string())
            .or_insert(10);

        // Check if we've exhausted the subnet (max 254 for last octet).
        // Counter is u8 and increments via saturating_add(1), so 255 is
        // both the maximum value and the exhausted-sentinel.
        if *counter == 255 {
            log::warn!("AS {} subnet exhausted (254 hosts assigned)", as_number);
            return None;
        }

        let ip = format!("{}.{}", subnet_base, counter);
        *counter = counter.saturating_add(1);

        // Track statistics
        if let Some(as_num) = Self::parse_as_number(as_number) {
            let region = if total_nodes > FALLBACK_AS_START as usize {
                get_region_for_node(as_num as usize, total_nodes)
            } else {
                AsRegion::from_as_number(as_num)
            };
            *self.assignments_per_region.entry(region).or_insert(0) += 1;
        }

        Some(ip)
    }

    /// Get the geographic region for an AS number
    pub fn get_region(&self, as_number: &str) -> AsRegion {
        Self::parse_as_number(as_number)
            .map(AsRegion::from_as_number)
            .unwrap_or(AsRegion::Unknown)
    }

    /// Get statistics about IP assignments
    pub fn get_stats(&self) -> String {
        let total: u32 = self.assignments_per_region.values().sum();
        let mut stats = format!("AS Subnet Manager Stats: {} total IPs assigned\n", total);

        for region in [
            AsRegion::NorthAmerica,
            AsRegion::Europe,
            AsRegion::Asia,
            AsRegion::SouthAmerica,
            AsRegion::Africa,
            AsRegion::Oceania,
            AsRegion::Unknown,
        ] {
            if let Some(&count) = self.assignments_per_region.get(&region) {
                if count > 0 {
                    stats.push_str(&format!("  {}: {} IPs\n", region.name(), count));
                }
            }
        }

        stats.push_str(&format!(
            "  Unique ASes used: {}\n",
            self.host_counters.len()
        ));
        stats
    }

    /// Get the number of unique ASes that have been assigned IPs
    pub fn unique_as_count(&self) -> usize {
        self.host_counters.len()
    }
}

impl Default for AsSubnetManager {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_subnet_base_calculation() {
        // AS 0 (North America, offset 0) -> ARIN first octet 3
        assert_eq!(
            AsSubnetManager::get_subnet_base("0", 1200),
            Some("3.0.0".to_string())
        );

        // AS 1 (North America, offset 1) -> ARIN first octet 4
        assert_eq!(
            AsSubnetManager::get_subnet_base("1", 1200),
            Some("4.0.0".to_string())
        );

        // AS 255 (Europe, offset 55) -> RIPE octet 84, second=2
        assert_eq!(
            AsSubnetManager::get_subnet_base("255", 1200),
            Some("84.2.0".to_string())
        );

        // AS 256 (Europe, offset 56) -> RIPE octet 85, second=2
        assert_eq!(
            AsSubnetManager::get_subnet_base("256", 1200),
            Some("85.2.0".to_string())
        );

        // AS 1199 (Oceania, offset 99) -> APNIC/OC octet 122, second=12
        assert_eq!(
            AsSubnetManager::get_subnet_base("1199", 1200),
            Some("122.12.0".to_string())
        );

        // AS 1200 (first fallback AS, offset 0) -> union octet 0 (NA's 3),
        // second 0, third pinned to 1 so it cannot collide with AS 0's 3.0.0.
        assert_eq!(
            AsSubnetManager::get_subnet_base("1200", 1200),
            Some("3.0.1".to_string())
        );

        // AS 1227 used to map to loopback 127.24.0 (the >1200-node GML bug).
        assert_eq!(
            AsSubnetManager::get_subnet_base("1227", 1200),
            Some("62.0.1".to_string())
        );

        // AS 65535 (fallback, offset 64335): union octet 64335%84=75 (AF's 197),
        // second (64335/84)%256=253, third 1+(64335/21504)%255=3
        assert_eq!(
            AsSubnetManager::get_subnet_base("65535", 1200),
            Some("197.253.3".to_string())
        );
    }

    /// Parse "a.b.c" into (a, b, c).
    fn octets(subnet: &str) -> (u8, u8, u8) {
        let v: Vec<u8> = subnet.split('.').map(|o| o.parse().unwrap()).collect();
        assert_eq!(v.len(), 3, "subnet base must be three octets: {}", subnet);
        (v[0], v[1], v[2])
    }

    /// True if the /24 lies in a block Shadow's DNS rejects or that is
    /// otherwise reserved (RFC 1122/1918/3927/5737/6598, multicast, class E).
    fn is_reserved(subnet: &str) -> bool {
        let (a, b, c) = octets(subnet);
        matches!(a, 0 | 10 | 127 | 224..=255)
            || (a == 100 && (64..=127).contains(&b))
            || (a == 169 && b == 254)
            || (a == 172 && (16..=31).contains(&b))
            || (a == 192 && b == 168)
            || (a == 192 && b == 0 && (c == 0 || c == 2))
            || (a == 198 && (b == 18 || b == 19))
            || (a == 198 && b == 51 && c == 100)
            || (a == 203 && b == 0 && c == 113)
    }

    #[test]
    fn subnets_beyond_region_tables_avoid_reserved_ranges() {
        // Regression: GMLs with >1200 nodes number AS 1200..N-1, which used to
        // hit a fallback minting 127.x (loopback) and 100.64/10 (CGNAT) and
        // killing the Shadow run at DNS registration. Every AS the generator
        // can emit for a 10k-node topology must land in a routable /24.
        for as_num in 0..=10_000u32 {
            let subnet = AsSubnetManager::get_subnet_base(&as_num.to_string(), 10_001).unwrap();
            assert!(
                !is_reserved(&subnet),
                "AS {} mapped to reserved /24 {}",
                as_num,
                subnet
            );
        }
    }

    #[test]
    fn subnets_are_distinct_across_large_as_range() {
        // Every distinct AS must get its own /24 (the eclipse attacker fleet
        // relies on /24 diversity), including across the 1199/1200 boundary.
        let mut seen: HashMap<String, u32> = HashMap::new();
        for as_num in 0..=10_000u32 {
            let subnet = AsSubnetManager::get_subnet_base(&as_num.to_string(), 10_001).unwrap();
            if let Some(prev) = seen.insert(subnet.clone(), as_num) {
                panic!("AS {} and AS {} share /24 {}", prev, as_num, subnet);
            }
        }
    }

    #[test]
    fn test_ip_assignment() {
        let mut manager = AsSubnetManager::new();

        // First agent in AS 0 (North America) -> ARIN octet 3
        let ip1 = manager.assign_as_aware_ip("0", 1200).unwrap();
        assert_eq!(ip1, "3.0.0.10");

        // Second agent in AS 0 -> same subnet, next host
        let ip2 = manager.assign_as_aware_ip("0", 1200).unwrap();
        assert_eq!(ip2, "3.0.0.11");

        // First agent in AS 1 (North America) -> ARIN octet 4
        let ip3 = manager.assign_as_aware_ip("1", 1200).unwrap();
        assert_eq!(ip3, "4.0.0.10");

        // First agent in AS 500 (Asia, offset 0) -> APNIC octet 1
        let ip4 = manager.assign_as_aware_ip("500", 1200).unwrap();
        assert_eq!(ip4, "1.0.0.10");
    }

    #[test]
    fn region_octet_tables_are_pairwise_disjoint() {
        // Invariant guard: the six AS-aware region tables must not share a
        // first octet with each other or with the registry dynamic-path map,
        // or the two IP-realism systems can mint the same /24 for different
        // agents (silent collision). See the invariant note above the tables.
        let tables: [(&str, &[u8]); 6] = [
            ("NA", &NA_OCTETS),
            ("EU", &EU_OCTETS),
            ("ASIA", &ASIA_OCTETS),
            ("SA", &SA_OCTETS),
            ("AF", &AF_OCTETS),
            ("OC", &OC_OCTETS),
        ];

        for i in 0..tables.len() {
            for j in (i + 1)..tables.len() {
                for &octet in tables[i].1 {
                    assert!(
                        !tables[j].1.contains(&octet),
                        "octet {} shared between {} and {} region tables",
                        octet,
                        tables[i].0,
                        tables[j].0
                    );
                }
            }
        }

        // Registry dynamic/fallback path octets must avoid every table too.
        let registry = crate::ip::registry::REGISTRY_REGION_OCTETS;
        for (name, table) in tables {
            for &r in &registry {
                assert!(
                    !table.contains(&r),
                    "registry octet {} collides with as_manager {} region table",
                    r,
                    name
                );
            }
        }

        // Registry octets must also be internally distinct so different
        // dynamic-path regions can't share a /24 either.
        for i in 0..registry.len() {
            for j in (i + 1)..registry.len() {
                assert_ne!(
                    registry[i], registry[j],
                    "registry region octets must be distinct"
                );
            }
        }
    }

    // ---- GEN-9: GMLs over 1,200 nodes get one /16 per AS ----

    /// (first, second) octets of an AS's /24 base ("a.b.c").
    fn pair(subnet: &str) -> (u8, u8) {
        let (a, b, _) = octets(subnet);
        (a, b)
    }

    #[test]
    fn large_gml_gives_every_as_its_own_slash16_in_its_region() {
        for n in [1201usize, 3000, 5000, 15_000] {
            let mut seen: HashMap<(u8, u8), u32> = HashMap::new();
            for as_num in 0..n as u32 {
                let subnet = AsSubnetManager::get_subnet_base(&as_num.to_string(), n)
                    .unwrap_or_else(|| panic!("N={n}: AS {as_num} has no subnet"));
                let (a, b) = pair(&subnet);
                if let Some(prev) = seen.insert((a, b), as_num) {
                    panic!("N={n}: AS {prev} and AS {as_num} share /16 {a}.{b}");
                }
                // The IP's first octet is from the region the distributor
                // places this node in.
                let region = get_region_for_node(as_num as usize, n);
                assert!(
                    ALL_REGION_OCTET_TABLES[region.index()].contains(&a),
                    "N={n}: AS {as_num} is in {region:?} but got first octet {a}"
                );
            }
        }
    }

    #[test]
    fn the_review_case_as_0_and_as_1200_no_longer_share_a_slash16() {
        // 3.0.0.0/24 and 3.0.1.0/24 before the fix.
        let a = AsSubnetManager::get_subnet_base("0", 3000).unwrap();
        let b = AsSubnetManager::get_subnet_base("1200", 3000).unwrap();
        assert_ne!(pair(&a), pair(&b), "{a} vs {b}");
    }

    #[test]
    fn a_region_past_its_octet_table_capacity_has_no_subnet_instead_of_sharing() {
        // 20,000 nodes: South America holds 3,333 ASes but its 10 first
        // octets x 256 second octets cover 2,560.
        let n = 20_000;
        let sa_start = calculate_region_boundaries(n)[3].1 as u32;
        assert!(AsSubnetManager::get_subnet_base(&(sa_start + 2559).to_string(), n).is_some());
        assert!(AsSubnetManager::get_subnet_base(&(sa_start + 2560).to_string(), n).is_none());
    }

    #[test]
    fn gmls_of_1200_nodes_or_fewer_keep_the_old_addresses() {
        // The legacy per-AS /24 layout is untouched at or below 1,200 nodes.
        for n in [30usize, 60, 150, 1200] {
            assert_eq!(
                AsSubnetManager::get_subnet_base("17", n),
                Some("66.0.0".to_string()),
                "N={n}"
            );
        }
        assert_eq!(
            AsSubnetManager::get_subnet_base("29", 30),
            Some("18.1.0".to_string())
        );
    }

    // ---- GEN-10: region boundaries on small GMLs ----

    /// Nodes of a boundary, empty when it holds none.
    fn nodes_of(b: &RegionBoundary) -> std::ops::RangeInclusive<usize> {
        b.1..=b.2
    }

    #[test]
    fn boundaries_cover_exactly_the_existing_nodes_for_every_small_size() {
        for n in 1..=30usize {
            let bounds = calculate_region_boundaries(n);
            let mut seen = vec![0u32; n];
            for b in &bounds {
                for node in nodes_of(b) {
                    assert!(node < n, "N={n}: region {:?} claims node {node}", b.0);
                    seen[node] += 1;
                }
            }
            assert!(
                seen.iter().all(|&c| c == 1),
                "N={n}: every node must be in exactly one region: {bounds:?}"
            );
            // Every region is non-empty whenever there are enough nodes.
            if n >= 6 {
                assert!(
                    bounds.iter().all(|b| b.1 <= b.2),
                    "N={n}: empty region: {bounds:?}"
                );
            }
        }
    }

    #[test]
    fn boundaries_for_the_shipped_gml_sizes_are_unchanged() {
        let pins: [(usize, [(usize, usize); 6]); 5] = [
            (
                30,
                [(0, 4), (5, 12), (13, 20), (21, 25), (26, 27), (28, 29)],
            ),
            (
                60,
                [(0, 9), (10, 24), (25, 39), (40, 49), (50, 54), (55, 59)],
            ),
            (
                150,
                [
                    (0, 24),
                    (25, 62),
                    (63, 100),
                    (101, 125),
                    (126, 137),
                    (138, 149),
                ],
            ),
            (
                1200,
                [
                    (0, 199),
                    (200, 499),
                    (500, 799),
                    (800, 999),
                    (1000, 1099),
                    (1100, 1199),
                ],
            ),
            (
                5000,
                [
                    (0, 833),
                    (834, 2083),
                    (2084, 3333),
                    (3334, 4167),
                    (4168, 4584),
                    (4585, 4999),
                ],
            ),
        ];
        for (n, want) in pins {
            let got: Vec<(usize, usize)> = calculate_region_boundaries(n)
                .iter()
                .map(|b| (b.1, b.2))
                .collect();
            assert_eq!(got, want.to_vec(), "N={n}");
        }
    }

    #[test]
    fn test_region_classification() {
        assert_eq!(AsRegion::from_as_number(0), AsRegion::NorthAmerica);
        assert_eq!(AsRegion::from_as_number(199), AsRegion::NorthAmerica);
        assert_eq!(AsRegion::from_as_number(200), AsRegion::Europe);
        assert_eq!(AsRegion::from_as_number(500), AsRegion::Asia);
        assert_eq!(AsRegion::from_as_number(800), AsRegion::SouthAmerica);
        assert_eq!(AsRegion::from_as_number(1000), AsRegion::Africa);
        assert_eq!(AsRegion::from_as_number(1100), AsRegion::Oceania);
        assert_eq!(AsRegion::from_as_number(5000), AsRegion::Unknown);
    }

    #[test]
    fn test_stats() {
        let mut manager = AsSubnetManager::new();

        // Assign IPs across different regions
        manager.assign_as_aware_ip("0", 1200); // North America
        manager.assign_as_aware_ip("50", 1200); // North America
        manager.assign_as_aware_ip("200", 1200); // Europe
        manager.assign_as_aware_ip("500", 1200); // Asia

        assert_eq!(manager.unique_as_count(), 4);

        let stats = manager.get_stats();
        assert!(stats.contains("North America: 2"));
        assert!(stats.contains("Europe: 1"));
        assert!(stats.contains("Asia: 1"));
    }
}
