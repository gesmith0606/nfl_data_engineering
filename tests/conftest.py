"""Suite-wide fixtures."""

import pytest


@pytest.fixture(autouse=True)
def _isolate_llm_cost_ledger(tmp_path_factory, monkeypatch):
    """Keep test runs out of the tracked LLM cost ledger.

    ``SentimentPipeline`` builds a default ``CostLog()`` when none is injected,
    and that default is ``data/ops/llm_costs/`` -- a tracked directory. Tests
    that drove the pipeline with a fake Claude client wrote one fake record
    per call there (500 in / 200 out tokens, $0.0015); 188 of them were
    committed as if they were production telemetry. Every test now gets a
    throwaway ledger unless it passes its own ``base_dir``.
    """
    monkeypatch.setenv("LLM_COST_LOG_DIR", str(tmp_path_factory.mktemp("llm_costs")))


@pytest.fixture(autouse=True)
def _no_claude_subscription_token(monkeypatch):
    """Never let a developer's exported subscription token reach a test.

    With ``CLAUDE_CODE_OAUTH_TOKEN`` set and ``claude`` on PATH, the sentiment
    clients build a ``ClaudeCliClient``, so tests that only unset
    ``ANTHROPIC_API_KEY`` to force the rule path would start real
    ``claude -p`` calls. Tests that need the token set it themselves.
    """
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
