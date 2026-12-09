"""Numbers in an answer must come from tool results (issues #9 and #68).

A tool marked ``grounded=True`` returns facts about data (counts, eigenvalues, support
values). When a turn used such a tool, :class:`~xcalibur.agents.runtime.AgentLoop` checks
the final answer: every number written in it must match a number in those results, or in
the user's own message, at the precision the answer shows (``78.2`` matches ``78.18``).
The model gets one chance to correct an answer that fails; if it still fails, the answer
is shown with a warning listing the numbers that could not be traced.

Rules (#68):

* Only **numeric values** of a result count as sources. Numbers inside its strings (a
  rule such as ``"UFBoot >= 95"``, a note, a caveat) do not, so they cannot vouch for an
  unrelated claim; a tool that wants a threshold to be quotable returns it as a number.
* A **percentage** in the answer (``95%``, ``95 por cento``, ``95 percent``) must match a
  value whose key contains ``percent`` or ``pct``.
* Numbers **written as words** from zero to one hundred are checked too, in Portuguese
  and English (``seis``, ``vinte e sete``, ``twenty-seven``). ``um``, ``uma`` and ``one``
  are left out: they are mostly articles or pronouns.
* The user's message counts as a source for any number it contains.
* **Scientific notation** (``1e-5``, ``2.3E+4``) is read as one number, at the precision of
  its mantissa: ``2.3E+4`` matches 23 000 +/- 500, and ``0.00001`` matches ``1e-5``. So is
  the ``× 10`` form (#118): ``7.2 × 10⁻⁷``, ``7,2 x 10^-7``, ``7.2·10^-7`` and ``7.2*10^-7``
  (a superscript exponent, or ``^`` with ``-``, ``+`` or the minus sign ``−``).
* A **zero** does not stand for a value of another scale (#118). ``0`` (or ``0.0``)
  matches a source of 0, or a nonzero source that rounds to it at the precision shown and
  is at least a hundredth of the last place shown: ``0`` matches 0.3 and 0.01 but not
  0.004, ``0.0`` matches 0.04 but not 0.0004, and "total length 0" against a branch length
  of 7.2e-07 is caught. Counts of zero ("0 samples", "0%") match a zero in the results.

A grounded tool must return its numbers as Python ``int``/``float``. The runtime turns
other types (numpy scalars, ``Decimal``) into strings when it serializes a result, and
numbers inside strings are not sources, so they would not ground anything.

It is a safety net, not a proof: a wrong number that equals another value of the results
of the same kind still passes.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

# A number on its own: not part of a word or identifier (PC1, SA2, R1, run_3), not an
# issue or PR reference (#52), not glued to letters. Points and commas may be decimal
# marks or thousands separators.
_NUMBER = re.compile(r"(?<![\w.,/#-])-?\d+(?:[.,]\d+)*(?![\w])")
# Scientific notation (1e-5, 2.3E+4, 1,5e-3) is one number, read before _NUMBER so that it
# is not split into its mantissa and exponent.
_EXPONENT = re.compile(r"(?<![\w.,/#-])(-?\d+)(?:[.,](\d+))?[eE]([-+]?\d+)(?![\w]|\.\d)")
# The "× 10" form of scientific notation (7.2 × 10⁻⁷, 7,2 x 10^-7, 7.2·10^-7, 7.2*10^-7),
# also read before _NUMBER. The exponent is required: "3 x 10" is a product, not a number.
_SUPERSCRIPT_DIGITS = "\u2070\u00b9\u00b2\u00b3\u2074-\u2079"
_TIMES_TEN = re.compile(
    r"(?<![\w.,/#-])(-?\d+)(?:[.,](\d+))?\s*[×xX·*]\s*10"
    rf"(?:\^\s*([-+\u2212]?\d+)|([\u207a\u207b]?[{_SUPERSCRIPT_DIGITS}]+))"
    rf"(?![\w{_SUPERSCRIPT_DIGITS}]|\.\d)"
)
# A fractional exponent (1e-7.5, 1.5 x 10^-7.5) is not a number this module reads: the
# whole token is reported as untraced, never cut to its integer exponent (#118).
_FRACTIONAL_EXPONENT = re.compile(
    r"(?<![\w.,/#-])-?\d+(?:[.,]\d+)?(?:[eE]|\s*[×xX·*]\s*10\^\s*)[-+\u2212]?\d+\.\d+(?!\w)"
)
_SUPERSCRIPTS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻\u2212", "0123456789+--")
# A zero matches a nonzero source only if the source is at least this fraction of the
# last place shown ("0" matches 0.01, not 0.004 nor 7.2e-07).
_ZERO_FLOOR = 0.01
# Leading list markers ("1. ", "2) ") are not data.
_ENUMERATION = re.compile(r"^(\s*)\d+[.)](?=\s)", re.MULTILINE)
_PERCENT_AFTER = re.compile(r"\s?(?:%|por\s?cento\b|percent\b|per\s?cent\b)", re.IGNORECASE)
_PERCENT_KEY = re.compile(r"percent|pct", re.IGNORECASE)

_UNITS = {
    "zero": 0, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6,
    "sete": 7, "oito": 8, "nove": 9, "dez": 10, "onze": 11, "doze": 12, "treze": 13,
    "catorze": 14, "quatorze": 14, "quinze": 15, "dezesseis": 16, "dezasseis": 16,
    "dezessete": 17, "dezassete": 17, "dezoito": 18, "dezenove": 19, "dezanove": 19,
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {
    "vinte": 20, "trinta": 30, "quarenta": 40, "cinquenta": 50, "sessenta": 60,
    "setenta": 70, "oitenta": 80, "noventa": 90,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}
_HUNDRED = {"cem": 100, "hundred": 100}
# Units that may follow a ten ("vinte e um", "twenty-one"): here "um/one" is a number.
_TAIL_UNITS = {**{k: v for k, v in _UNITS.items() if 0 < v < 10}, "um": 1, "uma": 1,
               "one": 1}
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


@dataclass(frozen=True)
class Mention:
    """A number as written in the answer."""

    text: str
    readings: tuple[tuple[float, int], ...]
    """(value, decimals shown) for every way the token can be read."""
    percent: bool


def numbers_in_text(text: str) -> list[str]:
    """Number tokens as written in ``text`` (digits and words), in order."""
    return [m.text for m in mentions(text)]


def mentions(text: str) -> list[Mention]:
    cleaned = _ENUMERATION.sub(r"\1", text)
    found: list[tuple[int, Mention]] = []
    taken: list[tuple[int, int]] = []
    for match in _FRACTIONAL_EXPONENT.finditer(cleaned):
        found.append((match.start(), Mention(match.group(0), ((math.inf, 0),), False)))
        taken.append(match.span())
    scientific = [(m, m.group(3)) for m in _EXPONENT.finditer(cleaned)]
    scientific += [(m, m.group(3) or m.group(4)) for m in _TIMES_TEN.finditer(cleaned)]
    for match, power in scientific:
        if any(start <= match.start() < end for start, end in taken):
            continue
        whole, frac = match.group(1), match.group(2) or ""
        exponent = int(power.translate(_SUPERSCRIPTS))
        sign = -1.0 if whole.startswith("-") else 1.0
        try:
            value = sign * float(f"{whole.lstrip('-')}.{frac or 0}") * 10.0 ** exponent
        except OverflowError:  # "1e400": no result holds it, so it is never grounded
            value = math.inf
        percent = bool(_PERCENT_AFTER.match(cleaned, match.end()))
        found.append((match.start(), Mention(match.group(0), ((value, len(frac) - exponent),),
                                             percent)))
        taken.append(match.span())
    for match in _NUMBER.finditer(cleaned):
        if any(start <= match.start() < end for start, end in taken):
            continue
        token = match.group(0)
        percent = bool(_PERCENT_AFTER.match(cleaned, match.end()))
        found.append((match.start(), Mention(token, _readings(token), percent)))
    found.extend(_word_mentions(cleaned))
    return [m for _, m in sorted(found, key=lambda item: item[0])]


def ungrounded_numbers(text: str, sources: Iterable[Any]) -> list[str]:
    """Numbers of ``text`` that no source supports, without repeats.

    A ``str`` source is free text (the user's message): any number in it counts. Any
    other source is data (a tool result): only its numeric values count, and those under
    a key containing ``percent``/``pct`` are the only ones that can back a percentage.
    """
    values: list[float] = []
    percents: list[float] = []
    for source in sources:
        if isinstance(source, str):
            for mention in mentions(source):
                numbers = [value for value, _ in mention.readings]
                values.extend(numbers)
                percents.extend(numbers)
        else:
            _walk(source, False, values, percents)
    missing: list[str] = []
    for mention in mentions(text):
        if mention.text in missing:
            continue
        pool = percents if mention.percent else values
        if not any(_matches(value, decimals, pool) for value, decimals in mention.readings):
            missing.append(mention.text)
    return missing


def _walk(data: Any, in_percent: bool, values: list[float], percents: list[float]) -> None:
    """Collect numeric leaves; strings are skipped on purpose."""
    if isinstance(data, bool) or data is None or isinstance(data, str):
        return
    if isinstance(data, (int, float)):
        values.append(float(data))
        if in_percent:
            percents.append(float(data))
    elif isinstance(data, dict):
        for key, value in data.items():
            _walk(value, in_percent or bool(_PERCENT_KEY.search(str(key))), values, percents)
    elif isinstance(data, (list, tuple, set)):
        for item in data:
            _walk(item, in_percent, values, percents)


def _matches(number: float, decimals: int, pool: list[float]) -> bool:
    if not math.isfinite(number):
        return False
    half = 0.5 * 10 ** -decimals
    if number == 0:
        floor = _ZERO_FLOOR * 10 ** -decimals
        return any(v == 0 or floor <= abs(v) <= half * (1 + 1e-9) for v in pool)
    # The slack covers float error only, so it scales with the values compared: a fixed
    # 1e-9 let any value near 1e-9 match another of that scale, and one relative to the
    # half place broke ties of large values (9684.34635 shown as 9684.3464) (#118).
    # Infinite values are skipped: their ulp is infinite and would match anything.
    return any(
        math.isfinite(v) and abs(number - v) <= half + 4 * math.ulp(max(abs(number), abs(v)))
        for v in pool
    )


def _readings(token: str) -> tuple[tuple[float, int], ...]:
    """``1,5`` may be 1.5 (decimal comma) or 15 (thousands); ``1.000`` likewise."""
    sign = -1.0 if token.startswith("-") else 1.0
    body = token.lstrip("-")
    out: list[tuple[float, int]] = []
    marks = [m for m in (".", ",") if m in body]
    if not marks:
        return ((sign * float(body), 0),)
    for mark in marks:  # one kind of mark used once: a decimal mark
        if body.count(mark) == 1 and len(marks) == 1:
            whole, frac = body.split(mark)
            out.append((sign * float(f"{whole}.{frac}"), len(frac)))
    for decimal in (".", ","):  # marks as thousands separators, the last one maybe decimal
        thousands = "," if decimal == "." else "."
        cleaned = body.replace(thousands, "")
        if cleaned.count(decimal) <= 1 and cleaned.replace(decimal, "").isdigit():
            frac = cleaned.split(decimal)[1] if decimal in cleaned else ""
            out.append((sign * float(cleaned.replace(decimal, ".")), len(frac)))
    return tuple(out)


def _word_mentions(text: str) -> list[tuple[int, Mention]]:
    words = [(m.start(), m.end(), _fold(m.group(0))) for m in _WORD.finditer(text)]
    out: list[tuple[int, Mention]] = []
    i = 0
    while i < len(words):
        start, end, word = words[i]
        value: int | None = None
        used = 1
        if word in _HUNDRED:
            value = 100
        elif word in _TENS:
            value = _TENS[word]
            # "vinte e sete" / "twenty seven" / "twenty-seven"
            if i + 2 < len(words) and words[i + 1][2] == "e" and words[i + 2][2] in _TAIL_UNITS:
                value += _TAIL_UNITS[words[i + 2][2]]
                used = 3
            elif i + 1 < len(words) and words[i + 1][2] in _TAIL_UNITS and \
                    text[end:words[i + 1][0]] in ("-", " "):
                value += _TAIL_UNITS[words[i + 1][2]]
                used = 2
        elif word in _UNITS:
            value = _UNITS[word]
        if value is None:
            i += 1
            continue
        last_end = words[i + used - 1][1]
        percent = bool(_PERCENT_AFTER.match(text, last_end))
        out.append((start, Mention(text[start:last_end], ((float(value), 0),), percent)))
        i += used
    return out


def _fold(word: str) -> str:
    """Lowercase without accents ("três" -> "tres")."""
    decomposed = unicodedata.normalize("NFKD", word.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))
