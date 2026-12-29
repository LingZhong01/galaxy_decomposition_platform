import asyncio
import io
import zipfile
from pathlib import Path
from tempfile import SpooledTemporaryFile

import pytest
from fastapi import BackgroundTasks, UploadFile

from test_account_project_capabilities import expect_http_error, load_isolated_app


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    app = load_isolated_app(monkeypatch, tmp_path)
    monkeypatch.setattr(app, "render_source_preview", lambda _: {"path": "", "status": "pending", "error": ""})
    app.register(app.RegisterIn(username="deletion_owner", password="Deletion-Test-2026!"))
    with app.connect() as conn:
        owner = dict(conn.execute("SELECT * FROM users WHERE username='deletion_owner'").fetchone())
    return app, owner


def import_galaxy(app, owner, contents, galaxy_id="GALAXY_1"):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{galaxy_id}/raw/image.fits", contents)
    with SpooledTemporaryFile() as upload:
        upload.write(buffer.getvalue())
        upload.seek(0)
        return asyncio.run(app.import_project_archive(
            "Reupload", "single_band", UploadFile(file=upload, filename="data.zip"), owner,
        ))


def create_task(app, owner, project_id, **kwargs):
    body = app.FitTaskIn(project_id=project_id, task_name="Fit", target_ids=["GALAXY_1"], **kwargs)
    return app.create_fit_task(body, BackgroundTasks(), owner)["fit_task_id"]


def test_single_band_round_default(workspace):
    app, owner = workspace
    project = import_galaxy(app, owner, b"single")["project_id"]
    task_id = create_task(app, owner, project)
    with app.connect() as conn:
        assert conn.execute("SELECT fit_max_round FROM fit_tasks WHERE fit_task_id=?", (task_id,)).fetchone()[0] == 3


def test_same_name_upload_preserves_historical_source_and_nodes(workspace):
    app, owner = workspace
    original = import_galaxy(app, owner, b"original")
    project = original["project_id"]
    galaxy = "GALAXY_1"
    original_id = original["targets"][0]["source_version_id"]
    expect_http_error(409, lambda: import_galaxy(app, owner, b"duplicate"))
    old_task = create_task(app, owner, project)
    expect_http_error(409, lambda: app.delete_target(project, galaxy, owner))
    with app.connect() as conn:
        node_id = conn.execute("SELECT node_id FROM result_nodes WHERE fit_task_id=?", (old_task,)).fetchone()[0]
        conn.execute("UPDATE result_nodes SET fitting_status='Success' WHERE node_id=?", (node_id,))
        conn.execute(
            "UPDATE fit_task_targets SET fitting_status='Success',ai_selected_node_id=? WHERE fit_task_id=?",
            (node_id, old_task),
        )
        conn.execute("UPDATE galaxy_targets SET accepted_node_id=? WHERE project_id=?", (node_id, project))
    app.delete_target(project, galaxy, owner)
    assert app.targets(project, owner) == []
    new_id = import_galaxy(app, owner, b"replacement")["targets"][0]["source_version_id"]
    assert new_id != original_id
    with app.connect() as conn:
        sources = {row["source_version_id"]: Path(row["storage_dir"]) for row in conn.execute("SELECT * FROM source_versions")}
        assert (sources[original_id] / "raw/image.fits").read_bytes() == b"original"
        assert (sources[new_id] / "raw/image.fits").read_bytes() == b"replacement"
        assert app._export_snapshot(conn, project, [galaxy])["targets"][0]["nodes"] == []
    current = app.targets(project, owner)[0]
    assert current["result_count"] == 0
    assert current["accepted_node_id"] is None
    assert current["latest_fit_task_id"] is None
    assert app.history(project, galaxy, owner)["nodes"] == []
    assert app.history(project, galaxy, owner, original_id)["nodes"][0]["node_id"] == node_id
    historical_target = app.fit_task_detail(old_task, owner)["targets"][0]
    assert historical_target["read_only"] is True
    assert historical_target["node"]["node_id"] == node_id
    assert create_task(app, owner, project) != old_task


