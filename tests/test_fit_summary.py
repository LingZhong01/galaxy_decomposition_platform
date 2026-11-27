from __future__ import annotations

from app.main import normalize_fit_summary


def test_normalize_fit_summary_supports_round_status_metrics():
    summary = normalize_fit_summary(
        {
            "metrics": {
                "chi2_nu": 1.23456,
                "bic": 123.45678,
                "bic_eff": 98.76543,
            },
            "model_components": ["disk", "bulge"],
        }
    )

    assert summary["reduced_chisq"] == 1.23456
    assert summary["bic"] == 123.45678
    assert summary["bic_eff"] == 98.76543
    assert summary["model_components"] == ["disk", "bulge"]
    assert "metrics" not in summary


def test_normalize_fit_summary_supports_callback_aliases():
    summary = normalize_fit_summary(
        {
            "fit_statistics": {"reduced_chi_square": 0.98765, "BIC": 42.125},
            "convergence": {"flag": "ok"},
        }
    )

    assert summary["reduced_chisq"] == 0.98765
    assert summary["bic"] == 42.125
    assert summary["convergence_status"] == "ok"
    assert "fit_statistics" not in summary
