"""CRS Lending BI as code: dataset contract, dashboards, roles and the apply step for Superset.

Everything except `apply/` (common, objects, security) is plain data and imports without Superset installed, so the
unit tests can read it; `apply/layout.py` is pure too.
"""