def test_delete_task_group_requires_stopped_targets_and_keeps_records(workspace):
    app, owner = workspace
    project = import_galaxy(app, owner, b"image")["project_id"]
    root = create_task(app, owner, project)
    child = create_task(app, owner, project, source_fit_task_id=root)
    expect_http_error(409, lambda: app.delete_fit_task(root, owner))
    expect_http_error(404, lambda: app.delete_fit_task(root, {"user_id": "another-user"}))
    with app.connect() as conn:
        pending = conn.execute("SELECT fit_task_target_id FROM fit_task_targets WHERE fit_task_id=?", (child,)).fetchone()[0]
    app.stop_fit_target(pending)
    # The older attempt is still pending even though the latest one has stopped.
    expect_http_error(409, lambda: app.delete_fit_task(root, owner))
    app.stop_fit_task(root, owner)
    assert app.list_fit_tasks(user=owner)[0]["can_delete"] is True
    assert app.delete_fit_task(child, owner)["fit_task_id"] == root
    assert app.delete_fit_task(root, owner)["fit_task_id"] == root
    assert app.list_fit_tasks(user=owner) == []
    assert app.targets(project, owner)[0]["latest_fit_task_id"] is None
    with app.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM fit_tasks").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM source_versions").fetchone()[0] == 1
    expect_http_error(409, lambda: app.retry_failed_fit_task(root, BackgroundTasks(), owner))
    expect_http_error(409, lambda: app.restart_stopped_fit_task(root, BackgroundTasks(), owner))


def test_delete_failed_task_group_hides_all_attempts_and_preserves_nodes(workspace):
    app, owner = workspace
    project = import_galaxy(app, owner, b"image")["project_id"]
    root = create_task(app, owner, project)
    retry = create_task(app, owner, project, source_fit_task_id=root)
    with app.connect() as conn:
        conn.execute("UPDATE fit_task_targets SET fitting_status='Failed' WHERE fit_task_id=?", (root,))
    assert app.list_fit_tasks(user=owner)[0]["can_delete"] is False
    expect_http_error(409, lambda: app.delete_fit_task(root, owner))

    with app.connect() as conn:
        conn.execute("UPDATE fit_task_targets SET fitting_status='Failed' WHERE fit_task_id=?", (retry,))
    assert app.list_fit_tasks(user=owner)[0]["can_delete"] is True
    assert app.delete_fit_task(root, owner)["fit_task_id"] == root
    assert app.list_fit_tasks(user=owner) == []
    with app.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM result_nodes").fetchone()[0] == 2


