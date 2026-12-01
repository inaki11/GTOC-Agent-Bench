#!/usr/bin/env python3
"""Compact verified imports in the local result archive and regenerate the report."""

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1]
CONTROL = BENCH / "archive/compact-local-20261201"
REPORT = BENCH / "analysis/comparisons/current"
VAULT = CONTROL / "vault"
MARGIN = 16 * 1024**3


def read_json(path):
    return json.loads(path.read_bytes())


def write_json(path, value):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as stream:
        part = Path(stream.name)
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    part.replace(path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def verified_packages(batch):
    batch = batch.absolute()
    if batch.resolve() != batch or not batch.is_relative_to(BENCH / "results"):
        raise ValueError(f"La recogida debe estar dentro de results/ y ser una ruta real: {batch}")
    receipts = batch / "verification"
    if not receipts.is_dir() or receipts.resolve() != receipts:
        raise ValueError(f"Faltan los recibos de verificación de {batch.name}")
    for receipt in sorted(receipts.glob("*.json")):
        if receipt.is_symlink():
            raise ValueError(f"Recibo enlazado: {receipt.name}")
        proof = read_json(receipt)
        if (
            proof.get("reused_archive")
            or proof.get("compact_source")
            or proof.get("seal_mismatches")
        ):
            continue
        if not (proof.get("archive_sha256") and proof.get("sealed_files_verified")):
            continue
        package = Path(proof["archive"])
        if package.resolve() != package or not package.is_relative_to(batch):
            raise ValueError(f"Ruta de paquete inesperada: {package}")
        if package.name != proof["run_id"] + ".tar.zst":
            raise ValueError(f"Nombre de paquete inesperado: {package.name}")
        yield package, proof


def tree_fingerprint(root):
    if not root.is_dir() or root.resolve() != root:
        raise ValueError(f"La carpeta no es una copia local directa: {root}")
    digest = hashlib.sha256()

    def fail(error):
        raise error

    for dirname, dirs, names, fd in os.fwalk(root, onerror=fail, follow_symlinks=False):
        dirs.sort()
        for name in sorted(dirs + names):
            path = (Path(dirname) / name).relative_to(root).as_posix()
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if st.st_uid != os.geteuid() or not (
                stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)
            ):
                raise ValueError(f"Entrada protegida en la copia de {root.name}")
            destination = os.readlink(name, dir_fd=fd) if stat.S_ISLNK(st.st_mode) else None
            data = [
                path,
                st.st_dev,
                st.st_ino,
                st.st_size,
                st.st_mtime_ns,
                st.st_ctime_ns,
                st.st_mode,
                destination,
            ]
            digest.update(json.dumps(data).encode() + b"\n")
    return digest.hexdigest()


