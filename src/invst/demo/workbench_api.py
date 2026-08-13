"""Provider-backed Workbench facade mounted into the LangGraph development server."""

import os
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from pydantic_core import to_jsonable_python
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from invst.adapters.postgres import PostgresEvaluationRepository, apply_migrations
from invst.application.evaluation import (
    CatalogIdentity,
    CatalogStale,
    EvaluationNotFound,
    EvaluationService,
    EventCursorError,
    ModelRuntimeConfiguration,
    ProviderCatalogSnapshot,
    ProviderCatalogUnavailable,
    StartEvaluationCommand,
)
from invst.application.ids import canonical_digest
from invst.contracts.autonomy import (
    EvaluationInvalidReason,
    ProviderAlertDescriptor,
    ProviderBaselineVersion,
)
from invst.demo.dataset import PublicDatasetProjection, load_public_dataset
from invst.prompts import PromptBundle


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
        "token_budget_enforced": os.getenv("INVST_DEMO_DISABLE_TOKEN_BUDGET", "true")
        .strip()
        .lower()
        not in {"1", "true", "yes", "on"},
        "missing_configuration": missing,
        "message": (
            "真实模型已连接, 新启动将计入 Provider 能力评测。"
            if provider_backed
            else "当前为离线回归或配置不完整, 启动会记录为无效评测。"
        ),
    }


def _source_label(source: dict[str, Any]) -> str:
    location = source.get("file") or source.get("partition") or source.get("record_selector")
    repository = source.get("repository") or source.get("dataset") or "local-provider"
    return f"{repository} :: {location}" if location else str(repository)


def _alert_descriptor(dataset: PublicDatasetProjection) -> dict[str, Any]:
    """Legacy helper retained for the existing local catalog unit contract."""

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
    """Legacy in-process view; HTTP uses the persisted shared contracts below."""

    dataset = load_public_dataset()
    return {
        "contract_version": "provider-alert-catalog.v1",
        "alerts": [_alert_descriptor(dataset)],
    }


def _parse_timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        parsed = datetime.strptime(value, "%m/%d/%Y %I:%M:%S %p").replace(tzinfo=UTC)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _authorized_time_range(dataset: PublicDatasetProjection) -> tuple[datetime, datetime]:
    configured_start = dataset.provenance.get("authorized_time_start")
    configured_end = dataset.provenance.get("authorized_time_end")
    if configured_start and configured_end:
        return _parse_timestamp(str(configured_start)), _parse_timestamp(str(configured_end))
    timestamps = [_parse_timestamp(str(item["timestamp"])) for item in dataset.observations]
    if not timestamps:
        raise ValueError("provider catalog has no authorized time range")
    return min(timestamps), max(timestamps)


def _initial_entities(dataset: PublicDatasetProjection) -> list[dict[str, str]]:
    # Seeds come only from the alert claim.  Observation-derived hosts would turn the
    # catalog into a prearranged investigation path.
    return [
        {
            "entity_type": "IP",
            "canonical_value": "external alert actor",
            "source_ref": str(dataset.alert["ref"]),
        }
    ]