def test_restart_only_stopped_targets_from_original_source(workspace):
    app, owner = workspace
    project = import_galaxy(app, owner, b"first")["project_id"]
    original = import_galaxy(app, owner, b"second", "GALAXY_2")
    root = app.create_fit_task(app.FitTaskIn(
        project_id=project, task_name="Fit", target_ids=["GALAXY_1", "GALAXY_2"],
        target_components=dict.fromkeys(["GALAXY_1","GALAXY_2"], "disk(sersic)"),
        fit_max_round=2, common_instruction="Fit the disk", target_instructions={"GALAXY_2": "Check residuals"},
    ), BackgroundTasks(), owner)["fit_task_id"]
    with app.connect() as conn:
        conn.execute("UPDATE fit_task_targets SET fitting_status='Success' WHERE fit_task_id=?", (root,))
        conn.execute("UPDATE result_nodes SET fitting_status='Success' WHERE fit_task_id=?", (root,))
        base = conn.execute(
            "SELECT node_id FROM result_nodes WHERE fit_task_id=? AND galaxy_id='GALAXY_2'", (root,),
        ).fetchone()[0]

    child = app.create_fit_task(app.FitTaskIn(
        project_id=project, task_name="Refine", target_ids=["GALAXY_2"], source_fit_task_id=root,
    ), BackgroundTasks(), owner)["fit_task_id"]
    with app.connect() as conn:
        conn.execute(
            """UPDATE fit_task_targets SET base_node_id=?,target_instruction='Adjust previous result',
               effective_instruction='Use previous node',instruction_mode='replace' WHERE fit_task_id=?""",
            (base, child),
        )
    expect_http_error(409, lambda: app.restart_stopped_fit_task(root, BackgroundTasks(), owner))
    app.stop_fit_task(root, owner)
    assert app.list_fit_tasks(user=owner)[0]["can_restart"] is True
    background = BackgroundTasks()
    restarted = app.restart_stopped_fit_task(root, background, owner)
    assert restarted["target_count"] == 1 and restarted["task_group_id"] == root
    assert len(background.tasks) == 1
    with app.connect() as conn:
        task = conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=?", (restarted["fit_task_id"],)).fetchone()
        target = conn.execute(
            "SELECT * FROM fit_task_targets WHERE fit_task_id=?", (task["fit_task_id"],),
        ).fetchone()
        node = conn.execute("SELECT * FROM result_nodes WHERE fit_task_id=?", (task["fit_task_id"],)).fetchone()
        assert (task["entry_source"], task["fit_max_round"]) == ("restart_stopped", 2)
        assert (task["workflow_mode"], task["expert_components"]) == ("expert", "disk(sersic)")
        assert target["galaxy_id"] == "GALAXY_2"
        assert target["source_version_id"] == original["targets"][0]["source_version_id"]
        assert target["effective_instruction"] == "Fit the disk\nCheck residuals"
        assert target["base_node_id"] is None and node["parent_node_id"] is None and node["round_index"] == 1
        assert conn.execute("SELECT fitting_status FROM result_nodes WHERE node_id=?", (base,)).fetchone()[0] == "Success"
        assert conn.execute("SELECT fitting_status FROM fit_task_targets WHERE fit_task_id=?", (child,)).fetchone()[0] == "Cancelled"
    listed = app.list_fit_tasks(user=owner)[0]
    assert listed["can_restart"] is False and listed["success_count"] == 1 and listed["active_count"] == 1
    expect_http_error(409, lambda: app.restart_stopped_fit_task(root, BackgroundTasks(), owner))


def test_default_fit_task_names_count_same_day_per_project(workspace, monkeypatch):
    app, owner = workspace
    project = import_galaxy(app, owner, b"first")["project_id"]
    import_galaxy(app, owner, b"second", "GALAXY_2")
    stamp = "2026-12-17T16:00:00Z"
    monkeypatch.setattr(app, "now", lambda: stamp)

    def submit(targets, request_id, task_name=None):
        return app.create_fit_task(app.FitTaskIn(
            project_id=project, target_ids=targets, request_id=request_id, task_name=task_name,
        ), BackgroundTasks(), owner)

    single = ["GALAXY_1"]
    batch = ["GALAXY_1", "GALAXY_2"]
    assert app.suggest_fit_task_name(project, single[0], owner)["task_name"] == "2026-12-18_GALAXY_1"
    first = submit(single, "single-first")
    assert first["task_name"] == "2026-12-18_GALAXY_1"
    assert submit(single, "single-first")["fit_task_id"] == first["fit_task_id"]
    assert app.suggest_fit_task_name(project, single[0], owner)["task_name"] == "2026-12-18_GALAXY_1-1"
    assert submit(single, "single-second")["task_name"] == "2026-12-18_GALAXY_1-1"
    assert submit(single, "single-third")["task_name"] == "2026-12-18_GALAXY_1-2"
    assert submit(["GALAXY_2"], "another-galaxy")["task_name"] == "2026-12-18_GALAXY_2"

    assert submit(batch, "batch-first")["task_name"] == "2026-12-18_00-00-00_批量拟合"
    stamp = "2026-12-18T01:23:45Z"
    assert app.suggest_fit_task_name(project, user=owner)["task_name"] == "2026-12-18_09-23-45_批量拟合-1"
    assert submit(batch, "batch-second")["task_name"] == "2026-12-18_09-23-45_批量拟合-1"
    assert submit(batch, "batch-third")["task_name"] == "2026-12-18_09-23-45_批量拟合-2"
    assert submit(batch, "explicit", "我的批次")["task_name"] == "我的批次"
    stamp = "2026-12-18T16:00:00Z"
    assert submit(single, "next-day")["task_name"] == "2026-12-19_GALAXY_1"


