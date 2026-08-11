"""Provider-oriented envelope encryption and raw-evidence lifecycle."""

import base64
import hashlib
import json
import secrets
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import Any, Protocol
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from invst.app.alert_tracing_agent.runtime import ActivationRuntimeContext, EphemeralRawCache
from invst.application.ids import canonical_digest, new_uuid7
from invst.contracts.raw import RawFragmentHandle, RawFragmentRequest, RawReadPrincipal


class ObjectStorePort(Protocol):
    def put_if_absent(self, key: str, payload: bytes) -> None: ...

    def get(self, key: str) -> bytes: ...

    def delete(self, key: str) -> None: ...


class EnvelopeKmsPort(Protocol):
    def wrap(self, dek: bytes, *, context: bytes) -> str: ...

    def unwrap(self, wrapped_dek: str, *, context: bytes) -> bytes: ...


class RawEvidenceBlocked(RuntimeError):
    pass


class InjectedRawIngestCrash(RuntimeError):
    pass


class InMemoryImmutableObjectStore:
    def __init__(self) -> None:
        self._objects: dict[str, bytes] = {}
        self._lock = RLock()
        self.fail_delete = False

    def put_if_absent(self, key: str, payload: bytes) -> None:
        with self._lock:
            if key in self._objects:
                if self._objects[key] != payload:
                    raise FileExistsError("immutable object key already contains different bytes")
                return
            self._objects[key] = payload

    def get(self, key: str) -> bytes:
        with self._lock:
            return self._objects[key]

    def delete(self, key: str) -> None:
        with self._lock:
            if self.fail_delete:
                raise OSError("injected object deletion failure")
            self._objects.pop(key, None)

    def contains(self, key: str) -> bool:
        with self._lock:
            return key in self._objects


class LocalEnvelopeKms:
    """Development provider: KEK stays outside metadata and wraps per-attempt DEKs."""

    def __init__(self, kek: bytes | None = None, *, kek_ref: str = "local-kms/kek-v1") -> None:
        self._kek = kek or secrets.token_bytes(32)
        self.kek_ref = kek_ref
        self.available = True

    def wrap(self, dek: bytes, *, context: bytes) -> str:
        if not self.available:
            raise RawEvidenceBlocked("KMS unavailable; plaintext fallback is forbidden")
        nonce = secrets.token_bytes(12)
        wrapped = AESGCM(self._kek).encrypt(nonce, dek, context)
        return base64.b64encode(nonce + wrapped).decode("ascii")

    def unwrap(self, wrapped_dek: str, *, context: bytes) -> bytes:
        if not self.available:
            raise RawEvidenceBlocked("KMS unavailable; plaintext fallback is forbidden")
        payload = base64.b64decode(wrapped_dek)
        return AESGCM(self._kek).decrypt(payload[:12], payload[12:], context)


@dataclass(frozen=True, slots=True)
class RawReceiptRef:
    receipt_id: UUID
    raw_object_id: UUID
    attempt_id: UUID
    plaintext_sha256: str
    ciphertext_sha256: str