def build_provider_catalog(
    dataset: PublicDatasetProjection, identity: CatalogIdentity
) -> ProviderCatalogSnapshot:
    start, end = _authorized_time_range(dataset)
    baseline_ref = (
        f"{dataset.provenance['id']}@{dataset.provenance['commit']}:authorized-readonly-v1:"
        f"{identity.source_instance_ref}:{identity.capability_snapshot_ref}"
    )
    descriptor_payload: dict[str, Any] = {
        "provider_baseline_ref": baseline_ref,
        "alert_ref": str(dataset.alert["ref"]),
        "alert_version": str(dataset.provenance["commit"]),
        "source_instance_ref": identity.source_instance_ref,
        "status": str(dataset.alert.get("status", "NEW")),
        "severity": str(dataset.alert.get("severity", "HIGH")),
        "external_claim": {
            "claim_ref": str(dataset.alert["ref"]),
            "claim_type": "ALERT",
            "title": str(dataset.alert["title"]),
            "summary": str(dataset.alert.get("summary") or dataset.alert["title"]),
            "occurred_at": start,
            "attributes": {
                "upstream_reference": str(dataset.alert.get("upstream_reference", "")),
            },
        },
        "allowed_time_range": {"start": start, "end": end},
        "initial_entities": _initial_entities(dataset),
        "allowed_data_source_refs": [identity.source_instance_ref],
        "allowed_capability_refs": ["provider.read-security-events.v1"],
        "allowed_fields": [
            "timestamp",
            "host",
            "event_id",
            "summary",
            "details",
            "source",
        ],
        "known_coverage_limits": list(dataset.limitations),
    }
    descriptor_payload["descriptor_digest"] = canonical_digest(descriptor_payload)
    descriptor = ProviderAlertDescriptor.model_validate(descriptor_payload)
    catalog_digest = canonical_digest(
        {
            "provider_baseline_ref": baseline_ref,
            "alerts": [descriptor.descriptor_digest],
        }
    )
    baseline_payload: dict[str, Any] = {
        "provider_baseline_ref": baseline_ref,
        "provider_id": "public-dataset-readonly",
        "dataset_id": str(dataset.provenance["id"]),
        "dataset_version": str(dataset.provenance["commit"]),
        "catalog_version": f"catalog:{dataset.provenance['commit']}",
        "query_contract_version": "provider-readonly-query.v1",
        "catalog_digest": catalog_digest,
        "capability_snapshot_ref": identity.capability_snapshot_ref,
        "query_capability_refs": ["provider.read-security-events.v1"],
        "scope_semantics_version": "provider-authorized-scope.v1",
        "provenance_refs": [
            str(dataset.provenance["repository"]),
            str(dataset.provenance["dataset_page"]),
            f"license:{dataset.provenance['license']}",
        ],
        "read_only": True,
        "status": "DEPLOYED",
    }
    baseline_payload["content_digest"] = canonical_digest(baseline_payload)
    baseline = ProviderBaselineVersion.model_validate(baseline_payload)
    return ProviderCatalogSnapshot(baseline=baseline, alerts=(descriptor,))


class PublicDatasetCatalog:
    def read_catalog(self, identity: CatalogIdentity) -> ProviderCatalogSnapshot:
        return build_provider_catalog(load_public_dataset(), identity)


def _model_runtime_configuration() -> ModelRuntimeConfiguration:
    profile = runtime_profile()
    invalid_reason_items: list[EvaluationInvalidReason] = []
    if not profile["provider_backed"]:
        invalid_reason_items.append(EvaluationInvalidReason.MODEL_CONFIGURATION_MISSING)
    try:
        prompt = PromptBundle.load()
        prompt_ref = f"{prompt.version}:{prompt.source_digest}"
    except Exception:
        prompt_ref = "prompt-bundle-unavailable"
        invalid_reason_items.append(EvaluationInvalidReason.MODEL_CONFIGURATION_MISSING)
    try:
        temperature = float(os.getenv("INVST_DEMO_TEMPERATURE", "0"))
        max_output_tokens = int(os.getenv("INVST_DEMO_MAX_OUTPUT_TOKENS", "4096"))
        if max_output_tokens <= 0:
            raise ValueError("max output tokens must be positive")
    except ValueError:
        temperature = 0.0
        max_output_tokens = 4096
        invalid_reason_items.append(EvaluationInvalidReason.CONFIGURATION_DRIFT)
    return ModelRuntimeConfiguration(
        provider=str(profile["mode"] or "unconfigured"),
        model_id=str(profile["model"] or "unconfigured"),
        model_revision=os.getenv("INVST_DEMO_MODEL_REVISION", "").strip() or None,
        prompt_bundle_ref=prompt_ref,
        sampling_summary={
            "contract_version": "evaluation-sampling.v1",
            "temperature": temperature,
            "max_output_tokens": max_output_tokens,
            "streaming": os.getenv("DEEPSEEK_STREAMING", "false").lower() == "true",
        },
        invalid_reasons=tuple(dict.fromkeys(invalid_reason_items)),
    )


@lru_cache(maxsize=1)
def _evaluation_service() -> EvaluationService:
    dsn = os.getenv(
        "INVST_DEMO_POSTGRES_DSN",
        "postgresql://invst:invst-dev-only@127.0.0.1:5432/invst",
    ).strip()
    if not dsn:
        raise RuntimeError("INVST_DEMO_POSTGRES_DSN cannot be empty")
    apply_migrations(dsn)
    return EvaluationService(
        PostgresEvaluationRepository(dsn),
        PublicDatasetCatalog(),
        _model_runtime_configuration,
    )


def _service(request: Request) -> EvaluationService:
    configured = getattr(request.app.state, "evaluation_service", None)
    return configured if configured is not None else _evaluation_service()


def _error(code: str, message: str, status_code: int) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status_code=status_code)


