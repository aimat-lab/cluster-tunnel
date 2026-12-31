#!/usr/bin/env python3
"""sbatch_recorder.py: submit with sbatch and store a ctun job record for each job.

For a workflow manager (jobflow-remote, FireWorks, Snakemake, ...) that calls
``sbatch`` itself on the cluster, so its jobs never pass through ``ctun run``.
Installed next to ``records.sh``, behind a shim named ``sbatch`` early on the
manager's PATH (see the skill's reference.md):

    sbatch_recorder.py --sbatch /usr/bin/sbatch --project P [--note N] [--repo R] -- <sbatch args>

sbatch's output and exit code pass through unchanged, so the manager parses them
as before. A record that cannot be stored costs a warning on stderr, never the
submission. Standard library only, Python 3.6+: it runs with the cluster's python3.
"""

import argparse
import base64
import json
import os
import re
import socket
import subprocess
import sys
from datetime import datetime, timezone

# Must match records.SCHEMA_VERSION.
SCHEMA_VERSION = 1
RECORDS_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "records.sh")
# What sbatch prints for a job: "Submitted batch job N", or just "N" with --parsable.
# A job sent to another cluster (-M) names it: " on cluster X", or ";X" with --parsable.
SUBMITTED = re.compile(r"^(?:Submitted batch job )?(\d+)(?:(?: on cluster |;)(\S+))?$", re.MULTILINE)
# Seconds for records.sh to read the facts or store a record; a hung file system
# must not hold up the workflow manager.
RECORDS_TIMEOUT = 30


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Run sbatch and store a ctun job record per job.")
    parser.add_argument("--sbatch", required=True, help="The real sbatch.")
    parser.add_argument("--project", required=True, help="The project of every record.")
    parser.add_argument("--note", help="The note of every record, unconfirmed until a person reviews it.")
    parser.add_argument("--repo", help="The git repo of the code; by default the job's working directory.")
    parser.add_argument("sbatch_args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.sbatch_args[:1] == ["--"]:
        args.sbatch_args = args.sbatch_args[1:]
    return args


def records_sh(*args):
    """Run records.sh with ``args``; return its stdout, or raise RuntimeError."""
    result = subprocess.run(
        ["bash", RECORDS_SCRIPT] + list(args),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding="utf-8", errors="replace", timeout=RECORDS_TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "records.sh exited with {}".format(result.returncode))
    return result.stdout


def parse_facts(output):
    """The ``key=value`` lines of ``records.sh facts`` as the record's fields (as facts.parse reads them)."""
    values = {}
    dirty = []
    omitted = 0
    for line in output.splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        if key == "dirty":
            dirty.append(value)
        elif key == "dirty_omitted" and value.isdigit():
            omitted = int(value)
        else:
            values[key] = value
    has_repo = "commit" in values
    return {
        "slurm_cluster": values.get("slurm_cluster"),
        "job_name": values.get("job_name"),
        "code": {
            "workdir": values.get("workdir"),
            "commit": values.get("commit"),
            "branch": values.get("branch"),
            "pushed": values["pushed"] == "yes" if "pushed" in values else None,
            "uncommitted": dirty if has_repo else None,
            "uncommitted_omitted": omitted if has_repo else None,
        },
    }


def build_record(job_id, facts, project, note, command):
    """A record of ``job_id`` with the same fields as records.build writes."""
    return {
        "schema_version": SCHEMA_VERSION,
        "slurm_cluster": facts["slurm_cluster"],
        "job_id": job_id,
        "job_name": facts["job_name"],
        "project": project,
        "note": note or None,
        "note_confirmed": False,
        "submitted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "submitted_from": socket.gethostname(),
        "code": facts["code"],
        "command": command,
        "changes": [],
    }


def store_record(job_id, cluster, project, note, repo, command):
    """Collect the facts of ``job_id`` and store its record; raise RuntimeError if that fails.

    ``cluster`` is the cluster sbatch named for the job (after -M), or empty. The job
    belongs to that one: the facts and the store here would be those of another job.
    """
    facts = parse_facts(records_sh("facts", job_id, repo or ""))
    if cluster and cluster != facts["slurm_cluster"]:
        raise RuntimeError("it went to cluster {}, not to {}".format(cluster, facts["slurm_cluster"] or "this one"))
    record = build_record(job_id, facts, project, note, command)
    payload = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    records_sh("write", job_id, base64.b64encode(payload.encode("utf-8")).decode("ascii"))


def main(argv):
    args = parse_args(argv)
    submitted = subprocess.run([args.sbatch] + args.sbatch_args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    # As bytes: no locale can change or reject them.
    sys.stdout.buffer.write(submitted.stdout)
    sys.stderr.buffer.write(submitted.stderr)
    sys.stdout.flush()
    sys.stderr.flush()
    for job_id, cluster in SUBMITTED.findall(submitted.stdout.decode("utf-8", errors="replace")):
        try:
            store_record(job_id, cluster, args.project, args.note, args.repo, ["sbatch"] + args.sbatch_args)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            sys.stderr.write("ctun: no record for job {}: {}\n".format(job_id, error))
    return submitted.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
