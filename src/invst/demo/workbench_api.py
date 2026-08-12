"""Read-only Workbench facade mounted into the LangGraph development server."""

import os
from functools import lru_cache
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from invst.demo.dataset import PublicDatasetProjection, load_public_dataset


def _configured_mode() -> str:
    mode = os.getenv("INVST_DEMO_MODE", "auto").strip().lower()
    return os.getenv("LLM_PROVIDER", "offline").strip().lower() if mode == "auto" else mode


def runtime_profile() -> dict[str, Any]:
    mode = _configured_mode()
    model = (
        os.getenv("DEEPSEEK_MODEL", "").strip()
        if mode == "deepseek"
        else os.getenv("INVST_DEMO_MODEL", "").strip()
        if mode == "openai"
        else "invst-offline-demo"
    )
    missing: list[str] = []
    if mode == "deepseek":
        missing = [
            name
            for name in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL")
            if not os.getenv(name, "").strip()
        ]
    elif mode == "openai":
        missing = [
            name
            for name in ("OPENAI_API_KEY", "INVST_DEMO_MODEL")
            if not os.getenv(name, "").strip()
        ]
    elif mode != "offline":
        missing = ["INVST_DEMO_MODE"]
    provider_backed = mode in {"deepseek", "openai"} and not missing
    return {
        "contract_version": "workbench-runtime-profile.v1",
        "mode": mode,
        "model": model,
        "provider_backed": provider_backed,
        "evaluation_enabled": provider_backed,
        "missing_configuration": missing,
        "message": (
            "真实模型已连接, 运行将计入 Provider 能力评测。"
            if provider_backed
            else "当前是离线回归或配置不完整, 禁止作为模型能力评测。"
        ),
    }


def _source_label(source: dict[str, Any]) -> str:
    location = source.get("file") or source.get("partition") or source.get("record_selector")
    repository = source.get("repository") or source.get("dataset") or "local-provider"
    return f"{repository} :: {location}" if location else str(repository)


def _alert_descriptor(dataset: PublicDatasetProjection) -> dict[str, Any]:
    starts = sorted(str(item["timestamp"]) for item in dataset.observations)
    entry_services: list[str] = []
    for observation in dataset.observations:
        details = observation.get("details", {})
        if not isinstance(details, dict):
            continue
        for value in details.get("entry_services", []):
            if str(value) not in entry_services:
                entry_services.append(str(value))
    initial_entities = [
        {
            "entity_type": "IP",
            "canonical_value": "external AI attacker",
            "source_ref": str(dataset.alert["ref"]),
        },
        *[
            {
                "entity_type": "HOST",
                "canonical_value": value,
                "source_ref": str(dataset.alert["ref"]),
            }
            for value in entry_services
        ],
    ]
    baseline_id = (
        f"{dataset.provenance['id']}@{dataset.provenance['commit']}:authorized-readonly-v1"
    )
    return {
        "contract_version": "provider-alert-descriptor.v1",
        "alert_ref": str(dataset.alert["ref"]),
        "status": "NEW",
        "severity": "HIGH",
        "title": str(dataset.alert["title"]),
        "upstream_reference": str(dataset.alert.get("upstream_reference", "")),
        "external_claim": dataset.alert,
        "investigation_objective": str(dataset.provenance["investigation_question"]),
        "provider_baseline": {
            "provider_baseline_id": baseline_id,
            "dataset_id": str(dataset.provenance["id"]),
            "title": str(dataset.provenance["title"]),
            "repository": str(dataset.provenance["repository"]),
            "version": str(dataset.provenance["commit"]),
            "license": str(dataset.provenance["license"]),
            "mode": "READ_ONLY_AUTHORIZED_QUERY",
        },
        "authorized_scope": {
            "time_range": {"start": starts[0], "end": starts[-1]},
            "initial_entities": initial_entities,
            "data_sources": sorted(
                {_source_label(dict(item["source"])) for item in dataset.observations}
            ),
            "allowed_fields": [
                "timestamp",
                "host",
                "event_id",
                "summary",
                "details",
                "source",
            ],
            "read_only": True,
        },
        "known_coverage_limits": list(dataset.limitations),
    }


@lru_cache(maxsize=1)
def alert_catalog() -> dict[str, Any]:
    dataset = load_public_dataset()
    return {
        "contract_version": "provider-alert-catalog.v1",
        "alerts": [_alert_descriptor(dataset)],
    }


async def list_alerts(_request: Request) -> JSONResponse:
    try:
        return JSONResponse(alert_catalog())
    except Exception as error:  # pragma: no cover - exercised by local deployment failures
        return JSONResponse(
            {"error": "PROVIDER_CATALOG_UNAVAILABLE", "message": str(error)}, status_code=503
        )


async def get_runtime(_request: Request) -> JSONResponse:
    return JSONResponse(runtime_profile())


async def health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "component": "investigation-workbench"})


app = Starlette(
    routes=[
        Route("/workbench/alerts", list_alerts, methods=["GET"]),
        Route("/workbench/runtime", get_runtime, methods=["GET"]),
        Route("/workbench/health", health, methods=["GET"]),
    ]
)
