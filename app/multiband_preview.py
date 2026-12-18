"""GalfitS original-image previews, using the uploaded lyric's band definitions."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from astropy import units as u
from astropy.io import fits
from astropy.wcs import WCS
from astropy.wcs.utils import proj_plane_pixel_scales
from matplotlib.figure import Figure

from .source_preview import _render_asinh_panel


MULTIBAND_PREVIEW_NAME = "source_galfits_original_preview.png"


def _read_band_hdu(
    field: str, files: dict[str, list[Path]], *, optional: bool = False
) -> tuple[np.ndarray, fits.Header] | None:
    match = re.match(r"\[\s*([^,\]]*)\s*,\s*(\d+)\s*(?:,\s*[^\],]+)?\]", field)
    if not match:
        raise ValueError("GalfitS 图像或掩膜需要使用 [文件, HDU] 格式")
    reference = match[1].strip().strip("\"'")
    if optional and reference.casefold() in {"", "none", "null", "nil", "0"}:
        return None
    basename = reference.replace("\\", "/").rsplit("/", 1)[-1]
    candidates = files.get(basename, [])
    if len(candidates) != 1:
        raise ValueError(f"GalfitS 原图预览找不到唯一的源文件：{basename}")
    # Uploads can reference their original machine's absolute paths. Resolve
    # only against files in this source version, as the fitting worker does.
    with fits.open(candidates[0], memmap=False) as hdus:
        hdu = hdus[int(match[2])]
        image = np.asarray(hdu.data, dtype=float).squeeze()
        if image.ndim != 2:
            raise ValueError(f"{basename} 的 HDU {match[2]} 不是二维 FITS 图像")
        return image, hdu.header.copy()


def _draw_compass(axes, header: fits.Header, shape: tuple[int, int]) -> float | None:
    """Draw east and north in the native pixel frame of this band."""
    try:
        wcs = WCS(header).celestial
        if not wcs.has_celestial:
            return None
        scale = float(proj_plane_pixel_scales(wcs)[0] * 3600)
        height, width = shape
        center = wcs.pixel_to_world((width - 1) / 2, (height - 1) / 2)
        base = np.asarray(wcs.world_to_pixel(center))
        vectors = [
            np.asarray(wcs.world_to_pixel(center.directional_offset_by(angle * u.deg, 1 * u.arcsec))) - base
            for angle in (90, 0)
        ]
        lengths = [np.linalg.norm(vector) for vector in vectors]
        if all(np.isfinite(length) and length > 0 for length in lengths):
            tail = np.array([(width - 1) * 0.78, (height - 1) * 0.78])
            for label, vector, length in zip(("E", "N"), vectors, lengths):
                tip = tail + vector * (0.14 * min(width, height) / length)
                axes.annotate("", xy=tip, xytext=tail, arrowprops={"arrowstyle": "->", "color": "lime"})
                axes.annotate(label, xy=tip, xytext=(3, 3), textcoords="offset points", color="lime", fontsize=7)
        return scale if np.isfinite(scale) and scale > 0 else None
    except (ValueError, TypeError, ArithmeticError):
        return None


def render_multiband_preview(source_dir: str | Path, *, reuse: bool = True) -> dict[str, str]:
    root = Path(source_dir).resolve()
    output = root / MULTIBAND_PREVIEW_NAME
    temp_path = None
    try:
        if reuse and output.is_file():
            return {"status": "success", "path": str(output), "error": ""}
        if not reuse:
            output.unlink(missing_ok=True)
        files: dict[str, list[Path]] = defaultdict(list)
        lyrics = []
        for path in root.rglob("*"):
            if path.is_file() and path.resolve().is_relative_to(root):
                files[path.name].append(path)
                if path.suffix.lower() == ".lyric":
                    lyrics.append(path)
        if len(lyrics) != 1:
            raise ValueError("多波段原图需要一份 GalfitS .lyric")

        bands: dict[str, dict[str, str]] = {}
        for line in lyrics[0].read_text(encoding="utf-8-sig").splitlines():
            match = re.match(r"^\s*I([A-Za-z]+)([126])\)\s*(.*)", line.split("#", 1)[0])
            if match:
                slot, number, value = match.groups()
                bands.setdefault(slot, {})[number] = value.strip()
        if len(bands) < 2:
            raise ValueError("GalfitS .lyric 中没有至少两个可用波段")

        figure = Figure(figsize=(7.68, 3.84 * len(bands)), layout="constrained")
        for axes, fields in zip(figure.subplots(len(bands), 2), bands.values()):
            band = fields["2"].strip("\"'")
            science, header = _read_band_hdu(fields["1"], files)
            mask_data = _read_band_hdu(fields["6"], files, optional=True) if "6" in fields else None
            mask = np.zeros(science.shape, dtype=bool)
            if mask_data is not None:
                if mask_data[0].shape != science.shape:
                    raise ValueError(f"{band} 波段的原图与掩膜尺寸不一致")
                mask = mask_data[0] != 0
            for ax, percentile in zip(axes, (99.5, 99.99)):
                _render_asinh_panel(ax, science, mask, percentile)
                scale = _draw_compass(ax, header, science.shape)
                pixel_scale = f' · {scale:.4f}"/px' if scale else ""
                ax.set_title(f"{band} · {percentile:g}th percentile{pixel_scale}", fontsize=8)
            axes[0].set_ylabel("Y (pixels)", fontsize=7)

        with NamedTemporaryFile(dir=root, prefix=".galfits-preview-", suffix=".png", delete=False) as temp:
            temp_path = Path(temp.name)
            figure.savefig(temp, format="png", dpi=100, facecolor="white")
        temp_path.replace(output)
        return {"status": "success", "path": str(output), "error": ""}
    except Exception as exc:
        return {"status": "failed", "path": "", "error": str(exc)[:1000]}
    finally:
        if temp_path:
            temp_path.unlink(missing_ok=True)
