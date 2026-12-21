"""Unit tests for text_fixes.fix_weekdays (no database or network needed)."""
from datetime import date

from text_fixes import fix_weekdays

TODAY = date(2026, 12, 20)


def test_day_first_dates_are_corrected_with_and_without_year():
    assert fix_weekdays("Thursday 1 Jan 2027 - Wednesday 8 Jan 2027", TODAY) == "Friday 1 Jan 2027 - Friday 8 Jan 2027"
    assert fix_weekdays("| Thu 1 Jan |", TODAY) == "| Fri 1 Jan |"
    assert fix_weekdays("Mon 5 Jan", TODAY) == "Tue 5 Jan"


def test_month_first_dates_are_corrected():
    assert fix_weekdays("Mon Jan 2", TODAY) == "Sat Jan 2"
    assert fix_weekdays("Tue Jan 3 and Sun Jan 8", TODAY) == "Sun Jan 3 and Fri Jan 8"
    assert fix_weekdays("Monday, January 4, 2027", TODAY) == "Monday, January 4, 2027"
    assert fix_weekdays("Tuesday, January 4, 2027", TODAY) == "Monday, January 4, 2027"


def test_correct_weekdays_are_left_alone():
    for text in ["Tuesday 12 Jan 2027", "Mon 18 Jan 2027", "Thu 31 Dec 2026", "SUN 3 JAN", "Thurs 7 Jan", "Sat Jan 2", "Fri Jan 1 2027"]:
        assert fix_weekdays(text, TODAY) == text


def test_impossible_dates_and_plain_text_are_untouched():
    assert fix_weekdays("Fri 31 Feb", TODAY) == "Fri 31 Feb"
    assert fix_weekdays("Fri Feb 31", TODAY) == "Fri Feb 31"
    assert fix_weekdays("The sun rises at 7 in January", TODAY) == "The sun rises at 7 in January"


def test_year_is_not_changed_only_the_weekday():
    assert fix_weekdays("arrive 2 Jan 2028 and Thu 1 Jan 2027", TODAY) == "arrive 2 Jan 2028 and Fri 1 Jan 2027"
