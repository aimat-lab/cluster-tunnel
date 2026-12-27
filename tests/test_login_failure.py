"""The sentence a person reads after a failed login."""

from __future__ import annotations

import pytest

from cluster_tunnel import pty_login
from cluster_tunnel.login_failure import explain


@pytest.mark.parametrize(
    "ending, output, reason",
    [
        (pty_login.OTP_REJECTED, "Permission denied, please try again.\r\n", "haicore rejected the OTP."),
        (pty_login.PASSWORD_REJECTED, "", "haicore rejected the password."),
        (pty_login.OTP_MISSING, "", "haicore asked for an OTP, but none was entered."),
        (pty_login.SSH_EXITED, "ssh: Could not resolve hostname h: Name or service not known\r\n", "The host name of haicore was not found."),
        (pty_login.SSH_EXITED, "ssh: connect to host h port 22: Connection timed out\r\n", "haicore does not answer. Connect to a trusted network first."),
        (pty_login.SSH_EXITED, "ssh: connect to host h port 22: Connection refused\r\n", "haicore is down"),
        (pty_login.SSH_EXITED, "Host key verification failed.\r\n", "The host key of haicore is not one that ctun trusts"),
        (pty_login.SSH_EXITED, "u@h: Permission denied (publickey).\r\n", "haicore denied the login."),
        (pty_login.SSH_EXITED_AFTER_ANSWER, "Connection closed by 10.0.0.2 port 22\r\n", "haicore did not reject your login, but closed the connection."),
        (pty_login.NEVER_ASKED, "", "haicore does not answer."),
        (pty_login.TIMED_OUT, "", "haicore did not finish the login within 120 s."),
        (pty_login.SSH_EXITED, "", "ssh could not log in to haicore and gave no reason."),
    ],
)
def test_names_the_reason(ending: str, output: str, reason: str) -> None:
    assert explain("haicore", ending, output, 120).startswith(reason)


def test_an_unknown_failure_shows_the_last_line_that_is_not_routine() -> None:
    output = (
        "OpenSSH_9.6p1\r\n"
        "debug1: connect to address 10.0.0.1 port 22: Connection timed out\r\n"
        "Connection closed by 10.0.0.2 port 22\r\n"
        "Transferred: sent 3000, received 2000 bytes\r\n"
    )
    assert explain("haicore", pty_login.SSH_EXITED, output, 120) == (
        "ssh could not log in to haicore: Connection closed by 10.0.0.2 port 22")
