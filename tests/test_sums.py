from typing import Any

import pytest

from jarvis.actions.sums import SumError, calculate, calculate_spec


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("12 times 7", 84),
        ("2 + 3 * 4", 14),
        ("(2 + 3) * 4", 20),
        ("15% of 80", 12),
        ("the square root of 144", 12),
        ("2 to the power of 10", 1024),
        ("10 divided by 4", 2.5),
        ("two hundred and five plus five", 210),
    ],
)
def test_sums(text: str, value: float) -> None:
    assert calculate(text) == pytest.approx(value)


@pytest.mark.parametrize(
    "text",
    [
        "1 / 0",
        "9 ** 9 ** 9 ** 9",
        "10 ** 100000",
        "__import__('os').system('x')",
        "().__class__",
        "print(1)",
        "x + 1",
        "(" * 500 + "1" + ")" * 500,
        "",
    ],
)
def test_only_sums_are_worked_out(text: str) -> None:
    with pytest.raises(SumError):
        calculate(text)


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        ("5 miles in km", "5 miles is 8.0467 kilometres."),
        ("100 fahrenheit to celsius", "37.78 degrees Celsius."),
        ("60 mph in km/h", "60 miles per hour is 96.5606 kilometres per hour."),
        ("5 kg in metres", ""),
    ],
)
def test_conversions(run: Any, text: str, answer: str) -> None:
    result = run(calculate_spec(), expression=text)
    assert result.ok == bool(answer) and answer in result.message
