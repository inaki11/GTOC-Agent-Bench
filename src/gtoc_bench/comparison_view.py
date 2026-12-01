"""Compact, presentation-ready data for the interactive comparative report.

Everything here is derived from the canonical comparison dictionary. No score, token
count or price is recomputed with different rules: the view only selects, labels and
packs values so the report script can draw them.
"""

import base64
import json
import os
import statistics
from urllib.parse import quote

from . import ROOT
from .comparison import report_model_key
from .comparison_activity import BUCKETS, DECILES, SERIES

UNITS = {"gtoc12": "kg"}
INDEX_TARGET_RUNS = 5
STATUS = {"valid": "v", "invalid": "i", "validator_error": "e", "unverified": "u"}
TEAM_ICON_DIR = ROOT / "references/leaderboards/team-icons"
TEAM_ICON_MIME = {".png": "image/png", ".ico": "image/x-icon", ".svg": "image/svg+xml"}

# Translations of operator notes in the original run records. Match the complete
# note so a revised account is never silently replaced by an older translation.
OPERATOR_NOTES = {
    ("El primer envío abortó el juez protegido con SIGABRT; no hubo ningún veredicto válido/invalid "
     "de la solución. Se descarta el tramo migrado a Spark2 y se restaura el checkpoint anterior "
     "con 16 evaluaciones."):
        "The validator aborted on the first submission (SIGABRT) and returned no verdict. "
        "The Spark2 segment was discarded. The previous checkpoint retained 16 evaluations.",
    ("El cliente del validador era inaccesible para el agente desde el inicio del tramo "
     "(fuentes root con modo 0600; en el primer tramo también faltaba el auxiliar oficial de Codex)."):
        "The agent could not read the validator client from the start. Its files were readable only "
        "by root. The first segment also lacked the official Codex helper.",
    ("Presupuesto de 8 h agotado. El cierre del controlador falló por un timeout de docker kill; "
     "las comprobaciones posteriores confirmaron el controlador detenido y la ausencia del contenedor. "
     "La mejor solución se revalidó con la misma imagen: 11.528,8 kg. Faltan el resumen y el sello "
     "final originales; recuperación posterior para comparación descriptiva."):
        "The 8-hour budget expired. Docker timed out during shutdown. Later checks confirmed that "
        "the controller had stopped and the container was gone. The same image revalidated the best "
        "solution at 11,528.8 kg. The original summary and integrity seal are missing.",
}


def team_image_uri(path):
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{TEAM_ICON_MIME[path.suffix]};base64,{encoded}"


def historical_team_icons(panels, directory=TEAM_ICON_DIR):
    """Annotate view rows by exact edition and team name, embedding each matching image once."""
    catalog = directory / "catalog.json"
    if not catalog.is_file():
        return {}
    icons = json.loads(catalog.read_text(encoding="utf-8"))["icons"]
    affiliations = {
        (problem, name): key
        for key, icon in icons.items()
        for problem, names in icon["teams"].items()
        for name in names
    }
    embedded = {}
    for panel in panels:
        for team in panel["history"]["teams"]:
            key = affiliations.get((panel["problem"], team["name"]))
            if key is None:
                continue
            team["icon"] = key
            if key in embedded:
                continue
            icon = icons[key]
            image = {
                "label": icon["label"],
                "style": icon.get("style", "emblem"),
                "src": team_image_uri(directory / icon["file"]),
            }
            if portrait := icon.get("portrait"):
                image["portrait"] = {
                    "label": portrait["label"],
                    "src": team_image_uri(directory / portrait["file"]),
                }
            embedded[key] = image
    return embedded


def agent_name(config, agent):
    return config["agent_names"].get(agent, agent)


def model_name(config, model):
    return config["model_names"].get(model, model)


def pair_key(agent, model, reasoning):
    return f"{agent}/{model}/{reasoning}"


def group_key(group, groups):
    """Agent versions of one pair share a series unless they meet in the same panel."""
    key = pair_key(group["agent"], group["model"], group["reasoning"])
    clash = sum(
        (g["agent"], g["model"], g["reasoning"])
        == (group["agent"], group["model"], group["reasoning"])
        for g in groups
    )
    return key + (f"@{group['agent_version']}" if clash > 1 else "")


