"""The report page: one hash-authorized script, inert data and stable series identity."""

import base64
import hashlib
import json
import re

from gtoc_bench.comparison_interactive import CSP, SCRIPT, SCRIPT_HASH, data_block, document
from gtoc_bench.comparison_view import TEAM_ICON_DIR, build_pairs, historical_team_icons


def presentation(**overrides):
    return {
        "primary_agents": ["claude_code", "codex"],
        "excluded_models": {},
        "series_order": ["claude_code/model-b", "codex/model-a"],
        "agent_names": {"codex": "Codex", "claude_code": "Claude Code"},
        "model_names": {"model-a": "Model A"},
        "secondary_section": {},
    } | overrides


def group(agent, model, version="1", reasoning="max"):
    return {"agent": agent, "model": model, "agent_version": version, "reasoning": reasoning}


def test_script_hash_matches_the_policy_and_the_fixed_script():
    digest = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    assert digest == SCRIPT_HASH and f"'sha256-{digest}'" in CSP
    assert "innerHTML" not in SCRIPT and "eval(" not in SCRIPT


def test_data_block_cannot_close_its_element_or_inject_markup():
    hostile = {"name": "</script><script>alert(1)</script>", "line": "a b", "amp": "&"}
    block = data_block(hostile)
    inner = block.removeprefix('<script type="application/json" id="report-data">')
    inner = inner.removesuffix("</script>")
    assert "<" not in inner and ">" not in inner and "&" not in inner
    assert json.loads(inner) == hostile
    page = document(hostile)
    assert page.count("<script>") == 1
    assert re.findall(r"<script[ >]", page).count("<script ") == 1


def test_author_profiles_and_institution_logos_render_without_standings():
    footer = document({}).split('<footer class="report-footer">', 1)[1].split("</footer>", 1)[0]
    profiles = re.findall(r'<li><a href="https://www\.linkedin\.com/in/([^"]+)/">([^<]+)</a>', footer)
    assert profiles == [
        ("i%C3%B1aki-del-campo-7664b9206", "Iñaki del Campo"),
        ("vrodriguezf90", "Víctor Rodríguez-Fernández"),
        ("roberto-armellin-7012957", "Roberto Armellin"),
        ("jackyarndley", "Jack Yarndley"),
        ("richard-linares-68769427", "Richard Linares"),
    ]
    assert re.findall(r'id="credit-(\w+)-logo" alt="" src="data:image/svg\+xml;base64,', footer) == [
        "upm", "auckland", "mit"
    ]


def test_historical_icons_are_edition_specific_and_embed_the_portrait_once():
    def panel(problem, names):
        return {"problem": problem, "history": {"teams": [{"name": name} for name in names]}}

    panels = [
        panel("gtoc11", ["TsinghuaLAD&509", "theAntipodes"]),
        panel("gtoc12", ["Jet Propulsion Laboratory", "ESA's Advanced Concepts Team & Friends"]),
        panel("gtoc13", ["TheAntipodes", "ACT&Friends", "THU-LAD", "SJTU_LAD", "Unknown team"]),
        panel("other", ["ACT&Friends", "TheAntipodes"]),
    ]
    icons = historical_team_icons(panels)
    keys = [[team.get("icon") for team in p["history"]["teams"]] for p in panels]
    assert keys == [
        ["tsinghua", "theantipodes"],
        ["nasa", "esa"],
        ["theantipodes", "esa", "tsinghua", "sjtu", None],
        [None, None],
    ]
    assert set(icons) == {"tsinghua", "theantipodes", "nasa", "esa", "sjtu"}
    emblem = icons["theantipodes"]
    portrait = emblem["portrait"]
    assert emblem["label"] == "University of Auckland" and emblem["style"] == "emblem"
    assert portrait["label"] == "Roberto Armellin"
    page = document({"panels": panels, "team_icons": icons})
    for image, filename in [(emblem, "auckland.svg"), (portrait, "roberto-armellin.png")]:
        original = (TEAM_ICON_DIR / filename).read_bytes()
        assert base64.b64decode(image["src"].split(",", 1)[1]) == original
        assert page.count(image["src"]) == 1


def test_historical_icon_catalog_matches_exact_names_in_official_standings():
    catalog = json.loads((TEAM_ICON_DIR / "catalog.json").read_text())
    for problem in catalog["rosters"]:
        standings = json.loads((TEAM_ICON_DIR.parent / problem / "official-final.json").read_text())
        teams = [{"name": row["team"]} for row in standings["entries"]]
        icons = historical_team_icons([{"problem": problem, "history": {"teams": teams}}])
        assignments = [
            (name, key)
            for key, entry in catalog["icons"].items()
            for name in entry["teams"].get(problem, [])
        ]
        assert sorted(assignments) == sorted((t["name"], t["icon"]) for t in teams if "icon" in t)
        assert all(icon["src"].startswith("data:image/") for icon in icons.values())


def test_series_slots_follow_configuration_not_rank_and_other_agents_share_model_colour():
    report = {
        "presentation": presentation(),
        "panels": [
            {
                "groups": [
                    group("codex", "model-a"),
                    group("swe_agent", "model-a"),
                    group("claude_code", "model-b"),
                    group("codex", "model-c"),
                ]
            }
        ],
    }
    pairs = {p["key"]: p for p in build_pairs(report, report["presentation"])}
    assert pairs["claude_code/model-b/max"]["slot"] == 0
    assert pairs["codex/model-a/max"]["slot"] == 1
    assert pairs["codex/model-c/max"]["slot"] == 2  # next free slot, never a reused one
    other = pairs["swe_agent/model-a/max"]
    assert other["tier"] == "secondary" and other["dashed"] and other["slot"] == 1
    assert pairs["codex/model-a/max"]["label"] == "Codex · Model A"
    assert other["label"] == "swe_agent · Model A"


def test_two_versions_in_one_panel_stay_separate_series():
    report = {
        "presentation": presentation(),
        "panels": [{"groups": [group("codex", "model-a", "1"), group("codex", "model-a", "2")]}],
    }
    keys = [p["key"] for p in build_pairs(report, report["presentation"])]
    assert sorted(keys) == ["codex/model-a/max@1", "codex/model-a/max@2"]


def test_catalog_family_orders_effort_variants_without_inventing_runs():
    config = presentation(
        primary_agents=["antigravity"],
        series_order=["antigravity/gemini-4-neon", "antigravity/gemini-4-argon"],
        hidden_by_default=["antigravity/gemini-4-argon"],
        model_names={"gemini-4-argon": "Gemini 4 Argon"},
    )
    report = {"panels": [{"groups": [group("antigravity", "gemini-4-argon-high")]}]}
    pair, = build_pairs(report, config)
    assert pair["series"] == "antigravity/gemini-4-argon" and pair["slot"] == 1
    assert pair["model"] == "gemini-4-argon-high" and pair["model_name"] == "Gemini 4 Argon"
    assert pair["default_hidden"]
