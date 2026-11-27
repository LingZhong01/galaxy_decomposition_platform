from pathlib import Path

import pytest
from fastapi import HTTPException

from app.main import read_galaxy_structure


def test_missing_galaxy_structure_is_optional(tmp_path: Path) -> None:
    assert read_galaxy_structure(tmp_path, "G1") == ""


def test_galaxy_structure_accepts_utf8_bom_and_trims(tmp_path: Path) -> None:
    (tmp_path / "galaxy_structure.txt").write_text(
        "\ufeff增加 bar 成分，并固定 bulge n=4。\n",
        encoding="utf-8",
    )
    assert read_galaxy_structure(tmp_path, "G1") == "增加 bar 成分，并固定 bulge n=4。"


def test_galaxy_structure_rejects_too_many_characters(tmp_path: Path) -> None:
    (tmp_path / "galaxy_structure.txt").write_text("x" * 8001, encoding="utf-8")
    with pytest.raises(HTTPException) as error:
        read_galaxy_structure(tmp_path, "G1")
    assert error.value.status_code == 422