class InMemoryRawEvidenceStore:
    """Canonical test adapter; diagnostic output deliberately omits secrets and plaintext."""

    def __init__(self) -> None:
        self.journals: dict[UUID, dict[str, Any]] = {}
        self.metadata: dict[UUID, dict[str, Any]] = {}
        self.receipts: dict[UUID, dict[str, Any]] = {}
        self.access_audit: list[dict[str, Any]] = []
        self.holds: dict[UUID, dict[str, Any]] = {}
        self.tombstones: dict[UUID, dict[str, Any]] = {}
        self.dependencies: dict[UUID, dict[str, bool]] = {}
        self._lock = RLock()

    def plan_ingest(
        self, *, attempt_id: UUID, deployment_id: UUID, case_id: UUID, object_key: str
    ) -> UUID:
        with self._lock:
            existing = next(
                (row for row in self.journals.values() if row["attempt_id"] == attempt_id), None
            )
            if existing is not None:
                return existing["journal_id"]
            journal_id = new_uuid7()
            self.journals[journal_id] = {
                "journal_id": journal_id,
                "attempt_id": attempt_id,
                "deployment_id": deployment_id,
                "case_id": case_id,
                "object_key": object_key,
                "object_key_digest": canonical_digest(object_key),
                "state": "PLANNED",
                "package": None,
                "created_at": datetime.now(UTC),
            }
            return journal_id

    def object_stored(self, journal_id: UUID, package: Mapping[str, Any]) -> None:
        with self._lock:
            row = self.journals[journal_id]
            row["state"] = "OBJECT_STORED"
            row["package"] = deepcopy(dict(package))

    def link_receipt(self, journal_id: UUID) -> RawReceiptRef:
        with self._lock:
            journal = self.journals[journal_id]
            existing = next(
                (
                    row
                    for row in self.receipts.values()
                    if row["attempt_id"] == journal["attempt_id"]
                ),
                None,
            )
            if existing is not None:
                return RawReceiptRef(
                    existing["receipt_id"],
                    existing["raw_object_id"],
                    existing["attempt_id"],
                    existing["plaintext_sha256"],
                    existing["ciphertext_sha256"],
                )
            package = journal["package"]
            if package is None:
                raise RuntimeError("stored object has no recovery package")
            raw_object_id, receipt_id = new_uuid7(), new_uuid7()
            metadata = {
                "raw_object_id": raw_object_id,
                "attempt_id": journal["attempt_id"],
                "deployment_id": journal["deployment_id"],
                "case_id": journal["case_id"],
                **deepcopy(package),
                "status": "STORED",
                "stored_at": datetime.now(UTC),
                "deleted_at": None,
            }
            receipt = {
                "receipt_id": receipt_id,
                "raw_object_id": raw_object_id,
                "attempt_id": journal["attempt_id"],
                "deployment_id": journal["deployment_id"],
                "case_id": journal["case_id"],
                "plaintext_sha256": package["plaintext_sha256"],
                "ciphertext_sha256": package["ciphertext_sha256"],
                "schema_fingerprint": package["schema_fingerprint"],
                "record_index": deepcopy(package["record_index"]),
            }
            self.metadata[raw_object_id] = metadata
            self.receipts[receipt_id] = receipt
            journal["state"] = "RECEIPT_LINKED"
            journal["package"] = None
            return RawReceiptRef(
                receipt_id,
                raw_object_id,
                journal["attempt_id"],
                receipt["plaintext_sha256"],
                receipt["ciphertext_sha256"],
            )

    def diagnostic_text(self) -> str:
        with self._lock:
            safe = {
                "journals": [
                    {
                        "journal_id": str(row["journal_id"]),
                        "attempt_id": str(row["attempt_id"]),
                        "object_key_digest": row["object_key_digest"],
                        "state": row["state"],
                    }
                    for row in self.journals.values()
                ],
                "audit": deepcopy(self.access_audit),
                "tombstones": deepcopy(list(self.tombstones.values())),
            }
            return json.dumps(safe, default=str, sort_keys=True)


class EnvelopeRawIngestor:
    def __init__(
        self,
        store: InMemoryRawEvidenceStore,
        objects: ObjectStorePort,
        kms: LocalEnvelopeKms,
    ) -> None:
        self._store = store
        self._objects = objects
        self._kms = kms

    def ingest(
        self,
        *,
        attempt_id: UUID,
        deployment_id: UUID,
        case_id: UUID,
        records: Sequence[Mapping[str, Any]],
        schema_fingerprint: str,
        retention_until: datetime,
        fail_after_upload: bool = False,
    ) -> RawReceiptRef:
        plaintext = json.dumps(records, sort_keys=True, separators=(",", ":")).encode()
        object_key = f"raw/{deployment_id}/{case_id}/{attempt_id}"
        journal_id = self._store.plan_ingest(
            attempt_id=attempt_id,
            deployment_id=deployment_id,
            case_id=case_id,
            object_key=object_key,
        )
        journal = self._store.journals[journal_id]
        if journal["state"] in {"OBJECT_STORED", "RECEIPT_LINKED"}:
            return self._store.link_receipt(journal_id)
        context = f"{deployment_id}:{case_id}:{attempt_id}".encode()
        dek = secrets.token_bytes(32)
        nonce = secrets.token_bytes(12)
        ciphertext = AESGCM(dek).encrypt(nonce, plaintext, context)
        wrapped_dek = self._kms.wrap(dek, context=context)
        self._objects.put_if_absent(object_key, ciphertext)
        record_index = [
            {
                "record_selector": f"record:{index}",
                "record_digest": canonical_digest(record),
                "field_paths": sorted(self._field_paths(record)),
            }
            for index, record in enumerate(records)
        ]
        self._store.object_stored(
            journal_id,
            {
                "internal_object_locator": object_key,
                "ciphertext_sha256": hashlib.sha256(ciphertext).hexdigest(),
                "plaintext_sha256": hashlib.sha256(plaintext).hexdigest(),
                "size_bytes": len(ciphertext),
                "media_type": "application/json",
                "wrapped_dek": wrapped_dek,
                "kek_ref": self._kms.kek_ref,
                "encryption_algorithm": "AES-256-GCM",
                "nonce_metadata": base64.b64encode(nonce).decode("ascii"),
                "schema_fingerprint": schema_fingerprint,
                "record_index": record_index,
                "retention_until": retention_until,
            },
        )
        if fail_after_upload:
            raise InjectedRawIngestCrash("crash after object upload before Receipt link")
        return self._store.link_receipt(journal_id)

    def recover(self) -> list[RawReceiptRef]:
        recovered: list[RawReceiptRef] = []
        for journal_id, row in list(self._store.journals.items()):
            if row["state"] == "OBJECT_STORED":
                recovered.append(self._store.link_receipt(journal_id))
        return recovered

    @classmethod
    def _field_paths(cls, value: Mapping[str, Any], prefix: str = "$") -> list[str]:
        paths: list[str] = []
        for key, item in value.items():
            path = f"{prefix}.{key}"
            if isinstance(item, Mapping):
                paths.extend(cls._field_paths(item, path))
            else:
                paths.append(path)
        return paths


