"""Colour tokens of the approved dashboards. dashboard.css repeats them; a unit test compares the two."""

GROUND = "#F4F4F5"
CARD = "#FFFFFF"
INK = "#111111"
LABEL = "#52525B"
RULE = "#E4E4E7"
APPROVED = "#111111"
MANUAL_REVIEW = "#A1A1AA"
REJECTED = "#C8102E"
INVESTIGATE = "#B45309"

CHIP_STABLE = ("#F4F4F5", "#111111")
CHIP_INVESTIGATE = ("#FEF3E2", "#8A3A05")
CHIP_ALERT = ("#FDECEE", "#9B0C23")

# Series order of the decision mix: approved, manual review, rejected, then the investigate accent.
SCHEME_ID = "crs_lending"
SCHEME_LABEL = "CRS Lending"
SCHEME_COLORS = [APPROVED, MANUAL_REVIEW, REJECTED, INVESTIGATE]

LABEL_COLORS = {
    "Approved": APPROVED, "approved": APPROVED,
    "Manual review": MANUAL_REVIEW, "manual_review": MANUAL_REVIEW,
    "Rejected": REJECTED, "rejected": REJECTED,
    "Investigate": INVESTIGATE,
}
