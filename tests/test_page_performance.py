import io
from PIL import Image
from test_delete_and_reupload import workspace, import_galaxy


def test_focus_keeps_all_targets(workspace):
    app, user = workspace
    project = import_galaxy(app, user, b"data")["project_id"]
    import_galaxy(app, user, b"another", "GALAXY_2")
    body = app.FitTaskIn(project_id=project, task_name="Fit", target_ids=["GALAXY_1", "GALAXY_2"])
    task = app.create_fit_task(body, app.BackgroundTasks(), user)["fit_task_id"]
    full = app.fit_task_detail(task, user)
    assert all("nodes" in t for t in full["targets"])
    first, second = app.fit_task_detail(task, user, compact=True, focus="GALAXY_2")["targets"]
    assert first["detail_pending"] and "nodes" not in first
    assert second["galaxy_id"] == "GALAXY_2" and "nodes" in second


def test_small_preview_is_separate_from_original(workspace):
    app, user = workspace
    path = app.STORAGE_ROOT / "preview.png"
    Image.new("RGB", (1200, 600), "red").save(path)
    original = path.read_bytes()
    response = app.list_thumbnail(str(path))
    assert response.headers["vary"] == "Cookie"
    assert "private, max-age=300" in response.headers["cache-control"]
    assert Image.open(io.BytesIO(response.body)).size == (256, 128)
    assert path.read_bytes() == original
    assert app.list_thumbnail(str(path)).body == response.body
    assert app._list_jpeg.cache_info().hits == 1


def test_review_preview_preserves_original_and_reuses_encoded_bytes(workspace):
    app, _ = workspace
    path = app.STORAGE_ROOT / "chart.png"
    Image.effect_noise((1500, 1200), 70).convert("RGB").save(path)
    original = path.read_bytes()
    response = app.review_preview(str(path))
    assert Image.open(io.BytesIO(response.body)).size == (1025, 820)
    assert len(response.body) < len(original)
    assert app.review_preview(str(path)).body == response.body
    assert app._review_preview.cache_info().hits == 1
    assert path.read_bytes() == original


def test_home_embeds_only_public_viewer_fields(workspace, monkeypatch):
    import json
    from starlette.requests import Request

    app, user = workspace
    user["display_name"] = "</script><script>alert(1)</script>"
    monkeypatch.setattr(app, "current_user", lambda token: user)
    page = app.home(Request({"type": "http", "method": "GET", "path": "/", "headers": []}), "test")
    assert "no-store" in page.headers["cache-control"]
    viewer = page.body.decode().split('id="viewer" type="application/json">')[1].split("</script>")[0]
    assert json.loads(viewer) == app.me(user)
    assert "password_hash" not in viewer
