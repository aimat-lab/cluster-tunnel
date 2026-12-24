"""Your jobs: the overview across clusters (jobs, jobs list) and changing their records (jobs edit)."""

from __future__ import annotations

import re

import rich_click as click
from click.core import ParameterSource

from cluster_tunnel.cli.errors import fail

#: `--since` duration units expressed in minutes. A bare number is minutes.
_SINCE_UNITS = {"m": 1, "h": 60, "d": 60 * 24, "w": 60 * 24 * 7}
_SINCE_RE = re.compile(r"^\s*(\d+)\s*([mhdw]?)\s*$", re.IGNORECASE)


def _parse_since(text: str) -> int:
    """Parse a ``--since`` value like ``24h`` / ``90m`` / ``2d`` into minutes.

    A bare number is minutes; ``0`` (any unit) disables the finished-job window.
    Raises :class:`click.BadParameter` on anything else.
    """
    m = _SINCE_RE.match(text)
    if not m:
        raise click.BadParameter(
            f"invalid duration {text!r}; use e.g. 24h, 90m, 2d (or 0 for active only)."
        )
    value, unit = int(m.group(1)), m.group(2).lower()
    return value * _SINCE_UNITS.get(unit, 1)


def _fmt_since(minutes: int) -> str:
    """Render a minute count back as a compact duration for messages."""
    if minutes % (60 * 24) == 0:
        return f"{minutes // (60 * 24)}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def _state_style(state: str) -> str:
    """Rich style for a Slurm state word (first token of the raw state).

    RUNNING (live) and COMPLETED (finished OK) get deliberately distinct hues —
    green vs. blue — so an active job never reads as a finished one at a glance.
    """
    head = state.split()[0].upper() if state else ""
    if head == "RUNNING":
        return "green"
    if head == "PENDING":
        return "yellow"
    if head == "COMPLETED":
        return "blue"
    if head in {"FAILED", "TIMEOUT", "OUT_OF_MEMORY", "NODE_FAIL", "BOOT_FAIL"}:
        return "red"
    if head == "CANCELLED":
        return "bright_red"
    return "white"


_DEFAULT_SINCE = "24h"
_SINCE_OPTION = click.option(
    "-s", "--since", "since", default=None, metavar="DURATION",
    help=f"Finished-job history window (e.g. 24h, 90m, 2d; 0 = active only); {_DEFAULT_SINCE} by default.",
)
_PROJECT_OPTION = click.option(
    "--project", "project", default=None, metavar="PROJECT",
    help="Every job of this project and those nested in it, however old; not with --since.",
)
_JSON_OPTION = click.option("-j", "--json", "as_json", is_flag=True, help="Machine-readable JSON output.")


def _given(ctx: click.Context, *names: str) -> bool:
    """True if any of the options ``names`` was given on the command line (not left at its default)."""
    return any(ctx.get_parameter_source(name) is not ParameterSource.DEFAULT for name in names)


