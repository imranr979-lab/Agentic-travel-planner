"""Small deterministic fixes for model output (kept out of backend.py so they can be unit-tested without a database)."""
import logging
import re

log = logging.getLogger("travel_planner.text_fixes")

_WD_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_MONTH_NUM = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_WD = r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun)([a-z]*)\.?"
_MON = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)([a-z]*)\.?"
# "Thu 1 Jan 2027" / "Thursday 1st January"
_DAY_FIRST = re.compile(_WD + r"(,?\s+)(\d{1,2})(?:st|nd|rd|th)?(\s+)" + _MON + r"(?:(,?\s+)(20\d\d))?\b", re.IGNORECASE)
# "Mon Jan 2" / "Monday, January 2, 2027"
_MONTH_FIRST = re.compile(_WD + r"(,?\s+)" + _MON + r"(\s+)(\d{1,2})(?:st|nd|rd|th)?(?:(,?\s+)(20\d\d))?\b", re.IGNORECASE)


def _resolve(day, mon_abbr, year, today):
    """The date being named, or None if it does not exist. Without a year: the next occurrence (a month of slack)."""
    from datetime import date, timedelta
    month = _MONTH_NUM[mon_abbr.lower()]
    try:
        if year:
            return date(int(year), month, int(day))
        d = date(today.year, month, int(day))
        return d if d >= today - timedelta(days=31) else date(today.year + 1, month, int(day))
    except ValueError:
        return None


def _shown_weekday(d, given_abbr, given_rest):
    full = _WD_NAMES[d.weekday()]
    given = (given_abbr + given_rest).lower()
    if full.lower().startswith(given):
        return None                                    # already correct
    shown = full if len(given) > 4 else full[:3]
    return shown.upper() if given_abbr.isupper() else shown


def fix_weekdays(text: str, today=None) -> str:
    """Recompute the weekday in 'Thu 1 Jan 2027' and 'Mon Jan 2' style dates so they match the real calendar."""
    from datetime import date
    today = today or date.today()
    fixed = 0

    def day_first(m):
        nonlocal fixed
        wd, rest, sep1, day, sep2, mon, mon_rest, sep3, year = m.groups()
        d = _resolve(day, mon, year, today)
        shown = _shown_weekday(d, wd, rest) if d else None
        if not shown:
            return m.group(0)
        fixed += 1
        return f"{shown}{sep1}{day}{sep2}{mon}{mon_rest}" + ((sep3 + year) if year else "")

    def month_first(m):
        nonlocal fixed
        wd, rest, sep1, mon, mon_rest, sep2, day, sep3, year = m.groups()
        d = _resolve(day, mon, year, today)
        shown = _shown_weekday(d, wd, rest) if d else None
        if not shown:
            return m.group(0)
        fixed += 1
        return f"{shown}{sep1}{mon}{mon_rest}{sep2}{day}" + ((sep3 + year) if year else "")

    out = _MONTH_FIRST.sub(month_first, _DAY_FIRST.sub(day_first, text))
    if fixed:
        log.info("Corrected %d weekday label(s) in model output", fixed)
    return out
