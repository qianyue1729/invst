"""Composable deterministic system used by the approved-asset tracer bullet."""

from dataclasses import dataclass
from uuid import UUID

from invst.adapters.alerting import FakeAlertEscalationAdapter
from invst.adapters.postgres import MemoryCanonicalRepository, PostgresCanonicalRepository
from invst.app.activation_scheduler import ActivationScheduler, BoundaryCheckpointStore
from invst.app.supervisor import SupervisorFacade
from invst.application.gateway import GatewayService
from invst.application.ids import new_uuid7
from invst.release import AutoEscalationGate
from invst.workers.query import QueryWorker
from invst.workers.query.fakes import (
    FakeIntentCompiler,
    FakeKms,
    FakeObjectStore,
    FakeReadonlyMcp,
)


@dataclass(frozen=True, slots=True)
class ApprovedFixture:
    deployment_id: UUID
    data_source_instance_id: UUID
    capability_snapshot_id: UUID
    asset_bundle_version_id: UUID
    autonomy_policy_version_id: UUID
    strategy_version_ref: str


class TestSystem:
    __test__ = False

    def __init__(
        self,
        *,
        fixture: ApprovedFixture,
        repository: MemoryCanonicalRepository | PostgresCanonicalRepository,
        supervisor: SupervisorFacade,
        scheduler: ActivationScheduler,
        query_worker: QueryWorker,
        checkpoints: BoundaryCheckpointStore,
        alert_adapter: FakeAlertEscalationAdapter,
    ) -> None:
        self.fixture = fixture
        self.repository = repository
        self.supervisor = supervisor
        self.scheduler = scheduler
        self.query_worker = query_worker
        self.checkpoints = checkpoints
        self.alert_adapter = alert_adapter

    def run_until_terminal(self, task_id: UUID) -> None:
        for _ in range(10):
            if self.supervisor.check_alert_tracing(task_id).lifecycle_status == "TERMINAL":
                return
            self.scheduler.run_next_activation()
            self.query_worker.run_next_action()
        raise TimeoutError("deterministic alert tracing did not reach a terminal state")


def create_test_system(
    repository: MemoryCanonicalRepository | PostgresCanonicalRepository | None = None,
) -> TestSystem:
    fixture = ApprovedFixture(
        deployment_id=new_uuid7(),
        data_source_instance_id=new_uuid7(),
        capability_snapshot_id=new_uuid7(),
        asset_bundle_version_id=new_uuid7(),
        autonomy_policy_version_id=new_uuid7(),
        strategy_version_ref="strategy-approved-v1",
    )
    repository = repository or MemoryCanonicalRepository()
    repository.seed_approved_fixture(fixture)
    checkpoints = BoundaryCheckpointStore()
    alert_adapter = FakeAlertEscalationAdapter()
    object_store = FakeObjectStore()
    gateway = GatewayService(
        repository,
        FakeIntentCompiler(),
        object_store,
        alert_adapter,
        AutoEscalationGate(
            enabled=True,
            allowed_asset_version_ids=frozenset({fixture.asset_bundle_version_id}),
        ),
        strategy_version_ref=fixture.strategy_version_ref,
    )
    scheduler = ActivationScheduler(repository, gateway, checkpoints)
    query_worker = QueryWorker(repository, FakeReadonlyMcp(), object_store, FakeKms())
    supervisor = SupervisorFacade(
        repository,
        deployment_id=fixture.deployment_id,
        main_thread_id="main-test-thread",
    )
    return TestSystem(
        fixture=fixture,
        repository=repository,
        supervisor=supervisor,
        scheduler=scheduler,
        query_worker=query_worker,
        checkpoints=checkpoints,
        alert_adapter=alert_adapter,
    )
