"""The definition of an active link, in one place, and the one clock of the store.

A link is active on day D when the start date is empty or on or before D, and the end
date is empty or on or after D. A missing start date means "from the start", a missing
end date means "still there". Every query builds its filter from active(), with the day
of the call or the day of the store. The store uses one clock, today(). A query never
uses current_date of Postgres, so the flags, the filters and the writes agree on the
day. See docs/plans/done/answers-over-time-plan.md.
"""

import datetime as dt


def today() -> dt.date:
    """The day of the store. The flags, the filters and the writes use this day."""
    return dt.date.today()


def _place(month: int, day: int, year: int) -> dt.date:
    try:
        return dt.date(year, month, day)
    except ValueError:
        # 29 February, in a year without that day.
        return dt.date(year, 2, 28)


def next_birthday(month: int, day: int, today: dt.date) -> dt.date:
    """The next day on which the birthday falls, from today on.

    The month and the day of the birthday, without the year. 29 February is on
    28 February in a year without that day (the plan of the birthday reminders,
    decision 1).
    """
    candidate = _place(month, day, today.year)
    if candidate < today:
        candidate = _place(month, day, today.year + 1)
    return candidate


def active(alias: str = "r", ref: str = "%(d)s") -> str:
    """The SQL predicate that the link with the dates on `alias` is active on `ref`.

    ref is a SQL expression that evaluates to a day, usually the parameter name %(d)s.
    """
    return (
        f"({alias}.start_date IS NULL OR {alias}.start_date <= {ref}) AND"
        f" ({alias}.end_date IS NULL OR {alias}.end_date >= {ref})"
    )
