"""Composable deterministic system used by the approved-asset tracer bullet."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from invst.adapters.alerting import FakeAlertEscalationAdapter
from invst.adapters.postgres import (
    MemoryCanonicalRepository,
    PostgresBudgetLedger,
    PostgresCanonicalRepository,
    PostgresQueryBudgetController,
)
from invst.app.activation_scheduler import ActivationScheduler, BoundaryCheckpointStore
from invst.app.supervisor import SupervisorFacade
from invst.application.gateway import GatewayService
from invst.application.ids import new_uuid7
from invst.domain.query import BudgetResource
from invst.release import AutoEscalationGate
from invst.testing.query_budget import InMemoryQueryBudgetController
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
        gateway: GatewayService,
        query_worker: QueryWorker,
        query_budget: Any,
        checkpoints: BoundaryCheckpointStore,
        alert_adapter: FakeAlertEscalationAdapter,
    ) -> None:
        self.fixture = fixture
        self.repository = repository
        self.supervisor = supervisor
        self.scheduler = scheduler
        self.gateway = gateway
        self.query_worker = query_worker
        self.query_budget = query_budget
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
    query_limits = {
        BudgetResource.CALLS: 40,
        BudgetResource.ROWS: 400,
        BudgetResource.BYTES: 4_194_304,
        BudgetResource.COST_UNITS: 40,
    }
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
        query_budget_limits={
            **{resource.value.lower(): value for resource, value in query_limits.items()},
            "actions": 40,
        },
    )
    scheduler = ActivationScheduler(repository, gateway, checkpoints)
    query_budget = (
        PostgresQueryBudgetController(
            PostgresBudgetLedger(repository.dsn), case_limits=query_limits
        )
        if isinstance(repository, PostgresCanonicalRepository)
        else InMemoryQueryBudgetController(case_limits=query_limits)
    )
    query_worker = QueryWorker(
        repository,
        FakeReadonlyMcp(),
        object_store,
        FakeKms(),
        budget=query_budget,
    )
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
        gateway=gateway,
        query_worker=query_worker,
        query_budget=query_budget,
        checkpoints=checkpoints,
        alert_adapter=alert_adapter,
    )
