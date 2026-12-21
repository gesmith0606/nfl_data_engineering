"""Tests for the headless Claude Code backend (``ClaudeCliClient``).

No real ``claude`` process is ever started: the subprocess runner is
injected, and availability checks monkeypatch env + ``shutil.which``.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.sentiment.processing import claude_cli_client as cli_mod
from src.sentiment.processing.claude_cli_client import (
    DEFAULT_SYSTEM_PROMPT,
    ClaudeCliClient,
    ClaudeCliError,
    claude_cli_available,
    llm_backend_available,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_TOKEN_VALUE = "dummy-subscription-token-for-tests"


class _Recorder:
    """Fake ``subprocess.run`` that records the call and returns canned output."""

    def __init__(
        self,
        stdout: str = "",
        returncode: int = 0,
        exc: Exception = None,
    ) -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.exc = exc
        self.calls: List[Dict[str, Any]] = []

    def __call__(self, argv: List[str], **kwargs: Any) -> Any:
        record = {"argv": list(argv), **kwargs}
        # Capture the system prompt while the temp file still exists.
        idx = argv.index("--system-prompt-file")
        record["system_text"] = Path(argv[idx + 1]).read_text(encoding="utf-8")
        record["cwd_listing"] = os.listdir(kwargs["cwd"])
        self.calls.append(record)
        if self.exc is not None:
            raise self.exc
        return subprocess.CompletedProcess(
            argv, self.returncode, stdout=self.stdout, stderr="boom"
        )


def _ok_stdout(text: str = '[{"player_name": "X"}]', **usage: int) -> str:
    base_usage = {
        "input_tokens": 11,
        "output_tokens": 22,
        "cache_read_input_tokens": 33,
        "cache_creation_input_tokens": 44,
    }
    base_usage.update(usage)
    return json.dumps(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": text,
            "usage": base_usage,
            "total_cost_usd": 0.001,
        }
    )


def _user(content: Any = "hello") -> List[Dict[str, Any]]:
    return [{"role": "user", "content": content}]


# ---------------------------------------------------------------------------
# Success path
# ---------------------------------------------------------------------------


def test_success_returns_text_and_usage() -> None:
    runner = _Recorder(stdout=_ok_stdout())
    client = ClaudeCliClient(runner=runner)
    resp = client.messages.create(
        model="claude-haiku-4-5", max_tokens=512, messages=_user("body text")
    )
    assert resp.content[0].text == '[{"player_name": "X"}]'
    assert resp.usage.input_tokens == 11
    assert resp.usage.output_tokens == 22
    assert resp.usage.cache_read_input_tokens == 33
    assert resp.usage.cache_creation_input_tokens == 44

    call = runner.calls[0]
    assert call["input"] == "body text"
    argv = call["argv"]
    assert argv[0].endswith("claude")
    assert argv[argv.index("--model") + 1] == "claude-haiku-4-5"
    assert call["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "512"
    assert call["timeout"] == 180


def test_api_key_is_not_passed_to_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stale API key in the env would outrank the subscription token."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "stale-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "stale-auth")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sub-token")
    runner = _Recorder(stdout=_ok_stdout())
    ClaudeCliClient(runner=runner).messages.create(
        model="claude-haiku-4-5", max_tokens=64, messages=_user()
    )
    env = runner.calls[0]["env"]
    assert "ANTHROPIC_API_KEY" not in env
    assert "ANTHROPIC_AUTH_TOKEN" not in env
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "sub-token"


def test_missing_usage_defaults_to_zero() -> None:
    payload = json.dumps({"type": "result", "is_error": False, "result": "ok"})
    client = ClaudeCliClient(runner=_Recorder(stdout=payload))
    resp = client.messages.create(model="m", max_tokens=10, messages=_user())
    assert resp.content[0].text == "ok"
    assert resp.usage.input_tokens == 0
    assert resp.usage.output_tokens == 0
    assert resp.usage.cache_read_input_tokens == 0
    assert resp.usage.cache_creation_input_tokens == 0


def test_system_list_is_flattened_and_cache_control_ignored() -> None:
    runner = _Recorder(stdout=_ok_stdout())
    client = ClaudeCliClient(runner=runner)
    system = [
        {"type": "text", "text": "PREFIX", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "ROSTER", "cache_control": {"type": "ephemeral"}},
    ]
    client.messages.create(model="m", max_tokens=10, system=system, messages=_user())
    text = runner.calls[0]["system_text"]
    assert "PREFIX" in text and "ROSTER" in text
    assert text.index("PREFIX") < text.index("ROSTER")
    assert "cache_control" not in text and "ephemeral" not in text


def test_system_string_passed_through() -> None:
    runner = _Recorder(stdout=_ok_stdout())
    ClaudeCliClient(runner=runner).messages.create(
        model="m", max_tokens=10, system="SYS", messages=_user()
    )
    assert runner.calls[0]["system_text"] == "SYS"


def test_default_system_prompt_when_none() -> None:
    runner = _Recorder(stdout=_ok_stdout())
    ClaudeCliClient(runner=runner).messages.create(
        model="m", max_tokens=10, messages=_user()
    )
    assert runner.calls[0]["system_text"] == DEFAULT_SYSTEM_PROMPT
    assert DEFAULT_SYSTEM_PROMPT.strip()


def test_temp_files_cleaned_up() -> None:
    runner = _Recorder(stdout=_ok_stdout())
    ClaudeCliClient(runner=runner).messages.create(
        model="m", max_tokens=10, messages=_user()
    )
    call = runner.calls[0]
    assert not os.path.exists(call["cwd"])
    argv = call["argv"]
    assert not os.path.exists(argv[argv.index("--system-prompt-file") + 1])


# ---------------------------------------------------------------------------
# Failure paths
# ---------------------------------------------------------------------------


def test_is_error_true_raises_even_with_success_subtype() -> None:
    payload = json.dumps(
        {
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "result": "Invalid API key · Please run /login",
        }
    )
    client = ClaudeCliClient(runner=_Recorder(stdout=payload))
    with pytest.raises(ClaudeCliError):
        client.messages.create(model="m", max_tokens=10, messages=_user())


def test_nonzero_exit_raises() -> None:
    client = ClaudeCliClient(runner=_Recorder(stdout=_ok_stdout(), returncode=1))
    with pytest.raises(ClaudeCliError):
        client.messages.create(model="m", max_tokens=10, messages=_user())


def test_timeout_raises_and_cleans_up() -> None:
    runner = _Recorder(exc=subprocess.TimeoutExpired(cmd="claude", timeout=5))
    client = ClaudeCliClient(runner=runner, timeout=5)
    with pytest.raises(ClaudeCliError):
        client.messages.create(model="m", max_tokens=10, messages=_user())
    assert runner.calls[0]["timeout"] == 5
    assert not os.path.exists(runner.calls[0]["cwd"])


def test_missing_binary_raises() -> None:
    client = ClaudeCliClient(runner=_Recorder(exc=FileNotFoundError("claude")))
    with pytest.raises(ClaudeCliError):
        client.messages.create(model="m", max_tokens=10, messages=_user())


def test_launches_resolved_path_not_bare_name(monkeypatch: pytest.MonkeyPatch) -> None:
    shim = r"C:\\npm\\claude.cmd"
    monkeypatch.setattr(cli_mod.shutil, "which", lambda name: shim)
    runner = _Recorder(stdout=_ok_stdout())
    ClaudeCliClient(runner=runner).messages.create(
        model="m", max_tokens=10, messages=_user()
    )
    assert runner.calls[0]["argv"][0] == shim


def test_os_error_on_launch_raises_cli_error() -> None:
    client = ClaudeCliClient(runner=_Recorder(exc=PermissionError("denied")))
    with pytest.raises(ClaudeCliError):
        client.messages.create(model="m", max_tokens=10, messages=_user())


def test_subprocess_uses_explicit_utf8_decoding() -> None:
    runner = _Recorder(stdout=_ok_stdout())
    ClaudeCliClient(runner=runner).messages.create(
        model="m", max_tokens=10, messages=_user()
    )
    call = runner.calls[0]
    assert call["encoding"] == "utf-8"
    assert call["errors"] == "replace"


def test_bad_json_raises() -> None:
    client = ClaudeCliClient(runner=_Recorder(stdout="not json at all"))
    with pytest.raises(ClaudeCliError):
        client.messages.create(model="m", max_tokens=10, messages=_user())


def test_non_object_json_raises() -> None:
    client = ClaudeCliClient(runner=_Recorder(stdout="[1, 2]"))
    with pytest.raises(ClaudeCliError):
        client.messages.create(model="m", max_tokens=10, messages=_user())


def test_error_message_never_contains_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", _TOKEN_VALUE)
    client = ClaudeCliClient(runner=_Recorder(stdout="garbage", returncode=2))
    with pytest.raises(ClaudeCliError) as excinfo:
        client.messages.create(model="m", max_tokens=10, messages=_user())
    assert _TOKEN_VALUE not in str(excinfo.value)
    assert "CLAUDE_CODE_OAUTH_TOKEN=" not in str(excinfo.value)


def test_error_is_runtime_error() -> None:
    assert issubclass(ClaudeCliError, RuntimeError)


@pytest.mark.parametrize(
    "messages",
    [
        [],
        [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}],
        [{"role": "user", "content": [{"type": "text", "text": "a"}]}],
        [{"role": "assistant", "content": "a"}],
    ],
)
def test_invalid_messages_raise_value_error(messages: List[Dict[str, Any]]) -> None:
    runner = _Recorder(stdout=_ok_stdout())
    with pytest.raises(ValueError):
        ClaudeCliClient(runner=runner).messages.create(
            model="m", max_tokens=10, messages=messages
        )
    assert runner.calls == []


# ---------------------------------------------------------------------------
# Security: untrusted article text must never reach tools / MCP / repo files
# ---------------------------------------------------------------------------


def test_security_flags_and_isolated_cwd() -> None:
    runner = _Recorder(stdout=_ok_stdout())
    ClaudeCliClient(runner=runner).messages.create(
        model="m", max_tokens=10, messages=_user()
    )
    call = runner.calls[0]
    argv = call["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in argv
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert "--disable-slash-commands" in argv
    assert "--no-session-persistence" in argv
    assert argv[argv.index("--output-format") + 1] == "json"
    assert "-p" in argv
    assert "--bare" not in argv
    # Prompt goes over stdin, never argv.
    assert "hello" not in argv
    # cwd is a fresh empty temp dir, not the repo.
    cwd = Path(call["cwd"]).resolve()
    assert cwd != _REPO_ROOT
    assert _REPO_ROOT not in cwd.parents
    assert call["cwd_listing"] == []


# ---------------------------------------------------------------------------
# Availability truth tables
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "token,binary,key,cli_ok,backend_ok,cred_ok",
    [
        (True, True, False, True, True, True),
        (True, False, False, False, False, True),
        (False, True, False, False, False, False),
        (False, False, True, False, True, True),
        (True, True, True, True, True, True),
        (False, False, False, False, False, False),
        (True, False, True, False, True, True),
    ],
)
def test_availability_truth_table(
    monkeypatch: pytest.MonkeyPatch,
    token: bool,
    binary: bool,
    key: bool,
    cli_ok: bool,
    backend_ok: bool,
    cred_ok: bool,
) -> None:
    if token:
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", _TOKEN_VALUE)
    else:
        monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    if key:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    else:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(
        cli_mod.shutil, "which", lambda name: "/usr/bin/claude" if binary else None
    )
    assert claude_cli_available() is cli_ok
    assert llm_backend_available() is backend_ok
    assert llm_backend_available(require_binary=False) is cred_ok


def test_empty_token_counts_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(cli_mod.shutil, "which", lambda name: "/usr/bin/claude")
    assert claude_cli_available() is False
    assert llm_backend_available() is False


# ---------------------------------------------------------------------------
# _build_client precedence (extractor + enrichment)
# ---------------------------------------------------------------------------


def _set_env(
    monkeypatch: pytest.MonkeyPatch, token: bool, binary: bool, key: bool
) -> None:
    if token:
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", _TOKEN_VALUE)
    else:
        monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    if key:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    else:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(
        cli_mod.shutil, "which", lambda name: "/usr/bin/claude" if binary else None
    )


class _FakeAnthropic:
    def __init__(self, api_key: str) -> None:
        self.api_key = api_key


@pytest.fixture
def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types

    mod = types.ModuleType("anthropic")
    mod.Anthropic = _FakeAnthropic  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "anthropic", mod)


def _builders() -> List[Any]:
    from src.sentiment.enrichment.llm_enrichment import LLMEnrichment
    from src.sentiment.processing.extractor import ClaudeExtractor

    return [ClaudeExtractor, LLMEnrichment]


@pytest.mark.parametrize("cls_index", [0, 1])
def test_build_client_token_and_binary_wins(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: None, cls_index: int
) -> None:
    _set_env(monkeypatch, token=True, binary=True, key=True)
    obj = _builders()[cls_index]()
    assert isinstance(obj._client, ClaudeCliClient)


@pytest.mark.parametrize("cls_index", [0, 1])
def test_build_client_key_only_uses_sdk(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: None, cls_index: int
) -> None:
    _set_env(monkeypatch, token=False, binary=True, key=True)
    obj = _builders()[cls_index]()
    assert isinstance(obj._client, _FakeAnthropic)
    assert obj._client.api_key == "test-key"


@pytest.mark.parametrize("cls_index", [0, 1])
def test_build_client_token_without_binary_falls_to_sdk(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: None, cls_index: int
) -> None:
    _set_env(monkeypatch, token=True, binary=False, key=True)
    obj = _builders()[cls_index]()
    assert isinstance(obj._client, _FakeAnthropic)


@pytest.mark.parametrize("cls_index", [0, 1])
def test_build_client_neither_returns_none(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: None, cls_index: int
) -> None:
    _set_env(monkeypatch, token=False, binary=False, key=False)
    obj = _builders()[cls_index]()
    assert obj._client is None
