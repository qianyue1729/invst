from __future__ import annotations

import json
from pathlib import Path
from typing import NoReturn

from invst.demo import dataset
from invst.providers.dedale import DedaleProviderSettings


def _unexpected_hidden_truth_call() -> NoReturn:
    raise AssertionError("runtime loader reached post-run hidden truth")


def test_dedale_runtime_projection_does_not_load_post_run_truth(
    dedale_root: Path,
    provider_settings: DedaleProviderSettings,
    monkeypatch,
) -> None:
    monkeypatch.setattr(dataset, "verify_dedale_archives", lambda _root: ())
    monkeypatch.setattr(
        dataset,
        "_dedale_hidden_evaluation_observations",
        _unexpected_hidden_truth_call,
    )
    monkeypatch.setattr(dataset, "_dedale_nodes", _unexpected_hidden_truth_call)
    monkeypatch.setattr(dataset, "_dedale_edges", _unexpected_hidden_truth_call)
    monkeypatch.setattr(dataset, "_dedale_evidence_rounds", _unexpected_hidden_truth_call)
    monkeypatch.setattr(dataset, "_dedale_conclusion", _unexpected_hidden_truth_call)

    projection = dataset._load_dedale_dataset(
        dedale_root, provider_settings=provider_settings
    )

    assert projection.observations == ()
    assert projection.nodes == ()
    assert projection.edges == ()
    assert projection.evidence_rounds == ()
    assert projection.conclusion == {}
    runtime_payload = json.dumps(projection.snapshot(), ensure_ascii=False).casefold()
    assert "dedale-raw:" not in runtime_payload
    assert "ssh.exe" not in runtime_payload
    assert "scp" not in runtime_payload
    assert "expected_path" not in runtime_payload
