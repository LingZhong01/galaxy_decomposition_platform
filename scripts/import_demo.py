"""Import a small, real KILOGAS result set into the local MVP database."""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.db import STORAGE_ROOT, connect, init_database, json_value, now  # noqa: E402


PROTOTYPE = ROOT.parent / "plaform_v4"
SOURCE_JSON = PROTOTYPE / "data" / "mock-backend-records.json"
LIMIT = 6


def copy_artifact(relative: str | None, destination: Path) -> Path | None:
    if not relative:
        return None
    source = PROTOTYPE / relative
    if not source.exists():
        return None
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        destination.unlink()
    try:
        os.link(source.resolve(), destination)
    except OSError:
        shutil.copy2(source.resolve(), destination)
    return destination


def main() -> None:
    init_database()
    data = json.loads(SOURCE_JSON.read_text(encoding="utf-8"))
    project_id = "PRJ-KILOGAS-001"
    owner_id = "USR-ZL-001"
    task_id = "TASK-KILOGAS-DEMO-001"
    stamp = now()
    with connect() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO fit_tasks(
                fit_task_id,project_id,owner_id,task_name,task_type,entry_source,source_fit_task_id,
                note,common_instruction,fitting_mode,data_type,fit_max_round,task_status,target_count,
                created_at,submitted_at,updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (task_id, project_id, owner_id, "KILOGAS 单波段示例任务", "batch", "import", None,
             "由旧版原型的实际拟合结果导入", "自动完成单波段形态分解", "Image Fitting", "single_band",
             8, "Completed", LIMIT, stamp, stamp, stamp),
        )
        for target in data["targets"][:LIMIT]:
            galaxy_id = target["target_id"]
            source_id = f"SOURCE-V001-{project_id}-{galaxy_id}"
            galaxy_root = STORAGE_ROOT / "ZL" / "KILOGAS" / galaxy_id
            source_dir = galaxy_root / "source_versions" / "SOURCE-V001"
            source_dir.mkdir(parents=True, exist_ok=True)
            source_files = []
            for relative in target.get("source_files", []):
                source = PROTOTYPE / relative
                if source.exists():
                    source_files.append({"name": source.name, "size": source.stat().st_size, "path": str(source.resolve())})
            conn.execute(
                """INSERT OR IGNORE INTO galaxy_targets(project_id,galaxy_id,display_name,data_type,current_source_version_id,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (project_id, galaxy_id, target["display_name"], "single_band", source_id, stamp, stamp),
            )
            conn.execute(
                "INSERT OR IGNORE INTO source_versions VALUES (?,?,?,?,?,?,?,?,?)",
                (source_id, project_id, galaxy_id, 1, "r", str(source_dir), json_value(source_files), owner_id, stamp),
            )
            task_target_id = f"TASKTARGET-DEMO-{galaxy_id}"
            selected_node = target["review_result_node_id"]
            conn.execute(
                """INSERT OR IGNORE INTO fit_task_targets(
    fit_task_target_id,fit_task_id,galaxy_id,base_node_id,source_version_id,
    target_instruction,effective_instruction,instruction_mode,fitting_status,ai_selected_node_id,
    communication_task_id,error_message,created_at,updated_at
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (task_target_id, task_id, galaxy_id, None, source_id, None, "自动完成单波段形态分解", "append", "Success", selected_node, None, None, stamp, stamp),
            )
            for node in target["result_nodes"]:
                node_id = node["result_node_id"]
                node_dir = galaxy_root / node_id
                input_dir = node_dir / "input"
                output_dir = node_dir / "output"
                input_dir.mkdir(parents=True, exist_ok=True)
                output_dir.mkdir(parents=True, exist_ok=True)
                artifact_items = []
                mappings = [
                    ("comparison_image", "fit_comparison.png", "fit_image"),
                    ("summary", "summary.md", "summary"),
                    ("feedme", "model.feedme", "config"),
                    ("constraint", "constraints.cons", "constraint"),
                    ("round_status", "round_status.json", "round_status"),
                ]
                for key, name, kind in mappings:
                    base = input_dir if kind in {"config", "constraint"} else output_dir
                    copied = copy_artifact(node.get("artifacts", {}).get(key), base / name)
                    if copied:
                        artifact_items.append({"name": copied.name, "type": kind, "path": str(copied)})
                input_files = [item for item in artifact_items if item["type"] in {"config", "constraint"}]
                output_files = [item for item in artifact_items if item["type"] not in {"config", "constraint"}]
                metrics = node.get("metrics", {})
                result_summary = {
                    "model_components": [item.get("name", item.get("type", "component")) for item in node.get("components", [])],
                    "reduced_chisq": metrics.get("chi2_nu"),
                    "bic_eff": metrics.get("bic_eff"),
                    "convergence_status": metrics.get("convergence", {}).get("flag"),
                }
                created = node.get("created_at", stamp)
                conn.execute(
                    """INSERT OR IGNORE INTO result_nodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (node_id, node.get("parent_result_node_id"), project_id, galaxy_id, source_id, task_id, task_target_id,
                     f"RUN-DEMO-{node_id}", node["round_id"], node["round_number"], 1, str(node["round_number"]),
                     "single_band", "Image Fitting", "AI", "Success", "Unverified", 0, 0,
                     str(input_dir), str(output_dir), json_value(input_files), json_value(output_files), None,
                     json_value(result_summary), created, created),
                )
                conn.execute(
                    """INSERT OR IGNORE INTO fit_runs(fit_run_id,node_id,fit_task_id,fit_task_target_id,run_status,started_at,completed_at,exit_code)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (f"RUN-DEMO-{node_id}", node_id, task_id, task_target_id, "Success", created, created, 0),
                )
            selected_row = conn.execute(
                "SELECT output_dir,output_dir_file_list FROM result_nodes WHERE node_id=?", (selected_node,)
            ).fetchone()
            if selected_row:
                selected_files = json.loads(selected_row["output_dir_file_list"] or "[]")
                for key, name, kind in (
                    ("report", "analysis.md", "agent_analysis"),
                    ("working_note", "working_note.md", "working_note"),
                ):
                    copied = copy_artifact(target.get("agent", {}).get(key), Path(selected_row["output_dir"]) / name)
                    if copied and not any(item.get("type") == kind for item in selected_files):
                        selected_files.append({"name": copied.name, "type": kind, "path": str(copied)})
                conn.execute(
                    "UPDATE result_nodes SET output_dir_file_list=? WHERE node_id=?",
                    (json_value(selected_files), selected_node),
                )
            review = target.get("review", {})
            review_state = {"pending": "Unreviewed", "accept": "Accept", "refine": "Refine"}.get(review.get("state"), "Unreviewed")
            conversation_id = f"CONV-DEMO-{task_id}"
            conn.execute(
                """INSERT OR IGNORE INTO fit_task_reviews(
                       fit_task_id,galaxy_id,ai_selected_node_id,review_result_node_id,
                       selection_source,review_status,accepted_node_id,refine_from_node_id,
                       refine_instruction,conversation_id,reviewed_by,reviewed_at,updated_at
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (task_id, galaxy_id, selected_node, selected_node, "ai_default", review_state,
                 selected_node if review_state == "Accept" else None, selected_node if review_state == "Refine" else None,
                 "", conversation_id, review.get("reviewer"), review.get("updated_at"), stamp),
            )
            conn.execute(
                """INSERT OR IGNORE INTO review_conversations(
                       conversation_id,fit_task_id,galaxy_id,initial_node_id,status,created_by,created_at,updated_at,
                       prepared_at,context_digest
                   ) VALUES(?,?,'*',NULL,'active',?,?,?,NULL,NULL)""",
                (conversation_id, task_id, owner_id, stamp, stamp),
            )
            for index, message in enumerate(review.get("conversation", []), 1):
                conn.execute(
                    """INSERT OR IGNORE INTO review_messages(
                           message_id,conversation_id,role,content,context_node_id,proposal_json,created_at,scope,galaxy_id
                       ) VALUES(?,?,?,?,?,?,?,'task',?)""",
                    (f"MSG-DEMO-{galaxy_id}-{index:02d}", conversation_id, message.get("role", "user"), message.get("text", ""), selected_node, None, stamp, galaxy_id),
                )
            if review_state == "Accept":
                conn.execute(
                    "UPDATE galaxy_targets SET accepted_node_id=?,accepted_from_fit_task_id=?,accepted_by=?,accepted_at=? WHERE project_id=? AND galaxy_id=?",
                    (selected_node, task_id, owner_id, review.get("updated_at") or stamp, project_id, galaxy_id),
                )
    print(f"Imported {LIMIT} KILOGAS targets into {STORAGE_ROOT}")


if __name__ == "__main__":
    main()
