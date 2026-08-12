"""Provider-reported token usage is preserved exactly in model audit records."""

from langchain_core.messages import AIMessage

from invst.app.alert_tracing_agent.middleware import _message_token_usage


def test_langchain_usage_metadata_is_counted() -> None:
    message = AIMessage(
        content="done",
        usage_metadata={"input_tokens": 123, "output_tokens": 45, "total_tokens": 168},
    )

    assert _message_token_usage([message]) == (123, 45)


def test_legacy_provider_token_usage_is_counted_without_estimation() -> None:
    message = AIMessage(
        content="done",
        response_metadata={"token_usage": {"prompt_tokens": 12, "completion_tokens": 7}},
    )

    assert _message_token_usage([message]) == (12, 7)
    assert _message_token_usage([AIMessage(content="usage omitted")]) == (0, 0)
