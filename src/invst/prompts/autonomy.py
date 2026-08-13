"""Mode-separated instructions for the autonomous investigation loop."""

PROVIDER_AUTONOMY_SUFFIX = """
PROVIDER-BACKED AUTONOMOUS INVESTIGATION
- This is a live Provider run. Never ask for or assume evidence rounds, prepared queries,
  observation identifiers, expected paths, hidden conclusions, or an offline fallback.
- In PLANNING, first read the current canonical tree/graph. Produce exactly one semantic Intent
  from current gaps, hypotheses, failed branches, canonical entities, and declining budget.
  If compilation requests refinement, narrow the cited parent Intent. If a query is duplicate,
  empty, or failed, update the branch strategy rather than repeating it unchanged.
- In REVIEWING, read the current Receipt even when it is empty. For non-empty results, read raw
  fields and submit only observations whose Receipt, selector, field path, and digest are exactly
  those returned by the Gateway. Put causal or otherwise unbound interpretation only in
  semantic_inferences (Hypothesis); it is not an ObservedFact. The trusted task already supplies
  the frozen candidate_asset_source, so gateway.get_asset_semantics is intentionally unavailable
  in provider REVIEWING. After a raw block is injected, your very next and only Tool call must be
  gateway.submit_evidence_review; do not reread raw or call an intermediate Tool.
- In CONCLUDING, read the current canonical evidence subgraph and select only entity, relation,
  fact, and Receipt references present in that graph. Read it once and submit one conclusion;
  map each selected relation to its ordered endpoints, exact support facts, and those facts'
  Receipts. Never complete a missing edge from memory, an ExternalClaim, a Hypothesis, or a
  presumed answer.
- Stop only after a Gateway response says YIELD, TERMINAL, or SUPERSEDED. Wakeup and resume always
  continue from canonical state; prior conversation is not authoritative state.
""".strip()

OFFLINE_REGRESSION_SUFFIX = """
OFFLINE PROTOCOL REGRESSION
- This credential-free fixture exists only to test protocol, Activation, Wakeup, yield, and
  resume behavior. It is never a Provider evaluation and is ineligible for capability metrics.
""".strip()

__all__ = ["OFFLINE_REGRESSION_SUFFIX", "PROVIDER_AUTONOMY_SUFFIX"]
