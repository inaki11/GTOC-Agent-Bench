"""Apply judge ownership and modes after the last COPY in every image recipe."""

import os
from pathlib import Path

# COPY preserves source checkout modes, including private 0600 edited files.
# The unprivileged CLI must be able to import trusted benchmark code.
for path in [Path("/opt/gtoc/src"), *Path("/opt/gtoc/src").rglob("*")]:
    if path.is_symlink():
        raise ValueError(f"Unexpected symlink in benchmark source: {path}")
    os.chown(path, 0, 0)
    path.chmod(0o755 if path.is_dir() else 0o644)

for directory in Path("/opt/gtoc/problems").glob("*/validator"):
    for path in [directory, *directory.rglob("*")]:
        if path.is_symlink():
            raise ValueError(f"Unexpected symlink in protected judge: {path}")
        os.chown(path, 0, 1001)
        executable = path.name.endswith("_Verify") or path.name == "GTOC11Check_Linux"
        path.chmod(0o750 if path.is_dir() else 0o550 if executable else 0o440)

# Known-answer smoke controls are benchmark internals, not agent solution data.
for path in [
    Path("/opt/gtoc/environments/judge-checks"),
    *Path("/opt/gtoc/environments/judge-checks").rglob("*"),
]:
    if path.is_symlink():
        raise ValueError(f"Unexpected symlink in evaluator controls: {path}")
    os.chown(path, 0, 1001)
    path.chmod(0o750 if path.is_dir() else 0o440)
