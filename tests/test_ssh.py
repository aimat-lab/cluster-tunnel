"""SSH ControlMaster argv construction (no real ssh invoked)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from cluster_tunnel import config as cfg
from cluster_tunnel import ssh, wsl
from cluster_tunnel.ssh import ConnSpec


def _config(tmp_path: Path, body: str):
    p = tmp_path / "config.yaml"
    p.write_text(body)
    return cfg.load_config(str(p))


def test_conn_spec(tmp_path: Path) -> None:
    c = _config(
        tmp_path,
        "defaults:\n  control_persist: '8h'\nclusters:\n  k:\n    host: hh\n    user: uu\n",
    )
    spec = ssh.conn_spec(c, "k")
    assert spec.target == "uu@hh"
    assert spec.control_persist == "8h"
    assert spec.socket.name == "k"


def test_open_master_argv(tmp_path: Path) -> None:
    c = _config(tmp_path, "clusters:\n  k:\n    host: hh\n    ssh_alias: al\n")
    spec = ssh.conn_spec(c, "k")
    argv = ssh.open_master_argv(spec)
    assert argv[0] == "ssh"
    assert {"-M", "-N", "-f"} <= set(argv)
    assert argv[-1] == "al"
    assert any(a.startswith("ControlPersist=") for a in argv)


def test_run_argv(tmp_path: Path, monkeypatch) -> None:
    c = _config(tmp_path, "clusters:\n  k:\n    host: hh\n")
    spec = ssh.conn_spec(c, "k")
    captured: dict = {}

    def fake_run(argv, *a, **k):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    rc = ssh.run(spec, ["squeue", "--me"])
    assert rc == 0
    assert captured["argv"][-1] == "squeue --me"
    assert "BatchMode=yes" in captured["argv"]


def test_ssh_config_reaches_every_ssh_call(tmp_path: Path) -> None:
    c = _config(
        tmp_path,
        "defaults:\n  ssh_config: /etc/ctun/ssh_config\n"
        "clusters:\n  k:\n    host: hh\n  j:\n    host: jj\n    ssh_config: /other/config\n",
    )
    spec = ssh.conn_spec(c, "k")
    expected = str(Path("/etc/ctun/ssh_config"))  # native separators off WSL
    for argv in (ssh.open_master_argv(spec), ssh.check_argv(spec), ssh.control_opts(spec)):
        assert argv[argv.index("-F") + 1] == expected
    assert ssh.conn_spec(c, "j").ssh_config == "/other/config"  # per-cluster override


def test_windows_spec_uses_wsl_paths(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(wsl, "enabled", lambda: True)
    monkeypatch.setenv(wsl.DISTRO_VARIABLE, "Ubuntu")
    c = _config(
        tmp_path,
        "defaults:\n  wsl_distro: Ignored\n"
        "clusters:\n  k:\n    host: hh\n    identity_file: ~/.ssh/id_k\n",
    )
    spec = ssh.conn_spec(c, "k")
    assert str(spec.socket) == "~/.cache/cluster-tunnel/sockets/k"
    assert spec.wsl_distro == "Ubuntu"
    argv = ssh.open_master_argv(spec)
    assert argv[argv.index("-S") + 1] == "~/.cache/cluster-tunnel/sockets/k"
    assert argv[argv.index("-i") + 1] == "~/.ssh/id_k"  # WSL's ssh expands ~ itself


def test_windows_run_goes_through_wsl(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(wsl, "enabled", lambda: True)
    monkeypatch.setenv(wsl.DISTRO_VARIABLE, "Ubuntu")
    c = _config(tmp_path, "clusters:\n  k:\n    host: hh\n")
    spec = ssh.conn_spec(c, "k")
    captured: dict = {}

    def fake_run(argv, *a, **k):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert ssh.run(spec, ["squeue", "--me"]) == 0
    assert captured["argv"][:5] == ["wsl.exe", "-d", "Ubuntu", "-e", "ssh"]
    assert captured["argv"][-1] == "squeue --me"


def test_windows_prepare_socket_runs_inside_wsl(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(wsl, "enabled", lambda: True)
    spec = ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")
    seen: dict = {}

    def fake_run(argv, distro=None, *, stdin=b"", timeout=None):
        seen.update(argv=argv, stdin=stdin)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(wsl, "run", fake_run)
    ssh.prepare_socket(spec)
    assert seen["argv"][:4] == ["sh", "-s", "--", "~/.cache/cluster-tunnel/sockets/k"]
    assert seen["argv"][4:] == ssh.check_argv(spec)
    assert seen["stdin"] == ssh._PREPARE_SOCKET.encode("utf-8")


def test_prepare_socket_creates_missing_dir(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(wsl, "enabled", lambda: False)
    monkeypatch.setattr(ssh, "is_live", lambda spec: False)
    spec = ConnSpec("k", "u@h", tmp_path / "a" / "b" / "k", "12h", 60, 3, None)
    ssh.prepare_socket(spec)
    assert (tmp_path / "a" / "b").is_dir()


def test_missing_launcher_reads_as_not_live(tmp_path: Path, monkeypatch) -> None:
    # No ssh (or no wsl.exe on Windows): "not live" instead of a traceback.
    spec = ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")

    def missing(argv, *a, **k):
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(subprocess, "run", missing)
    assert ssh.check(spec).returncode == 127
    assert not ssh.is_live(spec)


def test_windows_prepare_socket_failure_raises(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(wsl, "enabled", lambda: True)
    spec = ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")
    monkeypatch.setattr(
        wsl, "run",
        lambda argv, distro=None, **k: subprocess.CompletedProcess(argv, 1, "", "mkdir: Permission denied"),
    )
    with pytest.raises(wsl.WslError, match="Permission denied"):
        ssh.prepare_socket(spec)


def test_check_timeout_reads_as_not_live(tmp_path: Path, monkeypatch) -> None:
    # A hung WSL must not freeze status/info/run.
    spec = ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")

    def hang(argv, *a, **k):
        raise subprocess.TimeoutExpired(argv, k.get("timeout"))

    monkeypatch.setattr(subprocess, "run", hang)
    assert ssh.check(spec).returncode == 124
    assert not ssh.is_live(spec)


def test_windows_open_master_starts_ssh_with_sighup_ignored(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(wsl, "enabled", lambda: True)
    monkeypatch.setattr(ssh, "prepare_socket", lambda spec: None)
    spec = ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")
    captured: dict = {}

    def fake_run(argv, *a, **k):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert ssh.open_master(spec) == 0
    argv = captured["argv"]
    assert argv[:6] == ["wsl.exe", "-e", "sh", "-c", 'trap "" HUP; exec "$@"', "sh"]
    assert argv[6:] == ssh.open_master_argv(spec)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX sh")
def test_sighup_wrapper_survives_exec() -> None:
    # The program exec'd by the wrapper starts with SIGHUP ignored.
    probe = "import signal; print(signal.getsignal(signal.SIGHUP) == signal.SIG_IGN)"
    res = subprocess.run(
        ["sh", "-c", 'trap "" HUP; exec "$@"', "sh", sys.executable, "-c", probe],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert res.stdout.strip() == "True", res.stderr


def _timing_out(seen: dict):
    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    return fake_run


def test_capture_timeout_comes_back_as_exit_124(tmp_path: Path, monkeypatch) -> None:
    spec = ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")
    seen: dict = {}
    monkeypatch.setattr(subprocess, "run", _timing_out(seen))
    res = ssh.capture(spec, ["sleep", "100"], timeout=3)
    assert seen["timeout"] == 3
    assert res.returncode == 124 and "no answer after 3s" in res.stderr


def test_feed_script_timeout_comes_back_as_exit_124(tmp_path: Path, monkeypatch) -> None:
    spec = ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")
    script = tmp_path / "probe.sh"
    script.write_text("sleep 100\n", encoding="utf-8")
    seen: dict = {}
    monkeypatch.setattr(subprocess, "run", _timing_out(seen))
    res = ssh.feed_script(spec, script, [], timeout=5)
    assert seen["timeout"] == 5 and res.returncode == 124


def test_capture_without_timeout_waits(tmp_path: Path, monkeypatch) -> None:
    spec = ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")
    seen: dict = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, "ok\n", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert ssh.capture(spec, ["true"]).stdout == "ok\n"
    assert seen["timeout"] is None


def test_master_accepts_new_host_keys_by_default(tmp_path: Path) -> None:
    spec = ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")
    argv = ssh.open_master_argv(spec)
    assert "StrictHostKeyChecking=accept-new" in argv
    assert not any(a.startswith("UserKnownHostsFile") for a in argv)


def test_pinned_master_checks_strictly_against_its_own_file(tmp_path: Path) -> None:
    body = (
        "clusters:\n  k:\n    host: hh\n    strict_host_key_checking: 'yes'\n"
        "    known_hosts_file: '~/my keys/known_hosts'\n"
    )
    spec = ssh.conn_spec(_config(tmp_path, body), "k")
    argv = ssh.open_master_argv(spec)
    assert "StrictHostKeyChecking=yes" in argv
    expanded = str(Path("~/my keys/known_hosts").expanduser())
    assert f'UserKnownHostsFile="{expanded}"' in argv  # quoted: ssh splits at spaces
    # The options precede the destination, and the first value of an option wins.
    assert argv.index("StrictHostKeyChecking=yes") < argv.index("hh")


def test_windows_pinned_master_leaves_the_tilde_to_ssh(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(wsl, "enabled", lambda: True)
    body = "clusters:\n  k:\n    host: hh\n    known_hosts_file: ~/.config/cluster-tunnel/known_hosts\n"
    spec = ssh.conn_spec(_config(tmp_path, body), "k")
    assert 'UserKnownHostsFile="~/.config/cluster-tunnel/known_hosts"' in ssh.open_master_argv(spec)


def test_scan_opts_never_authenticate_or_reuse_a_master(tmp_path: Path) -> None:
    body = "defaults:\n  ssh_config: /etc/ctun_ssh_config\nclusters:\n  k:\n    host: hh\n    identity_file: ~/.ssh/id\n"
    opts = ssh.scan_opts(ssh.conn_spec(_config(tmp_path, body), "k"))
    for option in (
        "ControlPath=none", "BatchMode=yes", "StrictHostKeyChecking=accept-new",
        "GlobalKnownHostsFile=/dev/null", "HashKnownHosts=no", "PubkeyAuthentication=no",
        "PasswordAuthentication=no", "KbdInteractiveAuthentication=no",
    ):
        assert option in opts, option
    assert opts[-2:] == ["-F", str(Path("/etc/ctun_ssh_config"))]  # the cluster's ssh config applies
    assert "-i" not in opts  # no identity offered
    assert not any(o.startswith("UserKnownHostsFile") for o in opts)  # the caller adds it


_PINNED = (
    "clusters:\n  k:\n    host: hh\n    strict_host_key_checking: 'yes'\n"
    "    known_hosts_file: /etc/ctun/known_hosts\n"
)


def test_a_pinned_master_trusts_nothing_but_its_file(tmp_path: Path) -> None:
    argv = ssh.open_master_argv(ssh.conn_spec(_config(tmp_path, _PINNED), "k"))
    assert "GlobalKnownHostsFile=/dev/null" in argv
    assert "VerifyHostKeyDNS=no" in argv


def test_commands_carry_the_pin_but_unpinned_ones_stay_as_they_were(tmp_path: Path, monkeypatch) -> None:
    seen: list = []

    def fake_run(argv, *a, **k):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    pinned = ssh.conn_spec(_config(tmp_path, _PINNED), "k")
    ssh.run(pinned, ["ls"])
    ssh.capture(pinned, ["ls"])
    assert all("StrictHostKeyChecking=yes" in argv for argv in seen)
    rsync_e = " ".join(ssh.control_opts(pinned))
    assert "StrictHostKeyChecking=yes" in rsync_e and "GlobalKnownHostsFile=/dev/null" in rsync_e

    plain = ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")
    seen.clear()
    ssh.run(plain, ["ls"])
    assert not any("HostKey" in a or "KnownHosts" in a for a in seen[0])
    assert not any("HostKey" in a or "KnownHosts" in a for a in ssh.control_opts(plain))


def test_check_opts_judge_with_the_masters_files_and_record_nothing(tmp_path: Path) -> None:
    pinned = ssh.check_opts(ssh.conn_spec(_config(tmp_path, _PINNED), "k"))
    assert "StrictHostKeyChecking=yes" in pinned
    assert any(o.startswith("UserKnownHostsFile=") for o in pinned)
    plain = ssh.check_opts(ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k"))
    assert "StrictHostKeyChecking=yes" in plain
    assert not any("KnownHostsFile" in o for o in plain)  # ssh's own files, as the master uses them


@pytest.mark.parametrize("opts", ["check", "scan"])
def test_connections_that_never_log_in_forward_nothing(tmp_path: Path, opts: str) -> None:
    spec = ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")
    built = ssh.check_opts(spec) if opts == "check" else ssh.scan_opts(spec)
    for option in ("ForwardAgent=no", "ForwardX11=no", "ClearAllForwardings=yes", "PermitLocalCommand=no"):
        assert option in built, option


def test_scan_asks_for_the_algorithm_a_login_negotiates(tmp_path: Path) -> None:
    spec = ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")
    assert "HostKeyAlgorithms=rsa-sha2-512" in ssh.scan_opts(spec, "rsa-sha2-512")
    assert not any(o.startswith("HostKeyAlgorithms") for o in ssh.scan_opts(spec))


# --- run with on_line: the streamed output, for real --------------------------------


def _streaming(tmp_path: Path, monkeypatch, code: str) -> ConnSpec:
    """A spec whose `run` starts a local Python child running ``code`` instead of ssh.

    The children write bytes, as ssh does: a text stdout would end lines in
    ``\\r\\n`` on Windows.
    """
    monkeypatch.setattr(wsl, "launch", lambda argv, distro=None: [sys.executable, "-c", code])
    return ssh.conn_spec(_config(tmp_path, "clusters:\n  k:\n    host: hh\n"), "k")


def test_streamed_run_passes_stdout_through_and_scans_its_lines(tmp_path: Path, monkeypatch, capsys) -> None:
    code = "import sys; sys.stdout.buffer.write(b'a\\nSubmitted batch job 7\\ntail'); sys.exit(3)"
    spec = _streaming(tmp_path, monkeypatch, code)
    lines: list[str] = []
    assert ssh.run(spec, ["sbatch", "j.sh"], on_line=lines.append) == 3
    assert capsys.readouterr().out == "a\nSubmitted batch job 7\ntail"
    assert lines == ["a", "Submitted batch job 7", "tail"]


def test_streamed_run_joins_a_line_split_across_reads(tmp_path: Path, monkeypatch) -> None:
    code = (
        "import sys, time\n"
        "sys.stdout.buffer.write(b'Submitted ba'); sys.stdout.flush(); time.sleep(0.2)\n"
        "sys.stdout.buffer.write(b'tch job 8\\n')\n"
    )
    spec = _streaming(tmp_path, monkeypatch, code)
    lines: list[str] = []
    assert ssh.run(spec, ["sbatch", "j.sh"], on_line=lines.append) == 0
    assert lines == ["Submitted batch job 8"]


def test_streamed_run_keeps_only_the_start_of_a_huge_line(tmp_path: Path, monkeypatch, capsys) -> None:
    code = "import sys; sys.stdout.buffer.write(b'x' * 300000 + b'\\nok\\n')"
    spec = _streaming(tmp_path, monkeypatch, code)
    lines: list[str] = []
    assert ssh.run(spec, ["cat", "big"], on_line=lines.append) == 0
    assert lines == ["x" * ssh._SCAN_LINE_BYTES, "ok"]
    assert len(capsys.readouterr().out) == 300000 + len("\nok\n")  # the output itself is whole


def test_streamed_run_writes_text_to_a_stdout_without_bytes(tmp_path: Path, monkeypatch) -> None:
    import io

    code = "import sys; sys.stdout.buffer.write('h\\u00e9llo\\nSubmitted batch job 9\\n'.encode('utf-8'))"
    spec = _streaming(tmp_path, monkeypatch, code)
    out = io.StringIO()  # as under contextlib.redirect_stdout
    monkeypatch.setattr(sys, "stdout", out)
    lines: list[str] = []
    assert ssh.run(spec, ["sbatch", "j.sh"], on_line=lines.append) == 0
    assert out.getvalue() == "h\u00e9llo\nSubmitted batch job 9\n"
    assert lines == ["h\u00e9llo", "Submitted batch job 9"]


def test_streamed_run_without_a_stdout_still_scans(tmp_path: Path, monkeypatch) -> None:
    spec = _streaming(tmp_path, monkeypatch, "import sys; sys.stdout.buffer.write(b'Submitted batch job 10\\n')")
    monkeypatch.setattr(sys, "stdout", None)  # as under pythonw.exe
    lines: list[str] = []
    assert ssh.run(spec, ["sbatch", "j.sh"], on_line=lines.append) == 0
    assert lines == ["Submitted batch job 10"]


def test_streamed_run_into_a_closed_pipe_ends_like_ssh_would(tmp_path: Path, monkeypatch) -> None:
    import io
    import os

    # The child stands in for ssh: it gives up with 141 (SIGPIPE) once its pipe is closed.
    code = (
        "import os, sys\n"
        "out = sys.stdout.buffer\n"
        "out.write(b'Submitted batch job 11\\n'); out.flush()\n"
        "try:\n"
        "    for _ in range(100000):\n"
        "        out.write(b'y' * 1000 + b'\\n'); out.flush()\n"
        "except OSError:\n"
        "    os._exit(141)\n"
    )
    spec = _streaming(tmp_path, monkeypatch, code)
    read_end, write_end = os.pipe()
    os.close(read_end)  # as after `| head` has exited
    broken = io.TextIOWrapper(open(write_end, "wb"), encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", broken)
    lines: list[str] = []
    try:
        assert ssh.run(spec, ["cat", "big"], on_line=lines.append) == 141
    finally:
        monkeypatch.undo()
        broken.close()  # fd now points at devnull, so this flush succeeds
    assert lines[0] == "Submitted batch job 11"
