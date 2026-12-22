import json

from test_account_project_capabilities import load_isolated_app


def test_gallery(monkeypatch, tmp_path):
    app = load_isolated_app(monkeypatch, tmp_path)

    def node(names, data_type="multi_band", stage=None):
        return app.public_node_payload(dict(
            node_id="N", project_id="P", galaxy_id="G", data_type=data_type,
            result_summary=json.dumps({"galfits_stage": stage}),
            output_dir_file_list=json.dumps([app.artifact_record("/private/" + name) for name in names]),
        ))

    pair = ["Gimage_fit.png", "all_bands_comparisonimage_fit.png"]
    image = node(pair)
    assert [pic["kind"] for pic in image["result_images"]] == ["comparison", "native"]
    assert image["preview_url"] == image["result_images"][0]["url"]
    assert image["result_summary"]["galfits_stage"] == "Image"
    assert "/private" not in json.dumps(image)
    sed = node([f"sed_{group}_{name}_result_{name}SED_model.png" for group, name in
                [("a", "bar"), ("a", "bulge"), ("a", "disk_1"), ("b", "disk_1")]])
    assert sed["result_summary"]["galfits_stage"] == "SED"
    assert [pic["label"] for pic in sed["result_images"]] == [
        "bar · a", "bulge · a", "disk_1 · a", "disk_1 · b"]
    joint = node(pair + ["GSED_model.png", "G.params"])
    assert [pic["kind"] for pic in joint["result_images"]] == ["comparison", "native", "total"]
    assert joint["result_summary"]["galfits_stage"] == "Image-SED"
    assert node(pair, stage="Image-SED")["result_summary"]["galfits_stage"] == "Image-SED"
    assert node([])["result_images"] == []
    assert "result_images" not in node(["galfit_comparisonimage_fit.png"], "single_band")


def test_backfill_uses_matching_round_only(monkeypatch, tmp_path):
    import sqlite3
    load_isolated_app(monkeypatch, tmp_path)
    from scripts.backfill_multiband_images import backfill
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE result_nodes(node_id,output_dir,output_dir_file_list,
                is_deleted,data_type,fitting_status,input_dir,result_summary,input_dir_file_list)""")
    output = tmp_path / "N" / "output"
    output.mkdir(parents=True)
    archive = tmp_path / "staging" / "output" / "iter5_sed"
    archive.mkdir(parents=True)
    native = archive / "Gimage_fit.png"
    native.write_bytes(b"image")
    (output / "round_status.json").write_text(json.dumps({"outputs": [str(native)]}))
    (output / "all_bands_comparisonimage_fit.png").write_bytes(b"expected")
    comparison = archive / "all_bands_comparison.png"
    comparison.write_bytes(b"unrelated")
    db.execute("INSERT INTO result_nodes VALUES ('N',?,'[]',0,'multi_band','Success',?,'{}','[]')",
               (str(output), str(output.parent / "input")))
    assert backfill(db, tmp_path / "staging", True) == 0
    comparison.write_bytes(b"expected")
    assert backfill(db, tmp_path / "staging") == 1
    assert not (output / native.name).exists()
    assert backfill(db, tmp_path / "staging", True) == 1
    assert (output / native.name).read_bytes() == b"image"
    assert backfill(db, tmp_path / "staging", True) == 0
