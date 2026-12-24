"""Times and lengths as people say them, such as "tomorrow at half past 7"."""

import re
from datetime import datetime, time, timedelta

MAX_AHEAD = timedelta(days=5 * 366)

_ONE_NAMES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen"
    " fifteen sixteen seventeen eighteen nineteen"
)
_TEN_NAMES = "twenty thirty forty fifty sixty seventy eighty ninety"
_ORDINAL_NAMES = (
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth"
    " fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth"
)
_ONES, _TENS, _ORDINALS = _ONE_NAMES.split(), _TEN_NAMES.split(), _ORDINAL_NAMES.split()
NUMBER_WORDS = {word: n for n, word in enumerate(_ONES)} | {
    word: 10 * n for n, word in enumerate(_TENS, 2)
}
_NUMBER_WORD = re.compile(
    rf"\b(?:({'|'.join(_TENS)})(?:[ -]({'|'.join(_ONES[1:10])}))?|({'|'.join(reversed(_ONES))}))\b"
)
_UNITS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
    "week": 604800, "weeks": 604800,
}  # fmt: skip
_UNIT = "|".join(sorted(_UNITS, key=len, reverse=True))
_PIECE = re.compile(
    rf"(?P<half>half (?:an? )?|(?:a )?quarter of an? )(?P<half_unit>hour|minute|day)\b"
    rf"|(?P<count>\d+(?:\.\d+)?|an?|a couple of|a few) ?(?P<and_half>and a half )?"
    rf"(?P<unit>{_UNIT})(?![a-z])(?P<more> and a (?P<part>half|quarter))?"
)
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
# Not shortened, because "sun" and "sat" are other words too.
_WEEKDAY = "|".join(_WEEKDAYS)
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_MONTH = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?"
    r"|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
_PARTS = {"morning": 9, "afternoon": 15, "evening": 19, "night": 21}
_PART = re.compile(r"(?:the )?(morning|afternoon|evening|night)\b")
_HALF = r"am|pm|a\.m|p\.m"
_CLOCK = re.compile(
    rf"(?:(?P<past>half|quarter|\d{{1,2}})(?: minutes?)? (?P<side>past|after|to|before) )?"
    rf"(?P<hour>\d{{1,2}})(?:[:. ](?P<minute>[0-5]\d))?(?: ?(?P<half>{_HALF})\b\.?)?"
    r"(?: o'?clock)?(?: ?(?P<half2>am|pm)\b)?(?P<sharp> sharp)?"
)
_NAMED = {"noon": time(12), "midday": time(12), "midnight": time(0)}
_DAY = re.compile(
    rf"(?P<tonight>tonight|this evening)|(?P<today>today|this (?P<tpart>morning|afternoon))"
    rf"|(?P<after>(?:the )?day after tomorrow)|(?P<tomorrow>tomorrow|tmrw)"
    rf"|(?:on |this |coming )*(?P<next>next )?(?P<weekday>{_WEEKDAY})\b"
    rf"|(?:on )?(?:the )?(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? (?P<month>{_MONTH})\b"
    rf"(?:,? (?P<year>20\d\d))?"
    rf"|(?:on )?(?P<month2>{_MONTH}) (?:the )?(?P<day2>\d{{1,2}})(?:st|nd|rd|th)?\b"
    rf"(?:,? (?P<year2>20\d\d))?"
    rf"|(?:on )?the (?P<only>\d{{1,2}})(?:st|nd|rd|th)\b"
    rf"|(?:on )?(?P<iso>20\d\d-\d\d-\d\d)"
    rf"|(?P<week>(?:in a week|next week))|in (?P<days>\d+|a couple of) days?"
)


def _spell(text: str) -> str:
    """Write numbers as digits, so that only one form is left to understand."""
    text = " ".join(text.casefold().replace("’", "'").split()).strip(" .,!?")
    for n, word in enumerate(_ORDINALS, 1):
        # "Second" is far more often a unit.
        if word != "second":
            text = re.sub(rf"\b{word}\b", f"{n}th", text)

    def digits(found: re.Match[str]) -> str:
        if found[3]:
            return str(NUMBER_WORDS[found[3]])
        return str(NUMBER_WORDS[found[1]] + (NUMBER_WORDS[found[2]] if found[2] else 0))

    text = _NUMBER_WORD.sub(digits, text)
    return re.sub(r"(\d)-(?=[a-z])", r"\1 ", text)