def prepare(batches, output):
    from package_archive import digest_file, discard_incomplete, pack_one
    from vault import Archive, identity, regular
    from verify_tar_restore import check

    records = read_json(output) if output.is_file() else {}
    limit = (VAULT / "data.pack").stat().st_size + max(0, shutil.disk_usage(VAULT).free - MARGIN)
    packages = {p: v for batch in batches for p, v in verified_packages(batch)}
    run_ids = {proof["run_id"] for proof in packages.values()}
    related = set()
    for proof in packages.values():
        if not proof.get("core"):
            continue
        continuation = Path(proof["core"]) / "continuation.json"
        if continuation.is_relative_to(BENCH / "results") and regular(continuation):
            parent = read_json(continuation).get("parent_run_id")
            if parent in run_ids:
                related.update((parent, proof["run_id"]))
    archive = Archive(VAULT, write=True, limit=limit)
    try:
        page_size = archive.db.execute("pragma page_size").fetchone()[0]
        for package, proof in sorted(
            packages.items(),
            key=lambda item: (-item[1]["archive_bytes"], str(item[0])),
        ):
            name = package.relative_to(BENCH).as_posix()
            previous = records.get(name)
            if (
                previous
                and previous.get("kept_compressed")
                and identity(package.stat()) == previous["identity"]
            ):
                continue
            existing = archive.db.execute(
                "select id, complete, metadata from source where name=?", (name,)
            ).fetchone()
            if not package.exists() and name in records and records[name].get("retired"):
                continue
            if not regular(package) or package.stat().st_size != proof["archive_bytes"]:
                raise ValueError(f"El paquete difiere de su recibo: {package.name}")
            before = identity(package.stat())
            start = archive.pos
            if existing is None:
                pages_before = archive.db.execute("pragma page_count").fetchone()[0]
                try:
                    record = pack_one(
                        archive,
                        name,
                        proof["archive_bytes"],
                        "verified import",
                        proof["run_id"],
                        expected_sha256=proof["archive_sha256"],
                    )
                except BaseException:
                    discard_incomplete(archive, name, start)
                    raise
                source = record["id"]
                added = record["added_bytes"]
                expected = record["encoded_archive_sha256"]
                pages_after = archive.db.execute("pragma page_count").fetchone()[0]
                marginal = added + (pages_after - pages_before) * page_size
                if (
                    marginal >= proof["archive_bytes"]
                    and not proof.get("expanded_copies")
                    and proof["run_id"] not in related
                ):
                    archive.db.execute("update source set complete=0 where id=?", (source,))
                    discard_incomplete(archive, name, start)
                    records[name] = {
                        "run_id": proof["run_id"],
                        "identity": before,
                        "archive_bytes": proof["archive_bytes"],
                        "sha256": expected,
                        "unique_pack_bytes": 0,
                        "kept_compressed": True,
                    }
                    write_json(output, records)
                    print(f"Conservado {proof['run_id']} en su paquete comprimido", flush=True)
                    continue
            else:
                source, complete, raw = existing
                info = json.loads(raw)
                if (
                    not complete
                    or before[:4] != info["original"][:4]
                    or (
                        before != info["original"]
                        and digest_file(package) != info["archive_sha256"]
                    )
                ):
                    raise ValueError(
                        f"El paquete cambió desde su incorporación al archivo: {package.name}"
                    )
                added = records.get(name, {}).get("unique_pack_bytes", 0)
                expected = info["archive_sha256"]
            if expected != proof["archive_sha256"]:
                raise ValueError(f"El SHA-256 difiere del recibo de transferencia: {package.name}")
            if previous and previous.get("verified_tar_stream") and previous["identity"] == before:
                continue
            restored = check(archive, source)
            records[name] = restored | {
                "run_id": proof["run_id"],
                "identity": before,
                "archive_bytes": proof["archive_bytes"],
                "sha256": expected,
                "unique_pack_bytes": added,
                "verified_tar_stream": True,
                "retired": False,
                "expanded_copies": proof.get("expanded_copies", []),
            }
            write_json(output, records)
            print(
                f"Verificado {proof['run_id']} · {proof['archive_bytes'] / 1e9:.2f} GB → {added / 1e9:.2f} GB únicos",
                flush=True,
            )
    finally:
        archive.close()


def compare(output):
    subprocess.run(
        [
            sys.executable,
            "-m",
            "gtoc_bench",
            "compare",
            "--results",
            str(BENCH / "results"),
            "--wall-seconds",
            "28800",
            "--output",
            str(output),
        ],
        cwd=BENCH,
        check=True,
    )


def csv_payload(folder):
    return {path.name: path.read_bytes() for path in folder.glob("*.csv")}


