# GTOC-Bench

GTOC-Bench measures how well AI coding agents solve spacecraft trajectory
optimization problems from the Global Trajectory Optimisation Competition (GTOC).

**[Explore the GTOC-Bench leaderboard](https://gtoc-bench.com/)**

Compare Codex, Claude Code and Antigravity across three missions. Each score
uses the best valid solution found in eight hours. The index averages each
system’s performance relative to the historical winners.

| Mission | Agent rankings | Best submission and code |
| --- | --- | --- |
| GTOC 11 · Dyson sphere construction | [GTOC 11 results](https://gtoc-bench.com/gtoc11/) | [GTOC 11 solution](https://gtoc-bench.com/best-solutions/gtoc11/) |
| GTOC 12 · Sustainable asteroid mining | [GTOC 12 results](https://gtoc-bench.com/gtoc12/) | [GTOC 12 solution](https://gtoc-bench.com/best-solutions/gtoc12/) |
| GTOC 13 · Robotic exploration of an exoplanetary system | [GTOC 13 results](https://gtoc-bench.com/gtoc13/) | [GTOC 13 solution](https://gtoc-bench.com/best-solutions/gtoc13/) |

[Methods and data](https://gtoc-bench.com/methods/) · [Summary CSV](https://gtoc-bench.com/summary.csv) · [Per-run results CSV](https://gtoc-bench.com/runs.csv)

## Earlier research

GTOC-Bench grew out of our earlier study of AI agents on GTOC 12.

Del Campo Sánchez-Hermosilla, I., Cuervo, P., Rodriguez-Fernandez, V.,
Armellin, R., & Yarndley, J. (2026). *Can LLMs Do Rocket Science? Exploring the
Limits of Complex Reasoning with GTOC 12*. AIAA SciTech 2026 Forum.
[DOI 10.2514/6.2026-2379](https://doi.org/10.2514/6.2026-2379) ·
[Extended version on arXiv](https://arxiv.org/abs/2602.03630)

## How it works

The main comparison has a hard limit of **8 hours per run** and uses **20 logical
CPU cores** as the reference budget. Each run pairs a coding agent with a
language model. The agent gets the problem statement and data, runs its code
in a container, and can submit solutions to the validator throughout the run.

The benchmark records every submission and scores the run by its best valid
solution. The report averages those scores across repeated runs of each pair
and shows progress by time, tokens, and estimated API cost.

The historical rankings show where those scores would place among the original
teams. Human teams had longer to work, and their scores can include bonuses for
early submissions or weights based on other teams' results. GTOC-Bench uses
fixed values for those factors. For GTOC 13, the historical comparison applies
the 2.5% day-28 bonus to agent scores. Raw validator scores stay unchanged.

## Problems

The public report covers GTOC 11, 12 and 13. GTOC X is also available locally.

| Problem | Task |
| --- | --- |
| [GTOC X](problems/gtocx/statement.md) | Settle stars across the galaxy. |
| [GTOC 11](problems/gtoc11/statement.md) | Deliver asteroids to build a Dyson ring. |
| [GTOC 12](problems/gtoc12/statement.md) | Mine asteroids and return material to Earth. |
| [GTOC 13](problems/gtoc13/statement.md) | Explore an exoplanetary system with solar sails. |

## Try it locally

Check an included GTOC 13 solution from the repository root.
[Install uv](https://docs.astral.sh/uv/getting-started/installation/).

```sh
uv run --locked --python 3.13 --extra judge gtoc validate --problem gtoc13 --local \
  tests/fixtures/gtoc13/planetx-conic.txt
```

The validator returns a valid score of about 21.93 points.

To run Codex on GTOC 12, install Docker and choose a model your OpenAI API
account can use. Set `OPENAI_API_KEY` in the file specified by
`provider.env_file`. Keep that file outside the repository with permissions
`600`. [Example configuration](configs/codex.yaml).

```sh
uv run --locked gtoc build
uv run --locked gtoc run configs/codex.yaml
```

The example has a one-hour limit and makes billable API calls. It saves
submissions, scores, and available traces to `results/`.
[Other agents and sign-in options](configs/).

## Build a report

With saved runs in `results/`, generate the eight-hour comparison locally.

```sh
uv run --locked gtoc compare --wall-seconds 28800
```

Open `analysis/comparisons/current/index.html`. For runs with another time
budget, change `--wall-seconds`. The generator works from recorded results.

## Documentation

- [Benchmark design and experimental protocol](DESIGN.md)
- [Container setup and validator checks](docs/container-images.md)
- [Report metrics and scoring](docs/comparative-analysis.md)
- [Historical leaderboards and sources](references/leaderboards/README.md)
- [License](LICENSE)
