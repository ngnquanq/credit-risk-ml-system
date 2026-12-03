"""Compare dbt bureau features with the serving UDF using JSON on stdin.

Input: ``{"ids": [...], "bureau": [...], "balance": [...], "mart": [...]}``.
The UDF module is supplied by the Flink image at ``/opt/app/jobs``; tests can
provide a compatible module through ``BUREAU_UDF_PATH``.
"""

import collections
import json
import math
import os
import sys


udf_path = os.environ.get("BUREAU_UDF_PATH", "/opt/app/jobs")
sys.path.insert(0, udf_path)
import bureau_aggregation_udfs as udfs  # noqa: E402


def same(a, b):
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    try:
        return math.isclose(float(a), float(b), rel_tol=1e-6, abs_tol=1e-9)
    except (TypeError, ValueError):
        return a == b


def compare(data):
    required = {"ids", "bureau", "balance", "mart"}
    missing = required - data.keys()
    if missing:
        raise ValueError(f"input is missing required keys: {', '.join(sorted(missing))}")

    bureau = collections.defaultdict(list)
    for row in data["bureau"]:
        bureau[str(row["SK_ID_CURR"])].append({k.lower(): v for k, v in row.items()})
    balance = collections.defaultdict(list)
    for row in data["balance"]:
        balance[str(row["SK_ID_BUREAU"])].append({k.lower(): v for k, v in row.items()})
    mart = {str(row["SK_ID_CURR"]): row for row in data["mart"]}

    if not data["ids"]:
        raise ValueError("sample contains no customer ids")
    duplicate_ids = len(data["ids"]) - len({str(value) for value in data["ids"]})
    if duplicate_ids:
        raise ValueError(f"sample contains {duplicate_ids} duplicate customer ids")

    compared = customers_with_difference = 0
    differences = collections.Counter()
    kinds = collections.defaultdict(collections.Counter)
    expected_columns = None
    missing_customers = []
    for customer in data["ids"]:
        customer = str(customer)
        row = mart.get(customer)
        if row is None:
            missing_customers.append(customer)
            continue
        columns = set(row) - {"SK_ID_CURR"}
        if expected_columns is None:
            expected_columns = columns
        elif columns != expected_columns:
            raise ValueError(f"inconsistent mart feature columns for customer {customer}")

        records = bureau.get(customer, [])
        balance_rows = [
            month
            for record in records
            for month in balance.get(str(record["sk_id_bureau"]), [])
        ]
        features = udfs._transform_bureau_data(records, balance_rows)
        compared += 1
        differs = False
        for name in sorted(expected_columns):
            if name not in features:
                differences[name] += 1
                kinds[name]["missing UDF feature"] += 1
                differs = True
                continue
            value = row[name]
            if same(value, features[name]):
                continue
            differs = True
            differences[name] += 1
            kinds[name][
                "dbt NULL" if value is None else ("UDF NULL" if features[name] is None else "different values")
            ] += 1
        customers_with_difference += bool(differs)

    columns = len(expected_columns or ())
    return {
        "compared": compared,
        "customers_with_difference": customers_with_difference,
        "differences": differences,
        "kinds": kinds,
        "columns": columns,
        "missing_customers": missing_customers,
    }


def main():
    try:
        result = compare(json.load(sys.stdin))
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        print(f"invalid parity input: {exc}", file=sys.stderr)
        return 2

    differences = result["differences"]
    missing = result["missing_customers"]
    print(
        f"customers compared: {result['compared']}; "
        f"with a difference: {result['customers_with_difference']}; "
        f"columns that differ: {len(differences)} of {result['columns']}; "
        f"missing mart rows: {len(missing)}"
    )
    for name, count in differences.most_common():
        print(f"  {name}: {count}/{result['compared']}  {dict(result['kinds'][name])}")
    if missing:
        print("  missing customers: " + ", ".join(missing))
    return int(bool(differences or missing or not result["compared"]))


if __name__ == "__main__":
    sys.exit(main())
