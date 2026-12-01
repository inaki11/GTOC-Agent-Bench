"""Interactive comparative report and CSV exports, built only from canonical run data."""

import csv
import io

from .comparison_activity import SERIES
from .comparison_interactive import document
from .comparison_view import build_view, group_key
from .pricing import CATEGORIES
from .storage import atomic_write, utc_now

BREAKDOWN_FIELDS = (
    "input",
    "cached_input",
    "input_with_unknown_cache",
    "output",
    "reasoning",
    "unclassified_output",
)


def write_csv(path, rows, fields):
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    atomic_write(path, stream.getvalue().encode())


def tier(report, agent):
    primary = report["presentation"]["primary_agents"]
    return "primary" if not primary or agent in primary else "secondary"


def summary_rows(report, view):
    rows = []
    for panel, shown in zip(report["panels"], view["panels"]):
        for group in panel["groups"]:
            s = group["maximum_scores"]
            pair = shown["pairs"][group_key(group, panel["groups"])]
            breakdown = pair["breakdown"] or {}
            rows.append(
                {
                    "problem": panel["problem"],
                    "wall_seconds": panel["wall_seconds"],
                    "token_limit": panel["token_limit"],
                    "tier": tier(report, group["agent"]),
                    "agent": group["agent"],
                    "agent_version": group["agent_version"],
                    "model": group["model"],
                    "reasoning": group["reasoning"],
                    "n": s["n"],
                    "validator_attempts": pair["validations"]["attempts"],
                    "validator_attempts_per_run": pair["validations"]["attempts_per_run"],
                    "validator_valid": pair["validations"]["valid"],
                    "validator_valid_fraction": pair["validations"]["valid_fraction"],
                    "validator_improvements": pair["validations"]["improvements"],
                    "validator_improvement_fraction": pair["validations"]["improvement_fraction"],
                    "mean_maximum_score": s["mean"],
                    "sample_stddev": s["stddev"],
                    "best_observed_score": s["max"],
                    "worst_observed_score": s["min"],
                    "historical_rank_mean": group.get("historical_rank_mean"),
                    "historical_rank_best": group.get("historical_rank_best"),
                    "mean_known_tokens": pair["tokens"],
                    **{f"mean_{f}_tokens": breakdown.get(f) for f in BREAKDOWN_FIELDS},
                    "tokens_partial": pair["tokens_partial"],
                    "mean_known_usd": pair["usd"],
                    "usd_partial": pair["usd_partial"],
                    "mean_seconds_to_best": pair["time_to_best"],
                    "valid_evaluations": group["valid_evaluations"],
                    "completed_evaluations": group["completed_evaluations"],
                    "recovered_evaluations": group["recovered_evaluations"],
                    "clock_policies": "|".join(group["clock_policies"]),
                }
            )
    return rows


def run_rows(report, view):
    rows = []
    for e in report["evaluations"]:
        run = view["runs"][e["evaluation_id"]]
        breakdown = run["breakdown"] or {}
        rows.append(
            {
                "evaluation_id": e["evaluation_id"],
                "problem": e["problem"],
                "tier": tier(report, e["agent"]["id"]),
                "agent": e["agent"]["id"],
                "agent_version": e["agent"]["version"],
                "model": e["model"]["id"],
                "reasoning": e["model"].get("reasoning"),
                "best_score": e["best_score"],
                "milestones": run["milestones"],
                "validator_attempts": e["validations"]["attempts"],
                "validator_valid_fraction": e["validations"]["valid_fraction"],
                "validator_improvement_fraction": e["validations"]["improvement_fraction"],
                "validator_no_verdict": e["validations"]["without_verdict"],
                **{
                    f"exclusive_{k}_seconds": v if e["activity"]["observable"][k] else None
                    for k, v in e["activity"]["exclusive_seconds"].items()
                },
                "thinking_execution_overlap_seconds": (
                    e["activity"]["thinking_execution_overlap_seconds"]
                    if e["activity"]["observable"]["thinking_overlap"]
                    else None
                ),
                "valid_submissions": run["verdicts"].get("valid", 0),
                "other_submissions": e["candidate_count"] - run["verdicts"].get("valid", 0),
                "seconds_to_best": run["time_to_best"],
                "observed_seconds": e["observed_seconds"],
                "known_tokens": e["known_tokens"],
                **{f"{f}_tokens": breakdown.get(f) for f in BREAKDOWN_FIELDS},
                "known_usd": e["known_usd"],
                **{f"priced_{k}_tokens": (e["priced_tokens"] or {}).get(k) for k in CATEGORIES},
                **{f"{k}_usd": (e["category_usd"] or {}).get(k) for k in CATEGORIES},
                "price_partial": e["price_partial"],
                "protocol_finished": e["protocol_finished"],
                "recovered_finalization": e["recovered_finalization"],
                "segments": len(e["segments"]),
                "clock_policy": e["clock_policy"],
            }
        )
    return rows


