"""Pinned official Codex host client; only the client reads its credentials."""

import base64
import hashlib
import io
import json
import os
import platform
import subprocess
import tarfile
from pathlib import Path

from . import ROOT
from .auth import Profiles, auth_path, checked_profile, http_client
from .config import pins
from .storage import atomic_write

DEFAULT_DIR = "~/.config/gtoc-bench/codex"


def binary_path():
    return Path.home() / ".local/share/gtoc-bench/codex" / pins()["codex"]["version"] / "codex"


def verify_binary():
    binary = binary_path()
    helper = binary.with_name("codex-code-mode-host")
    manifest = binary.with_name("verified-package.json")
    if any(not p.is_file() or p.is_symlink() for p in (binary, helper, manifest)):
        raise ValueError("Install the pinned official client: gtoc install-agent codex")
    recorded = json.loads(manifest.read_text())
    files = recorded["files"]
    for path in (binary, helper):
        if hashlib.sha256(path.read_bytes()).hexdigest() != files.get(path.name):
            raise ValueError("Pinned Codex executable/helper checksum mismatch")
    result = subprocess.check_output([str(binary), "--version"], text=True, timeout=30).strip()
    if result != "codex-cli " + pins()["codex"]["version"]:
        raise ValueError("Host Codex version does not match the benchmark pin")
    subprocess.run([str(helper), "--help"], capture_output=True, check=True, timeout=20)
    return {
        "version": result,
        "sha256": files["codex"],
        "helper_sha256": files["codex-code-mode-host"],
        "package_integrity": recorded["package_integrity"],
    }


def install():
    system = {"Linux": "linux", "Darwin": "darwin"}.get(platform.system())
    cpu = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "x64"}.get(platform.machine())
    if not system or not cpu:
        raise ValueError("Native Codex supports Linux/macOS arm64 and x64 hosts")
    lock = json.loads((ROOT / "environments/package-lock.json").read_text())
    entry = lock["packages"][f"node_modules/@openai/codex-{system}-{cpu}"]
    if entry["version"] != f"{pins()['codex']['version']}-{system}-{cpu}":
        raise ValueError("Codex platform package does not match the agent pin")
    if not entry["resolved"].startswith("https://registry.npmjs.org/@openai/codex/-/"):
        raise ValueError("Codex package must come from the official npm package")
    with http_client() as client:
        response = client.get(entry["resolved"])
        response.raise_for_status()
        data = response.content
    expected = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
    if expected != entry["integrity"]:
        raise ValueError("Codex platform package integrity mismatch")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        candidates = [m for m in archive if m.isfile() and Path(m.name).name == "codex"]
        if len(candidates) != 1:
            raise ValueError("No unique Codex binary in the pinned platform package")
        parent = Path(candidates[0].name).parent
        executables = {
            Path(m.name).name: archive.extractfile(m).read()
            for m in archive
            if m.isfile() and Path(m.name).parent == parent
        }
    if not {"codex", "codex-code-mode-host"}.issubset(executables):
        raise ValueError("Pinned official platform package is missing a required Codex helper")
    destination = binary_path()
    auth_path(destination.parent).mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, payload in executables.items():
        path = destination.with_name(name)
        atomic_write(path, payload)
        path.chmod(0o700)
    atomic_write(
        destination.with_name("verified-package.json"),
        json.dumps(
            {
                "package_integrity": entry["integrity"],
                "files": {
                    name: hashlib.sha256(payload).hexdigest()
                    for name, payload in executables.items()
                },
            },
            indent=2,
        ).encode(),
    )
    verify_binary()
    return destination


def profile_environment(directory=DEFAULT_DIR, profile="default"):
    base = Profiles(directory, checked_profile(profile))
    base.prepare()
    home = auth_path(base.directory / profile)
    Profiles(home).prepare()
    # Never inherit keys, desktop credentials, custom endpoints or personal config.
    env = {
        k: os.environ[k]
        for k in ("HOME", "PATH", "USER", "LOGNAME", "LANG", "TERM", "TMPDIR")
        if k in os.environ
    }
    env["CODEX_HOME"] = str(home)
    return base, env


def auth_command(action, directory=DEFAULT_DIR, profile="default", device=False):
    verify_binary()
    base, env = profile_environment(directory, profile)
    with base.lock(timeout=0):
        command = [str(binary_path()), "-c", 'cli_auth_credentials_store="file"']
        command += (
            ["login", "--device-auth"]
            if action == "login" and device
            else ["login"]
            if action == "login"
            else ["login", "status"]
            if action == "status"
            else ["logout"]
        )
        return subprocess.call(command, env=env, cwd=env["CODEX_HOME"], umask=0o077)