def parse_length(text: str) -> timedelta | None:
    """Return the length that `text` consists of, or None."""
    rest = re.sub(r"^(?:in|for|about) ", "", _spell(text))
    # "1 and a half hours"
    rest = re.sub(r"^(\d+|an?) and a half (?=[a-z])", lambda m: f"{_count(m[1]) + 0.5} ", rest)
    seconds = 0.0
    last_unit = float("inf")
    while rest:
        found = _PIECE.match(rest)
        if found is None:
            return None
        if found["half"]:
            unit, count = _UNITS[found["half_unit"]], 0.5 if "half" in found["half"] else 0.25
        else:
            unit, count = _UNITS[found["unit"]], _count(found["count"])
            count += 0.5 * bool(found["and_half"])
            count += {"half": 0.5, "quarter": 0.25, None: 0}[found["part"]]
        if unit >= last_unit:
            return None
        seconds += unit * count
        last_unit = unit
        rest = re.sub(r"^(?:,? and |, ?| )", "", rest[found.end() :])
        # "1 hour 30"
        if unit == 3600 and re.fullmatch(r"[1-5]?\d", rest):
            seconds += 60 * int(rest)
            rest = ""
    length = timedelta(seconds=round(seconds))
    return length if timedelta(0) < length <= MAX_AHEAD else None


def _count(word: str) -> float:
    return {"a": 1.0, "an": 1.0, "a couple of": 2.0, "a few": 3.0}.get(word) or float(word)


def parse_when(
    text: str, now: datetime, *, morning: bool = False, fixed: bool = False
) -> datetime | None:
    """Return the next local time that `text` means, or None if it is not only a time.

    `now` is local time without a zone. `morning` decides "7", which otherwise means the next 7,
    or with `fixed` the same half of the day whenever it is said.
    """
    try:
        return _parse_when(text, now, morning=morning, fixed=fixed)
    except (ValueError, OverflowError):
        # Such as 31 February.
        return None


def _parse_when(text: str, now: datetime, *, morning: bool, fixed: bool) -> datetime | None:
    words = _spell(text)
    if exact := re.fullmatch(r"(20\d\d-\d\d-\d\d)[t ](\d\d:\d\d)(?::\d\d)?", words):
        found = datetime.fromisoformat(f"{exact[1]} {exact[2]}")
        return found if now < found <= now + MAX_AHEAD else None
    if words.startswith("in ") and (length := parse_length(words)):
        return now + length
    if re.search(r"^\S.* from now$", words) and (length := parse_length(words[:-9])):
        return now + length

    read = _read(words, now)
    if read is None:
        return None
    return _combine(*read, now, morning=morning, fixed=fixed)


def _read(words: str, now: datetime) -> tuple[datetime | None, str, time | None, bool, bool] | None:
    """Return the day, part of the day and time, whether that is clear, and if the day repeats."""
    date: datetime | None = None
    part = ""
    clock: time | None = None
    is_clear = True
    moves = False
    rest = words
    while rest:
        rest = re.sub(r"^(?:at|by|around|about|in the|,|and|for) ?", "", rest)
        if (name := rest.split(" ")[0]) in _NAMED and clock is None:
            clock, rest = _NAMED[name], rest[len(name) :].strip()
        elif not part and (found_part := _PART.match(rest)):
            part, rest = found_part[1], rest[found_part.end() :].strip()
        elif date is None and (day := _DAY.match(rest)):
            date, implied = _date(day, now)
            moves = bool(day["weekday"])
            part = part or implied
            rest = rest[day.end() :].strip()
        elif clock is None and (said := _CLOCK.match(rest)):
            if (found_clock := _clock(said)) is None:
                return None
            clock, is_clear = found_clock
            rest = rest[said.end() :].strip()
        else:
            return None
    if date is None and clock is None and not part:
        return None
    return date, part, clock, is_clear, moves


