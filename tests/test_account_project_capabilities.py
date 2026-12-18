from __future__ import annotations

import importlib
import json
import sys

from fastapi import HTTPException


def load_isolated_app(monkeypatch, tmp_path):
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("PLATFORM_RUNTIME_ROOT", str(runtime))
    monkeypatch.setenv("PLATFORM_DB_PATH", str(runtime / "platform.sqlite3"))
    monkeypatch.setenv("PLATFORM_STORAGE_ROOT", str(tmp_path / "storage"))
    monkeypatch.setenv("MODEL_SETTINGS_KEY_FILE", str(runtime / "model-settings.key"))
    for module_name in ("app.main", "app.db", "app.model_settings"):
        sys.modules.pop(module_name, None)
    main = importlib.import_module("app.main")
    main.init_database()
    return main


def expect_http_error(status_code, operation):
    try:
        operation()
    except HTTPException as exc:
        assert exc.status_code == status_code
    else:
        raise AssertionError(f"expected HTTP {status_code}")


def test_anthropic_fit_agent_probe_checks_tool_call(monkeypatch, tmp_path):
    main = load_isolated_app(monkeypatch, tmp_path)
    profile = {
        "api_format": "anthropic",
        "base_url": "https://fit.example.com/apps/anthropic",
        "api_key": "test-key",
        "model_name": "test-model",
    }
    requests = []

    class Response:
        status = 200
        content = [{"type": "tool_use", "name": "check_connection", "input": {}}]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return json.dumps({"content": self.content}).encode()

    def respond(request, timeout):
        assert request.full_url == "https://fit.example.com/apps/anthropic/v1/messages"
        requests.append(json.loads(request.data))
        return Response()

    monkeypatch.setattr(main, "urlopen", respond)
    assert main.test_model_profile("fit_agent", profile)["tool_call_verified"] is True
    assert requests[-1]["tools"][0]["name"] == "check_connection"

    Response.content = [{"type": "text", "text": "OK"}]
    expect_http_error(502, lambda: main.test_model_profile("fit_agent", profile))
    assert main.test_model_profile("review_chat", profile)["tool_call_verified"] is False
    assert "tools" not in requests[-1]