def stage_expanded(record, staged):
    for copy in record.get("expanded_copies", ()):
        root = Path(copy["path"])
        if (
            not root.is_relative_to(BENCH / "results")
            or root.name != record["run_id"]
            or root.parent.name != "runs"
            or tree_fingerprint(root) != copy["fingerprint"]
        ):
            raise ValueError(f"La copia expandida cambió: {root}")
        stage = Path(copy["core"]) if copy.get("core") else None
        if stage and (
            not stage.is_relative_to(BENCH / "results")
            or stage.resolve() != stage
            or not stage.is_dir()
        ):
            raise ValueError(f"Ruta inesperada para los datos del informe: {stage}")
        saved = root.with_name("." + root.name + ".precompact")
        if saved.exists() or saved.is_symlink():
            raise FileExistsError(saved)
        root.rename(saved)
        staged.append((root, saved, stage, copy["fingerprint"]))
        if stage:
            stage.rename(root)


def finalize(ledger):
    from package_archive import digest_file
    from vault import Archive, identity, regular, relpath

    records = read_json(ledger)
    archive = Archive(VAULT)
    try:
        with tempfile.TemporaryDirectory(prefix=".report-build-", dir=REPORT.parent) as temp:
            temp = Path(temp)
            compare(temp / "before")
            staged = []
            try:
                for name, record in records.items():
                    if record.get("retired") or record.get("kept_compressed"):
                        continue
                    package = BENCH / relpath(name)
                    row = archive.db.execute(
                        "select name,kind,complete from source where id=?", (record["source"],)
                    ).fetchone()
                    if (
                        not package.is_relative_to(BENCH / "results")
                        or not regular(package)
                        or identity(package.stat())[:4] != record["identity"][:4]
                        or not record["verified_tar_stream"]
                        or row != (name, "tar", 1)
                        or digest_file(package) != record["sha256"]
                    ):
                        raise ValueError(f"La copia a sustituir cambió: {package.name}")
                    saved = package.with_name("." + package.name + ".precompact")
                    if saved.exists() or saved.is_symlink():
                        raise FileExistsError(saved)
                    package.rename(saved)
                    views = []
                    staged.append((name, package, saved, views))
                    stage_expanded(record, views)
                compare(temp / "after")
                before = csv_payload(temp / "before")
                if not before or before != csv_payload(temp / "after"):
                    raise ValueError("Los CSV difieren después de la compactación")
                for _, _, _, views in staged:
                    for root, saved, _, expected in views:
                        if (
                            tree_fingerprint(saved) != expected
                            or not shutil.rmtree.avoids_symlink_attacks
                        ):
                            raise ValueError(
                                f"La copia original cambió antes de retirar {root.name}"
                            )
                for name, _, saved, views in staged:
                    record = records[name]
                    record.update(retired=True, restore="recover.py tar", equivalent_report=True)
                    write_json(ledger, records)
                    for _, old_view, _, _ in views:
                        shutil.rmtree(old_view)
                    saved.unlink()
                previous_report = temp / "previous-report"
                if REPORT.exists():
                    REPORT.rename(previous_report)
                try:
                    (temp / "after").rename(REPORT)
                except BaseException:
                    if previous_report.exists():
                        previous_report.rename(REPORT)
                    raise
            finally:
                for name, package, saved, views in reversed(staged):
                    if records[name].get("retired"):
                        continue
                    for root, old_view, stage, _ in reversed(views):
                        if old_view.exists():
                            if stage and root.is_dir():
                                root.rename(stage)
                            old_view.rename(root)
                    if saved.exists() and not package.exists():
                        saved.rename(package)
    finally:
        archive.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "finalize", "run"))
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("batches", type=Path, nargs="*")
    args = parser.parse_intermixed_args()
    if args.action != "finalize" and not args.batches:
        parser.error("indica las carpetas de recogida verificadas")
    batches = [path.absolute() for path in args.batches]
    ledger = args.ledger.absolute()
    if not ledger.is_relative_to(BENCH / "results") or ledger.resolve() != ledger:
        parser.error("el recibo de compactación debe estar dentro de results/")
    os.umask(0o077)
    os.chdir(BENCH)
    sys.path.insert(0, str(CONTROL))
    with (CONTROL / "compact.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action != "finalize":
            prepare(batches, ledger)
        if args.action != "prepare":
            finalize(ledger)


if __name__ == "__main__":
    main()
