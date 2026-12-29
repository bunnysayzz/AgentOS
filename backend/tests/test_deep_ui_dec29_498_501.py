"""Dec 29 deep-UI batch: provider outage fallback (#498), artifact
content-type healing (#494)."""

from app.services.artifact_service import infer_content_type
from app.services.provider_metadata import (
    get_fallback_chain,
    is_provider_outage_error,
)


def test_provider_outage_errors_fall_through():
    assert is_provider_outage_error(
        "AgentRouter is having server issues (HTTP 502). Try again shortly."
    )
    assert is_provider_outage_error("Couldn't reach Mistral. Try again in a moment.")
    assert is_provider_outage_error("Groq timed out. Try again in a moment.")
    assert is_provider_outage_error("request failed (HTTP 503)")


def test_request_errors_are_not_outages():
    assert not is_provider_outage_error(
        "OpenAI rejected the request (HTTP 400). Try a different prompt."
    )
    assert not is_provider_outage_error("")
    assert not is_provider_outage_error("model not found (HTTP 404)")


def test_fallback_chain_includes_custom_configured_provider():
    chain = get_fallback_chain(["agentrouter", "my-custom-provider"])
    assert "my-custom-provider" in chain
    assert chain.index("agentrouter") < chain.index("my-custom-provider")


def test_artifact_content_type_heals_by_extension():
    assert infer_content_type("report.pdf", "text/plain") == "application/pdf"
    assert infer_content_type("report.pdf", None) == "application/pdf"
    assert infer_content_type("notes.txt", "text/plain") == "text/plain"
    # An explicit specific type stays.
    assert infer_content_type("report.pdf", "application/pdf") == "application/pdf"
    assert infer_content_type("data.bin", "application/zip") == "application/zip"
