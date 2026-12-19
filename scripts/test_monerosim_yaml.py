"""Tests for scripts/monerosim_yaml.py (YAML 1.2 booleans, as serde_yaml reads them)."""
import io

import yaml

from scripts import monerosim_yaml


def test_only_true_and_false_are_booleans():
    d = monerosim_yaml.load(
        "a: off\nb: On\nc: yes\nd: no\ne: y\nf: TRUE\ng: false\nh: True\ni: FALSE\n")
    assert d == {'a': 'off', 'b': 'On', 'c': 'yes', 'd': 'no', 'e': 'y',
                 'f': True, 'g': False, 'h': True, 'i': False}


def test_other_scalars_and_stdlib_loader_are_unchanged():
    assert monerosim_yaml.load("n: 5\ns: 1h\nx: ~\nl: [1, 2]\n") == \
        {'n': 5, 's': '1h', 'x': None, 'l': [1, 2]}
    assert yaml.safe_load("a: off") == {'a': False}  # the stdlib loader is not patched


def test_string_off_survives_a_dump_and_reload():
    text = monerosim_yaml.dump({'general': {'fallback_seeds': 'off', 'flag': True}})
    assert "fallback_seeds: 'off'" in text
    assert monerosim_yaml.load(text) == {'general': {'fallback_seeds': 'off', 'flag': True}}
    # and a YAML 1.1 reader also sees a string, because the dump quoted it
    assert yaml.safe_load(text)['general']['fallback_seeds'] == 'off'


def test_dump_keeps_key_order_and_writes_to_a_stream():
    buf = io.StringIO()
    monerosim_yaml.dump({'z': 1, 'a': {'y': 2, 'b': 3}}, buf)
    assert buf.getvalue() == "z: 1\na:\n  y: 2\n  b: 3\n"