def test_direct_upload_can_reuse_deleted_name(workspace):
    app, owner = workspace
    project = import_galaxy(app, owner, b"old data")["project_id"]
    app.delete_target(project, "GALAXY_1", owner)
    with SpooledTemporaryFile() as upload:
        upload.write(b"new data")
        upload.seek(0)
        replacement = asyncio.run(app.upload_target(
            project, "GALAXY_1", "", "r",
            [UploadFile(file=upload, filename="image.fits")], owner,
        ))
    current = app.targets(project, owner)[0]
    assert current["current_source_version_id"] == replacement["source_version_id"]
    with app.connect() as conn:
        row = conn.execute(
            "SELECT source_generation,storage_dir FROM source_versions WHERE source_version_id=?",
            (replacement["source_version_id"],),
        ).fetchone()
        assert row["source_generation"] == 2
        assert (Path(row["storage_dir"]) / "image.fits").read_bytes() == b"new data"


def test_review_progress_counts_only_the_current_refit_execution(workspace):
    app, owner = workspace
    project = import_galaxy(app, owner, b"image")["project_id"]
    root_id = create_task(app, owner, project)
    with app.connect() as conn:
        conn.execute("UPDATE fit_tasks SET created_at='2026-01-01T00:00:00Z' WHERE fit_task_id=?", (root_id,))
        root_target_id = conn.execute(
            "SELECT fit_task_target_id FROM fit_task_targets WHERE fit_task_id=?", (root_id,)
        ).fetchone()[0]
    app.complete_mock_target(root_target_id)
    app.decide_review(root_id, "GALAXY_1", app.ReviewDecisionIn(decision="Refine"), owner)
    refit_id = app.refit_review_targets(root_id, app.RefitReviewIn(), BackgroundTasks(), owner)["fit_task_id"]

    with app.connect() as conn:
        refit_node = conn.execute(
            "SELECT node_id,round_index FROM result_nodes WHERE fit_task_id=?", (refit_id,)
        ).fetchone()
        assert refit_node["round_index"] == 2
        conn.execute(
            """UPDATE fit_task_targets SET fitting_status='Running',communication_task_id='refit-execution'
               WHERE fit_task_id=?""",
            (refit_id,),
        )

    target = app.fit_task_detail(root_id, owner)["targets"][0]
    assert target["fit_task_id"] == refit_id
    assert len(target["nodes"]) == 1
    assert target["execution_current_round"] == 1
    assert target["execution_completed_rounds"] == 0

    app.fitting_callback({
        "task_id": "refit-execution", "node_id": refit_node["node_id"],
        "event": "fit_round_finished", "status": "success", "has_next_round": True,
    })

    target = app.fit_task_detail(root_id, owner)["targets"][0]
    assert len(target["nodes"]) == 2
    assert target["execution_current_round"] == 2
    assert target["execution_completed_rounds"] == 1


def test_workflow_mode_validation_and_identity(workspace):
    app, owner = workspace
    project = import_galaxy(app, owner, b"data")["project_id"]
    args = dict(project_id=project, target_ids=["GALAXY_1"])
    def create(**settings):
        return app.create_fit_task(app.FitTaskIn(**args, **settings), BackgroundTasks(), owner)["fit_task_id"]
    def edit(**fields):
        return app.update_target_initial_instruction(project, "GALAXY_1", app.TargetInstructionIn(**fields), owner)
    edit(instruction="检查中心残差")
    ordinary = create()
    assert edit(expert_components="disk(sersic)")["initial_fit_instruction"] == "检查中心残差"
    disk = create()
    edit(expert_components="bulge(sersic)")
    bulge = create()
    assert len({ordinary, disk, bulge}) == 3
    assert app.fit_task_detail(ordinary, owner)["task"]["workflow_mode"] == "standard"
    assert app.fit_task_detail(disk, owner)["task"]["expert_components"] == "disk(sersic)"
    event = app._activity_from_event({"type":"workflow.starting","payload":{"workflow_file":"workflow_galfit_s1.md"}})
    assert "workflow_galfit_s1.md" in event["detail"]