def mean(values):
    values = [v for v in values if v is not None]
    return statistics.mean(values) if values else None


def round_or_none(value, digits=6):
    return None if value is None else round(value, digits)


def build_pairs(report, config):
    """Keep each measured configuration distinct, ordered by its catalog family."""
    order = {key: index for index, key in enumerate(config["series_order"])}
    primary = set(config["primary_agents"])
    found = {}
    for panel in report["panels"]:
        for group in panel["groups"]:
            key = group_key(group, panel["groups"])
            series = report_model_key(f"{group['agent']}/{group['model']}", order)
            entry = found.setdefault(
                key,
                {
                    "key": key,
                    "series": series,
                    "default_hidden": series in config.get("hidden_by_default", []),
                    "agent": group["agent"],
                    "model": group["model"],
                    "reasoning": group["reasoning"],
                    "agent_name": agent_name(config, group["agent"]),
                    "model_name": config["model_names"].get(
                        group["model"], model_name(config, series.split("/", 1)[1])
                    ),
                    "versions": [],
                    "tier": "primary" if not primary or group["agent"] in primary else "secondary",
                },
            )
            if group["agent_version"] not in entry["versions"]:
                entry["versions"].append(group["agent_version"])
    pairs = sorted(
        found.values(),
        key=lambda p: (
            p["tier"] != "primary",
            order.get(p["series"], len(order)),
            p["agent"],
            p["model"],
            str(p["reasoning"]),
        ),
    )
    # Reserve catalog slots even when a model has no runs in this report.
    used, by_model = set(), {}
    for pair in pairs:
        slot = order.get(pair["series"])
        if slot is not None and pair["tier"] == "primary" and slot not in used:
            pair["slot"] = slot
            used.add(slot)
            by_model[pair["model"]] = slot
    free = iter(range(len(order), len(order) + len(pairs)))
    for pair in pairs:
        if "slot" in pair:
            continue
        if pair["tier"] == "secondary" and pair["model"] in by_model:
            pair["slot"] = by_model[pair["model"]]
        else:
            pair["slot"] = next(free)
            by_model.setdefault(pair["model"], pair["slot"])
        pair["dashed"] = pair["tier"] == "secondary"
    variants = {}
    for pair in pairs:
        variants.setdefault((pair["agent"], pair["model_name"]), set()).add(
            (pair["model"], pair["reasoning"])
        )
    for pair in pairs:
        pair.setdefault("dashed", False)
        pair["label"] = (
            f"{pair['agent_name']} · {pair['model_name']}"
            + (
                f" · {pair['reasoning']}"
                if len(variants[pair["agent"], pair["model_name"]]) > 1
                else ""
            )
            + (f" · {pair['versions'][0]}" if "@" in pair["key"] else "")
        )
    return pairs


