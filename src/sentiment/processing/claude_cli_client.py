"""Headless Claude Code backend for the sentiment LLM calls.

``ClaudeCliClient`` runs the same prompts the Anthropic SDK path sends, but
through ``claude -p`` authenticated by a Claude subscription token
(``CLAUDE_CODE_OAUTH_TOKEN``), so the pipeline can run with no
``ANTHROPIC_API_KEY``. It duck-types the ``ClaudeClient`` Protocol from
``extractor.py`` (``client.messages.create(...)`` returning an object with
``.content[0].text`` and ``.usage``).

Security: article and Reddit text is untrusted input. Every call runs with no
tools, no MCP servers, no skills / slash commands, no settings files and a
fresh empty working directory, so a prompt injection has nothing to act on.
``--bare`` is deliberately NOT used: it disables OAuth authentication.

This module must not import from ``extractor.py`` (extractor imports it).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Union

logger = logging.getLogger(__name__)

TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
API_KEY_ENV = "ANTHROPIC_API_KEY"
CLAUDE_BINARY = "claude"
DEFAULT_TIMEOUT_SEC = 180
DEFAULT_SYSTEM_PROMPT = (
    "You are a precise text-analysis assistant. "
    "Follow the user's instructions exactly."
)


class ClaudeCliError(RuntimeError):
    """Raised when a ``claude -p`` call fails (exit code, timeout, bad output)."""


@dataclass(frozen=True)
class _TextBlock:
    """One content block, mirroring the SDK's ``TextBlock.text``."""

    text: str


@dataclass(frozen=True)
class _Usage:
    """Token counts, mirroring the SDK's ``Usage`` attributes."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass(frozen=True)
class _Response:
    """Minimal stand-in for the SDK's ``Message`` response."""

    content: List[_TextBlock]
    usage: _Usage = field(default_factory=_Usage)


def claude_cli_available() -> bool:
    """Return True iff the subscription token is set and ``claude`` is on PATH.

    Returns:
        Whether the headless Claude Code backend can be used.
    """
    return bool(os.environ.get(TOKEN_ENV)) and shutil.which(CLAUDE_BINARY) is not None


def llm_backend_available(require_binary: bool = True) -> bool:
    """Return True iff some LLM backend (CLI or SDK) has what it needs.

    Args:
        require_binary: When False, only credentials are checked (the token
            or the API key is set), not whether the ``claude`` binary is
            installed. Used by gates that run on a runner without the CLI.

    Returns:
        Whether LLM extraction / enrichment can run.
    """
    if os.environ.get(API_KEY_ENV):
        return True
    if require_binary:
        return claude_cli_available()
    return bool(os.environ.get(TOKEN_ENV))


def _flatten_system(system: Optional[Union[str, List[Dict[str, Any]]]]) -> str:
    """Collapse an SDK-style ``system`` argument into one prompt string.

    Args:
        system: None, a string, or a list of ``{"type": "text", "text": ...}``
            blocks (``cache_control`` keys are ignored).

    Returns:
        The system prompt text; ``DEFAULT_SYSTEM_PROMPT`` when None/empty.
    """
    if system is None:
        return DEFAULT_SYSTEM_PROMPT
    if isinstance(system, str):
        return system or DEFAULT_SYSTEM_PROMPT
    parts = [str(block.get("text", "")) for block in system if block.get("text")]
    return "\n\n".join(parts) or DEFAULT_SYSTEM_PROMPT


def _single_user_text(messages: List[Dict[str, Any]]) -> str:
    """Return the text of the only user message, or raise ``ValueError``.

    Args:
        messages: SDK-style messages list.

    Returns:
        The user message content string.

    Raises:
        ValueError: unless there is exactly one ``user`` message whose
            content is a string.
    """
    if len(messages) != 1:
        raise ValueError("ClaudeCliClient supports exactly one user message")
    msg = messages[0]
    if msg.get("role") != "user" or not isinstance(msg.get("content"), str):
        raise ValueError("ClaudeCliClient needs one user message with string content")
    return msg["content"]


class _Messages:
    """The ``client.messages`` namespace exposing ``create(...)``."""

    def __init__(self, owner: "ClaudeCliClient") -> None:
        self._owner = owner

    def create(
        self,
        model: str,
        max_tokens: int,
        messages: List[Dict[str, Any]],
        system: Optional[Union[str, List[Dict[str, Any]]]] = None,
        **_: Any,
    ) -> _Response:
        """Run one prompt through ``claude -p``; see ``ClaudeCliClient.call``."""
        return self._owner.call(
            model=model, max_tokens=max_tokens, messages=messages, system=system
        )


