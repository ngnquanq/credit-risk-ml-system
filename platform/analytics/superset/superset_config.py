import os

SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]
SQLALCHEMY_DATABASE_URI = "sqlite:////app/superset_home/superset.db"
WTF_CSRF_ENABLED = True

EXTRA_CATEGORICAL_COLOR_SCHEMES = [
    {
        "id": "crs_lending",
        "label": "CRS Lending",
        "colors": ["#111111", "#c8102e", "#52525b", "#f0a3ae", "#a1a1aa"],
    },
]
