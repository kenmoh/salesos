from datetime import UTC, datetime

import pytest
from fastapi import HTTPException

from app.sales.routes import _parse_date_range


def test_bare_dates_become_utc_and_to_date_includes_whole_day():
    start, end = _parse_date_range("2026-11-05", "2026-12-04")

    assert start == datetime(2026, 11, 5, tzinfo=UTC)
    assert end == datetime(2026, 12, 4, 23, 59, 59, 999999, tzinfo=UTC)


def test_timestamps_keep_their_precision():
    start, end = _parse_date_range(
        "2026-11-05T10:30:00+01:00", "2026-12-04T23:00:00+01:00"
    )

    assert start.isoformat() == "2026-11-05T10:30:00+01:00"
    assert end.isoformat() == "2026-12-04T23:00:00+01:00"


def test_invalid_dates_are_rejected():
    with pytest.raises(HTTPException) as exc:
        _parse_date_range("not-a-date", None)

    assert exc.value.status_code == 422


def test_missing_dates_stay_none():
    assert _parse_date_range(None, None) == (None, None)