class ClaudeCliClient:
    """``ClaudeClient``-compatible client backed by headless Claude Code.

    Attributes:
        messages: Namespace with ``create(model=, max_tokens=, system=,
            messages=)``, matching ``anthropic.Anthropic().messages``.
    """

    def __init__(
        self,
        timeout: int = DEFAULT_TIMEOUT_SEC,
        runner: Optional[Callable[..., Any]] = None,
    ) -> None:
        """Initialise the client.

        Args:
            timeout: Seconds before a single ``claude -p`` call is killed.
            runner: ``subprocess.run``-compatible callable (injectable so
                tests never start a real process).
        """
        self.timeout = timeout
        self._runner = runner if runner is not None else subprocess.run
        self.messages = _Messages(self)

    def call(
        self,
        model: str,
        max_tokens: int,
        messages: List[Dict[str, Any]],
        system: Optional[Union[str, List[Dict[str, Any]]]] = None,
    ) -> _Response:
        """Send one prompt to ``claude -p`` and return an SDK-shaped response.

        Args:
            model: Claude model id passed to ``--model``.
            max_tokens: Output cap, passed as ``CLAUDE_CODE_MAX_OUTPUT_TOKENS``.
            messages: Exactly one user message with string content.
            system: None, a string, or a list of SDK text blocks.

        Returns:
            Response with ``.content[0].text`` and ``.usage``.

        Raises:
            ValueError: on an unsupported ``messages`` shape.
            ClaudeCliError: on non-zero exit, timeout, missing binary,
                non-JSON output, or ``is_error: true``.
        """
        user_text = _single_user_text(messages)
        system_text = _flatten_system(system)

        workdir = tempfile.mkdtemp(prefix="claude-cli-cwd-")
        fd, system_path = tempfile.mkstemp(prefix="claude-cli-sys-", suffix=".txt")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(system_text)
            argv = [
                # Resolved path so a Windows npm ``claude.cmd`` shim launches.
                shutil.which(CLAUDE_BINARY) or CLAUDE_BINARY,
                "-p",
                "--model",
                model,
                "--system-prompt-file",
                system_path,
                "--tools",
                "",
                "--output-format",
                "json",
                "--no-session-persistence",
                "--strict-mcp-config",
                "--setting-sources",
                "",
                "--disable-slash-commands",
            ]
            env = dict(os.environ)
            # Claude Code prefers an API key over the subscription token, so
            # a stale key left in the environment as the SDK fallback would
            # be used (and 401) instead of the token this backend is for.
            for name in (API_KEY_ENV, "ANTHROPIC_AUTH_TOKEN"):
                env.pop(name, None)
            env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(max_tokens)
            try:
                proc = self._runner(
                    argv,
                    input=user_text,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    cwd=workdir,
                    env=env,
                    timeout=self.timeout,
                )
            except subprocess.TimeoutExpired as exc:
                raise ClaudeCliError(
                    f"claude -p timed out after {self.timeout}s"
                ) from exc
            except FileNotFoundError as exc:
                raise ClaudeCliError("claude binary not found on PATH") from exc
            except OSError as exc:
                raise ClaudeCliError(
                    f"claude binary could not be launched: {exc}"
                ) from exc
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
            try:
                os.remove(system_path)
            except OSError:
                pass

        return self._parse(proc)

    @staticmethod
    def _parse(proc: Any) -> _Response:
        """Turn a finished process into a response, or raise ``ClaudeCliError``.

        Args:
            proc: ``CompletedProcess``-like object with returncode/stdout.

        Returns:
            Parsed response.

        Raises:
            ClaudeCliError: on any failure signal.
        """
        try:
            payload = json.loads(proc.stdout or "")
        except ValueError:
            payload = None
        if isinstance(payload, dict) and payload.get("is_error"):
            # The result text is the CLI's own error message (e.g. "OAuth
            # access token has expired"); it never contains the token.
            # Checked before the exit code so the log says WHY it failed.
            detail = str(payload.get("result", ""))[:200]
            raise ClaudeCliError(
                f"claude -p reported an error (exit {proc.returncode}): {detail}"
            )
        if proc.returncode != 0:
            raise ClaudeCliError(f"claude -p exited with code {proc.returncode}")
        if payload is None:
            raise ClaudeCliError("claude -p returned non-JSON output")
        if not isinstance(payload, dict):
            raise ClaudeCliError("claude -p returned an unexpected JSON shape")
        result = payload.get("result")
        if not isinstance(result, str):
            raise ClaudeCliError("claude -p output has no text result")

        raw_usage = payload.get("usage") or {}

        def _tok(name: str) -> int:
            try:
                return int(raw_usage.get(name) or 0)
            except (TypeError, ValueError):
                return 0

        usage = _Usage(
            input_tokens=_tok("input_tokens"),
            output_tokens=_tok("output_tokens"),
            cache_read_input_tokens=_tok("cache_read_input_tokens"),
            cache_creation_input_tokens=_tok("cache_creation_input_tokens"),
        )
        return _Response(content=[_TextBlock(text=result)], usage=usage)