def test_project_membership_and_user_selected_model_apis(monkeypatch, tmp_path):
    main = load_isolated_app(monkeypatch, tmp_path)

    for username in ("project_owner", "project_viewer", "project_outsider"):
        main.register(main.RegisterIn(username=username, password="Capability-Test-2026!"))
    with main.connect() as conn:
        users = {
            row["username"]: dict(row)
            for row in conn.execute(
                "SELECT * FROM users WHERE username IN ('project_owner','project_viewer','project_outsider')"
            ).fetchall()
        }
    owner = users["project_owner"]
    viewer = users["project_viewer"]
    outsider = users["project_outsider"]

    stamp = main.now()
    with main.connect() as conn:
        conn.execute(
            "INSERT INTO projects(project_id,project_name,owner_id,description,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            ("PRJ-CAPABILITY", "Capability Project", owner["user_id"], "", stamp, stamp),
        )

    added = main.add_project_member(
        "PRJ-CAPABILITY",
        main.ProjectMemberIn(username=viewer["username"], role="viewer"),
        owner,
    )
    assert added["role"] == "viewer"
    assert [item["username"] for item in main.project_members("PRJ-CAPABILITY", owner)] == [
        "project_viewer"
    ]

    shared = main.projects("shared", viewer)
    assert [(item["project_id"], item["access_role"]) for item in shared] == [
        ("PRJ-CAPABILITY", "viewer")
    ]
    assert main.projects("shared", outsider) == []

    # Viewer access is read-only and cannot enumerate or mutate membership.
    expect_http_error(404, lambda: main.project_members("PRJ-CAPABILITY", viewer))
    expect_http_error(
        404,
        lambda: main.remove_project_member("PRJ-CAPABILITY", viewer["user_id"], viewer),
    )
    expect_http_error(
        409,
        lambda: main.add_project_member(
            "PRJ-CAPABILITY",
            main.ProjectMemberIn(username=viewer["username"], role="viewer"),
            owner,
        ),
    )

    # Every account can independently select API URL, key and model for all
    # three model purposes. Connection tests are mocked to avoid external I/O.
    main.test_model_profile = lambda purpose, profile: {
        "status": "success",
        "purpose": purpose,
        "model": profile["model_name"],
        "latency_ms": 7,
    }
    purposes = {
        "fit_agent": ("anthropic", "https://fit.example.com", "fit-model"),
        "mcp_analysis": ("gemini", "https://generativelanguage.googleapis.com", "gemini-model"),
        "review_chat": ("openai", "https://chat.example.com/v1", "chat-model"),
    }
    for purpose, (api_format, base_url, model_name) in purposes.items():
        saved = main.save_model_setting(
            purpose,
            main.ModelSettingIn(
                api_format=api_format,
                base_url=base_url,
                api_key=f"secret-{purpose}",
                model_name=model_name,
            ),
            owner,
        )
        assert saved["has_api_key"] is True
        assert "api_key" not in saved
        # Saving makes the profile the account's persistent default. Testing
        # remains an explicit connectivity diagnostic and does not control
        # whether later tasks inherit the saved profile.
        saved_active = main.model_profile_for_user(owner["user_id"], purpose)
        assert saved_active and saved_active["api_format"] == api_format
        tested = main.test_model_setting(purpose, owner)
        assert tested["model"] == model_name
        active = main.model_profile_for_user(owner["user_id"], purpose)
        assert active and active["api_format"] == api_format

    owner_settings = {item["purpose"]: item for item in main.get_model_settings(owner)}
    assert set(owner_settings) == set(purposes)
    assert all(item["test_status"] == "success" for item in owner_settings.values())
    assert all(item["has_api_key"] for item in owner_settings.values())
    assert all(not item["has_api_key"] for item in main.get_model_settings(viewer))

    # A user can remove one personal profile without touching the other two.
    # Subsequent tasks then fall back to the platform default for that purpose.
    deleted = main.delete_model_setting("mcp_analysis", owner)
    assert deleted["purpose"] == "mcp_analysis"
    assert deleted["has_api_key"] is False
    assert main.model_profile_for_user(owner["user_id"], "mcp_analysis") is None
    remaining = {item["purpose"]: item for item in main.get_model_settings(owner)}
    assert remaining["fit_agent"]["has_api_key"] is True
    assert remaining["review_chat"]["has_api_key"] is True
    openai_fit = main.save_model_setting(
        "fit_agent",
        main.ModelSettingIn(
            api_format="openai",
            base_url="https://api.openai.com/v1/chat/completions",
            api_key="not-used",
            model_name="gpt-test",
        ),
        owner,
    )
    assert openai_fit["api_format"] == "openai"
    assert main.model_profile_for_user(owner["user_id"], "fit_agent")["base_url"] == "https://api.openai.com/v1"

    # Older platform clients did not send api_format. They continue to use
    # the declared default for the selected purpose.
    legacy_saved = main.save_model_setting(
        "review_chat",
        main.ModelSettingIn(
            base_url="https://legacy-chat.example.com",
            api_key="legacy-secret",
            model_name="legacy-chat",
        ),
        viewer,
    )
    assert legacy_saved["api_format"] == "anthropic"
    assert main.normalize_model_base_url(
        "https://generativelanguage.googleapis.com/v1beta/openai", "gemini"
    ) == "https://generativelanguage.googleapis.com"

    # Repeated browser submissions with the same request_id must reuse the
    # first task instead of allocating more task records and result nodes.
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    feedme = source_dir / "model.feedme"
    feedme.write_text("A) image.fits\n", encoding="utf-8")
    stamp = main.now()
    with main.connect() as conn:
        conn.execute(
            """INSERT INTO galaxy_targets(
                   project_id,galaxy_id,display_name,data_type,current_source_version_id,
                   created_at,updated_at,is_deleted
               ) VALUES(?,?,?,?,?,?,?,0)""",
            ("PRJ-CAPABILITY", "GALAXY-IDEMPOTENT", "Idempotent Galaxy", "single_band", "SOURCE-IDEMPOTENT", stamp, stamp),
        )
        conn.execute(
            """INSERT INTO source_versions(
                   source_version_id,project_id,galaxy_id,version_index,band,storage_dir,
                   files_json,created_by,created_at,thumbnail_status
               ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                "SOURCE-IDEMPOTENT", "PRJ-CAPABILITY", "GALAXY-IDEMPOTENT", 1, "r",
                str(source_dir), json.dumps([{"name": feedme.name, "path": str(feedme)}]),
                owner["user_id"], stamp, "pending",
            ),
        )
    request = main.FitTaskIn(
        project_id="PRJ-CAPABILITY",
        task_name="Idempotency test",
        target_ids=["GALAXY-IDEMPOTENT"],
        common_instruction="Fit a single-band galaxy",
        request_id="browser-request-001",
    )
    first = main.create_fit_task(request, main.BackgroundTasks(), owner)
    second = main.create_fit_task(request, main.BackgroundTasks(), owner)
    assert second["idempotent_replay"] is True
    assert second["fit_task_id"] == first["fit_task_id"]
    with main.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM fit_tasks WHERE task_name='Idempotency test'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM result_nodes WHERE fit_task_id=?", (first["fit_task_id"],)
        ).fetchone()[0] == 1

    with main.connect() as conn:
        encrypted = conn.execute(
            "SELECT api_key_encrypted FROM user_model_settings WHERE user_id=?",
            (owner["user_id"],),
        ).fetchall()
    assert len(encrypted) == len(purposes) - 1
    assert all("secret-" not in row["api_key_encrypted"] for row in encrypted)

    removed = main.remove_project_member("PRJ-CAPABILITY", viewer["user_id"], owner)
    assert removed["status"] == "success"
    assert main.projects("shared", viewer) == []
