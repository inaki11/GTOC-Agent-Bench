import gzip
import hashlib
import io
import json
import tarfile

import pytest

from gtoc_bench.activity_archive import restore_activity
from gtoc_bench.comparison_activity import SegmentActivity, summarize_activity


def add_file(archive, name, data):
    member = tarfile.TarInfo(name)
    member.size = len(data)
    archive.addfile(member, io.BytesIO(data))


def test_restore_verified_timing_for_multiple_runs_without_mixing_clocks(tmp_path):
    trace = "requests/abc/response.jsonl.gz"
    archive_path = tmp_path / "backup.tar.gz"
    runs = {}
    with tarfile.open(archive_path, "w:gz") as archive:
        for i, edition in enumerate(("gtoc11", "gtoc12", "gtoc13"), start=1):
            root = runs[edition] = tmp_path / edition
            root.mkdir()
            rows = []
            for phase, at in (("added", 2), ("done", 2 + i)):
                event = {
                    "type": f"response.output_item.{phase}",
                    "item": {"id": "r", "type": "reasoning"},
                }
                rows.append(
                    json.dumps({"elapsed_seconds": at, "data": f"data: {json.dumps(event)}\n\n"})
                )
            raw = gzip.compress(("\n".join(rows) + "\n").encode())
            files = {trace: hashlib.sha256(raw).hexdigest()}
            (root / "integrity.json").write_text(json.dumps({"files": files}))
            add_file(archive, f"./{edition}/{trace}", raw)
            add_file(archive, f"{edition}/workspace/notes", b"unrelated")
    for count, result in enumerate(
        (restore_activity(archive_path, runs), restore_activity(archive_path, runs))
    ):
        for i, (edition, root) in enumerate(runs.items(), start=1):
            assert result[edition] == {"restored": 1 - count, "existing": count, "missing": []}
            assert not (root / "workspace").exists()
            activity = SegmentActivity(root)
            activity.provider(root / "requests/abc", {})
            activity.receipts = {"candidate": 8}
            measured = summarize_activity([(activity.finish(root), 10)], 10)
            assert measured["trend"][8]["thinking_per_validation"] == {"n": 1, "median_seconds": i}


def test_restore_rejects_mismatches_and_ignores_links_and_traversal(tmp_path):
    root, archive_path = tmp_path / "copy", tmp_path / "backup.tar"
    root.mkdir()
    name = "agent/transcript.jsonl"
    original = b"verified"
    (root / "integrity.json").write_text(
        json.dumps({"files": {name: hashlib.sha256(original).hexdigest()}})
    )
    with tarfile.open(archive_path, "w") as archive:
        add_file(archive, "elsewhere", original)
        add_file(archive, f"run/../{name}", original)
        for link_type in (tarfile.SYMTYPE, tarfile.LNKTYPE):
            link = tarfile.TarInfo(f"run/{name}")
            link.type, link.linkname = link_type, "elsewhere"
            archive.addfile(link)
    assert restore_activity(archive_path, {"run": root})["run"]["missing"] == [name]
    assert not (root / name).exists()
    with tarfile.open(archive_path, "w") as archive:
        add_file(archive, f"run/{name}", b"wrong")
    with pytest.raises(ValueError, match="seal"):
        restore_activity(archive_path, {"run": root})
    assert not (root / name).exists()
    dest = root / name
    dest.write_bytes(b"existing")
    with pytest.raises(ValueError, match="Existing timing artifact differs"):
        restore_activity(archive_path, {"run": root})
    assert dest.read_bytes() == b"existing"


def test_unsealed_timing_requires_an_archive_and_run_bound_transfer_receipt(tmp_path):
    name = "requests/abc/response.jsonl"
    root, archive_path, proof = tmp_path / "run", tmp_path / "backup.tar", tmp_path / "receipt.json"
    (root / name).parent.mkdir(parents=True)
    (root / "requests/abc/metadata.json").write_text(json.dumps({"response_trace": {"path": name}}))
    event = {"sequence": 1, "type": "model_request_finished", "request_id": "abc"}
    (root / "manifest.json").write_text('{"run_id":"run-1"}')
    (root / "status.json").write_text("{}")
    (root / "events.jsonl").write_text(json.dumps(event) + "\n")
    with tarfile.open(archive_path, "w") as archive:
        add_file(archive, "run/" + name, b"source bytes")
    record = {
        "run_id": "run-1",
        "all_transfer_hashes_verified": True,
        "sealed": False,
        "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        "canonical_source_sha256": {
            f: hashlib.sha256((root / f).read_bytes()).hexdigest()
            for f in ("manifest.json", "events.jsonl", "status.json")
        },
    }
    proof.write_text(json.dumps(record | {"archive_sha256": "0" * 64}))
    with pytest.raises(ValueError, match="transfer receipt"):
        restore_activity(archive_path, {"run": root}, transfer_receipt=proof)
    assert not (root / name).exists()
    proof.write_text(json.dumps(record))
    assert (
        restore_activity(archive_path, {"run": root}, transfer_receipt=proof)["run"]["restored"]
        == 1
    )
    assert (root / name).read_bytes() == b"source bytes"
    (root / "status.json").write_text('{"state":"different"}')
    with pytest.raises(ValueError, match="transfer receipt"):
        restore_activity(archive_path, {"run": root}, transfer_receipt=proof)
