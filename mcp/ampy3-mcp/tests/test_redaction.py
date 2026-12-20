"""Secret redaction: credential shapes never survive a message."""

from __future__ import annotations

from ampy3_mcp.redaction import REDACTED, redact, safe_message


def test_bearer_value_is_redacted() -> None:
    text = redact("Authorization: Bearer abc123secret")
    assert "abc123secret" not in text
    assert REDACTED in text
    assert "Bearer [REDACTED]" in redact("tool failed: Bearer abc123secret")


def test_authorization_header_is_redacted() -> None:
    text = redact("authorization: Basic dXNlcjpwYXNz")
    assert "dXNlcjpwYXNz" not in text


def test_amp_token_is_redacted() -> None:
    text = redact("failed with amp_abcdefghijklmnop")
    assert "amp_abcdefghijklmnop" not in text
    assert REDACTED in text


def test_token_pair_is_redacted() -> None:
    text = redact("request failed token=abc123 api_key=xyz password=hunter2")
    assert "abc123" not in text
    assert "xyz" not in text
    assert "hunter2" not in text


def test_url_userinfo_is_redacted() -> None:
    text = redact("connecting to https://user:pass@ampy3.invalid/api")
    assert "user:pass@" not in text
    assert "ampy3.invalid" in text


def test_configured_secret_is_redacted_verbatim() -> None:
    secret = "amp_custom_secret_value"
    text = redact(f"the token {secret} leaked", secrets=(secret,))
    assert secret not in text
    assert REDACTED in text


def test_quoted_secret_is_redacted_but_a_path_is_kept() -> None:
    text = redact("failed for 'api_token_value' while reading 'src/main.py'")
    assert "api_token_value" not in text
    assert "'src/main.py'" in text


def test_safe_message_accepts_exceptions_and_strings() -> None:
    assert "hunter2" not in safe_message(RuntimeError("password=hunter2"))
    assert safe_message("  ") == ""
    assert safe_message("plain text") == "plain text"


def test_safe_message_is_bounded() -> None:
    assert len(safe_message("x" * 5000)) == 300
