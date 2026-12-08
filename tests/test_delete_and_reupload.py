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


def import_galaxy(app, owner, contents):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("GALAXY_1/raw/image.fits", contents)
    with SpooledTemporaryFile() as upload:
        upload.write(buffer.getvalue())
        upload.seek(0)
        return asyncio.run(app.import_project_archive(
            "Reupload", "single_band", UploadFile(file=upload, filename="data.zip"), owner,
        ))


def create_task(app, owner, project_id, **kwargs):
    body = app.FitTaskIn(project_id=project_id, task_name="Fit", target_ids=["GALAXY_1"], **kwargs)
    return app.create_fit_task(body, BackgroundTasks(), owner)["fit_task_id"]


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
