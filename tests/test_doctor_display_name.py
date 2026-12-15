"""A doctor's name gets one 'Dr.' title, never two."""

import pytest

from app.modules.customers.naming import doctor_display_name


@pytest.mark.parametrize(
    ("saved", "shown"),
    [
        ("Rohan Mehta", "Dr. Rohan Mehta"),
        ("Dr. Rohan Mehta", "Dr. Rohan Mehta"),
        ("Dr Rohan Mehta", "Dr. Rohan Mehta"),
        ("DR. ROHAN MEHTA", "Dr. ROHAN MEHTA"),
        ("dr.Rohan", "Dr. Rohan"),
        ("  Dr.  Meera  ", "Dr. Meera"),
        ("Drishti Rao", "Dr. Drishti Rao"),  # a name that merely starts with "Dr" keeps it
        ("Jjj", "Dr. Jjj"),
        ("", "Dr."),
        (None, "Dr."),
    ],
)
def test_doctor_display_name(saved: str | None, shown: str) -> None:
    assert doctor_display_name(saved) == shown
