"""Load and dump monerosim config YAML the way the Rust generator reads it.

PyYAML implements YAML 1.1, where a bare `on`, `off`, `yes` or `no` is a
boolean. The generator (serde_yaml) reads YAML 1.2: only `true` and `false`
are booleans, and `fallback_seeds: off` is the string "off". A helper that
loaded a config with plain `yaml.safe_load` and wrote it back turned `off`
into `false`, which the generator then rejected (review RUN-10).

Every Python reader of a monerosim config uses `load`. `dump` writes plain
data; PyYAML quotes a string such as "off" on the way out, so a round trip
keeps it a string.
"""

import re

import yaml

_BOOL_TAG = "tag:yaml.org,2002:bool"
_BOOL_RE = re.compile(r"^(?:true|false)$", re.IGNORECASE)


class ConfigLoader(yaml.SafeLoader):
    """SafeLoader whose only booleans are true and false (any case)."""


# Copy the resolver table first: SafeLoader's is shared with every other loader.
ConfigLoader.yaml_implicit_resolvers = {
    first: [(tag, rx) for tag, rx in resolvers if tag != _BOOL_TAG]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
ConfigLoader.add_implicit_resolver(_BOOL_TAG, _BOOL_RE, list("tTfF"))


def load(stream):
    """Parse a YAML document (file object or string) with YAML 1.2 booleans."""
    return yaml.load(stream, Loader=ConfigLoader)


def dump(data, stream=None, **kwargs):
    """Write plain data as block-style YAML, keeping key order."""
    kwargs.setdefault("default_flow_style", False)
    kwargs.setdefault("sort_keys", False)
    kwargs.setdefault("Dumper", yaml.SafeDumper)
    return yaml.dump(data, stream, **kwargs)
