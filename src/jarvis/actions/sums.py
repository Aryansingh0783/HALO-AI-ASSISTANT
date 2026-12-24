"""Sums and units, worked out here because models get them wrong."""

import ast
import math
import operator
import re
from collections.abc import Callable
from typing import Any

from pydantic import Field

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.when import NUMBER_WORDS
from jarvis.safety.policy import RiskTier

_MAX_BITS = 512
_OPERATORS: dict[type[ast.AST], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_FUNCTIONS: dict[str, Callable[[float], float]] = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "sin": lambda degrees: math.sin(math.radians(degrees)),
    "cos": lambda degrees: math.cos(math.radians(degrees)),
    "tan": lambda degrees: math.tan(math.radians(degrees)),
    "log": math.log10,
    "ln": math.log,
}
_N = r"\d+(?:\.\d+)?"
_SPOKEN = (
    (r"(?<=\d),(?=\d{3}\b)", ""),
    (r"[×✕]|\bmultiplied by\b|\btimes\b|(?<=[\d)]) ?x ?(?=[\d(])", "*"),
    (r"÷|\bdivided by\b|\bover\b", "/"),
    (r"\bplus\b|\band\b", "+"),
    (r"[−–]|\bminus\b", "-"),
    (r"\bto the power of\b|\bto the\b(?= \d)|\^", "**"),
    (r"\bsquared\b", "**2"),
    (r"\bcubed\b", "**3"),
    (r"\b(?:the )?square root of\b|√", "sqrt "),
    (r"\bpercent\b|\bper cent\b", "%"),
    (r"\bpoint\b", "."),
    (r"(?<=\d) ?\. ?(?=\d)", "."),
    (r"\bhalf of\b", "0.5 *"),
    (r"\bpi\b", str(math.pi)),
    (rf"({_N}) ?% off(?: of)? ({_N})", r"(\2 * (1 - \1 / 100))"),
    (rf"({_N}) ?% of\b", r"(\1 / 100) *"),
    # As on a calculator: 200 + 10% is 220.
    (rf"^(.+?) ?([+-]) ?({_N}) ?%$", r"(\1) * (1 \2 \3 / 100)"),
    (rf"({_N}) ?%(?! ?[\d(])", r"(\1 / 100)"),
    (rf"\b(sqrt|abs|round|sin|cos|tan|log|ln) +({_N})", r"\1(\2)"),
)


_SCALES = {"hundred": 100, "thousand": 1000, "million": 10**6, "billion": 10**9}
_NUMBER = "|".join([*NUMBER_WORDS, *_SCALES])
_SPOKEN_NUMBER = re.compile(
    rf"\b(?:(?:\d+(?:\.\d+)?|an?) (?=(?:{'|'.join(_SCALES)})\b))?(?:{_NUMBER})"
    rf"(?:(?: |-|(?<=d) and |(?<=n) and )(?:{_NUMBER}))*\b"
)


def _digits(found: re.Match[str]) -> str:
    total, part = 0.0, 0.0
    last = ""
    for word in re.split(r"[ -]", found[0]):
        if word in NUMBER_WORDS:
            # "Five six" are two numbers, but "sixty five" is one.
            if last in NUMBER_WORDS and not (NUMBER_WORDS[last] >= 20 and NUMBER_WORDS[word] < 10):
                return found[0]
            part += NUMBER_WORDS[word]
        elif word in {"a", "an"}:
            part = 1
        elif word == "hundred":
            part = (part or 1) * 100
        elif word in _SCALES:
            total, part = total + (part or 1) * _SCALES[word], 0
        elif word != "and":
            part = float(word)
        last = word
    return f"{total + part:.12g}"


def write_numbers(text: str) -> str:
    """Turn "two hundred and five" into "205"."""
    return _SPOKEN_NUMBER.sub(_digits, " ".join(text.casefold().split()))


class SumError(ValueError):
    """The message is safe to show."""


def calculate(text: str) -> float:
    """Work out a sum in signs or words. Raises SumError if it is not one."""
    sum_ = write_numbers(text).strip(" =?.")
    for pattern, sign in _SPOKEN:
        sum_ = re.sub(pattern, sign, sum_)
    try:
        value: float = _value(ast.parse(sum_.strip(), mode="eval").body)
        if isinstance(value, complex) or not math.isfinite(value):
            raise SumError("That has no result.")
    except ZeroDivisionError:
        raise SumError("Nothing can be divided by zero.") from None
    except (SyntaxError, TypeError, RecursionError, MemoryError):
        raise SumError("I could not read that as a sum.") from None
    except OverflowError:
        raise SumError("That number is too large.") from None
    except ValueError as exc:
        raise exc if isinstance(exc, SumError) else SumError("That has no result.") from None
    return value


