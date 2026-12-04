"""Print the ClickHouse query that exports one controlled drill snapshot: SK_ID_CURR, TARGET and the model inputs.

usage: drill_snapshot_sql.py FEATURES_JSON MOD [LIMIT]

FEATURES_JSON is the ordered feature list of the champion's contract (model_signature.inputs, read from MLflow, never typed here).
Rows are the applicants with SK_ID_CURR % 1000 == MOD, so two MODs give disjoint controlled samples. Derived features come from
their marts; the rest from application_dwh.application_train. Nulls are written as empty cells.
"""
import json
import re
import sys

DERIVED = {
    "b": ("application_mart.mart_bureau_features",
          {"BUREAU_AMT_MAX_OVERDUE_EVER", "BUREAU_DEBT_TO_CREDIT_RATIO", "BUREAU_ACTIVE_CREDIT_SUM"}),
    "p": ("application_mart.mart_pos_cash_balance",
          {"POS_MEAN_CONTRACT_LENGTH", "POS_TOTAL_MONTHS_OBSERVED", "POS_LATEST_MONTH"}),
    "v": ("application_mart.mart_previous_application",
          {"PREV_REFUSAL_RATE", "PREV_ANNUITY_MEAN", "PREV_GOODS_TO_CREDIT_RATIO"}),
}


def build(features: list[str], mod: int, limit: int = 300) -> str:
    if not all(isinstance(f, str) and re.fullmatch(r"[A-Z0-9_]+", f) for f in features):
        raise ValueError("feature names must be upper-case identifiers")
    owner = {name: alias for alias, (_t, names) in DERIVED.items() for name in names}
    columns = ", ".join(f"{owner.get(f, 'a')}.{f} AS {f}" for f in features)
    joins = " ".join(f"LEFT JOIN {table} AS {alias} ON a.SK_ID_CURR = {alias}.SK_ID_CURR" for alias, (table, _n) in DERIVED.items())
    return (f"SELECT a.SK_ID_CURR AS SK_ID_CURR, a.TARGET AS TARGET, {columns} FROM application_dwh.application_train AS a {joins} "
            f"WHERE a.SK_ID_CURR % 1000 = {int(mod)} ORDER BY a.SK_ID_CURR LIMIT {int(limit)} "
            "SETTINGS format_csv_null_representation = '' FORMAT CSVWithNames")


if __name__ == "__main__":
    print(build(json.load(open(sys.argv[1])), int(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 300))
