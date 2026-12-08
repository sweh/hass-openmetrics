"""Regression tests for the label parsing fast path and filter caching."""

import pytest

from custom_components.openmetrics.lib import prom_parser
from custom_components.openmetrics.lib.samples import Sample
from custom_components.openmetrics.metrics import filter as filter_module
from custom_components.openmetrics.metrics.filter import MetricFilter
from custom_components.openmetrics.providers.telegraf_extended import (
    ExtendedMetricFilter,
)

from .helpers import load_fixture

LABELS = [
    "",
    " ",
    'host="a"',
    'host="a",cpu="cpu0"',
    'host="a", cpu="cpu 0" ,path="/var/lib"',
    'host="a",',
    'a="x=y,z"',
    'a=""',
    'a="1",a="2"',
    'a="1" b="2"',
    'a="1",,b="2"',
    ',a="1"',
    'a = "1"',
    'a="x\\"y"',
    'a="x\\\\"',
    'a="line\\nbreak"',
    'a="1",b',
    'a="1"x',
    "a=1",
]


def _slow(text: str):
    original = prom_parser._parse_simple_labels  # noqa: SLF001
    prom_parser._parse_simple_labels = lambda _: None  # noqa: SLF001
    try:
        return prom_parser._parse_labels(text)  # noqa: SLF001
    except ValueError as err:
        return type(err), str(err)
    finally:
        prom_parser._parse_simple_labels = original  # noqa: SLF001


@pytest.mark.parametrize("text", LABELS)
def test_label_fast_path_matches_reference_parser(text):
    """The fast path returns exactly what the reference parser returns."""
    try:
        result = prom_parser._parse_labels(text)  # noqa: SLF001
    except ValueError as err:
        result = type(err), str(err)
    assert result == _slow(text)


def test_label_fast_path_is_used_for_plain_labels():
    """Plain labels never reach the slow parser."""
    assert prom_parser._parse_simple_labels('a="1", b="x y"') == {  # noqa: SLF001
        "a": "1",
        "b": "x y",
    }
    assert prom_parser._parse_simple_labels('a="x\\"y"') is None  # noqa: SLF001


def test_metric_filter_name_matching_and_cache():
    """Exact, regex, case-insensitive and invalid patterns behave as before."""
    exact = MetricFilter(metric_key="cpu_usage")
    assert exact.matches_metric("cpu_usage")
    assert not exact.matches_metric("memory")
    regex = MetricFilter(metric_key="^cpu_.*$")
    assert regex.matches_metric("CPU_user")
    assert regex.matches_metric("CPU_user")  # served from the cache
    assert not regex.matches_metric("mem_cpu")
    assert MetricFilter(metric_key="(").matches_metric("(")
    assert not MetricFilter(metric_key="(").matches_metric("x")


def test_metric_filter_cache_is_bounded(monkeypatch):
    """The per filter name cache cannot grow without limit."""
    monkeypatch.setattr(filter_module, "MAX_CACHED_NAMES", 3)
    metric_filter = MetricFilter(metric_key="^m")
    for index in range(10):
        assert metric_filter.matches_metric(f"m{index}")
    assert len(metric_filter._name_matches) <= 3  # noqa: SLF001


def test_metric_filter_labels():
    """Label filters match case-insensitively and require all labels."""
    metric_filter = MetricFilter(metric_key="x", label_filters={"host": ".+"})
    assert metric_filter.matches_labels(Sample("x", {"host": "a"}, 1.0))
    assert not metric_filter.matches_labels(Sample("x", {"host": ""}, 1.0))
    assert not metric_filter.matches_labels(Sample("x", {}, 1.0))
    assert not MetricFilter(metric_key="x").matches_labels(Sample("x", {"a": "b"}, 1.0))


def test_metric_filter_cache_follows_pattern_changes():
    """Cached positive and negative results do not survive a pattern change."""
    metric_filter = MetricFilter(metric_key="^cpu_")
    assert metric_filter.matches_metric("cpu_usage")
    assert not metric_filter.matches_metric("mem_usage")
    metric_filter.metric_key = "^mem_"
    assert not metric_filter.matches_metric("cpu_usage")
    assert metric_filter.matches_metric("mem_usage")
    # Repeated changes, including back to an earlier pattern
    for key, cpu, mem in (
        ("^cpu_", True, False),
        ("^mem_", False, True),
        ("(", False, False),
    ):
        metric_filter.metric_key = key
        assert metric_filter.matches_metric("cpu_usage") is cpu
        assert metric_filter.matches_metric("mem_usage") is mem


def test_metric_filter_cache_stays_bounded_across_pattern_changes(monkeypatch):
    """The cache size limit holds while the pattern changes."""
    monkeypatch.setattr(filter_module, "MAX_CACHED_NAMES", 5)
    metric_filter = MetricFilter(metric_key="^a")
    for round_ in range(4):
        metric_filter.metric_key = "^a" if round_ % 2 == 0 else "^b"
        for index in range(20):
            metric_filter.matches_metric(f"a{index}")
            assert len(metric_filter._name_matches) <= 5  # noqa: SLF001


def test_extended_filter_is_not_cached():
    """ExtendedMetricFilter always asks the engine."""
    wanted = {"cpu"}

    class Engine:
        def wants(self, name):
            return name in wanted

    extended = ExtendedMetricFilter(Engine())
    assert extended.matches_metric("cpu")
    wanted.clear()
    assert not extended.matches_metric("cpu")
    wanted.add("cpu")
    assert extended.matches_metric("cpu")
    assert extended.matches_labels(Sample("cpu", {"host": "a"}, 1.0))
    assert not extended.matches_labels(Sample("cpu", {}, 1.0))


def test_parser_fast_path_equivalent_on_large_fixture(monkeypatch):
    """Parsing the large Telegraf fixture is identical with and without fast path."""
    text = load_fixture("telegraf_extended.prom")

    def parse():
        return [
            (f.name, f.documentation, f.type, [tuple(s) for s in f.samples])
            for f in prom_parser.text_string_to_metric_families(text)
        ]

    fast = parse()
    monkeypatch.setattr(prom_parser, "_parse_simple_labels", lambda _: None)
    assert fast == parse()
    assert sum(len(family[3]) for family in fast) > 3000
