//! The Switch network's `bandwidth` and `latency` keys.
//!
//! Shadow's only built-in graph is `1_gbit_switch`: one node, 1 Gbit up and
//! down, with a 1 ms self-loop. With either key set the generator writes that
//! same one-node graph as GML, with the configured values, and gives every
//! host the configured bandwidth.

/// Shadow's only built-in graph, and the only Switch `type`.
pub const SWITCH_TYPE: &str = "1_gbit_switch";

const DEFAULT_BANDWIDTH: (u64, &str) = (1, "Gbit");
/// The built-in switch's self-loop latency (Shadow's ONE_GBIT_SWITCH_GRAPH).
const DEFAULT_LATENCY: (u64, &str) = (1, "ms");

/// A Switch network with a configured bandwidth and/or latency.
#[derive(Debug, Clone, PartialEq)]
pub struct SwitchLink {
    /// Host bandwidth, up and down, in bits per second.
    pub bandwidth_bits: u64,
    /// The same bandwidth in Shadow's unit syntax, e.g. `10 Mbit`.
    pub bandwidth: String,
    /// One-way host-to-host latency in Shadow's unit syntax, e.g. `50 ms`.
    pub latency: String,
}

/// Split `<positive integer><optional space><unit>`; `None` if it isn't that.
fn split_value(s: &str, units: &[&'static str]) -> Option<(u64, &'static str)> {
    let s = s.trim();
    let digits = s.find(|c: char| !c.is_ascii_digit()).unwrap_or(s.len());
    let value: u64 = s[..digits].parse().ok()?;
    let rest = &s[digits..];
    let unit = rest.strip_prefix(' ').unwrap_or(rest);
    let unit = units.iter().find(|u| **u == unit)?;
    (value > 0).then_some((value, *unit))
}

/// Check a Switch network's settings. `Ok(None)` when neither `bandwidth` nor
/// `latency` is set: the built-in graph is used as it is.
pub fn parse_switch_link(
    network_type: &str,
    bandwidth: Option<&str>,
    latency: Option<&str>,
) -> Result<Option<SwitchLink>, String> {
    if network_type != SWITCH_TYPE {
        return Err(format!(
            "network.type '{}' is not supported: the only switch type is '{}' \
             (set network.bandwidth and network.latency to change its speed)",
            network_type, SWITCH_TYPE
        ));
    }
    if bandwidth.is_none() && latency.is_none() {
        return Ok(None);
    }
    let (bw, bw_unit) = match bandwidth {
        None => DEFAULT_BANDWIDTH,
        Some(s) => split_value(s, &["Kbit", "Mbit", "Gbit"]).ok_or_else(|| {
            format!(
                "network.bandwidth '{}' is not valid: use a whole number above 0 and \
                 Kbit, Mbit or Gbit, e.g. '10 Mbit'",
                s
            )
        })?,
    };
    let (lat, lat_unit) = match latency {
        None => DEFAULT_LATENCY,
        Some(s) => split_value(s, &["us", "ms", "s"]).ok_or_else(|| {
            format!(
                "network.latency '{}' is not valid: use a whole number above 0 and \
                 us, ms or s, e.g. '50 ms'",
                s
            )
        })?,
    };
    let scale: u64 = match bw_unit {
        "Kbit" => 1_000,
        "Mbit" => 1_000_000,
        _ => 1_000_000_000,
    };
    let bandwidth_bits = bw.checked_mul(scale).ok_or_else(|| {
        format!(
            "network.bandwidth '{}' is too large",
            bandwidth.unwrap_or_default()
        )
    })?;
    Ok(Some(SwitchLink {
        bandwidth_bits,
        bandwidth: format!("{} {}", bw, bw_unit),
        latency: format!("{} {}", lat, lat_unit),
    }))
}

/// The one-node GML graph for a configured switch: Shadow's built-in
/// `1_gbit_switch` graph with the configured bandwidth and latency.
pub fn switch_gml(link: &SwitchLink) -> String {
    format!(
        "graph [\n  directed 0\n  node [\n    id 0\n    host_bandwidth_down \"{bw}\"\n    \
         host_bandwidth_up \"{bw}\"\n  ]\n  edge [\n    source 0\n    target 0\n    \
         latency \"{lat}\"\n    packet_loss 0.0\n  ]\n]\n",
        bw = link.bandwidth,
        lat = link.latency
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn link(bw: Option<&str>, lat: Option<&str>) -> SwitchLink {
        parse_switch_link(SWITCH_TYPE, bw, lat).unwrap().unwrap()
    }

    #[test]
    fn unset_keys_mean_the_builtin_graph() {
        assert_eq!(parse_switch_link(SWITCH_TYPE, None, None), Ok(None));
    }

    #[test]
    fn bandwidth_units_with_and_without_a_space() {
        assert_eq!(link(Some("10 Mbit"), None).bandwidth_bits, 10_000_000);
        assert_eq!(link(Some("10Mbit"), None).bandwidth, "10 Mbit");
        assert_eq!(link(Some("1 Gbit"), None).bandwidth_bits, 1_000_000_000);
        assert_eq!(link(Some("500 Kbit"), None).bandwidth_bits, 500_000);
        assert_eq!(link(Some("500Kbit"), None).bandwidth, "500 Kbit");
    }

    #[test]
    fn latency_units_and_defaults() {
        assert_eq!(link(None, Some("50 ms")).latency, "50 ms");
        assert_eq!(link(None, Some("200us")).latency, "200 us");
        assert_eq!(link(None, Some("1 s")).latency, "1 s");
        // One key set: the other takes the built-in switch's value.
        assert_eq!(link(None, Some("50 ms")).bandwidth_bits, 1_000_000_000);
        assert_eq!(link(None, Some("50 ms")).bandwidth, "1 Gbit");
        assert_eq!(link(Some("10 Mbit"), None).latency, "1 ms");
    }

    #[test]
    fn anything_else_is_an_error_naming_the_key() {
        for bad in [
            "", "fast", "10", "Mbit", "10 MB", "10 mbit", "1.5 Gbit", "0 Mbit", "-1 Mbit",
            "10  Mbit",
        ] {
            let e = parse_switch_link(SWITCH_TYPE, Some(bad), None).unwrap_err();
            assert!(e.contains("network.bandwidth"), "{bad}: {e}");
        }
        for bad in ["", "soon", "50", "ms", "50 min", "0 ms", "2.5 ms", "50 MS"] {
            let e = parse_switch_link(SWITCH_TYPE, None, Some(bad)).unwrap_err();
            assert!(e.contains("network.latency"), "{bad}: {e}");
        }
        let e = parse_switch_link("10_gbit_switch", None, None).unwrap_err();
        assert!(e.contains("10_gbit_switch") && e.contains("1_gbit_switch"));
    }

    #[test]
    fn gml_is_the_builtin_graph_with_the_configured_values() {
        let gml = switch_gml(&link(Some("10 Mbit"), Some("50 ms")));
        assert_eq!(
            gml,
            "graph [\n  directed 0\n  node [\n    id 0\n    host_bandwidth_down \"10 Mbit\"\n    \
             host_bandwidth_up \"10 Mbit\"\n  ]\n  edge [\n    source 0\n    target 0\n    \
             latency \"50 ms\"\n    packet_loss 0.0\n  ]\n]\n"
        );
    }
}
