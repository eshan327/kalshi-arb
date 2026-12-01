"""UTC dates for the 2026–27 Apex prospective study."""

from datetime import date, timedelta

FIRST = "2026-12-02"
CONFIRM = "2026-12-30"
LIQUIDATE = "2027-02-24"
STARTING_EQUITY = 1000.0
MIN_COVERAGE = 0.80
BLOCK_DAYS = 7


def confirmation_dates():
    day = date.fromisoformat(CONFIRM)
    while day < date.fromisoformat(LIQUIDATE):
        yield day.isoformat()
        day += timedelta(days=1)
