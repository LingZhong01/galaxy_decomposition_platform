import asyncio
import io
import zipfile
from pathlib import Path
from tempfile import SpooledTemporaryFile

import numpy as np
import pytest
from astropy.io import fits
from fastapi import BackgroundTasks, UploadFile
from PIL import Image

from test_account_project_capabilities import expect_http_error, load_isolated_app


@pytest.mark.parametrize("rounds,expected", [({}, 8), ({"fit_max_round": 2, "fitting_mode":"Image then SED"}, 2), ({"fit_max_round": 1, "fitting_mode":"Image Fitting"}, 1), ({"fit_max_round": 0}, 0)])
@pytest.mark.parametrize("fits_dir", ("G1/raw", "G1"), ids=("web-layout", "flat-layout"))
def test_multiband_upload_records_instruction_and_queues_agent_rounds(monkeypatch, tmp_path, fits_dir, rounds, expected):
    app = load_isolated_app(monkeypatch, tmp_path)
    monkeypatch.setattr(app, "SINGLE_BAND_ONLY", False)
    def unexpected_single_band_preview(*args):
        pytest.fail("GalfitS uploads must use the lyric-based original preview")

    monkeypatch.setattr(app, "render_source_preview", unexpected_single_band_preview)
    app.register(app.RegisterIn(username="multiband_owner", password="Multiband-Test-42!"))
    with app.connect() as conn:
        owner = dict(conn.execute("SELECT * FROM users WHERE username=?", ("multiband_owner",)).fetchone())

    lyric = """Ia1) [/original/image_g.fits, 1]
Ia2) decam_g
Ia4) [psf_g.fits, 0]
Ia6) [mask_g.fits, 1]
Ib1) [image_r.fits, 0]
Ib2) decam_r
Ib4) [PSF/psf_r.fits, 0]
"""

    science = np.arange(64, dtype=np.float32).reshape(8, 8)
    mask = (science < 4).astype(np.uint8)

    def fits_bytes(data, extension=False):
        buffer = io.BytesIO()
        hdus = [fits.PrimaryHDU(), fits.ImageHDU(data)] if extension else [fits.PrimaryHDU(data)]
        fits.HDUList(hdus).writeto(buffer)
        return buffer.getvalue()

    def upload(include_psf):
        with SpooledTemporaryFile() as buffer:
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("G1/phase1.lyric", lyric)
                archive.writestr("G1/galaxy_structure.txt", "bulge(sersic,psf), disk(sersic)")
                archive.writestr("G1/phase1.prior", "preserve this file")
                archive.writestr(f"{fits_dir}/image_g.fits", fits_bytes(science, extension=True))
                archive.writestr(f"{fits_dir}/mask_g.fits", fits_bytes(mask, extension=True))
                archive.writestr(f"{fits_dir}/image_r.fits", fits_bytes(science.T))
                archive.writestr(f"{fits_dir}/psf_g.fits", b"placeholder")
                if include_psf:
                    archive.writestr(f"{fits_dir}/PSF/psf_r.fits", b"placeholder")
            buffer.seek(0)
            return asyncio.run(app.import_project_archive(
                "Multiband", "multi_band", UploadFile(file=buffer, filename="data.zip"), owner,
            ))

    expect_http_error(422, lambda: upload(False))
    response = upload(True)
    assert response["component_count"] == 1
    target_data = app.targets(response["project_id"], owner)[0]
    assert target_data["thumbnail_url"].endswith("/galfits-preview")
    assert target_data["thumbnail_status"] == "success"
    with app.connect() as conn:
        preview = Path(conn.execute("SELECT thumbnail_path FROM source_versions").fetchone()[0])
        assert preview.is_file()
        # Existing uploads have the older thumbnail and no GalfitS preview yet.
        preview.unlink()
    image_response = app.multiband_source_preview(
        response["project_id"], "G1", target_data["current_source_version_id"], owner,
    )
    assert image_response.media_type == "image/png"
    with Image.open(image_response.path) as preview_image:
        assert preview_image.size == (768, 768)
    assert preview.is_file()
    if not rounds:
        expect_http_error(422, lambda: app.create_fit_task(app.FitTaskIn(
            project_id=response["project_id"], target_ids=["G1"], fit_max_round=2,
        ), BackgroundTasks(), owner))
    task = app.create_fit_task(app.FitTaskIn(
        project_id=response["project_id"], task_name="Multiband", target_ids=["G1"], **rounds,
        target_instructions={"G1": "检查 r 波段残差。"},
    ), BackgroundTasks(), owner)

    with app.connect() as conn:
        task_row = conn.execute("SELECT * FROM fit_tasks WHERE fit_task_id=?", (task["fit_task_id"],)).fetchone()
        node = conn.execute("SELECT * FROM result_nodes WHERE fit_task_id=?", (task["fit_task_id"],)).fetchone()
        target = conn.execute("SELECT * FROM fit_task_targets WHERE fit_task_id=?", (task["fit_task_id"],)).fetchone()
        assert task_row["fit_max_round"] == expected
        assert task_row["fitting_mode"] == rounds.get("fitting_mode", "All Stages")
        assert node["fit_type"] == "AI"
        assert target["effective_instruction"] == "检查 r 波段残差。"
        assert {record["name"] for record in app.parse_json(node["input_dir_file_list"], [])} == {
            "phase1.lyric", "phase1.prior", "galaxy_structure.txt",
        }

    sent = {}
    monkeypatch.setattr(app, "post_json", lambda url, data: sent.update(data) or {"task_id": "remote-test"})
    app.execute_remote_target(dict(task_row), dict(target), dict(node))
    assert sent["workflow_mode"] == "expert"
    assert sent["expert_components"] == "bulge(sersic,psf), disk(sersic)"
    assert sent["fitting_mode"] == task_row["fitting_mode"]