def run_view(evaluation, problem_panel, key, output):
    """Every candidate of one logical evaluation, joined across continuations."""
    axis = evaluation.get("axis_status", {})
    segments = []
    for segment in evaluation["segments"]:
        audit = os.path.join(segment["path"], "exports/audit.html")
        segments.append(
            {
                "id": segment["run_id"],
                "s": round(segment["start_seconds"], 3),
                "k": segment["start_tokens"],
                "u": round_or_none(segment.get("start_usd")),
                "elapsed": round(segment["elapsed_seconds"], 3),
                "stop": segment.get("stop_reason"),
                "recovery": segment.get("recovery_mode"),
                "recovered": bool(segment.get("post_run_recovery")),
                "audit": quote(os.path.relpath(audit, output), safe="/")
                if os.path.isfile(audit)
                else None,
            }
        )
    points = [
        [
            round(p["seconds"], 3),
            p["known_tokens"],
            round_or_none(p.get("known_usd")),
            p["score"],
            STATUS.get(p["status"], "u"),
        ]
        for p in evaluation["points"]
    ]
    improvements = evaluation.get("improvements", [])
    return {
        "id": evaluation["evaluation_id"],
        "panel": problem_panel,
        "pair": key,
        "version": evaluation["agent"]["version"],
        "best": evaluation["best_score"],
        "finished": evaluation["protocol_finished"],
        "recovered": evaluation["recovered_finalization"],
        "seconds": round(evaluation["observed_seconds"], 3),
        "horizon": {
            "t": round(evaluation["time_horizon"], 3),
            "k": evaluation["known_tokens"],
            "u": round_or_none(evaluation["known_usd"]),
        },
        "axes": {
            short: {
                "ok": axis.get(name, {}).get("available", True),
                "partial": axis.get(name, {}).get("partial", False),
                "reason": axis.get(name, {}).get("reason"),
            }
            for short, name in (("t", "seconds"), ("k", "known_tokens"), ("u", "known_usd"))
        },
        "tokens": evaluation["known_tokens"],
        "breakdown": evaluation.get("token_breakdown"),
        "usd": round_or_none(evaluation["known_usd"]),
        "priced_tokens": evaluation.get("priced_tokens"),
        "category_usd": evaluation.get("category_usd"),
        "price_partial": evaluation.get("price_partial", False),
        "time_to_best": round(improvements[-1]["seconds"], 3) if improvements else None,
        "milestones": len(improvements),
        "verdicts": evaluation.get("verdict_counts", {}),
        "validations": evaluation["validations"],
        "activity": evaluation["activity"],
        "clock_policy": evaluation.get("clock_policy"),
        "notes": [OPERATOR_NOTES.get(note, note) for note in evaluation.get("price_notes", [])],
        "segments": segments,
        "points": points,
    }


def pair_summary(group, runs):
    stats = group["maximum_scores"]
    attempts = sum(r["validations"]["attempts"] for r in runs)
    valid = sum(r["validations"]["valid"] for r in runs)
    improvements = sum(r["validations"]["improvements"] for r in runs)
    activities = [r["activity"] for r in runs]
    seconds = sum(a["seconds"] for a in activities)
    trend = []
    improvement_trend = []
    for i in range(DECILES):
        admissions = [a["admissions_per_decile"][i] for a in activities]
        improvement_trend.append(
            {
                "attempts": sum(admissions),
                "improvements": sum(a["improvements_per_decile"][i] for a in activities),
                "runs": sum(n > 0 for n in admissions),
            }
        )
        decile = {}
        for kind in SERIES:
            samples = [a["trend"][i][kind] for a in activities if a["trend"][i][kind]["n"]]
            decile[kind] = {
                "seconds": statistics.median(s["median_seconds"] for s in samples)
                if samples
                else None,
                "runs": len(samples),
                "n": sum(s["n"] for s in samples),
            }
        trend.append(decile)
    tokens = [r["tokens"] for r in runs]
    breakdowns = [r["breakdown"] for r in runs if r["breakdown"]]
    breakdown = (
        {f: mean([b.get(f, 0) for b in breakdowns]) for f in sorted(set().union(*breakdowns))}
        if breakdowns
        else None
    )
    curves = {}
    for short, name in (("t", "seconds"), ("k", "known_tokens"), ("u", "known_usd")):
        data = group["curves"][name]
        curves[short] = (
            {
                "rows": [[round(r[name], 6), r["mean"], r["stddev"], r["n"]] for r in data["rows"]],
                "n": data["n"],
                "partial": data["partial"],
            }
            if data["available"]
            else {"rows": None, "reason": data["reason"], "n": 0, "partial": True}
        )
    return {
        "n": stats["n"],
        "validations": {
            "attempts": attempts,
            "attempts_per_run": attempts / len(runs) if runs else None,
            "valid": valid,
            "valid_fraction": valid / attempts if attempts else None,
            "improvements": improvements,
            "improvement_fraction": improvements / attempts if attempts else None,
            "by_decile": improvement_trend,
        },
        "activity": {
            "fraction": {
                k: sum(a["exclusive_seconds"][k] for a in activities) / seconds if seconds else None
                for k in BUCKETS
            },
            "observable_runs": {k: sum(a["observable"][k] for a in activities) for k in BUCKETS},
            "thinking_runs": sum(bool(a["episodes"].get("thinking")) for a in activities),
            "command_runs": sum(bool(a["episodes"].get("command")) for a in activities),
            "thinking_overlap_seconds": sum(
                a["thinking_execution_overlap_seconds"] for a in activities
            ),
            "trend": trend,
            "admissions_per_decile": [d["attempts"] for d in improvement_trend],
        },
        "mean": stats["mean"],
        "sd": stats["stddev"],
        "best": stats["max"],
        "worst": stats["min"],
        "rank_mean": group.get("historical_rank_mean"),
        "rank_best": group.get("historical_rank_best"),
        "finished": group["completed_evaluations"],
        "recovered": group["recovered_evaluations"],
        "valid": group["valid_evaluations"],
        "tokens": mean(tokens),
        "breakdown": breakdown,
        "usd": mean([r["usd"] for r in runs]),
        "usd_partial": any(r["price_partial"] or r["usd"] is None for r in runs),
        "tokens_partial": any(r["axes"]["k"]["partial"] for r in runs),
        "time_to_best": mean([r["time_to_best"] for r in runs]),
        "runs": [r["id"] for r in runs],
        "curves": curves,
        "versions": [group["agent_version"]],
    }