def test_expert_defaults_follow_each_uploaded_galaxy(workspace):
    app, owner = workspace
    initial = {"G1": "disk(sersic)", "G2": "bulge(sersic,psf), disk(sersic)"}
    with SpooledTemporaryFile() as upload:
        with zipfile.ZipFile(upload, "w") as archive:
            for galaxy, components in initial.items():
                archive.writestr(f"{galaxy}/raw/image.fits", b"test")
                archive.writestr(f"{galaxy}/galaxy_structure.txt", components)
        upload.seek(0)
        project = asyncio.run(app.import_project_archive(
            "Structures", "single_band", UploadFile(file=upload, filename="data.zip"), owner,
        ))["project_id"]

    def snapshot(ids, **settings):
        task_id = app.create_fit_task(app.FitTaskIn(
            project_id=project, target_ids=ids, **settings,
        ), BackgroundTasks(), owner)["fit_task_id"]
        detail = app.fit_task_detail(task_id, owner)
        return {row["galaxy_id"]: row["expert_components"] for row in detail["targets"]}

    assert snapshot(["G1"]) == {"G1": initial["G1"]}
    assert snapshot(list(initial)) == initial
    assert snapshot(list(initial), target_components={"G2": "bar(sersic)"}) == {
        "G1": initial["G1"], "G2": "bar(sersic)"}
    assert {t["galaxy_id"]: t["expert_components"] for t in app.targets(project, owner)} == initial
    app.update_target_initial_instruction(project, "G2", app.TargetInstructionIn(expert_components="", instruction="检查残差"), owner)
    mixed = app.create_fit_task(app.FitTaskIn(project_id=project, target_ids=list(initial)), BackgroundTasks(), owner)
    detail = app.fit_task_detail(mixed["fit_task_id"], owner)
    assert detail["task"]["workflow_mode"] == "mixed"
    assert {t["galaxy_id"]: (t["expert_components"], t["effective_instruction"]) for t in detail["targets"]} == {
        "G1": (initial["G1"], ""), "G2": ("", "检查残差")}


@pytest.mark.parametrize("before,after", [("disk(sersic)", ""), ("", "bar(sersic)")])
def test_refine_components_are_independent(workspace, before, after):
    app, owner = workspace
    project = import_galaxy(app, owner, b"image")["project_id"]
    app.update_target_initial_instruction(project, "GALAXY_1", app.TargetInstructionIn(expert_components=before), owner)
    root = create_task(app, owner, project)
    with app.connect() as conn:
        tid = conn.execute("SELECT fit_task_target_id FROM fit_task_targets WHERE fit_task_id=?", (root,)).fetchone()[0]
    app.complete_mock_target(tid)
    app.decide_review(root, "GALAXY_1", app.ReviewDecisionIn(decision="Refine"), owner)
    result = app.refit_review_targets(root, app.RefitReviewIn(target_components={"GALAXY_1":after}), BackgroundTasks(), owner)
    with app.connect() as conn:
        row = conn.execute("SELECT expert_components FROM fit_task_targets WHERE fit_task_id=?", (result["fit_task_id"],)).fetchone()
    assert row[0] == after
    assert app.targets(project, owner)[0]["expert_components"] == before


def test_legacy_structure_stays_standard_on_upgrade(workspace):
    app, owner = workspace
    project = import_galaxy(app, owner, b"image")["project_id"]
    with app.connect() as conn:
        folder = conn.execute("SELECT storage_dir FROM source_versions").fetchone()[0]
        (Path(folder) / "galaxy_structure.txt").write_text("bulge+disk", encoding="utf-8")
        conn.execute("UPDATE galaxy_targets SET initial_fit_instruction='bulge+disk'")
        conn.execute("ALTER TABLE galaxy_targets DROP COLUMN expert_components")
    app.init_database()
    target = app.targets(project, owner)[0]
    assert target["expert_components"] == ""
    assert target["initial_fit_instruction"] == "bulge+disk"
    task = app.fit_task_detail(create_task(app, owner, project), owner)
    assert task["task"]["workflow_mode"] == "standard"
    assert task["targets"][0]["effective_instruction"] == "bulge+disk"