def _value(node: ast.AST) -> Any:
    if isinstance(node, ast.Constant) and type(node.value) in {int, float}:
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
        value: float = _value(node.operand)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp):
        left, right = _value(node.left), _value(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(right) * max(1.0, math.log2(abs(left) + 1)) > _MAX_BITS:
                raise OverflowError
            return left**right
        if work := _OPERATORS.get(type(node.op)):
            result = work(left, right)
            if isinstance(result, int) and result.bit_length() > _MAX_BITS:
                raise OverflowError
            return result
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _FUNCTIONS
        and len(node.args) == 1
        and not node.keywords
    ):
        return _FUNCTIONS[node.func.id](_value(node.args[0]))
    raise SumError("I could not read that as a sum.")


def say_number(value: float) -> str:
    if isinstance(value, int) or (value.is_integer() and abs(value) < 1e15):
        return f"{int(value):,}"
    size = abs(value)
    if size >= 1e15 or size < 1e-6:
        return f"{value:.4g}"
    # Enough places for three digits that count.
    places = 2 if size >= 100 else 4 if size >= 0.1 else 3 - math.floor(math.log10(size))
    return f"{value:,.{places}f}".rstrip("0").rstrip(".")


# The size of each unit in the first one of its kind.
_KINDS: list[dict[str, float]] = [
    {
        "metre|meter|m": 1, "kilometre|kilometer|km": 1000, "centimetre|centimeter|cm": 0.01,
        "millimetre|millimeter|mm": 0.001, "mile|mi": 1609.344, "yard|yd": 0.9144,
        "foot|feet|ft": 0.3048, "inch|inches|in": 0.0254, "nautical mile|nmi": 1852,
        "light year": 9.4607304725808e15,
    },
    {
        "kilogram|kilo|kg": 1, "gram|g": 0.001, "milligram|mg": 1e-6, "tonne|metric ton|t": 1000,
        "pound|lb": 0.45359237, "ounce|oz": 0.028349523125, "stone|st": 6.35029318,
        "short ton|ton": 907.18474,
    },
    {
        "litre|liter|l": 1, "millilitre|milliliter|ml": 0.001, "centilitre|centiliter|cl": 0.01,
        "gallon|gal|us gallon": 3.785411784, "imperial gallon|uk gallon": 4.54609,
        "quart": 0.946352946, "pint|us pint": 0.473176473, "imperial pint|uk pint": 0.56826125,
        "cup": 0.2365882365, "fluid ounce|fl oz": 0.0295735295625,
        "tablespoon|tbsp": 0.01478676478125, "teaspoon|tsp": 0.00492892159375,
        "cubic metre|cubic meter": 1000,
    },
    {
        "second|sec|s": 1, "millisecond|ms": 0.001, "minute|min": 60, "hour|hr|h": 3600,
        "day": 86400, "week": 604800, "year": 31557600, "month": 2629800,
    },
    {
        "metre per second|meter per second|m/s": 1,
        "kilometre per hour|kilometer per hour|km/h|kmh|kph": 1 / 3.6,
        "kilometres per hour|kilometers per hour": 1 / 3.6,
        "mile per hour|miles per hour|mph": 0.44704,
        "knot": 1852 / 3600,
    },
    {
        "byte|b": 1, "kilobyte|kb": 1e3, "megabyte|mb": 1e6, "gigabyte|gb": 1e9,
        "terabyte|tb": 1e12, "kibibyte|kib": 2**10, "mebibyte|mib": 2**20, "gibibyte|gib": 2**30,
        "tebibyte|tib": 2**40,
    },
    {
        "square metre|square meter|m2": 1, "square kilometre|square kilometer|km2": 1e6,
        "square foot|square feet|sq ft": 0.09290304, "square mile": 2589988.110336,
        "hectare|ha": 1e4, "acre": 4046.8564224,
    },
    {
        "joule|j": 1, "kilojoule|kj": 1000, "calorie|kilocalorie|kcal|cal": 4184,
        "kilowatt hour|kwh": 3.6e6,
    },
]  # fmt: skip
_UNITS = {
    alias: (number, names.split("|")[0].replace("tres per", "tre per"), size)
    for number, kind in enumerate(_KINDS)
    for names, size in kind.items()
    for alias in names.split("|")
}
_DEGREES = {
    "celsius": "Celsius", "c": "Celsius", "centigrade": "Celsius",
    "fahrenheit": "Fahrenheit", "f": "Fahrenheit", "kelvin": "kelvin", "k": "kelvin",
}  # fmt: skip
_PLURALS = {"foot": "feet", "inch": "inches", "square foot": "square feet", "stone": "stone"}