async def list_alerts(request: Request) -> JSONResponse:
    try:
        catalog = await run_in_threadpool(_service(request).list_alerts)
        return JSONResponse(
            {
                "contract_version": "workbench-alert-catalog.v1",
                "provider_baseline": catalog.baseline.model_dump(mode="json"),
                "alerts": [item.model_dump(mode="json") for item in catalog.alerts],
            }
        )
    except CatalogStale as error:
        return _error(error.code, str(error), 409)
    except Exception as error:  # pragma: no cover - local deployment failure path
        return _error("PROVIDER_CATALOG_UNAVAILABLE", str(error), 503)


async def start_evaluation(request: Request) -> JSONResponse:
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise ValueError("request body must be a JSON object")
        command = StartEvaluationCommand.model_validate(payload)
        started = await run_in_threadpool(_service(request).start_evaluation, command)
        return JSONResponse(
            {
                "contract_version": "workbench-evaluation-started.v1",
                "evaluation_run_id": str(started.evaluation.evaluation_run_id),
                "task_id": str(started.evaluation.task_id),
                "case_id": str(started.evaluation.case_id),
                "subagent_thread_id": str(started.subagent_thread_id),
                "status": started.dispatch_status,
                "evaluation": started.evaluation.model_dump(mode="json"),
            },
            status_code=202,
        )
    except (ValidationError, ValueError):
        return _error(
            "INVALID_EVALUATION_REQUEST",
            "request must contain only baseline, alert, descriptor digest, and optional "
            "idempotency key",
            422,
        )
    except CatalogStale as error:
        return _error(error.code, str(error), 409)
    except ProviderCatalogUnavailable as error:
        return _error(error.code, str(error), 503)
    except Exception as error:  # pragma: no cover - local deployment failure path
        return _error("EVALUATION_START_FAILED", str(error), 503)


async def get_evaluation(request: Request) -> JSONResponse:
    try:
        evaluation_run_id = UUID(request.path_params["evaluation_run_id"])
        evaluation = await run_in_threadpool(_service(request).get_evaluation, evaluation_run_id)
        return JSONResponse(evaluation.model_dump(mode="json"))
    except (ValueError, EvaluationNotFound) as error:
        return _error("EVALUATION_NOT_FOUND", str(error), 404)
    except Exception as error:  # pragma: no cover - local deployment failure path
        return _error("EVALUATION_READ_FAILED", str(error), 503)


async def list_case_events(request: Request) -> JSONResponse:
    try:
        case_id = UUID(request.path_params["case_id"])
        after = int(request.query_params.get("after", "0"))
        events = await run_in_threadpool(_service(request).list_case_events, case_id, after=after)
        next_cursor = events[-1].sequence if events else after
        return JSONResponse(
            {
                "contract_version": "workbench-case-event-page.v1",
                "case_id": str(case_id),
                "events": [item.model_dump(mode="json") for item in events],
                "next_cursor": next_cursor,
            }
        )
    except (ValueError, EvaluationNotFound) as error:
        return _error("CASE_NOT_FOUND", str(error), 404)
    except EventCursorError as error:
        return _error(error.code, str(error), 409)
    except Exception as error:  # pragma: no cover - local deployment failure path
        return _error("CASE_EVENT_READ_FAILED", str(error), 503)


async def get_case_snapshot(request: Request) -> JSONResponse:
    try:
        case_id = UUID(request.path_params["case_id"])
        snapshot = await run_in_threadpool(_service(request).get_case_snapshot, case_id)
        return JSONResponse(to_jsonable_python(snapshot))
    except (ValueError, EvaluationNotFound) as error:
        return _error("CASE_NOT_FOUND", str(error), 404)
    except EventCursorError as error:
        return _error("EVENT_STREAM_GAP", str(error), 409)
    except Exception as error:  # pragma: no cover - local deployment failure path
        return _error("CASE_SNAPSHOT_FAILED", str(error), 503)


async def get_runtime(_request: Request) -> JSONResponse:
    return JSONResponse(runtime_profile())


async def health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "component": "investigation-workbench"})


def create_app(evaluation_service: EvaluationService | None = None) -> Starlette:
    application = Starlette(
        routes=[
            Route("/workbench/alerts", list_alerts, methods=["GET"]),
            Route("/workbench/evaluations", start_evaluation, methods=["POST"]),
            Route(
                "/workbench/evaluations/{evaluation_run_id}",
                get_evaluation,
                methods=["GET"],
            ),
            Route("/workbench/cases/{case_id}/events", list_case_events, methods=["GET"]),
            Route("/workbench/cases/{case_id}/snapshot", get_case_snapshot, methods=["GET"]),
            Route("/workbench/runtime", get_runtime, methods=["GET"]),
            Route("/workbench/health", health, methods=["GET"]),
        ]
    )
    application.state.evaluation_service = evaluation_service
    return application


app = create_app()
