"""Static checks on the reporting marts: contract columns, aggregate-only output, tests declared in schema.yml, no PII."""

from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[3] / "ml_data_mart"
MARTS = {
    "mart_decision_mix_daily": ["decision_date", "model_version", "channel", "bureau_segment", "decided", "approved", "rejected",
                                "manual_review", "with_coverage", "coverage_sum"],
    "mart_final_score_daily": ["decision_date", "model_version", "score_bin_order", "score_range", "applicants", "approved",
                               "manual_review", "low_side_overrides", "high_side_overrides"],
    "mart_override_matrix_daily": ["decision_date", "model_version", "recommendation", "final_disposition", "override_direction",
                                   "applications", "top_reason_code"],
    "mart_reason_codes_daily": ["decision_date", "model_version", "outcome", "reason_code", "decisions_with_reason", "decisions_in_outcome"],
}
FORBIDDEN = ("application_key", "sk_id_curr", "recorded_by", "reviewer", "name_", "birth", "phone", "address", "citizen", "gender")


def final_select_columns(sql: str) -> list[str]:
    """Output column aliases of the last top-level SELECT list."""
    body = re.sub(r"\{\{.*?\}\}|\{%.*?%\}", "", sql, flags=re.S)
    top = [m.end() for m in re.finditer(r"^SELECT\s*$", body, flags=re.M)][-1]
    last = body[top:].split("\nFROM", 1)[0]
    names = []
    for part in re.split(r",\s*(?![^()]*\))", last):
        token = re.split(r"\s+AS\s+", part.strip(), flags=re.I)[-1].strip().split(".")[-1]
        names.append(token.split()[-1] if token else "")
    return names


def test_each_mart_outputs_exactly_the_contract_columns():
    for mart, columns in MARTS.items():
        sql = (ROOT / "models" / "mart" / f"{mart}.sql").read_text()
        assert final_select_columns(sql) == columns, mart


def test_marts_never_expose_pairing_keys_or_pii():
    macros = (ROOT / "macros" / "canonical_decisions.sql").read_text()
    for mart in MARTS:
        sql = (ROOT / "models" / "mart" / f"{mart}.sql").read_text().lower()
        assert "application_ref" not in sql
        for word in FORBIDDEN:
            assert word not in sql, (mart, word)
    assert "application_ref" in macros  # used only to pair a recommendation with its disposition inside the macros


def test_schema_declares_tests_and_a_grain_per_mart():
    schema = yaml.safe_load((ROOT / "models" / "mart" / "schema.yml").read_text())
    models = {m["name"]: m for m in schema["models"]}
    for mart, columns in MARTS.items():
        model = models[mart]
        assert {c["name"] for c in model["columns"]} <= set(columns)
        assert any("unique_combination_of_columns" in str(t) for t in model["tests"]), mart
        assert any("not_null" in str(c.get("tests")) for c in model["columns"])
    assert "accepted_values" in str(models["mart_override_matrix_daily"])


def test_final_score_reads_the_published_bin_edges_and_sources_are_declared():
    sources = yaml.safe_load((ROOT / "models" / "sources.yml").read_text())["sources"]
    monitoring = next(s for s in sources if s["name"] == "model_monitoring")
    assert monitoring["tables"][0]["name"] == "model_score_bin_edges"
    assert "model_score_bin_edges" in (ROOT / "models" / "mart" / "mart_final_score_daily.sql").read_text()


def test_dbt_model_refs_resolve():
    models = sorted((ROOT / "models").rglob("*.sql"))
    assert models
    model_names = {model.stem for model in models}
    ref = re.compile(r"""\bref\s*\(\s*(?:['"]ml_data_mart['"]\s*,\s*)?(['"])([^'"]+)\1""")
    for model in models:
        targets = {name for _, name in ref.findall(model.read_text(encoding="utf-8"))}
        missing = targets - model_names
        assert not missing, f"{model.relative_to(ROOT)} references missing models: {sorted(missing)}"
