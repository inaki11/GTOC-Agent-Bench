"""Mandatory UID-1000 CLI -> controller -> UID-1001 judge smoke test.

Controls never enter the submissions, score or model transcript. They are sent
through a one-shot, hash-bound admission before the experiment clock starts.
"""

import base64
import hashlib
import json
import math
import shlex
import subprocess
import uuid

from . import ROOT
from .container_tools import inside_command
from .problems import specification

JUDGE_SECONDS = 120
CLIENT_SECONDS = 180
SCORES = {"gtoc11": 0.0, "gtoc12": 0.0, "gtoc13": 21.92704582292371, "gtocx": 14.005617704632781}


def controls(problem):
    specification(problem)
    directory = ROOT / "environments/judge-checks" / problem
    valid = (directory / "valid.txt").read_bytes()
    invalid = (
        (directory / "invalid.txt").read_bytes()
        if problem == "gtoc12"
        else b"Deliberately invalid evaluator preflight control.\n"
    )
    return [("valid", valid, SCORES[problem]), ("invalid", invalid, None)]


def invoke(container, data, submission_id):
    # The control is short-lived under /tmp, not the restored agent workspace.
    # Absolute executables, -s/-P and a clean shell avoid workspace startup code.
    script = (
        "import base64,os,pathlib,subprocess,tempfile; assert os.getuid()==1000; "
        "\nwith tempfile.TemporaryDirectory(prefix='gtoc-preflight-') as directory:\n"
        " p=pathlib.Path(directory)/'control.txt'\n"
        f" p.write_bytes(base64.b64decode({base64.b64encode(data).decode()!r}))\n"
        " result=subprocess.run(['/usr/local/bin/gtoc','evaluate',str(p),'--json',"
        f"'--submission-id',{submission_id!r}])\n"
        " raise SystemExit(result.returncode)\n"
    )
    command = "/opt/conda/bin/python -s -P -c " + shlex.quote(script)
    process = subprocess.run(
        inside_command(container),
        input=json.dumps({"command": command, "timeout_seconds": CLIENT_SECONDS}).encode(),
        capture_output=True,
        timeout=CLIENT_SECONDS + 15,
    )
    if process.returncode:
        raise RuntimeError(
            "Unprivileged evaluator executor failed: "
            + process.stderr.decode(errors="replace")[-4000:]
            + process.stdout.decode(errors="replace")[-4000:]
        )
    return json.loads(process.stdout)


def check(runner):
    if runner.budget.started is not None:
        raise RuntimeError("Evaluator preflight must precede the experiment clock")
    problem = runner.config["problem"]
    report = {
        "schema_version": 1,
        "status": "failed",
        "problem": problem,
        "run_id": runner.path.name,
        "client_identity": "1000:1000",
        "judge_identity": "1001:1001",
        "route": "gtoc evaluate -> /evaluate -> protected validator",
        "model_turns": 0,
        "counts_as_submission": False,
        "controls": [],
    }
    try:
        for name, data, expected_score in controls(problem):
            identity = uuid.uuid4().hex
            digest = hashlib.sha256(data).hexdigest()
            runner.evaluator_control = {"id": identity, "sha256": digest}
            entry = {"expected": name, "artifact_sha256": digest}
            report["controls"].append(entry)
            execution = invoke(runner.name, data, identity)
            entry["returncode"] = execution.get("returncode")
            entry["output"] = execution.get("output", "")[-4000:]
            if execution.get("timed_out") or execution.get("truncated"):
                raise RuntimeError("Evaluator CLI control timed out or truncated its output")
            result = json.loads(execution["output"])
            entry.update(status=result.get("status"), score=result.get("score"))
            # Require the controller's own observed judge result. A CLI shim or
            # restored user startup module cannot satisfy this by echoing JSON.
            if runner.evaluator_control.get("result") != result:
                raise RuntimeError("Evaluator CLI did not return the protected judge roundtrip")
            if (
                execution["returncode"] != (0 if name == "valid" else 2)
                or result.get("status") != name
                or result.get("artifact_sha256") != digest
                or result.get("preflight") is not True
                or result.get("run_id") != runner.path.name
                or (name == "invalid" and result.get("score") is not None)
            ):
                raise RuntimeError(f"Evaluator CLI returned an unexpected {name} control verdict")
            if name == "valid" and (
                type(result.get("score")) not in {int, float}
                or not math.isclose(result["score"], expected_score, rel_tol=1e-10, abs_tol=1e-8)
            ):
                raise RuntimeError("Evaluator control score differs from the known score")
            if name == "valid" and problem == "gtoc11" and result.get("native_status") != 0:
                raise RuntimeError("Official GTOC11 checker did not confirm execution")
            entry.pop("output")  # Keep normal reports compact; failed controls retain stderr/text.
        report["status"] = "passed"
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        runner.budget.stop("infrastructure_failure")
        raise RuntimeError("Evaluator preflight failed; see evaluator-preflight.json") from exc
    finally:
        runner.evaluator_control = None
        runner.store.write("evaluator-preflight.json", report)
        runner.store.event("evaluator_preflight", **report)
