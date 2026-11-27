"""Render source FITS previews for the data-management table.

The visualization intentionally mirrors the two original-data panels used by
``galaxy_morphology_mcp/src/tools/run_galfit.py``: asinh stretches with the
bright end at the 99.5th and 99.99th percentiles, plus mask and isophotes.
This local copy keeps the platform independent from the MCP runtime.
"""

from __future__ import annotations

import re
import os
from pathlib import Path
from typing import Any

os.environ.setdefault("MPLCONFIGDIR", "/tmp/platform-v4-matplotlib")

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
from astropy.io import fits
from astropy.stats import sigma_clipped_stats
from astropy.visualization import simple_norm
from scipy.ndimage import gaussian_filter


FITS_SUFFIXES = {".fit", ".fits"}


def _config_value(config: Path, key: str) -> str | None:
    pattern = re.compile(rf"^\s*{re.escape(key)}\)\s*(.*?)\s*(?:#.*)?$")
    try:
        for line in config.read_text(encoding="utf-8", errors="replace").splitlines():
            match = pattern.match(line)
            if match and match.group(1).strip().lower() not in {"", "none"}:
                return match.group(1).strip().split()[0]
    except OSError:
        return None
    return None


def _resolve_config_path(config: Path, value: str | None) -> Path | None:
    if not value:
        return None
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = config.parent / candidate
    candidate = candidate.resolve()
    return candidate if candidate.is_file() else None


def _find_source_files(source_dir: Path) -> tuple[Path, Path | None]:
    configs = sorted(source_dir.glob("*.feedme"))
    if configs:
        image = _resolve_config_path(configs[0], _config_value(configs[0], "A"))
        mask = _resolve_config_path(configs[0], _config_value(configs[0], "F"))
        if image:
            return image, mask

    candidates = sorted(
        path for path in source_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in FITS_SUFFIXES
    )
    if not candidates:
        raise ValueError("源数据目录中没有 .fit 或 .fits 图像")

    def is_named(path: Path, words: tuple[str, ...]) -> bool:
        lowered = path.stem.lower()
        return any(word in lowered for word in words)

    masks = [path for path in candidates if is_named(path, ("mask", "badpix"))]
    science = [
        path for path in candidates
        if not is_named(path, ("mask", "badpix", "sigma", "psf", "weight", "noise"))
    ]
    preferred = [path for path in science if is_named(path, ("image", "science", "sci"))]
    return (preferred or science or candidates)[0], masks[0] if masks else None


def _read_2d(path: Path) -> np.ndarray:
    data = np.asarray(fits.getdata(path), dtype=float).squeeze()
    if data.ndim != 2:
        raise ValueError(f"{path.name} 不是二维 FITS 图像")
    return data


def _render_asinh_panel(ax: Any, science: np.ndarray, mask: np.ndarray, percentile: float) -> None:
    finite = np.isfinite(science)
    usable = finite & (mask == 0)
    if not np.any(usable):
        usable = finite
    values = science[usable]
    if values.size == 0:
        raise ValueError("FITS 图像没有有限像素")

    _, median, std = sigma_clipped_stats(science, mask=~usable)
    median = float(median) if np.isfinite(median) else float(np.nanmedian(values))
    std = float(std) if np.isfinite(std) and std > 0 else float(np.nanstd(values))
    std = std if np.isfinite(std) and std > 0 else 1.0
    vmin = median - std
    vmax = float(np.nanpercentile(values, percentile))
    if not np.isfinite(vmax) or vmax <= vmin:
        vmax = vmin + max(std, 1e-10)
    asinh_a = min(0.5, max(1e-4, 2.0 * std / (vmax - vmin)))
    # Astropy 8 renamed the explicit cut keywords from ``min_cut`` /
    # ``max_cut`` to ``vmin`` / ``vmax``.  The platform image intentionally
    # reuses the validated CPU fitting base, whose Astropy version can differ
    # from the development environment, so support both APIs.
    try:
        norm = simple_norm(science, "asinh", vmin=vmin, vmax=vmax, asinh_a=asinh_a)
    except TypeError as exc:
        if "unexpected keyword argument" not in str(exc):
            raise
        norm = simple_norm(science, "asinh", min_cut=vmin, max_cut=vmax, asinh_a=asinh_a)
    ax.imshow(science, norm=norm, origin="lower", cmap="Greys_r")

    filled = np.where(usable, science, median)
    smoothed = gaussian_filter(filled, sigma=3)
    levels = sorted({median + 5 * std, vmax})
    colors = ["lime", "red"][: len(levels)]
    try:
        ax.contour(smoothed, levels=levels, origin="lower", colors=colors,
                   linewidths=0.35, alpha=0.85)
    except ValueError:
        pass

    overlay = np.zeros((*mask.shape, 4), dtype=float)
    overlay[(mask > 0) | ~finite] = [0, 0, 0, 1.0]
    ax.imshow(overlay, origin="lower")
    ax.set_title(
        f"DATA ({'LOW' if percentile == 99.5 else 'HIGH'} DR)\n"
        f"vmax={percentile:g}th pctl · asinh a={asinh_a:.4f}",
        fontsize=8,
        pad=5,
    )
    ax.tick_params(axis="both", labelsize=6, length=2, width=0.5)
    ax.set_xlabel("X (pixels)", fontsize=7)


def render_source_preview(source_dir: str | Path) -> dict[str, str]:
    """Generate a two-panel PNG without making upload success depend on plotting."""
    root = Path(source_dir).resolve()
    output = root / "source_original_preview.png"
    try:
        image_path, mask_path = _find_source_files(root)
        science = _read_2d(image_path)
        mask = np.zeros(science.shape, dtype=int)
        if mask_path:
            candidate = _read_2d(mask_path)
            if candidate.shape == science.shape:
                mask = np.asarray(candidate != 0, dtype=int)

        figure, axes = plt.subplots(1, 2, figsize=(7.68, 3.84))
        try:
            _render_asinh_panel(axes[0], science, mask, 99.5)
            _render_asinh_panel(axes[1], science, mask, 99.99)
            axes[0].set_ylabel("Y (pixels)", fontsize=7)
            axes[1].tick_params(labelleft=False)
            figure.suptitle(image_path.name, fontsize=9)
            figure.tight_layout()
            figure.savefig(output, dpi=100, facecolor="white")
        finally:
            plt.close(figure)
        return {"status": "success", "path": str(output), "error": ""}
    except Exception as exc:  # plotting is intentionally best effort
        output.unlink(missing_ok=True)
        return {"status": "failed", "path": "", "error": str(exc)[:1000]}
