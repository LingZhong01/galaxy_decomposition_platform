#!/usr/bin/env python3
"""Generate missing source previews for source versions imported before preview support."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import connect, init_database, json_value, parse_json
from app.source_preview import render_source_preview


def main() -> None:
    init_database()
    with connect() as conn:
        rows = conn.execute(
            "SELECT source_version_id,storage_dir,files_json,thumbnail_path FROM source_versions ORDER BY created_at"
        ).fetchall()
    generated = failed = skipped = 0
    for row in rows:
        if row["thumbnail_path"] and Path(row["thumbnail_path"]).is_file():
            skipped += 1
            continue
        preview = render_source_preview(row["storage_dir"])
        files = parse_json(row["files_json"], [])
        if preview["path"]:
            path = Path(preview["path"])
            if not any(item.get("path") == str(path) for item in files):
                files.append({"name": path.name, "size": path.stat().st_size, "path": str(path)})
            generated += 1
        else:
            failed += 1
        with connect() as conn:
            conn.execute(
                """UPDATE source_versions SET files_json=?,thumbnail_path=?,thumbnail_status=?,thumbnail_error=?
                   WHERE source_version_id=?""",
                (json_value(files), preview["path"] or None, preview["status"],
                 preview["error"] or None, row["source_version_id"]),
            )
        label = "OK" if preview["path"] else f"FAILED: {preview['error']}"
        print(f"{row['source_version_id']}: {label}")
    print(f"generated={generated} failed={failed} skipped={skipped}")


if __name__ == "__main__":
    main()
