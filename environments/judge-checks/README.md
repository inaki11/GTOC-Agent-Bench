# Private evaluator smoke controls

Every run and continuation evaluates one known valid control and one invalid
control before starting its agent or experiment clock. The agent UID cannot
read this directory in the image; the controller provides short-lived controls
to the CLI and removes them before the agent starts.

- GTOC11: the ten initial departure records and unchanged ring/control rows
  from the organizer-provided example, with no asteroid transfers. The official
  checker accepts it with score zero. Derived from the existing regression
  fixture; it contains no historical competition submission.
- GTOC12: existing valid zero-mass and invalid controls.
- GTOC13: existing `planetx-conic.txt` regression fixture, score
  21.92704582292371 with B=1.
- GTOCX: existing `small-tree.txt` regression fixture, score
  14.005617704632781 with B=1.

These controls are infrastructure checks, never benchmark candidates or model
results. Keep their expected scores in `evaluator_preflight.py` synchronized.