def _unit(name: str) -> tuple[int, str, float] | None:
    name = name.strip().removesuffix(".")
    return _UNITS.get(name) or _UNITS.get(name.removesuffix("s"))


def _degree(name: str) -> str | None:
    name = re.sub(r"^(?:°|degrees? ?)", "", name.strip())
    return _DEGREES.get(name)


def _plural(name: str, amount: float) -> str:
    if amount == 1:
        return name
    if " per " in name:
        first, _, rest = name.partition(" ")
        return f"{first}s {rest}"
    return _PLURALS.get(name, f"{name}s")


def _kelvin(amount: float, unit: str) -> float:
    if unit == "Celsius":
        return amount + 273.15
    return (amount + 459.67) * 5 / 9 if unit == "Fahrenheit" else amount


def convert(amount: float, source: str, target: str) -> str | None:
    """Say `amount` of one unit in another one, or None if either is unknown."""
    old, new = _degree(source.casefold()), _degree(target.casefold())
    if old and new:
        kelvin = _kelvin(amount, old)
        value = {"Celsius": kelvin - 273.15, "Fahrenheit": kelvin * 9 / 5 - 459.67}.get(new, kelvin)
        value = round(value, 2)
        before, after = (
            f"{say_number(n)} {'' if u == 'kelvin' else 'degrees '}{u}"
            for n, u in ((amount, old), (value, new))
        )
        return f"{before} is {after}."
    one, other = _unit(source.casefold()), _unit(target.casefold())
    if one is None or other is None or one[0] != other[0]:
        return None
    # 12 inches are 1 foot, not 0.9999999999999999.
    value = float(f"{amount * one[2] / other[2]:.12g}")
    return (
        f"{say_number(amount)} {_plural(one[1], amount)} is "
        f"{say_number(value)} {_plural(other[1], value)}."
    )


_AMOUNT = rf"-?{_N}|an?"
_CONVERT = (
    rf"(?:convert |change |how much is |what is |what's )?(?P<amount>{_AMOUNT}) ?"
    r"(?P<source>[a-z°/][a-z0-9°/ ]*?) (?:to|in|into|as) (?P<target>[a-z°][a-z0-9°/ ]*)",
    rf"how many (?P<target>[a-z][a-z0-9/ ]*?) (?:are |is )?(?:there )?(?:in|make) "
    rf"(?P<amount>{_AMOUNT}) ?(?P<source>[a-z][a-z0-9/ ]*)",
)


def find_conversion(text: str) -> str | None:
    """Return the answer to "5 miles in km" or "how many cups in a litre"."""
    words = re.sub(r"(?<=\d),(?=\d{3}\b)", "", write_numbers(text).strip(" ?.="))
    for pattern in _CONVERT:
        if match := re.fullmatch(pattern, words):
            amount = 1.0 if match["amount"].startswith("a") else float(match["amount"])
            if answer := convert(amount, match["source"], match["target"]):
                return answer
    return None


def work_out(text: str) -> str:
    """Answer a sum or a conversion. Raises SumError if it is neither."""
    return find_conversion(text) or f"That's {say_number(calculate(text))}."


def calculate_spec() -> ToolSpec[Any]:
    class CalculateParams(ToolParams):
        expression: str = Field(
            min_length=1,
            max_length=300,
            description='A sum such as "17.5% of 80" or a conversion such as "5 miles in km".',
        )

    def run(params: CalculateParams) -> ActionResult:
        try:
            return ActionResult(ok=True, message=work_out(params.expression))
        except SumError as exc:
            return ActionResult(ok=False, message=str(exc))

    return ToolSpec(
        name="calculate",
        description="Work out a sum or convert units. Always use it instead of guessing.",
        params=CalculateParams,
        tier=RiskTier.READ,
        handler=run,
    )
