# Shadow rollout runbook

Shadow mode uses authorized read-only connections and produces an internal report for analyst comparison. It never calls the alert escalation adapter and cannot close alerts.

1. Pin the approved asset, autonomy policy, model profile, prompt bundle, budgets, connection fingerprint, and retention policy for the cohort.
2. Keep `AUTO_ESCALATION_ENABLED=false`; verify the auto-escalation allowlist is empty.
3. Run the known-good approved fixture and the unknown-platform candidate fixture. Candidate conclusions must enter `WAITING_HUMAN`.
4. Compare each report with the analyst result and sample its receipt/raw bindings using a separately authorized raw-reader role.
5. Record structured-output success, binding rejection, causal-boundary violations, tokens, latency, query rows/bytes/cost, and analyst agreement.
6. Stop the cohort for any P0/P1 security or consistency finding, raw-data leak, unauthorized Tool reachability, or external side effect.
7. Human owners approve thresholds, real provider configuration, reviewer roles, retention, the exact asset version, and finally the reversible escalation switch.

Rollback disables new case creation and `AUTO_ESCALATION_ENABLED`. In-flight canonical facts are retained. Revocation is forward-only; unknown provider outcomes require manual reconciliation.
