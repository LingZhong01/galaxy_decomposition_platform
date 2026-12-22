"""Restore missing GalfitS PNGs from recorded outputs. Dry run unless --apply."""
import argparse
import filecmp
import json
from pathlib import Path
import shutil
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def candidates(directory, staging):
    reference = directory / "all_bands_comparisonimage_fit.png"
    if not reference.exists():
        reference = directory / "all_bands_comparison.png"
    status = directory / "round_status.json"
    if not reference.is_file() or not status.is_file():
        return
    outputs = json.loads(status.read_text(encoding="utf-8")).get("outputs", [])
    for name in outputs:
        if not isinstance(name, str) or not name.lower().endswith(("image_fit.png", "imagefit.png", "sed_model.png", "sedmodel.png")):
            continue
        source = Path(name)
        if not source.is_absolute() or source.is_symlink() or not source.is_file():
            continue
        source = source.resolve()
        if not source.is_relative_to(staging) or source.parent.parent.name != "output":
            continue
        # A later SED round can reuse a non-adjacent Image round.
        comparison = source.parent / "all_bands_comparison.png"
        if comparison.is_file() and filecmp.cmp(reference, comparison, shallow=False):
            yield source


def backfill(conn, staging, apply=False):
    from app.main import artifact_record, merge_artifacts, sync_node_manifest
    rows = conn.execute("""SELECT node_id,output_dir,output_dir_file_list FROM result_nodes
        WHERE is_deleted=0 AND data_type='multi_band' AND fitting_status='Success'""").fetchall()
    count = 0
    for row in rows:
        directory = Path(row["output_dir"]).resolve()
        if directory.parent.name != row["node_id"] or directory.name != "output":
            continue
        additions = []
        manifest = row["output_dir_file_list"]
        known = {item["path"] for item in json.loads(manifest or "[]")}
        try:
            sources = list(candidates(directory, staging.resolve()))
        except (ValueError, OSError, AttributeError) as error:
            print(row["node_id"], "skipped", error)
            continue
        for source in sources:
            dest = directory / source.name
            if dest.is_symlink() or (dest.exists() and not filecmp.cmp(source, dest, shallow=False)):
                continue
            if dest.exists() and str(dest) in known:
                continue
            print(row["node_id"], source.name)
            if apply and not dest.exists():
                with source.open("rb") as src, dest.open("xb") as out:
                    shutil.copyfileobj(src, out)
            additions.append(artifact_record(str(dest)))
            count += 1
        if apply and additions:
            with conn:
                updated = conn.execute("""UPDATE result_nodes SET output_dir_file_list=?
                    WHERE node_id=? AND output_dir_file_list IS ? AND is_deleted=0""",
                    (json.dumps(merge_artifacts(manifest, additions)), row["node_id"], manifest))
                if updated.rowcount != 1:
                    raise RuntimeError("Node changed during backfill")
                sync_node_manifest(conn, row["node_id"])
    print("nodes:", len(rows), "restored:" if apply else "recoverable:", count)
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--staging", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    mode = "rw" if args.apply else "ro"
    with sqlite3.connect(args.db.resolve().as_uri() + "?mode=" + mode, uri=True) as db:
        db.row_factory = sqlite3.Row
        backfill(db, args.staging, args.apply)
