"""Why a login with a password failed, in one sentence for the person who typed it."""

from __future__ import annotations

from dataclasses import dataclass

from cluster_tunnel import pty_login

#: What ssh says when it refuses the server's host key.
HOST_KEY_TROUBLE = (
    "REMOTE HOST IDENTIFICATION HAS CHANGED",
    "Offending",
    "host key is known for",
    "Host key verification failed",
)
_UNKNOWN_HOST = ("Could not resolve hostname",)
_UNREACHABLE = ("Connection timed out", "Operation timed out", "No route to host", "Network is unreachable")
_CONNECTION_REFUSED = ("Connection refused",)
_CONNECTION_CLOSED = ("Connection closed by", "Connection reset by", "closed by remote host")
_LOGIN_DENIED = ("Permission denied", "Too many authentication failures")

#: Lines `ssh -v` prints whether or not the login works.
_ROUTINE_LINES = ("debug", "OpenSSH_", "Authenticated to", "Transferred:", "Bytes per second:", "Warning: Permanently added")


@dataclass
class FailedLogin:
    """``reason`` is one short text; ``diagnostics`` is what ssh said, empty if nothing worth showing."""

    reason: str
    diagnostics: str = ""


def explain(cluster: str, ending: str, output: str, timeout: float) -> str:
    """Why a login failed that ended with ``ending`` (of :mod:`pty_login`) and printed ``output``."""
    return (
        _reason_from_refusal(cluster, ending)
        or _reason_from_ssh(cluster, output)
        or _reason_from_hang_up(cluster, ending, output)
        or _reason_from_timeout(cluster, ending, timeout)
        or _last_words(cluster, output)
    )


def _reason_from_refusal(cluster: str, ending: str) -> str | None:
    return {
        pty_login.OTP_REJECTED: f"{cluster} rejected the OTP. Wait for a new code, then try again.",
        pty_login.PASSWORD_REJECTED: f"{cluster} rejected the password.",
        pty_login.OTP_MISSING: f"{cluster} asked for an OTP, but none was entered.",
        pty_login.PASSWORD_MISSING: f"{cluster} asked for a password, but none was entered.",
    }.get(ending)


def _reason_from_ssh(cluster: str, output: str) -> str | None:
    reasons = (
        (HOST_KEY_TROUBLE, f"The host key of {cluster} is not one that ctun trusts, so ssh stopped before the login."
                           f" Run `ctun -t {cluster} hostkey` to compare the keys."),
        (_UNKNOWN_HOST, f"The host name of {cluster} was not found. Check your network and `host` in the ctun config."),
        (_UNREACHABLE, _no_answer(cluster)),
        (_CONNECTION_REFUSED, f"{cluster} is down: it refuses connections. Try again later."),
        (_LOGIN_DENIED, f"{cluster} denied the login. Check the OTP, the password and the user name."),
    )
    for phrases, reason in reasons:
        if _said(output, phrases):
            return reason
    return None


def _reason_from_hang_up(cluster: str, ending: str, output: str) -> str | None:
    if ending != pty_login.SSH_EXITED_AFTER_ANSWER or not _said(output, _CONNECTION_CLOSED):
        return None
    return (f"{cluster} did not reject your login, but closed the connection."
            " The cluster probably has a problem. Try again later.")


def _reason_from_timeout(cluster: str, ending: str, timeout: float) -> str | None:
    return {
        pty_login.NEVER_ASKED: _no_answer(cluster),
        pty_login.TIMED_OUT: f"{cluster} did not finish the login within {timeout:g} s."
        " The cluster probably has a problem. Try again later, with a new OTP.",
    }.get(ending)


def _no_answer(cluster: str) -> str:
    return (f"{cluster} does not answer. Connect to a trusted network first."
            " If you are on one, the cluster is probably down.")


def _last_words(cluster: str, output: str) -> str:
    lines = _telling_lines(output)
    if not lines:
        return f"ssh could not log in to {cluster} and gave no reason."
    return f"ssh could not log in to {cluster}: {lines[-1]}"


def _said(output: str, phrases: tuple[str, ...]) -> bool:
    return any(phrase in line for line in _telling_lines(output) for phrase in phrases)


def _telling_lines(output: str) -> list[str]:
    lines = (line.strip() for line in output.splitlines())
    return [line for line in lines if line and not line.startswith(_ROUTINE_LINES)]
