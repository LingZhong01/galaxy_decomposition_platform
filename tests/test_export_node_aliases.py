from __future__ import annotations

import json
import hashlib
import zipfile

from test_account_project_capabilities import load_isolated_app


def test_node_aliases_preserve_ids_and_distinguish_parallel_branches(monkeypatch, tmp_path):
    main = load_isolated_app(monkeypatch, tmp_path)
    stamp = main.now()
    with main.connect() as conn:
        conn.execute(
            """INSERT INTO users(user_id,username,display_name,password_hash,created_at)
               VALUES(?,?,?,?,?)""",
            ("USER-OWNER", "alias_owner", "Alias Owner", main.hash_password("Alias-Test-2026!"), stamp),
        )
        conn.execute(
            "INSERT INTO projects(project_id,project_name,owner_id,description,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            ("PRJ-ALIAS", "Alias Project", "USER-OWNER", "", stamp, stamp),
        )
        conn.execute(
            """INSERT INTO galaxy_targets(
                   project_id,galaxy_id,display_name,data_type,current_source_version_id,
                   created_at,updated_at,is_deleted
               ) VALUES(?,?,?,?,?,?,?,0)""",
            ("PRJ-ALIAS", "GAL-1", "Galaxy 1", "single_band", "SRC-1", stamp, stamp),
        )
        for task_id, created_at in (("TASK-A", "2026-01-01T00:00:00+00:00"), ("TASK-B", "2026-01-02T00:00:00+00:00")):
            conn.execute(
                """INSERT INTO fit_tasks(
                       fit_task_id,project_id,owner_id,task_name,task_type,entry_source,note,
                       common_instruction,fitting_mode,data_type,fit_max_round,task_status,
                       target_count,created_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (task_id, "PRJ-ALIAS", "USER-OWNER", task_id, "single", "test", "", "",
                 "Image Fitting", "single_band", 3, "Completed", 1, created_at, created_at),
            )
            conn.execute(
                """INSERT INTO fit_task_targets(
                       fit_task_target_id,fit_task_id,galaxy_id,source_version_id,effective_instruction,
                       fitting_status,created_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?)""",
                (f"TARGET-{task_id}", task_id, "GAL-1", "SRC-1", "", "Success", created_at, created_at),
            )

        rows = [
            ("NODE-A1", None, "TASK-A", 1, 1, "2026-01-01T00:00:01+00:00"),
            ("NODE-A2", "NODE-A1", "TASK-A", 2, 1, "2026-01-01T00:00:02+00:00"),
            ("NODE-A2B", "NODE-A1", "TASK-A", 2, 2, "2026-01-01T00:00:03+00:00"),
            ("NODE-B1", None, "TASK-B", 1, 1, "2026-01-02T00:00:01+00:00"),
        ]
        for node_id, parent_id, task_id, round_index, child_index, created_at in rows:
            conn.execute(
                """INSERT INTO result_nodes(
                       node_id,parent_node_id,project_id,galaxy_id,source_version_id,fit_task_id,
                       fit_task_target_id,fit_run_id,round_id,round_index,child_index,display_name,
                       data_type,fitting_mode,fit_type,fitting_status,input_dir,output_dir,
                       input_dir_file_list,output_dir_file_list,result_summary,created_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (node_id, parent_id, "PRJ-ALIAS", "GAL-1", "SRC-1", task_id,
                 f"TARGET-{task_id}", f"RUN-{node_id}", f"ROUND-{node_id}", round_index,
                 child_index, node_id, "single_band", "Image Fitting", "AI", "Success", "", "",
                 "[]", "[]", "{}", created_at, created_at),
            )

        aliases = main.node_display_map(conn, "PRJ-ALIAS", "GAL-1")

    assert aliases["NODE-A1"]["display_id"] == "1-1"
    assert aliases["NODE-A2"]["display_id"] == "1-2A"
    assert aliases["NODE-A2B"]["display_id"] == "1-2B"
    assert aliases["NODE-A2B"]["parent_display_id"] == "1-1"
    assert aliases["NODE-B1"]["display_id"] == "2-1"


def test_export_artifacts_keep_only_final_round_configuration(monkeypatch, tmp_path):
    main = load_isolated_app(monkeypatch, tmp_path)
    storage = tmp_path / "storage" / "node"
    storage.mkdir(parents=True)
    files = {
        "_iter1.feedme": "G) iter1.cons\n",
        "_iter1.cons": "1 n 0.2 to 8\n",
        "_iter2.feedme": "G) iter2.cons\n",
        "_iter2.cons": "1 n 0.5 to 6\n",
        "image.fit": "raw image",
        "mask.fits": "mask",
        "fit.log": "done",
    }
    for name, content in files.items():
        (storage / name).write_text(content, encoding="utf-8")
    manifest = lambda names: json.dumps([
        {"name": name, "path": str(storage / name)} for name in names
    ])
    selected = main._final_node_artifacts({
        "round_index": 2,
        "input_dir_file_list": manifest(["_iter1.feedme", "_iter1.cons", "_iter2.feedme", "_iter2.cons", "image.fit", "mask.fits"]),
        "output_dir_file_list": manifest(["fit.log"]),
    })
    assert {path.name for path in selected} == {"_iter2.feedme", "_iter2.cons", "fit.log"}


def test_export_job_builds_human_readable_archive(monkeypatch, tmp_path):
    main = load_isolated_app(monkeypatch, tmp_path)
    main.register(main.RegisterIn(username="export_owner", password="Export-Test-2026!"))
    with main.connect() as conn:
        owner = dict(conn.execute("SELECT * FROM users WHERE username='export_owner'").fetchone())
    stamp = main.now()
    source_dir = tmp_path / "storage" / "source"
    node_dir = tmp_path / "storage" / "node"
    source_dir.mkdir(parents=True)
    node_dir.mkdir(parents=True)
    source_file = source_dir / "image.fit"
    source_file.write_text("source", encoding="utf-8")
    feedme = node_dir / "_iter1.feedme"
    constraint = node_dir / "_iter1.cons"
    result = node_dir / "summary.md"
    feedme.write_text("G) _iter1.cons\n", encoding="utf-8")
    constraint.write_text("1 n 0.2 to 8\n", encoding="utf-8")
    result.write_text("# Result\n", encoding="utf-8")
    manifest = lambda paths: json.dumps([
        {"name": path.name, "path": str(path)} for path in paths
    ])
    with main.connect() as conn:
        conn.execute(
            "INSERT INTO projects(project_id,project_name,owner_id,description,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            ("PRJ-EXPORT", "Export Project", owner["user_id"], "", stamp, stamp),
        )
        conn.execute(
            """INSERT INTO galaxy_targets(
                   project_id,galaxy_id,display_name,data_type,current_source_version_id,
                   created_at,updated_at,is_deleted
               ) VALUES(?,?,?,?,?,?,?,0)""",
            ("PRJ-EXPORT", "GAL-EXPORT", "Export Galaxy", "single_band", "SRC-EXPORT", stamp, stamp),
        )
        conn.execute(
            """INSERT INTO source_versions(
                   source_version_id,project_id,galaxy_id,version_index,storage_dir,files_json,
                   created_by,created_at,thumbnail_status
               ) VALUES(?,?,?,?,?,?,?,?,?)""",
            ("SRC-EXPORT", "PRJ-EXPORT", "GAL-EXPORT", 1, str(source_dir), manifest([source_file]),
             owner["user_id"], stamp, "pending"),
        )
        conn.execute(
            """INSERT INTO fit_tasks(
                   fit_task_id,project_id,owner_id,task_name,task_type,entry_source,note,
                   common_instruction,fitting_mode,data_type,fit_max_round,task_status,
                   target_count,created_at,updated_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("TASK-EXPORT", "PRJ-EXPORT", owner["user_id"], "Export", "single", "test", "", "",
             "Image Fitting", "single_band", 1, "Completed", 1, stamp, stamp),
        )
        conn.execute(
            """INSERT INTO fit_task_targets(
                   fit_task_target_id,fit_task_id,galaxy_id,source_version_id,effective_instruction,
                   fitting_status,created_at,updated_at
               ) VALUES(?,?,?,?,?,?,?,?)""",
            ("TARGET-EXPORT", "TASK-EXPORT", "GAL-EXPORT", "SRC-EXPORT", "", "Success", stamp, stamp),
        )
        conn.execute(
            """INSERT INTO result_nodes(
                   node_id,project_id,galaxy_id,source_version_id,fit_task_id,fit_task_target_id,
                   fit_run_id,round_id,round_index,display_name,data_type,fitting_mode,fit_type,
                   fitting_status,input_dir,output_dir,input_dir_file_list,output_dir_file_list,
                   result_summary,created_at,updated_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("NODE-EXPORT", "PRJ-EXPORT", "GAL-EXPORT", "SRC-EXPORT", "TASK-EXPORT", "TARGET-EXPORT",
             "RUN-EXPORT", "ROUND-EXPORT", 1, "Round 1", "single_band", "Image Fitting", "AI",
             "Success", str(node_dir), str(node_dir), manifest([source_file, feedme, constraint]),
             manifest([result]), "{}", stamp, stamp),
        )
        conn.execute(
            """INSERT INTO export_jobs(
                   export_id,owner_id,project_id,galaxy_ids_json,status,created_at,expires_at
               ) VALUES(?,?,?,?,?,?,?)""",
            ("EXPORT-TEST", owner["user_id"], "PRJ-EXPORT", json.dumps(["GAL-EXPORT"]),
             "Pending", stamp, "2099-01-01T00:00:00Z"),
        )

    main._build_export_job("EXPORT-TEST")
    with main.connect() as conn:
        job = dict(conn.execute("SELECT * FROM export_jobs WHERE export_id='EXPORT-TEST'").fetchone())
    assert job["status"] == "Ready"
    with zipfile.ZipFile(job["file_path"]) as archive:
        names = set(archive.namelist())
        assert "Export_Project/GAL-EXPORT/source/image.fit" in names
        assert "Export_Project/GAL-EXPORT/fit-01/round-01/model.feedme" in names
        assert "Export_Project/GAL-EXPORT/fit-01/round-01/constraints.cons" in names
        assert "Export_Project/GAL-EXPORT/fit-01/round-01/node.json" in names
        assert "Export_Project/GAL-EXPORT/history.json" in names
        assert "Export_Project/export-manifest.json" in names
        assert "Export_Project/GAL-EXPORT/fit-01/round-01/image.fit" not in names
        export_manifest = json.loads(archive.read("Export_Project/export-manifest.json"))
        source_record = export_manifest["targets"][0]["source_files"][0]
        assert source_record["archive_path"] == "Export_Project/GAL-EXPORT/source/image.fit"
        assert source_record["sha256"] == hashlib.sha256(b"source").hexdigest()

    with main.connect() as conn:
        snapshot = main._export_snapshot(conn, "PRJ-EXPORT", ["GAL-EXPORT"])
        fingerprint = main._snapshot_fingerprint(snapshot)
        conn.execute(
            "UPDATE export_jobs SET snapshot_fingerprint=?,snapshot_json=? WHERE export_id='EXPORT-TEST'",
            (fingerprint, json.dumps(snapshot)),
        )
    reused = main.create_export(
        main.ExportTargetsIn(project_id="PRJ-EXPORT", galaxy_ids=["GAL-EXPORT"]),
        main.BackgroundTasks(),
        owner,
    )
    assert reused["reused"] is True
    assert reused["export_id"] == "EXPORT-TEST"

    from starlette.requests import Request
    monkeypatch.setattr(main, "EXPORT_PUBLIC_URL", "https://public.example")
    for host in ("public.example", "untrusted.example"):
        request = Request({"type": "http", "scheme": "https", "path": "/", "headers": [(b"host", host.encode())]})
        result = main.export_download_script("EXPORT-TEST", owner, request).body.decode()
        expected = main.EXPORT_PUBLIC_URL if host == "public.example" else main.PLATFORM_PUBLIC_URL
        assert expected + "/api/download-exports/" in result
        assert "untrusted.example" not in result
    script_response = main.export_download_script("EXPORT-TEST", owner)
    script = script_response.body.decode("utf-8")
    compile(script, "download_EXPORT-TEST.py", "exec")
    assert '--output-dir' in script
    assert '--overwrite' in script
    assert "Refusing to overwrite existing export" in script
    assert "Unsafe archive member" in script