def render_report(report, output):
    report["created_at_utc"] = utc_now()
    view = build_view(report, output)
    report["indices"] = view["indices"]
    activity_rows = [
        {
            "evaluation_id": e["evaluation_id"],
            "decile": i + 1,
            "metric": k,
            "admissions": e["activity"]["admissions_per_decile"][i],
            "improvements": e["activity"]["improvements_per_decile"][i],
            **bucket[k],
        }
        for e in report["evaluations"]
        for i, bucket in enumerate(e["activity"]["trend"])
        for k in SERIES
    ]
    write_csv(
        output / "activity.csv",
        activity_rows,
        ["evaluation_id", "decile", "metric", "admissions", "improvements", "n", "median_seconds"],
    )
    coverage, curves, candidates, harness_rows = [], [], [], []
    for panel in report["panels"]:
        for group in panel["groups"]:
            n = group["maximum_scores"]["n"]
            for axis, data in group["curves"].items():
                reason = "; ".join(
                    sorted(
                        {
                            item["reason"]
                            for item in data["excluded_evaluations"] + data["limitations"]
                            if item["reason"]
                        }
                    )
                )
                coverage.append(
                    {
                        "panel": panel["id"],
                        "agent": group["agent"],
                        "model": group["model"],
                        "axis": axis,
                        "available": data["available"],
                        "n": data["n"],
                        "n_total": n,
                        "partial": data["partial"],
                        "reason": reason,
                    }
                )
                for point in data.get("rows", []):
                    curves.append(
                        {
                            "panel": panel["id"],
                            "pair": group["label"],
                            "axis": axis,
                            "x": point[axis],
                            "n": point["n"],
                            "mean": point["mean"],
                            "sample_stddev": point["stddev"],
                        }
                    )
        for comparison in panel["harness_comparisons"]:
            for harness in comparison["harnesses"]:
                stats = harness["maximum_scores"]
                harness_rows.append(
                    {
                        "problem": panel["problem"],
                        "wall_seconds": panel["wall_seconds"],
                        "token_limit": panel["token_limit"],
                        "model": comparison["model"],
                        "reasoning": comparison["reasoning"],
                        "agent": harness["agent"],
                        "agent_version": harness["agent_version"],
                        "n": stats["n"],
                        "mean_maximum_score": stats["mean"],
                        "sample_stddev": stats["stddev"],
                        "min": stats["min"],
                        "max": stats["max"],
                        "mean_observed_seconds": harness["observed_seconds"]["mean"],
                        "completed_evaluations": harness["completed_evaluations"],
                        "recovered_evaluations": harness["recovered_evaluations"],
                        "evaluation_ids": "|".join(harness["evaluation_ids"]),
                    }
                )
    for e in report["evaluations"]:
        candidates.extend(
            {
                "evaluation_id": e["evaluation_id"],
                "agent": e["agent"]["id"],
                "model": e["model"]["id"],
                **p,
            }
            for p in e["points"]
        )
    summaries, runs = summary_rows(report, view), run_rows(report, view)
    write_csv(output / "summary.csv", summaries, list(summaries[0]))
    write_csv(output / "runs.csv", runs, list(runs[0]))
    write_csv(
        output / "harnesses.csv",
        harness_rows,
        [
            "problem",
            "wall_seconds",
            "token_limit",
            "model",
            "reasoning",
            "agent",
            "agent_version",
            "n",
            "mean_maximum_score",
            "sample_stddev",
            "min",
            "max",
            "mean_observed_seconds",
            "completed_evaluations",
            "recovered_evaluations",
            "evaluation_ids",
        ],
    )
    write_csv(
        output / "coverage.csv",
        coverage,
        ["panel", "agent", "model", "axis", "available", "n", "n_total", "partial", "reason"],
    )
    write_csv(
        output / "progress.csv",
        candidates,
        [
            "evaluation_id",
            "agent",
            "model",
            "segment_run_id",
            "submission_id",
            "status",
            "score",
            "seconds",
            "known_tokens",
            "known_usd",
            "usage_pending",
            "pending_usage_responses",
            "unknown_usage_requests",
        ],
    )
    write_csv(
        output / "curves.csv", curves, ["panel", "pair", "axis", "x", "n", "mean", "sample_stddev"]
    )
    atomic_write(output / "index.html", document(view).encode())
    return view
