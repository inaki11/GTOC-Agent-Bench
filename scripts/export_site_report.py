"""Package the existing comparison report for static hosting."""

import argparse
import json
import re
from pathlib import Path

from gtoc_bench.comparison_interactive import document

DOWNLOADS = (
    ("summary.csv", "Summary by pair"),
    ("runs.csv", "Summary by run"),
    ("activity.csv", "Timings per run and tenth of the time budget"),
    ("progress.csv", "All submissions"),
    ("curves.csv", "Mean curves"),
    ("coverage.csv", "Chart coverage"),
    ("harnesses.csv", "Same model across agents"),
    ("prices.json", "Price list"),
)
PRIVATE_REFERENCE = re.compile(
    r"file://|/(?:Users|home|Volumes|private/tmp|mnt)/|\\Users\\|"
    r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}|"
    r"\bgh[pousr]_[A-Za-z0-9]{20,}",
    re.IGNORECASE,
)


def export_report(source, output):
    if source.resolve() == output.resolve():
        raise ValueError("The source report and Site output must be separate directories.")

    original = (source / "index.html").read_text(encoding="utf-8")
    _, marker, body = original.partition('<script type="application/json" id="report-data">')
    if not marker:
        raise ValueError("The source report has no embedded report data.")
    payload = json.loads(body.split("</script>", 1)[0])
    for run in payload["runs"].values():
        for segment in run["segments"]:
            segment.pop("audit", None)
    payload["excluded"] = [
        {"id": row["id"], "reason": row["reason"]} for row in payload["excluded"]
    ]
    payload["reproduce"] = {
        "workdir": "the repository root",
        "command": "uv run --locked gtoc compare --wall-seconds 28800",
    }
    payload["downloads"] = DOWNLOADS

    files = {name: (source / name).read_bytes() for name, _ in DOWNLOADS}
    files["index.html"] = document(payload, title="GTOC-Bench").encode("utf-8")
    for name, content in files.items():
        if PRIVATE_REFERENCE.search(content.decode("utf-8")):
            raise ValueError(f"Review {name} before publishing. It contains a private reference.")

    output.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (output / name).write_bytes(content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Generated comparison report directory")
    parser.add_argument("output", type=Path, help="Site static output directory")
    export_report(**vars(parser.parse_args()))
