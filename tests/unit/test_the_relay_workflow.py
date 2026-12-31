"""Guards on `.github/workflows/relay.yml`, the workflow that runs the relay.

The workflow cannot run in a unit test, and the project has no YAML dependency, so
these read the text. They hold the three things the approved proposal made rules
and that a later edit could undo without any test noticing: the schedule is every
15 minutes and no push starts the job, the job reads its credentials
from the `relay` Environment, and every action is pinned to a commit.
"""

import re
from pathlib import Path

_WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "relay.yml"


def _code_lines() -> list[str]:
    """The workflow without its comments, which explain the schedule."""
    lines = _WORKFLOW.read_text(encoding="utf-8").splitlines()
    return [line for line in lines if not line.lstrip().startswith("#")]


def test_the_workflow_runs_every_15_minutes_and_by_hand() -> None:
    code = "\n".join(_code_lines())
    assert "workflow_dispatch:" in code
    assert re.findall(r'cron:\s*"([^"]*)"', code) == ["4-59/15 * * * *"]
    assert not re.search(r"^\s*(push|pull_request)\s*:", code, re.MULTILINE)


def test_the_cloudflare_trigger_starts_two_workflows_and_no_web_request_can() -> None:
    worker = _WORKFLOW.parents[2] / "tools" / "cloudflare-relay-trigger" / "worker.js"
    code = worker.read_text(encoding="utf-8")
    assert re.findall(r'"([\w-]+)/actions/workflows/([\w.]+)"', code) == [
        ("devtools-rag-ingestion", _WORKFLOW.name),
        ("devtools-rag-retrieval", "consumer.yml"),
    ]
    runbook = _WORKFLOW.parents[2] / "docs" / "runbooks" / "relay-workflow.md"
    [cron] = re.findall(r'CONSUMER_CRON = "([^"]+)"', code)
    assert f"`{cron}`" in runbook.read_text(encoding="utf-8")
    assert re.findall(r"^  async (\w+)\(", code, re.MULTILINE) == ["scheduled"]


def test_the_job_runs_in_the_relay_environment() -> None:
    assert "    environment: relay" in _code_lines()


def test_the_command_passes_the_alarm_threshold_explicitly() -> None:
    code = "\n".join(_code_lines())
    assert "python -m rag_ingestion.relay --once --alarm-after-minutes 30" in code


def _step(name: str) -> str:
    steps = "\n".join(_code_lines()).split("\n      - ")
    (step,) = [step for step in steps if step.startswith(f"name: {name}\n")]
    return step


def test_indexing_reports_are_recorded_even_when_the_relay_fails() -> None:
    code = "\n".join(_code_lines())
    assert code.index("rag_ingestion.relay") < code.index(
        "rag_ingestion.indexing_consumer"
    )
    assert "id: install" in _step("Install the locked runtime dependencies")
    step = _step("Record indexing reports")
    condition = "if: ${{ !cancelled() && steps.install.outcome == 'success' }}"
    assert condition in step
    assert "run: uv run --no-sync python -m rag_ingestion.indexing_consumer --once" in (
        step
    )
    for name in ("DATABASE_URL", "REDIS_URL"):
        assert f"{name}: ${{{{ secrets.{name} }}}}" in step
    # A failed step must still fail the job.
    assert "continue-on-error" not in code


def test_runs_queue_and_never_cancel() -> None:
    code = _code_lines()
    assert "  group: relay" in code
    assert "  cancel-in-progress: false" in code


def test_every_action_is_pinned_to_a_commit() -> None:
    uses = [line for line in _code_lines() if re.match(r"\s*uses:", line)]
    assert uses
    for line in uses:
        assert re.search(r"@[0-9a-f]{40}\b", line), line


def test_credentials_come_from_secrets_and_never_from_a_literal() -> None:
    wanted = {
        "DATABASE_URL": "${{ secrets.DATABASE_URL }}",
        "REDIS_URL": "${{ secrets.REDIS_URL }}",
    }
    code = _code_lines()
    for name, reference in wanted.items():
        assert f"          {name}: {reference}" in code