def index_values(panels, key, references):
    parts = []
    for panel in panels:
        pair = panel["pairs"].get(key)
        reference = references[panel["id"]]
        value = None
        if pair and pair["mean"] is not None and reference is not None and reference > 0:
            value = 100 * pair["mean"] / reference
        parts.append(value)
    return parts, statistics.mean(parts) if None not in parts else None


def benchmark_indices(panels, pairs):
    """Compare independent run means with official winners at each resource budget."""
    primary = [p["key"] for p in pairs if p["tier"] == "primary"]
    budgets = {}
    for panel in panels:
        budgets.setdefault((panel["wall_hours"], panel["token_limit"]), []).append(panel)
    indices = []
    for (hours, tokens), members in budgets.items():
        references, agent_references = {}, {}
        for panel in members:
            history = panel["history"]
            teams = history["teams"] if history["available"] else []
            references[panel["id"]] = next(
                (team["score"] for team in teams if team["rank"] == 1), None
            )
            agent_references[panel["id"]] = max(
                (s["mean"] for k, s in panel["pairs"].items() if k in primary and s["mean"] is not None),
                default=None,
            )
        rows = []
        for key in primary:
            counts = [p["pairs"][key]["n"] if key in p["pairs"] else 0 for p in members]
            if not any(counts):
                continue
            parts, score = index_values(members, key, references)
            agent_parts, agent_score = index_values(members, key, agent_references)
            rows.append({
                "key": key,
                "parts": parts,
                "score": score,
                "sample_sizes": counts,
                "provisional": score is not None and min(counts) < INDEX_TARGET_RUNS,
                "agent_parts": agent_parts,
                "agent_score": agent_score,
            })
        indices.append(
            {
                "hours": hours,
                "token_limit": tokens,
                "panel_ids": [p["id"] for p in members],
                "labels": [p["label"] for p in members],
                "reference_kind": "official_historical_winner",
                "references": references,
                "agent_references": agent_references,
                "target_runs": INDEX_TARGET_RUNS,
                "rows": rows,
            }
        )
    return indices


