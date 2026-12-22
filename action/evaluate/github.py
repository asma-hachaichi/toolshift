"""GitHub calls for the toolshift evaluate action, through the `gh` CLI on the runner.

    python github.py verify  toolshift-in/pr.json   # prints the PR number, or fails
    python github.py status  <state> <description>
    python github.py passed  toolshift-results.json  # a success status that fits what happened
    python github.py comment <pr number> toolshift-report.md toolshift-results.json
    python github.py cache-run                      # an earlier run holding main's results

Everything in toolshift-in/ was written by a job that ran the pull request's code, so it is
checked before use: the PR number must name an open pull request whose head is the commit
this workflow run was triggered for.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

MARKER = "<!-- toolshift -->"
BOT = "github-actions[bot]"
MAX_BODY = 60_000  # GitHub's limit is 65,536 characters
CACHE_ARTIFACT = "toolshift-main-results"


def gh(*args: str, data: dict | None = None) -> str:
    command = ["gh", "api", *args]
    if data is not None:
        command += ["--input", "-"]
    done = subprocess.run(command, input=json.dumps(data) if data is not None else None,
                          capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"gh api {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


def repo() -> str:
    return os.environ["GITHUB_REPOSITORY"]


def run_url() -> str:
    return (f"{os.environ['GITHUB_SERVER_URL']}/{repo()}/actions/runs/"
            f"{os.environ['GITHUB_RUN_ID']}")


def verify(pr_file: str) -> None:
    try:
        number = json.loads(Path(pr_file).read_text(encoding="utf-8"))["number"]
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit("The snapshot job's pr.json is missing or unreadable.")
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        sys.exit("The snapshot job's pr.json does not hold a pull request number.")
    head = gh(f"repos/{repo()}/pulls/{number}", "--jq", ".head.sha").strip()
    if head != os.environ["HEAD_SHA"]:
        sys.exit(f"Pull request #{number} is at {head[:7]}, but this run was triggered for "
                 f"{os.environ['HEAD_SHA'][:7]}: the snapshots may be stale or forged. Skipping.")
    print(number)


def cache_run() -> None:
    """Print the id of the latest earlier run of this workflow that kept main's results.

    GitHub gives workflows started by pull requests a read-only Actions cache, so main's
    results travel as an artifact instead. Only this same workflow's `workflow_run` runs are
    searched: GitHub always starts those from the default branch's code. A pull request's own
    jobs could upload an artifact of the same name holding fake results, and so could this
    workflow itself, if a pull request edits it to run on `pull_request`.
    """
    current = os.environ["GITHUB_RUN_ID"]
    workflow = gh(f"repos/{repo()}/actions/runs/{current}", "--jq", ".workflow_id").strip()
    runs = gh(f"repos/{repo()}/actions/workflows/{workflow}/runs"
              "?status=completed&event=workflow_run&per_page=20",
              "--jq", ".workflow_runs[].id").split()
    for run in runs:
        if run == current:
            continue
        names = gh(f"repos/{repo()}/actions/runs/{run}/artifacts", "--jq",
                   ".artifacts[] | select(.expired == false) | .name").split()
        if CACHE_ARTIFACT in names:
            print(run)
            return


def status(state: str, description: str) -> None:
    gh(f"repos/{repo()}/statuses/{os.environ['HEAD_SHA']}", "--method", "POST",
       data={"state": state, "context": "toolshift", "description": description[:140],
             "target_url": run_url()})


def _ran(results_file: str) -> bool:
    """Whether any question was asked. If the file can't be read, assume so and show the report."""
    try:
        return json.loads(Path(results_file).read_text(encoding="utf-8")).get("ran", True)
    except (OSError, ValueError):
        return True


def passed(results_file: str) -> None:
    # Without a run there may be no comment to point at
    status("success", "See the toolshift comment" if _ran(results_file)
           else "Nothing to test: no tool change that the suite covers")


def comment(number: str, report_file: str, results_file: str) -> None:
    report = Path(report_file).read_text(encoding="utf-8")
    if len(report) > MAX_BODY:
        report = report[:MAX_BODY] + "\n\n(cut short; the full report is in the job summary)\n"
    body = f"{MARKER}\n{report}\n[Run details]({run_url()})\n"

    listed = gh(f"repos/{repo()}/issues/{number}/comments", "--paginate", "--jq",
                f'.[] | select(.user.login == "{BOT}" and (.body | startswith("{MARKER}"))) | .id')
    existing = listed.split()
    if existing:
        gh(f"repos/{repo()}/issues/comments/{existing[0]}", "--method", "PATCH",
           data={"body": body})
        print(f"Updated the toolshift comment on #{number}.")
    elif _ran(results_file):
        gh(f"repos/{repo()}/issues/{number}/comments", "--method", "POST", data={"body": body})
        print(f"Posted a toolshift comment on #{number}.")
    else:
        print("No tool changed and no earlier comment: nothing to post.")


if __name__ == "__main__":
    command, *rest = sys.argv[1:]
    {"verify": verify, "status": status, "passed": passed, "comment": comment, "cache-run": cache_run}[command](*rest)