class RawEvidenceReader:
    def __init__(
        self,
        store: InMemoryRawEvidenceStore,
        objects: ObjectStorePort,
        kms: EnvelopeKmsPort,
        cache: EphemeralRawCache,
    ) -> None:
        self._store = store
        self._objects = objects
        self._kms = kms
        self._cache = cache

    def read(
        self,
        *,
        principal: RawReadPrincipal,
        activation_id: UUID,
        request: RawFragmentRequest,
        allowed_receipt_ids: frozenset[UUID],
        allowed_field_paths: frozenset[str],
    ) -> RawFragmentHandle:
        receipt = self._store.receipts[request.receipt_id]
        allowed = (
            "RAW_EVIDENCE_READER" in principal.roles
            and receipt["deployment_id"] == principal.deployment_id
            and receipt["case_id"] == request.case_id
            and request.receipt_id in allowed_receipt_ids
            and set(request.field_paths).issubset(allowed_field_paths)
        )
        if not allowed:
            self._audit(principal, request, "DENIED")
            raise PermissionError("raw evidence permission denied")
        metadata = self._store.metadata[receipt["raw_object_id"]]
        if metadata["status"] != "STORED" or metadata["wrapped_dek"] is None:
            self._audit(principal, request, "BLOCKED")
            raise RawEvidenceBlocked("raw object is unavailable or cryptographically deleted")
        context = (
            f"{metadata['deployment_id']}:{metadata['case_id']}:{metadata['attempt_id']}"
        ).encode()
        try:
            dek = self._kms.unwrap(metadata["wrapped_dek"], context=context)
            nonce = base64.b64decode(metadata["nonce_metadata"])
            plaintext = AESGCM(dek).decrypt(
                nonce, self._objects.get(metadata["internal_object_locator"]), context
            )
        except RawEvidenceBlocked:
            self._audit(principal, request, "BLOCKED")
            raise
        records = json.loads(plaintext)
        index = {f"record:{number}": record for number, record in enumerate(records)}
        selected: dict[str, dict[str, Any]] = {}
        field_digests: dict[str, str] = {}
        for selector in request.record_selectors:
            if selector not in index:
                raise KeyError(selector)
            selected[selector] = {}
            for path in request.field_paths:
                value = self._field_value(index[selector], path)
                selected[selector][path] = value
                field_digests[f"{selector}:{path}"] = canonical_digest(value)
        content = json.dumps(selected, sort_keys=True, separators=(",", ":"))
        fragment = self._cache.put(
            activation_id=activation_id,
            receipt_id=request.receipt_id,
            content_json_string=content,
            field_digests=field_digests,
        )
        self._audit(principal, request, "ALLOWED")
        return RawFragmentHandle(
            fragment_handle=fragment.handle,
            receipt_id=request.receipt_id,
            content_sha256=fragment.content_sha256,
            field_digests=field_digests,
            record_count=len(selected),
            truncated=False,
        )

    def _audit(
        self, principal: RawReadPrincipal, request: RawFragmentRequest, result: str
    ) -> None:
        self._store.access_audit.append(
            {
                "access_id": str(new_uuid7()),
                "deployment_id": str(principal.deployment_id),
                "case_id": str(request.case_id),
                "receipt_id": str(request.receipt_id),
                "actor_id": principal.actor_id,
                "purpose": request.purpose,
                "selector_digest": canonical_digest(request.record_selectors),
                "field_path_digest": canonical_digest(request.field_paths),
                "result": result,
            }
        )

    @staticmethod
    def _field_value(record: Mapping[str, Any], path: str) -> Any:
        value: Any = record
        for component in path.removeprefix("$.").split("."):
            value = value[component]
        return value