class JobsCommandsMixin:
    """Mixin providing the `jobs` group: the overview (`jobs`, `jobs list`) and `jobs edit`."""

    @click.group("jobs", invoke_without_command=True)
    @click.pass_context
    @_SINCE_OPTION
    @_PROJECT_OPTION
    @_JSON_OPTION
    def jobs_command(ctx: click.Context, since: str | None, project: str | None, as_json: bool) -> None:
        """Show your Slurm jobs on the cluster(s): running, pending, recently finished.

        With a target (`-t <cluster>`), reports that cluster; without one, sweeps
        every configured cluster and reports each with a live tunnel (down ones
        are noted, never logged in to). For each cluster a bundled probe runs
        `squeue` (your running + pending jobs) and, unless `--since 0`, `sacct`
        (jobs that finished within the window) on the login node over the live
        tunnel — read-only, so it is never budget-guarded. `--project` lists
        all jobs of one project instead, however old, by their records.
        `--json` includes each job's record. `jobs list` does the same;
        `jobs edit` changes a job's project or note.
        """
        if ctx.invoked_subcommand is None:
            ctx.obj._list_jobs(since, project, as_json)
        elif ctx.invoked_subcommand == "edit" and _given(ctx, "since", "project", "as_json"):
            raise click.UsageError(
                "`jobs edit` takes no --since or --json, it always prints JSON; give --project after `edit`."
            )

    @jobs_command.command("list")
    @click.pass_context
    @_SINCE_OPTION
    @_PROJECT_OPTION
    @_JSON_OPTION
    def jobs_list_command(ctx: click.Context, since: str | None, project: str | None, as_json: bool) -> None:
        """List your Slurm jobs, as plain `ctun jobs` does."""
        # `ctun jobs --json list` means `ctun jobs list --json`; list's own options win.
        group = ctx.parent.params
        ctx.obj._list_jobs(
            group["since"] if since is None else since,
            group["project"] if project is None else project,
            as_json or group["as_json"],
        )

    @jobs_command.command("edit")
    @click.pass_obj
    @click.argument("job_ids", nargs=-1, required=True, metavar="JOB_ID...")
    @click.option("--project", default=None, help='New project; "" for Unassigned.')
    @click.option("--note", default=None, help='New note, unconfirmed until --confirm-note; "" removes it.')
    @click.option("--confirm-note", is_flag=True, help="Confirm the note: a human has reviewed it.")
    def jobs_edit_command(
        self, job_ids: tuple[str, ...], project: str | None, note: str | None, confirm_note: bool
    ) -> None:
        """Give one or more jobs the same project or note.

        Each change is stored in the job's record on the cluster, so every
        machine sees it. Prints the resulting records as JSON. All jobs are
        checked first: an unknown job or reference changes none of them.

        Example: ctun -t haicore jobs edit 51319 51322 --project htfm/mh
        """
        import json

        from cluster_tunnel import api

        if project is None and note is None and not confirm_note:
            raise click.UsageError("Give --project, --note or --confirm-note.")

        config = self.load_config()
        name, _ = self.resolve_cluster(config)
        try:
            edits = api.edit_jobs(
                name, job_ids, project=project, note=note, confirm_note=confirm_note,
                config=config, config_path=self.config_path,
            )
        except api.LoginRequired as exc:
            fail(str(exc), exc.exit_code)
        except api.NoteReferenceInvalid as exc:
            fail(f"Not saved: {exc}.", exc.exit_code)
        except api.RecordError as exc:
            raise click.ClickException(str(exc)) from exc
        for edit in edits:
            if edit.changed:
                click.secho(f"ctun: updated job {edit.job_id}", fg="bright_black", err=True)
            else:
                click.secho(f"ctun: job {edit.job_id} already has these values", fg="bright_black", err=True)
        click.echo(json.dumps([edit.record for edit in edits], indent=2, ensure_ascii=False))

    def _list_jobs(self, since: str | None, project: str | None, as_json: bool) -> None:
        from cluster_tunnel import api
        from cluster_tunnel.records import project_name

        if project is None:
            since_minutes = _parse_since(_DEFAULT_SINCE if since is None else since)
        else:
            since_minutes = None
            project = project_name(project)
            if since is not None:
                raise click.UsageError("--project lists its jobs of all time; leave out --since.")
            if not project:
                raise click.UsageError("Name the project to list.")

        config = self.load_config()
        if self.target:
            self.resolve_cluster(config)  # validate the target

        results = [
            entry.as_dict()
            for entry in api.jobs(
                self.target or None, since_minutes=since_minutes or 0, project=project, with_records=as_json,
                config=config, config_path=self.config_path,
            )
        ]

        if as_json:
            import json

            click.echo(json.dumps(
                {"since_minutes": since_minutes, "project": project, "clusters": results}, indent=2
            ))
            return

        self._render_jobs(results, since_minutes, project)

    def _render_jobs(self, results: list[dict], since_minutes: int | None, project: str | None) -> None:
        from rich.markup import escape
        from rich.table import Table

        cons = self.cons

        if not results:
            click.echo("No clusters configured. Run `ctun config --init`.")
            return

        if project is not None:
            cons.print(f"[dim]Every job of project {escape(project)}, nested projects included.[/dim]\n")
        elif since_minutes:
            cons.print(
                f"[dim]Your jobs — running, pending, and finished in the last "
                f"{_fmt_since(since_minutes)}.[/dim]\n"
            )
        else:
            cons.print("[dim]Your active jobs — running and pending.[/dim]\n")

        for r in results:
            name = r["cluster"]
            if not r["live"]:
                cons.print(
                    f"[bold cyan]{name}[/bold cyan]  "
                    f"[red]tunnel down[/red] [dim]— run `ctun -t {name} login`[/dim]\n"
                )
                continue
            if r["error"]:
                cons.print(
                    f"[bold cyan]{name}[/bold cyan]  "
                    f"[yellow]could not query jobs: {r['error']}[/yellow]\n"
                )
                continue

            if r["accounting_error"]:
                cons.print(
                    f"[bold cyan]{name}[/bold cyan]  "
                    f"[yellow]finished jobs missing or incomplete: {escape(r['accounting_error'])}[/yellow]"
                )

            jobs = r["jobs"]
            active = sum(1 for j in jobs if j["source"] == "active")
            done = len(jobs) - active
            counts = f"[dim]({active} active"
            counts += f", {done} finished)[/dim]" if since_minutes or project is not None else ")[/dim]"

            if not jobs:
                cons.print(
                    f"[bold cyan]{name}[/bold cyan]  [dim]no jobs[/dim]\n"
                )
                continue

            table = Table(
                title=f"[bold cyan]{name}[/bold cyan]  {counts}",
                title_justify="left",
                show_header=True,
                header_style="bold",
                border_style="bright_black",
                expand=True,
            )
            table.add_column("Job ID", style="orange3", no_wrap=True)
            table.add_column("Name", overflow="ellipsis", max_width=32)
            table.add_column("State", no_wrap=True)
            table.add_column("Elapsed", no_wrap=True)
            table.add_column("Time limit", no_wrap=True)
            table.add_column("Partition", no_wrap=True)
            table.add_column("Nodes", justify="right", no_wrap=True)
            for j in jobs:
                state = j["state"].split()[0] if j["state"] else "—"
                table.add_row(
                    j["jobid"],
                    j["name"] or "—",
                    f"[{_state_style(j['state'])}]{state}[/]",
                    j["elapsed"] or "—",
                    j["timelimit"] or "—",
                    j["partition"] or "—",
                    j["nodes"] or "—",
                )
            cons.print(table)
            cons.print()
