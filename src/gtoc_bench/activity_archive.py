"""Restore the timing inputs of compact runs from local audit archives."""

import hashlib
import json
import os
import re
import subprocess
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from .comparison_recovery import artifact, sha256
from .storage import read_events

TRACE = re.compile(r"requests/[A-Za-z0-9_-]{1,128}/response\.jsonl(?:\.gz)?")
AGENT_FILES = {"agent/transcript.jsonl", "native-client/tools.jsonl"}


def _transfer_files(run, archive, receipt_path):
    # Some early runs failed before sealing. Their operator receipt binds the
    # entire single-run archive to the same manifest, events and final status.
    receipt = json.loads(receipt_path.read_bytes())
    manifest = json.loads(artifact(run, "manifest.json").read_bytes())
    anchors = ("manifest.json", "events.jsonl", "status.json")
    if (
        receipt.get("run_id") != manifest["run_id"]
        or receipt.get("sealed") is not False
        or receipt.get("all_transfer_hashes_verified") is not True
        or receipt.get("archive_sha256") != sha256(archive)
        or any(
            sha256(artifact(run, name)) != receipt.get("canonical_source_sha256", {}).get(name)
            for name in anchors
        )
    ):
        raise ValueError("Timing archive does not match the verified transfer receipt and run")
    # These unsealed streams use the original relative path in the request metadata.
    names = {}
    for event in read_events(run / "events.jsonl"):
        if event["type"] != "model_request_finished":
            continue
        directory = f"requests/{event['request_id']}"
        metadata = artifact(run, f"{directory}/metadata.json")
        if metadata.is_file():
            name = (json.loads(metadata.read_bytes()).get("response_trace") or {}).get("path")
            if isinstance(name, str) and TRACE.fullmatch(name) and name.startswith(directory + "/"):
                names[name] = None
    return names


@contextmanager
def _members(path):
    if path.suffix == ".zst":
        with subprocess.Popen(
            ["zstd", "-qdc", "--", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as process:
            try:
                with tarfile.open(fileobj=process.stdout, mode="r|", bufsize=1024**2) as archive:
                    yield archive
            finally:
                # A partial read is intentional once all requested members have been found.
                process.terminate()
                process.stdout.close()
    else:
        with tarfile.open(path, mode="r|*", bufsize=1024**2) as archive:
            yield archive


def _restore_file(source, size, dest, expected):
    if size > 512 * 1024**2:
        raise ValueError(f"Timing artifact exceeds the size limit: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".restore-") as tmp:
        digest = hashlib.sha256()
        while chunk := source.read(1024**2):
            digest.update(chunk)
            tmp.write(chunk)
        if tmp.tell() != size or (expected is not None and digest.hexdigest() != expected):
            raise ValueError(f"Timing artifact does not match its seal: {dest}")
        tmp.flush()
        try:
            os.link(tmp.name, dest)
            return True
        except FileExistsError:
            if dest.is_symlink() or not dest.is_file() or sha256(dest) != digest.hexdigest():
                raise ValueError(f"Existing timing artifact differs: {dest}") from None
            return False


def restore_activity(archive, runs, *, transfer_receipt=None):
    """Read an archive once for {member prefix: run directory}, never extracting other members."""
    archive = Path(archive)
    if transfer_receipt and set(runs) != {"run"}:
        raise ValueError("A transfer receipt must describe one run under the 'run' prefix")
    pending, results = {}, {}
    for prefix, root in runs.items():
        parent = PurePosixPath(prefix)
        if parent.is_absolute() or ".." in parent.parts:
            raise ValueError("Archive member prefix must be relative")
        root = Path(root)
        if root.is_symlink() or not root.is_dir():
            raise ValueError(f"Missing or unsafe run directory: {root}")
        if transfer_receipt:
            files = _transfer_files(root, archive, Path(transfer_receipt))
        else:
            files = json.loads(artifact(root, "integrity.json").read_bytes())["files"]
        result = results[prefix] = {"restored": 0, "existing": 0, "missing": []}
        for name, expected in files.items():
            if name not in AGENT_FILES and not TRACE.fullmatch(name):
                continue
            if not transfer_receipt and not re.fullmatch(r"[0-9a-f]{64}", str(expected)):
                raise ValueError(f"Invalid timing artifact seal: {name}")
            dest = artifact(root, name)
            if dest.exists() and expected is not None:
                if not dest.is_file() or sha256(dest) != expected:
                    raise ValueError(f"Existing timing artifact differs: {dest}")
                result["existing"] += 1
            else:
                pending[str(parent / name)] = (dest, expected, prefix, name)
        del files
    if pending:
        try:
            with _members(archive) as stream:
                for member in stream:
                    stream.members.clear()
                    key = member.name.removeprefix("./")
                    entry = pending.get(key)
                    if entry is None or not member.isreg():
                        continue
                    dest, expected, prefix, _ = entry
                    with stream.extractfile(member) as source:
                        restored = _restore_file(source, member.size, dest, expected)
                    results[prefix]["restored" if restored else "existing"] += 1
                    del pending[key]
                    if not pending:
                        break
        except (tarfile.TarError, EOFError) as exc:
            raise ValueError(f"Unreadable timing archive: {archive}") from exc
    for _, _, prefix, name in pending.values():
        results[prefix]["missing"].append(name)
    return results