class GatewayRawEvidenceHandler:
    """CTX-03 adapter returning only a temporary handle and integrity metadata."""

    def __init__(
        self,
        reader: RawEvidenceReader,
        principal: RawReadPrincipal,
        *,
        allowed_receipt_ids: frozenset[UUID],
        allowed_field_paths: frozenset[str],
    ) -> None:
        self._reader = reader
        self._principal = principal
        self._allowed_receipt_ids = allowed_receipt_ids
        self._allowed_field_paths = allowed_field_paths

    def __call__(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        request = RawFragmentRequest.model_validate(
            {
                "case_id": context.case_id,
                "receipt_id": payload["receipt_id"],
                "record_selectors": payload["record_selectors"],
                "field_paths": payload["field_paths"],
                "purpose": payload["purpose"],
            }
        )
        handle = self._reader.read(
            principal=self._principal,
            activation_id=context.activation_id,
            request=request,
            allowed_receipt_ids=self._allowed_receipt_ids,
            allowed_field_paths=self._allowed_field_paths,
        )
        context.pending_raw_handle = handle.fragment_handle
        return handle.model_dump(mode="json")


class RetentionWorker:
    def __init__(
        self, store: InMemoryRawEvidenceStore, objects: ObjectStorePort
    ) -> None:
        self._store = store
        self._objects = objects

    def set_hold(
        self, raw_object_id: UUID, *, actor_id: str, reason: str, effect_key: str
    ) -> UUID:
        existing = next(
            (row for row in self._store.holds.values() if row["effect_key"] == effect_key), None
        )
        if existing is not None:
            return existing["hold_id"]
        hold_id = new_uuid7()
        self._store.holds[hold_id] = {
            "hold_id": hold_id,
            "raw_object_id": raw_object_id,
            "actor_id": actor_id,
            "reason": reason,
            "effect_key": effect_key,
            "released_at": None,
        }
        return hold_id

    def release_hold(self, hold_id: UUID) -> None:
        self._store.holds[hold_id]["released_at"] = datetime.now(UTC)

    def set_dependencies(
        self,
        raw_object_id: UUID,
        *,
        active_case: bool = False,
        open_review: bool = False,
        asset_dependency: bool = False,
    ) -> None:
        self._store.dependencies[raw_object_id] = {
            "active_case": active_case,
            "open_review": open_review,
            "asset_dependency": asset_dependency,
        }

    def sweep(self, now: datetime) -> list[UUID]:
        deleted: list[UUID] = []
        for raw_object_id, metadata in list(self._store.metadata.items()):
            if metadata["status"] == "DELETED" or metadata["retention_until"] > now:
                continue
            if any(
                hold["raw_object_id"] == raw_object_id and hold["released_at"] is None
                for hold in self._store.holds.values()
            ):
                continue
            if any(self._store.dependencies.get(raw_object_id, {}).values()):
                continue
            metadata["status"] = "DELETE_PENDING"
            try:
                self._objects.delete(metadata["internal_object_locator"])
            except OSError:
                continue
            metadata["wrapped_dek"] = None
            metadata["status"] = "DELETED"
            metadata["deleted_at"] = now
            tombstone_id = new_uuid7()
            self._store.tombstones[raw_object_id] = {
                "tombstone_id": tombstone_id,
                "raw_object_id": raw_object_id,
                "deployment_id": metadata["deployment_id"],
                "case_id": metadata["case_id"],
                "ciphertext_sha256": metadata["ciphertext_sha256"],
                "plaintext_sha256": metadata["plaintext_sha256"],
                "deleted_at": now,
                "reason": "RETENTION_EXPIRED",
            }
            deleted.append(raw_object_id)
        return deleted
