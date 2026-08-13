"""The pinned Deep Agents UI must receive the tracked investigation Workbench overlay."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_setup_script_applies_the_tracked_workbench_overlay() -> None:
    setup = (PROJECT_ROOT / "scripts" / "setup-demo-ui.ps1").read_text(encoding="utf-8")
    overlay = PROJECT_ROOT / "demo-ui-overrides"

    assert "demo-ui-overrides" in setup
    assert "overlay-manifest.json" in setup
    assert "Copy-Item" in setup
    assert (overlay / "overlay-manifest.json").is_file()
    assert (overlay / "next.config.ts").is_file()
    assert (overlay / "src" / "app" / "page.tsx").is_file()
    assert (overlay / "src" / "lib" / "config.ts").is_file()


def test_workbench_ui_uses_canonical_events_and_snapshot_without_a_second_start() -> None:
    page = (PROJECT_ROOT / "demo-ui-overrides" / "src" / "app" / "page.tsx").read_text(
        encoding="utf-8"
    )

    assert "/workbench/alerts" in page
    assert "/workbench/evaluations/" in page
    assert "/events?after=" in page
    assert "/snapshot" in page
    assert "evaluation_run_id" in page
    assert "client.runs.stream" in page
    assert 'chunk.event === "error"' in page
    assert "client.threads.getState" in page
    assert "invst-workbench-active-run.v1" in page
    assert "captureCanonicalRefs" in page
    assert 'fetch(apiUrl(config.deploymentUrl, "/workbench/evaluations"' not in page
    assert "dataset_round" not in page