def build_view(report, output):
    config = report["presentation"]
    pairs = build_pairs(report, config)
    evaluations = {e["evaluation_id"]: e for e in report["evaluations"]}
    counts = {}
    for panel in report["panels"]:
        counts[panel["problem"]] = counts.get(panel["problem"], 0) + 1
    runs, panels = {}, []
    for panel in report["panels"]:
        problem = panel["problem"]
        label = f"GTOC {problem[4:].upper()}" if problem.startswith("gtoc") else problem.upper()
        if counts[problem] > 1:
            label += f" · {panel['wall_seconds'] / 3600:g} h"
        summaries = {}
        for group in panel["groups"]:
            key = group_key(group, panel["groups"])
            members = []
            for rid in group["evaluation_ids"]:
                runs[rid] = run_view(evaluations[rid], panel["id"], key, output)
                members.append(runs[rid])
            summaries[key] = pair_summary(group, members)
        history = panel["history"]
        teams = []
        if history["available"]:
            teams = [
                {"name": r["name"], "score": r["score"], "rank": r["historical_rank"]}
                for r in history["rows"]
                if r["kind"] == "historical"
            ]
        harness = [
            {
                "model": c["model"],
                "model_name": model_name(config, c["model"]),
                "reasoning": c["reasoning"],
                "rows": [
                    {
                        "pair": group_key(
                            {**h, "model": c["model"], "reasoning": c["reasoning"]},
                            [
                                {**g, "model": c["model"], "reasoning": c["reasoning"]}
                                for g in c["harnesses"]
                            ],
                        ),
                        "agent_name": agent_name(config, h["agent"]),
                        "version": h["agent_version"],
                        "n": h["maximum_scores"]["n"],
                        "mean": h["maximum_scores"]["mean"],
                        "sd": h["maximum_scores"]["stddev"],
                        "runs": h["evaluation_ids"],
                        "finished": h["completed_evaluations"],
                    }
                    for h in c["harnesses"]
                ],
            }
            for c in panel["harness_comparisons"]
        ]
        panels.append(
            {
                "id": panel["id"],
                "problem": problem,
                "label": label,
                "unit": UNITS.get(problem, "points"),
                "wall_hours": panel["wall_seconds"] / 3600,
                "token_limit": panel["token_limit"],
                "pairs": summaries,
                "history": {
                    "available": history["available"],
                    "reason": history.get("reason"),
                    "comparable": history.get("benchmark_comparable", False),
                    "note": history.get("note"),
                    "source": history.get("source"),
                    "captured": history.get("captured_at_utc"),
                    "teams": teams,
                },
                "harness": harness,
            }
        )
    reasons = {
        "disqualified_infrastructure": "Disqualified after an infrastructure failure",
        "depends_on_disqualified_run": "Continuation of a disqualified run",
        "awaiting_provider_continuation": "Awaiting continuation after a provider failure",
        "missing_final_summary": "Missing final summary and no verified recovery",
        "not_a_finalized_started_evaluation": "Run start or completion could not be confirmed",
        "outside_selected_problem_or_original_budget": "Outside the selected edition or time budget",
        "explicit_research_time_extension": "Segment with an explicit time extension",
        "excluded_by_report_configuration": "Excluded by the report settings",
    }
    excluded = [
        {
            "id": item.get("run_id", item.get("root_run_id")),
            "reason": reasons.get(item["reason"], item["reason"]),
            "detail": OPERATOR_NOTES.get(item.get("detail"), item.get("detail")) or item.get("model") or "",
            "path": item.get("path", ""),
        }
        for item in report["excluded"]
    ]
    omitted = config["excluded_models"]
    prices = [
        {
            "model": model,
            "input": rates["input"],
            "cached": rates["cached_input"],
            "write": rates.get("cache_write"),
            "write_long": rates.get("cache_write_long"),
            "long_context": rates.get("long_context"),
            "output": rates["output"],
            "source": rates.get("source"),
        }
        for model, rates in report["prices"]["models"].items()
        if report_model_key(model, omitted) not in omitted
        and report["prices"].get("aliases", {}).get(model, model) == model
        and not any(
            report["prices"].get("aliases", {}).get(m) == model for m in omitted
        )
    ]
    team_icons = historical_team_icons(panels)
    return {
        "schema": 1,
        "generated": report["created_at_utc"],
        "prices_as_of": report["prices"]["as_of"],
        "reproduce": {
            "command": report["reproduce_command"],
            "workdir": report["reproduce_workdir"],
        },
        "duplicates": len(report["duplicate_copies"]),
        "pairs": pairs,
        "catalog": [
            {
                "series": series,
                "agent": agent,
                "agent_name": agent_name(config, agent),
                "model": model,
                "model_name": model_name(config, model),
                "default_hidden": series in config.get("hidden_by_default", []),
            }
            for series in config["series_order"]
            for agent, model in [series.split("/", 1)]
            if (not config["primary_agents"] or agent in config["primary_agents"])
            and report_model_key(model, omitted) not in omitted
        ],
        "panels": panels,
        "team_icons": team_icons,
        "indices": benchmark_indices(panels, pairs),
        "runs": runs,
        "excluded": excluded,
        "prices": prices,
    }
