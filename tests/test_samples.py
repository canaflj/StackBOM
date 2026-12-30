"""Every sample project has a hand-written list of what is really in it."""
import json
from pathlib import Path

import pytest

SAMPLES = sorted(p.parent for p in (Path(__file__).parent / "fixtures").glob("*/expected.json"))


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda p: p.name)
def test_sample(sample, scan):
    expected = json.loads((sample / "expected.json").read_text("utf-8"))
    result = scan(sample / "project")
    components = sorted(
        f"{c.name} {c.version or '?'} {'direct' if c.direct else 'indirect'} {c.scope} {c.confidence} {c.origin}"
        for c in result.components.values() if c.ecosystem != "python" or c.scope != "build" or c.confidence == "high")
    assert components == expected["components"]
    assert sorted(f"{a[1]}@{a[2]} > {b[1]}@{b[2]}" for a, b in result.edges) == expected["edges"]
    warnings = sorted(f"{w.file}: {w.message}" for w in result.warnings)
    assert len(warnings) == len(expected["warnings"]), warnings
    for actual, start in zip(warnings, expected["warnings"]):
        assert actual.startswith(start)


def test_every_component_names_its_source(scan):
    for sample in SAMPLES:
        for component in scan(sample / "project").components.values():
            assert component.sources, component
            for source in component.sources:
                assert (sample / "project" / source.file).exists(), source