def _date(day: re.Match[str], now: datetime) -> tuple[datetime, str]:
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if day["tonight"]:
        return today, "night" if day["tonight"] == "tonight" else "evening"
    if day["today"]:
        return today, day["tpart"] or ""
    if day["after"]:
        return today + timedelta(days=2), ""
    if day["tomorrow"]:
        return today + timedelta(days=1), ""
    if day["week"]:
        return today + timedelta(days=7), ""
    if day["days"]:
        return today + timedelta(days=2 if day["days"].startswith("a") else int(day["days"])), ""
    if day["weekday"]:
        wanted = next(n for n, name in enumerate(_WEEKDAYS) if name.startswith(day["weekday"][:3]))
        ahead = (wanted - today.weekday()) % 7
        if day["next"] and ahead == 0:
            ahead = 7
        return today + timedelta(days=ahead), ""
    if day["iso"]:
        return datetime.fromisoformat(day["iso"]), ""
    if day["only"]:
        number, year, month = int(day["only"]), today.year, today.month
        for _ in range(13):
            try:
                found = datetime(year, month, number)
            except ValueError:
                found = None
            if found and found >= today:
                return found, ""
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        raise ValueError("no such day")
    name = day["month"] or day["month2"]
    month = _MONTHS.index(name[:3]) + 1
    number = int(day["day"] or day["day2"])
    said_year = day["year"] or day["year2"]
    found = datetime(int(said_year) if said_year else today.year, month, number)
    if found < today and not said_year:
        found = datetime(today.year + 1, month, number)
    return found, ""


def _clock(said: re.Match[str]) -> tuple[time, bool] | None:
    """Return the time and whether it says which half of the day it means."""
    hour, minute = int(said["hour"]), int(said["minute"] or 0)
    half = (said["half"] or said["half2"] or "").replace(".", "")
    if hour > 23 or (half and not 1 <= hour <= 12):
        return None
    is_clear = bool(half) or hour > 12 or hour == 0 or (said["hour"][0] == "0" and hour > 0)
    if half:
        hour = hour % 12 + 12 * (half == "pm")
    if said["past"]:
        if said["minute"]:
            return None
        shift = {"half": 30, "quarter": 15}.get(said["past"]) or int(said["past"])
        if shift > 59:
            return None
        total = hour * 60 + (shift if said["side"] in {"past", "after"} else -shift)
        hour, minute = divmod(total % 1440, 60)
    return time(hour, minute), is_clear


def _combine(
    date: datetime | None,
    part: str,
    clock: time | None,
    is_clear: bool,
    moves: bool,
    now: datetime,
    *,
    morning: bool,
    fixed: bool,
) -> datetime | None:
    if clock is None:
        clock = time(_PARTS[part]) if part else time(9)
        is_clear = True
    elif not is_clear and part:
        hour = clock.hour % 12
        # 12 at night is midnight, and so are the hours after it.
        is_late = part in {"afternoon", "evening"} or (part == "night" and 5 <= hour <= 11)
        clock = clock.replace(hour=hour + 12 * is_late)
        if part == "night" and not is_late:
            date = (date or now) + timedelta(days=1)
        is_clear = True

    if fixed and not is_clear and not morning:
        clock = clock.replace(hour=clock.hour + 12 * (clock.hour < 7))
        is_clear = True

    if date is not None:
        if not is_clear:
            hour = clock.hour
            # Nobody makes plans for 3 in the night.
            clock = clock.replace(hour=hour + 12 if hour < 7 and not morning else hour)
        found = datetime.combine(date.date(), clock)
        if found <= now and not is_clear and clock.hour < 12:
            found += timedelta(hours=12)
        if found <= now and moves:
            found += timedelta(days=7)
        return found if now < found <= now + MAX_AHEAD else None

    found = datetime.combine(now.date(), clock)
    if not is_clear and not morning and found <= now < found + timedelta(hours=12):
        later = found + timedelta(hours=12)
        found = later if clock.hour < 12 else found + timedelta(days=1)
    if found <= now:
        found += timedelta(days=1)
    if not is_clear and not morning and found.hour < 7 <= now.hour < 22:
        # "At 3", said in the afternoon.
        found += timedelta(hours=12)
    return found


_REPEATS = (
    (r"\b(?:every|each) (?:week|working )day\b|\b(?:on )?weekdays\b", "weekdays", ""),
    (r"\b(?:every|each) weekend\b|\b(?:on |at )?(?:the )?weekends\b", "weekends", ""),
    (rf"\b(?:every|each) ({_WEEKDAY})\b", "weekly", r"on \1"),
    (rf"\bon ({_WEEKDAY})s\b", "weekly", r"on \1"),
    (r"\b(?:every|each) (morning|afternoon|evening|night)\b", "daily", r"in the \1"),
    (r"\b(?:every ?|each )day\b|\bdaily\b", "daily", ""),
)


