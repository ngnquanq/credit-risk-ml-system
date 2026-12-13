"""Development-time plots of the local training pipeline. Kept out of model_pipeline.py so that the orchestrator
holds the training decisions and these functions only draw. Nothing here decides or returns a metric."""

from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from loguru import logger
from sklearn.calibration import calibration_curve
from sklearn.metrics import ConfusionMatrixDisplay, confusion_matrix, precision_recall_curve, roc_curve

def save_optuna_history(study, model_type: str, assets_dir: Path) -> None:
    """Cumulative-best optimisation history chart."""
    valid_vals = [t.value for t in study.trials if t.value is not None]
    best_curve = np.maximum.accumulate(valid_vals)
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.plot(best_curve, lw=2)
    ax.set_xlabel("Trial")
    ax.set_ylabel("Best CV AUC (cumulative)")
    ax.set_title(f"{model_type.upper()} — Optuna Optimisation History")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(assets_dir / f"{model_type}_optuna_history.png", dpi=120)
    plt.close(fig)


def save_reliability_diagrams(y_test, proba_uncal, proba_cal, m_before, m_after, assets_dir: Path) -> Path:
    """Side-by-side reliability diagrams (test set)."""
    # Side-by-side reliability diagrams
    fig, axes = plt.subplots(1, 2, figsize=(13, 5))
    for ax, proba, title, m in [
        (axes[0], proba_uncal, "Before Calibration", m_before),
        (axes[1], proba_cal,   "After Calibration (isotonic)", m_after),
    ]:
        prob_true, prob_pred = calibration_curve(y_test, proba, n_bins=10)
        ax.plot(prob_pred, prob_true, "s-", lw=2,
                label=f"Model  Brier={m['Brier']:.4f}  ECE={m['ECE']:.4f}")
        ax.plot([0, 1], [0, 1], "k--", lw=1, alpha=0.5, label="Perfect calibration")
        ax.set_xlabel("Mean predicted probability")
        ax.set_ylabel("Fraction of positives")
        ax.set_title(title)
        ax.legend(fontsize=8)
        ax.grid(alpha=0.3)
    fig.suptitle(
        "Reliability Diagrams — Calibration Analysis (Test Set)", fontsize=12
    )
    fig.tight_layout()
    out = assets_dir / "calibration_comparison.png"
    fig.savefig(out, dpi=120, bbox_inches="tight")
    plt.close(fig)
    return out


def save_pr_curve(rec_arr, prec_arr, thresh_arr, f1_idx, biz_idx, y_test, threshold, assets_dir: Path) -> Path:
    """Precision-recall curve with the F1-optimal and business thresholds marked."""
    fig, ax = plt.subplots(figsize=(8, 6))
    ax.plot(rec_arr[:-1], prec_arr[:-1], lw=2)
    ax.scatter(rec_arr[f1_idx], prec_arr[f1_idx], s=120, color="red", zorder=5,
               label=f"F1-optimal  t={thresh_arr[f1_idx]:.3f}")
    ax.axvline(rec_arr[biz_idx], color="orange", linestyle="--", alpha=0.8,
               label=f"Business threshold  t={threshold}")
    ax.axhline(y_test.mean(), color="grey", linestyle=":", alpha=0.6,
               label=f"No-skill baseline ({y_test.mean():.2%})")
    ax.set_xlabel("Recall")
    ax.set_ylabel("Precision")
    ax.set_title("Precision-Recall Curve (Calibrated Model — Test Set)")
    ax.legend()
    ax.grid(alpha=0.3)
    fig.tight_layout()
    out = assets_dir / "pr_curve.png"
    fig.savefig(out, dpi=120)
    plt.close(fig)
    return out


def save_final_evaluation(final_pipe, y_test, proba_cal, y_pred, metrics, threshold, assets_dir: Path) -> Path:
    """ROC, PR, confusion matrix and feature importances in one figure."""
    fig, axes = plt.subplots(2, 2, figsize=(14, 10))
    fig.suptitle(
        f"Final Model Evaluation  (threshold={threshold} | "
        f"AUC={metrics['AUC-ROC']:.4f} | Brier={metrics['Brier Score']:.4f})",
        fontsize=12,
    )

    # ROC curve
    fpr, tpr, _ = roc_curve(y_test, proba_cal)
    axes[0, 0].plot(fpr, tpr, lw=2, label=f"AUC = {metrics['AUC-ROC']:.4f}")
    axes[0, 0].plot([0, 1], [0, 1], "k--", lw=1, alpha=0.5)
    axes[0, 0].set_xlabel("False Positive Rate")
    axes[0, 0].set_ylabel("True Positive Rate")
    axes[0, 0].set_title("ROC Curve")
    axes[0, 0].legend()
    axes[0, 0].grid(alpha=0.3)

    # PR curve
    prec, rec, _ = precision_recall_curve(y_test, proba_cal)
    axes[0, 1].plot(rec, prec, lw=2, label=f"AUC-PR = {metrics['AUC-PR']:.4f}")
    axes[0, 1].axhline(
        y_test.mean(), color="grey", linestyle="--", alpha=0.6,
        label=f"No-skill ({y_test.mean():.2%})"
    )
    axes[0, 1].set_xlabel("Recall")
    axes[0, 1].set_ylabel("Precision")
    axes[0, 1].set_title("Precision-Recall Curve")
    axes[0, 1].legend()
    axes[0, 1].grid(alpha=0.3)

    # Confusion matrix
    cm = confusion_matrix(y_test, y_pred)
    ConfusionMatrixDisplay(cm, display_labels=["Good", "Default"]).plot(
        ax=axes[1, 0], colorbar=False, cmap="Blues"
    )
    axes[1, 0].set_title(f"Confusion Matrix  (threshold={threshold})")

    # Feature importances
    try:
        if hasattr(final_pipe, "calibrated_classifiers_"):
            base = final_pipe.calibrated_classifiers_[0].estimator
        else:
            base = final_pipe
        clf_step = base.named_steps.get("clf")
        importances = getattr(clf_step, "feature_importances_", None)
        if importances is not None:
            clean_names = list(base.named_steps["pre"].get_feature_names_out())
            fi_df = (
                pd.DataFrame({"feature": clean_names, "importance": importances})
                .sort_values("importance", ascending=True)
                .tail(15)
            )
            axes[1, 1].barh(fi_df["feature"], fi_df["importance"])
            axes[1, 1].set_xlabel("Importance (gain)")
            axes[1, 1].set_title("Top 15 Feature Importances")
            axes[1, 1].grid(alpha=0.3, axis="x")
        else:
            axes[1, 1].text(
                0.5, 0.5, "Feature importance\nnot available",
                ha="center", va="center", transform=axes[1, 1].transAxes,
            )
    except Exception as exc:
        logger.warning(f"Feature importance plot failed: {exc}")
        axes[1, 1].text(
            0.5, 0.5, f"Feature importance error:\n{exc}",
            ha="center", va="center", transform=axes[1, 1].transAxes, fontsize=8,
        )

    fig.tight_layout()
    out = assets_dir / "final_evaluation.png"
    fig.savefig(out, dpi=120, bbox_inches="tight")
    plt.close(fig)
    return out
