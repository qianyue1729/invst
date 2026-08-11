# pyright: reportUnknownMemberType=false
# pyright: reportArgumentType=false
"""Deep Agents harness with no ambient filesystem, execution, memory or subagents."""

from typing import Any

from deepagents import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    create_deep_agent,
    register_harness_profile,
)
from langchain_core.language_models.chat_models import BaseChatModel

from invst.app.alert_tracing_agent.middleware import (
    ActivationBudgetMiddleware,
    AuditMiddleware,
    EphemeralRawBridgeMiddleware,
    GatewayOnlyToolFirewallMiddleware,
    PhaseContractMiddleware,
    StateConstraintMiddleware,
)
from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    EphemeralRawCache,
    ModelAuditSink,
)
from invst.app.alert_tracing_agent.tools import (
    TOOL_ARGUMENTS,
    GatewayToolExecutor,
    bind_tool_context,
    create_gateway_tools,
)
from invst.contracts.skills import ActivationFinal
from invst.prompts import PromptBundle

AMBIENT_TOOLS = frozenset(
    {
        "ls",
        "read_file",
        "write_file",
        "edit_file",
        "delete",
        "glob",
        "grep",
        "execute",
        "write_todos",
        "read_todos",
    }
)


class AlertTracingHarness:
    def __init__(
        self,
        *,
        model: BaseChatModel,
        provider_key: str,
        executor: GatewayToolExecutor,
        prompts: PromptBundle,
        raw_cache: EphemeralRawCache,
        audit_sink: ModelAuditSink,
        interactive: bool = False,
    ) -> None:
        register_harness_profile(
            provider_key,
            HarnessProfile(
                excluded_tools=AMBIENT_TOOLS,
                general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
            ),
        )
        self.tools = create_gateway_tools(executor)
        if {tool.name for tool in self.tools} != {name.value for name in TOOL_ARGUMENTS}:
            raise RuntimeError("Gateway Tool registry is incomplete")
        self.graph = create_deep_agent(
            model=model,
            tools=self.tools,
            system_prompt=prompts.core_policy + "\n\n" + prompts.sop,
            middleware=(
                StateConstraintMiddleware(),
                GatewayOnlyToolFirewallMiddleware(),
                PhaseContractMiddleware(prompts),
                EphemeralRawBridgeMiddleware(raw_cache),
                ActivationBudgetMiddleware(),
                AuditMiddleware(audit_sink, prompts),
            ),
            subagents=[],
            skills=None,
            memory=None,
            permissions=[],
            backend=None,
            interrupt_on=None,
            response_format=None if interactive else ActivationFinal,
            checkpointer=None,
            store=None,
            name="alert-tracing-agent",
        )
        tool_node = self.graph.nodes["tools"].bound
        registered = set(getattr(tool_node, "tools_by_name", {}))
        known = {name.value for name in TOOL_ARGUMENTS} | AMBIENT_TOOLS
        unknown = registered - known
        if unknown:
            raise RuntimeError(f"unknown Deep Agents Tools bypass the firewall: {sorted(unknown)}")

    def invoke(
        self,
        inputs: dict[str, Any],
        context: ActivationRuntimeContext,
    ) -> dict[str, Any]:
        with bind_tool_context(context):
            return self.graph.invoke(inputs, context=context)