def parse_schedule(
    text: str, now: datetime, *, morning: bool = False
) -> tuple[datetime, str] | None:
    """Return the first time and how it repeats, as in "every weekday at 7"."""
    words, repeat = _spell(text), ""
    if not words.strip():
        return None
    for pattern, name, rest in _REPEATS:
        words, count = re.subn(pattern, rest, words, count=1)
        if count:
            repeat = name
            break
    words = " ".join(words.split())
    due = parse_when(words or "in the morning", now, morning=morning, fixed=bool(repeat))
    if due is None or (repeat and re.match(r"in \d", words)):
        return None
    return first_repeat(due, repeat, now), repeat


# "Channel 4" and "2 tickets" are no times.
_ONLY_NUMBER = re.compile(r"\d+(?!\d|[:.]\d| ?(?:am|pm|a\.m|p\.m|o'clock))\b")


def split_request(text: str, now: datetime) -> tuple[str, str] | None:
    """Split "to call mum at 7" or "tomorrow to call mum" into what it is about and when."""
    words = text.split()
    if words and words[0] in {"to", "about", "that", "of"}:
        for start in range(2, len(words)):
            when = " ".join(words[start:])
            if not _ONLY_NUMBER.match(_spell(when)) and parse_schedule(when, now):
                if "and" in words[start - 1 : start + 1]:
                    # Two times, such as "in the morning and evening".
                    return None
                return " ".join(words[1:start]), when
        return None
    for middle in range(1, len(words) - 1):
        if words[middle] in {"to", "about", "that"}:
            when = " ".join(words[:middle])
            if parse_schedule(when, now):
                return " ".join(words[middle + 1 :]), when
    return None


def is_meant(text: str, due: datetime, repeat: str, now: datetime) -> bool:
    """Whether `text`, such as "7 am" or "tomorrow", can mean what is due then."""
    try:
        read = _read(_spell(text), now)
    except (ValueError, OverflowError):
        return False
    if read is None:
        return False
    date, part, clock, is_clear, moves = read
    if date is not None:
        weekly = (repeat == "weekly" or moves) and due.weekday() == date.weekday()
        every_day = bool(repeat) and repeat != "weekly" and _is_on(date, repeat)
        if due.date() != date.date() and not weekly and not every_day:
            return False
    hours_of = {
        "morning": range(12),
        "afternoon": range(12, 18),
        "evening": range(17, 24),
        "night": (*range(17, 24), *range(5)),
    }
    if part and due.hour not in hours_of[part]:
        return False
    if clock is None:
        return True
    hours = {clock.hour} if is_clear else {clock.hour % 12, clock.hour % 12 + 12}
    return due.hour in hours and due.minute == clock.minute


def next_repeat(due: datetime, repeat: str, now: datetime) -> datetime | None:
    """Return the first repetition after `now`, at the same time of day, or None if there is none.

    All of them are local times without a zone, so that 8 stays 8 when the clocks change.
    """
    days = {"daily": 1, "weekdays": 1, "weekends": 1, "weekly": 7}.get(repeat)
    if days is None:
        return None
    # Ends at the last one that is over, also if the PC was off for months.
    behind = max(0, (now - due).days // days)
    due += timedelta(days=behind * days)
    while due <= now or not _is_on(due, repeat):
        due += timedelta(days=days)
    return due


def _is_on(due: datetime, repeat: str) -> bool:
    if repeat == "weekdays":
        return due.weekday() < 5
    return due.weekday() >= 5 if repeat == "weekends" else True


def first_repeat(due: datetime, repeat: str, now: datetime) -> datetime:
    """Move the first time to a day on which it repeats."""
    if _is_on(due, repeat):
        return due
    return next_repeat(due, repeat, max(now, due)) or due


def say_length(length: timedelta) -> str:
    """Say how long it is, with the two largest parts."""
    left = max(0, round(length.total_seconds()))
    parts = []
    for name, size in (("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)):
        count, left = divmod(left, size)
        if count:
            parts.append(f"{count} {name}{'s' * (count != 1)}")
    return " and ".join(parts[:2]) or "0 seconds"


def say_time(when: datetime, now: datetime) -> str:
    """Say a local time as briefly as `now` allows."""
    clock = f"{when:%H:%M}"
    days = (when.date() - now.date()).days
    if days == 0:
        return f"{clock} today"
    if days == 1:
        return f"{clock} tomorrow"
    if days == -1:
        return f"{clock} yesterday"
    if 1 < days < 7:
        return f"{clock} on {when:%A}"
    year = f" {when.year}" if when.year != now.year else ""
    return f"{clock} on {when:%A} {when.day} {when:%B}{year}"
