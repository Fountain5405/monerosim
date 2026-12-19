//! Topology templates: the fixed peer links of the Hardcoded and Hybrid peer
//! modes.
//!
//! A template is a set of undirected links over the template members
//! m_0..m_{n-1} (the non-eclipsed agents that run a local daemon, in agent
//! order; see [`crate::topology::peer_connections::is_template_member`]).

use crate::topology::types::Topology;

/// The template's links over `n` members, as `(i, j)` pairs with `i < j`,
/// sorted, each link once.
///
/// * Star: every member links to m_0, the hub.
/// * Ring: m_i links to m_{i-1} and m_{i+1}, wrapping round.
/// * Mesh: every pair is linked.
/// * Dag: a binary tree, m_i (i >= 1) links to m_{(i-1)/2}.
pub fn template_edges(topology: &Topology, n: usize) -> Vec<(usize, usize)> {
    let mut edges: Vec<(usize, usize)> = match topology {
        Topology::Star => (1..n).map(|i| (0, i)).collect(),
        Topology::Ring => (0..n)
            .map(|i| (i, (i + 1) % n))
            .filter(|(a, b)| a != b)
            .map(|(a, b)| (a.min(b), a.max(b)))
            .collect(),
        Topology::Mesh => (0..n)
            .flat_map(|i| (i + 1..n).map(move |j| (i, j)))
            .collect(),
        Topology::Dag => (1..n).map(|i| ((i - 1) / 2, i)).collect(),
    };
    edges.sort_unstable();
    edges.dedup();
    edges
}

/// Each member's template neighbours, ascending by member index.
pub fn template_neighbours(topology: &Topology, n: usize) -> Vec<Vec<usize>> {
    let mut neighbours = vec![Vec::new(); n];
    for (a, b) in template_edges(topology, n) {
        neighbours[a].push(b);
        neighbours[b].push(a);
    }
    for list in &mut neighbours {
        list.sort_unstable();
    }
    neighbours
}

/// A template needs enough members to be the graph it names: Ring at least
/// 3, the others at least 2.
pub fn validate_template_size(topology: &Topology, members: usize) -> Result<(), String> {
    let min = if matches!(topology, Topology::Ring) {
        3
    } else {
        2
    };
    if members < min {
        return Err(format!(
            "network.topology {:?} needs at least {} agents that run a local daemon \
             (eclipsed agents and fallback seeds don't count); this config has {}",
            topology, min, members
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn edges(t: Topology, n: usize) -> Vec<(usize, usize)> {
        template_edges(&t, n)
    }

    #[test]
    fn star_links_everyone_to_the_hub() {
        assert_eq!(edges(Topology::Star, 0), vec![]);
        assert_eq!(edges(Topology::Star, 1), vec![]);
        assert_eq!(edges(Topology::Star, 2), vec![(0, 1)]);
        assert_eq!(edges(Topology::Star, 3), vec![(0, 1), (0, 2)]);
        assert_eq!(
            edges(Topology::Star, 6),
            vec![(0, 1), (0, 2), (0, 3), (0, 4), (0, 5)]
        );
    }

    #[test]
    fn ring_links_neighbours_and_wraps() {
        assert_eq!(edges(Topology::Ring, 0), vec![]);
        assert_eq!(edges(Topology::Ring, 1), vec![]);
        // Below 3 members a ring degenerates (and is rejected by validation).
        assert_eq!(edges(Topology::Ring, 2), vec![(0, 1)]);
        assert_eq!(edges(Topology::Ring, 3), vec![(0, 1), (0, 2), (1, 2)]);
        assert_eq!(
            edges(Topology::Ring, 4),
            vec![(0, 1), (0, 3), (1, 2), (2, 3)]
        );
        assert_eq!(
            edges(Topology::Ring, 5),
            vec![(0, 1), (0, 4), (1, 2), (2, 3), (3, 4)]
        );
        assert_eq!(
            edges(Topology::Ring, 6),
            vec![(0, 1), (0, 5), (1, 2), (2, 3), (3, 4), (4, 5)]
        );
    }

    #[test]
    fn mesh_links_every_pair() {
        assert_eq!(edges(Topology::Mesh, 1), vec![]);
        assert_eq!(edges(Topology::Mesh, 2), vec![(0, 1)]);
        assert_eq!(edges(Topology::Mesh, 3), vec![(0, 1), (0, 2), (1, 2)]);
        assert_eq!(
            edges(Topology::Mesh, 4),
            vec![(0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)]
        );
        for n in 0..=6usize {
            assert_eq!(edges(Topology::Mesh, n).len(), n * n.saturating_sub(1) / 2);
        }
    }

    #[test]
    fn dag_is_a_binary_tree_not_the_complete_graph() {
        assert_eq!(edges(Topology::Dag, 0), vec![]);
        assert_eq!(edges(Topology::Dag, 1), vec![]);
        assert_eq!(edges(Topology::Dag, 2), vec![(0, 1)]);
        assert_eq!(edges(Topology::Dag, 3), vec![(0, 1), (0, 2)]);
        assert_eq!(edges(Topology::Dag, 4), vec![(0, 1), (0, 2), (1, 3)]);
        assert_eq!(
            edges(Topology::Dag, 5),
            vec![(0, 1), (0, 2), (1, 3), (1, 4)]
        );
        assert_eq!(
            edges(Topology::Dag, 6),
            vec![(0, 1), (0, 2), (1, 3), (1, 4), (2, 5)]
        );
        // A tree: n - 1 links.
        for n in 1..=20usize {
            assert_eq!(edges(Topology::Dag, n).len(), n - 1);
        }
    }

    #[test]
    fn neighbours_are_symmetric_and_sorted() {
        assert_eq!(
            template_neighbours(&Topology::Ring, 5),
            vec![vec![1, 4], vec![0, 2], vec![1, 3], vec![2, 4], vec![0, 3]]
        );
        assert_eq!(
            template_neighbours(&Topology::Dag, 5),
            vec![vec![1, 2], vec![0, 3, 4], vec![0], vec![1], vec![1]]
        );
        assert_eq!(
            template_neighbours(&Topology::Star, 3),
            vec![vec![1, 2], vec![0], vec![0]]
        );
        assert_eq!(
            template_neighbours(&Topology::Mesh, 1),
            vec![Vec::<usize>::new()]
        );
    }

    #[test]
    fn template_sizes() {
        assert!(validate_template_size(&Topology::Ring, 2).is_err());
        assert!(validate_template_size(&Topology::Ring, 3).is_ok());
        for t in [Topology::Star, Topology::Dag, Topology::Mesh] {
            assert!(validate_template_size(&t, 1).is_err());
            assert!(validate_template_size(&t, 2).is_ok());
        }
        let e = validate_template_size(&Topology::Ring, 2).unwrap_err();
        assert!(e.contains("Ring") && e.contains("at least 3") && e.contains("has 2"));
    }
}
