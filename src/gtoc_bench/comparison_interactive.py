"""Fixed client code of the comparative report.

The page runs exactly one script, authorized by its SHA-256 in the Content Security
Policy. Report data travels in a non-executable JSON block, so regenerating a report
never changes the script or its hash.
"""

import base64
import hashlib
import json
from pathlib import Path
from xml.etree import ElementTree

ASSETS = Path(__file__).with_name("report_assets")
SCRIPT = (ASSETS / "report.js").read_text()
CSS = (ASSETS / "report.css").read_text()


def svg_uri(name):
    encoded = base64.b64encode((ASSETS / f"{name}.svg").read_bytes()).decode()
    return f"data:image/svg+xml;base64,{encoded}"


ICONS = {name: svg_uri(name) for name in ("gtoc-bench", "anthropic", "google", "openai")}


def agent_mark(asset, color, view_box=None):
    svg = ElementTree.parse(ASSETS / f"{asset}.svg").getroot()
    path = svg.find("{http://www.w3.org/2000/svg}path")
    return {"viewBox": view_box or svg.attrib["viewBox"], "path": path.attrib["d"], "color": color}


# Use the product marks on Pareto charts. The Codex mark reuses the foreground
# of the OpenAI icon. Claude and Antigravity use claude.ai/favicon.svg and
# antigravity.google/assets/image/brand/antigravity-icon__one-color.svg.
AGENT_MARKS = {
    "claude_code": agent_mark("claude-spark", "#d97757"),
    "codex": agent_mark("openai", "#ffffff", "2 2 44 44"),
    "antigravity": agent_mark("antigravity-symbol", "#4285f4"),
}
# UPM and MIT marks: https://www.upm.es/gsfs/SFS54020 and
# https://aeroastro.mit.edu/wp-content/uploads/2026/06/MIT.svg.
# The Auckland crest comes from references/leaderboards/team-icons/auckland.svg.
INSTITUTION_LOGOS = {name: svg_uri(name) for name in ("upm", "auckland", "mit")}
AUTHOR_GROUPS = (
    ("upm", "Technical University of Madrid", "UPM · Spain", "https://www.upm.es/internacional", (
        ("Iñaki del Campo", "i%C3%B1aki-del-campo-7664b9206"),
        ("Víctor Rodríguez-Fernández", "vrodriguezf90"),
    )),
    ("auckland", "University of Auckland", "UoA · New Zealand", "https://www.auckland.ac.nz/", (
        ("Roberto Armellin", "roberto-armellin-7012957"),
        ("Jack Yarndley", "jackyarndley"),
    )),
    ("mit", "Massachusetts Institute of Technology", "MIT AeroAstro · United States", "https://aeroastro.mit.edu/", (
        ("Richard Linares", "richard-linares-68769427"),
    )),
)
SCRIPT_HASH = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
CSP = (
    "default-src 'none'; "
    f"script-src 'sha256-{SCRIPT_HASH}'; "
    "img-src 'self' data:; style-src 'unsafe-inline'; connect-src 'none'; "
    "object-src 'none'; base-uri 'none'; form-action 'none'"
)


def data_block(payload):
    """JSON that cannot close its own script element or start markup."""
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    text = text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    text = text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return f'<script type="application/json" id="report-data">{text}</script>'


def author_credits():
    groups = []
    for key, institution, affiliation, website, authors in AUTHOR_GROUPS:
        profiles = "".join(
            f'<li><a href="https://www.linkedin.com/in/{profile}/">{name}</a></li>'
            for name, profile in authors
        )
        groups.append(
            f'<div class="author-group"><a class="institution" href="{website}">'
            f'<span class="institution-mark"><img id="credit-{key}-logo" alt="" '
            f'src="{INSTITUTION_LOGOS[key]}" width="40" height="40"></span>'
            f'<strong>{institution}</strong><small>{affiliation}</small></a>'
            f'<ul class="author-list">{profiles}</ul></div>'
        )
    return (
        '<section class="credits" aria-labelledby="authors-title"><h2 id="authors-title">Authors</h2>'
        f'<div class="author-groups">{"".join(groups)}</div></section>'
    )


def document(payload, title="GTOC-Bench Results"):
    # Share the embedded crest with the standings. Reports without a historical
    # leaderboard still render every author and logo, even with JavaScript off.
    teams = payload.get("team_icons", {})
    auckland = teams.get("theantipodes", {})
    if auckland.get("src") == INSTITUTION_LOGOS["auckland"]:
        payload = {**payload, "team_icons": {**teams, "theantipodes": {**auckland, "src": "#credit-auckland-logo"}}}
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
        f"<title>{title}</title><style>{CSS}</style></head><body>"
        '<div class="app"><header class="top"><div class="masthead">'
        f'<img src="{ICONS["gtoc-bench"]}" width="38" height="38" alt=""><h1>GTOC-Bench</h1></div>'
        '<nav class="tabs" id="tabs" role="tablist" aria-label="Report sections"></nav>'
        '<div class="filters" id="filters" role="group" aria-label="Model selection"></div>'
        '</header><main id="view"><noscript><p>Enable JavaScript to view the charts '
        'or download the <a href="summary.csv">summary CSV</a>.</p></noscript></main>'
        f'<footer class="report-footer">{author_credits()}'
        '<p class="acknowledgement">We thank <a href="https://aeroastro.mit.edu/people/richard-linares/">'
        'Richard Linares</a> of MIT AeroAstro.</p>'
        '<p id="consumption"></p></footer></div>'
        + data_block({**payload, "icons": ICONS, "agent_marks": AGENT_MARKS})
        + f"<script>{SCRIPT}</script></body></html>"
    )
