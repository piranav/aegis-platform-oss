"""Exact translation of a deliberately restricted Python/SHACL regex profile.

A pattern holds for a value when ``re.search(pattern, value)`` would match. The translation
covers literals, ``.``, character classes with explicit ranges, the categories ``\\s``,
``\\d`` and ``\\w``, groups, alternation, bounded repetition, the case-insensitive flag
(``sh:flags "i"`` or a leading ``(?i)``), and the anchors ``^``, ``\\A``, ``$`` and ``\\Z``
anywhere outside a repetition. Anchors are zero-width: ``^`` requires everything matched
before it to be empty, and ``$`` requires the rest of the value to be empty or a single
trailing newline.
"""

import _sre
import re
from functools import cache, lru_cache
from re import _casefix
from re import _parser as parser

import z3

from aegis.kernel.constraints import unsupported

MAX_ANCHORED_PATHS = 256
MAX_CASE_FOLDED_CLASS = 4096
MAX_CHAR = 0x10FFFF
START_ANCHORS = {parser.AT_BEGINNING, parser.AT_BEGINNING_STRING}
END_ANCHORS = {parser.AT_END: ("", "\n"), parser.AT_END_STRING: ("",)}
# Python's Unicode definitions of \s, \d and \w and their negations, per character.
CATEGORIES = {
    parser.CATEGORY_SPACE: str.isspace,
    parser.CATEGORY_NOT_SPACE: lambda char: not char.isspace(),
    parser.CATEGORY_DIGIT: str.isdecimal,
    parser.CATEGORY_NOT_DIGIT: lambda char: not char.isdecimal(),
    parser.CATEGORY_WORD: lambda char: char.isalnum() or char == "_",
    parser.CATEGORY_NOT_WORD: lambda char: not (char.isalnum() or char == "_"),
}


def regex_formula(value, pattern, flags=""):
    if not z3.is_string(value):
        unsupported("Pattern requires a string property")
    if set(flags) - {"i"}:
        unsupported("Only the case-insensitive regex flag (i) is supported")
    try:
        parsed = parser.parse(pattern, re.IGNORECASE if "i" in flags else 0)
    except re.error as exc:
        unsupported(f"Invalid regex: {exc}")
    if parsed.state.flags & ~(re.UNICODE | re.IGNORECASE):
        unsupported("Regex flags other than case-insensitive (i) are not supported")
    translator = _Translator(bool(parsed.state.flags & re.IGNORECASE))
    return z3.InRe(value, translator.search(list(parsed)))


class _Translator:
    def __init__(self, ignorecase: bool) -> None:
        self.ignorecase = ignorecase
        self.any_character = z3.AllChar(z3.ReSort(z3.StringSort()))
        self.any_text = z3.Star(self.any_character)

    def search(self, items):
        """Language of whole values in which the pattern matches somewhere."""
        return _union([self.whole(path) for path in self.paths(items)])

    def paths(self, items):
        """Flatten anchored alternatives into sequences of atoms and anchors."""
        result = [[]]
        for op, arg in items:
            if op == parser.AT:
                if arg in START_ANCHORS:
                    step = [[("start", None)]]
                elif arg in END_ANCHORS:
                    step = [[("end", END_ANCHORS[arg])]]
                else:
                    unsupported(f"Unsupported regex anchor: {arg}; use explicit expressions")
            elif op == parser.SUBPATTERN:
                if arg[1] or arg[2]:
                    unsupported("Scoped regex flags are unsupported")
                step = self.paths(arg[3])
            elif op == parser.BRANCH and any(_has_anchor(branch) for branch in arg[1]):
                step = [path for branch in arg[1] for path in self.paths(branch)]
            else:
                step = [[("atom", self.atom(op, arg))]]
            result = [path + more for path in result for more in step]
            if len(result) > MAX_ANCHORED_PATHS:
                unsupported("Regex has too many anchored alternatives to verify")
        return result

    def whole(self, path):
        end = next((i for i, (kind, _) in enumerate(path) if kind == "end"), None)
        prefix = self.any_text
        for kind, part in path if end is None else path[:end]:
            if kind == "atom":
                prefix = z3.Concat(prefix, part)
            else:
                # ``^`` holds only where nothing has been consumed yet.
                prefix = z3.Intersect(prefix, z3.Re(""))
        if end is None:
            return z3.Concat(prefix, self.any_text)
        return z3.Concat(prefix, self.rest(path[end:]))

    def rest(self, path):
        """Language of the remainder of the value from the current position."""
        parts = []
        for index, (kind, part) in enumerate(path):
            if kind == "start":
                unsupported("A ^ anchor after a $ anchor is unsupported")
            if kind == "end":
                remainder = self.rest(path[index + 1 :])
                allowed = _union([z3.Re(text) for text in part])
                return _concat([*parts, z3.Intersect(remainder, allowed)])
            parts.append(part)
        return _concat([*parts, self.any_text])

    def sequence(self, items):
        return _concat([self.atom(op, arg) for op, arg in items])

    def atom(self, op, arg):
        if op == parser.LITERAL:
            return self.characters(_ranges(self.literal(arg)))
        if op == parser.NOT_LITERAL:
            return self.excluding(_ranges(self.literal(arg)))
        if op == parser.ANY:
            return self.excluding([[ord("\n"), ord("\n")]])
        if op == parser.IN:
            members, negate = self.members(arg)
            return self.excluding(members) if negate else self.characters(members)
        if op == parser.SUBPATTERN:
            if arg[1] or arg[2]:
                unsupported("Scoped regex flags are unsupported")
            return self.sequence(arg[3])
        if op == parser.BRANCH:
            return _union([self.sequence(branch) for branch in arg[1]])
        if op in {parser.MAX_REPEAT, parser.MIN_REPEAT}:
            low, high, children = arg
            if _has_anchor(children):
                unsupported("Regex anchors inside a repetition are unsupported")
            if low > 1000 or (high != parser.MAXREPEAT and high > 1000):
                unsupported("Regex repetition exceeds the verified profile limit")
            inner = self.sequence(children)
            if high == parser.MAXREPEAT:
                return _concat([inner] * low + [z3.Star(inner)])
            return z3.Loop(inner, low, high)
        if op == parser.AT:
            unsupported("Regex anchors inside a repetition are unsupported")
        unsupported(f"Unsupported regex construct: {op}; use explicit regular expressions")

    def literal(self, code):
        if self.ignorecase and _sre.unicode_iscased(code):
            return _case_equivalents({code})
        return {code}

    def members(self, items):
        """Ranges of characters a class matches, and whether the class is negated."""
        literals, spans, categories, negate = set(), [], [], False
        for kind, item in items:
            if kind == parser.NEGATE:
                negate = True
            elif kind == parser.LITERAL:
                literals.add(item)
            elif kind == parser.RANGE:
                spans.append(item)
            elif kind == parser.CATEGORY and item in CATEGORIES:
                categories.append(item)
            else:
                unsupported(f"Unsupported regex class member: {item}")
        if self.ignorecase:
            for low, high in spans:
                if high - low >= MAX_CASE_FOLDED_CLASS:
                    unsupported("Case-insensitive character ranges this wide are unsupported")
            explicit = literals.union(*(range(low, high + 1) for low, high in spans))
            # Like ``re``, a class with any cased member compares each character's lowercase
            # form against the members' case-folded forms, categories included.
            if any(_sre.unicode_iscased(code) for code in explicit):
                codes = _case_equivalents(explicit)
                codes.update(*(_lowered_category(category) for category in categories))
                return _ranges(codes), negate
        codes = set(literals).union(*(_category(category) for category in categories))
        return _ranges(codes) + [list(span) for span in spans], negate

    def characters(self, ranges):
        if not ranges:
            return z3.Empty(z3.ReSort(z3.StringSort()))
        return _union(
            [
                z3.Re(chr(low)) if low == high else z3.Range(chr(low), chr(high))
                for low, high in ranges
            ]
        )

    def excluding(self, ranges):
        return z3.Intersect(self.any_character, z3.Complement(self.characters(ranges)))


def _case_equivalents(codes):
    """Characters Python's case-insensitive matching treats as equal to any of ``codes``.

    Mirrors ``re``: a character matches when its lowercase form is the lowercase form of a
    member, or one of that form's extra Unicode case equivalents (for example ``k`` and
    the Kelvin sign).
    """
    folded = set()
    for code in codes:
        lower = _sre.unicode_tolower(code)
        folded.add(lower)
        folded.update(_casefix._EXTRA_CASES.get(lower, ()))
    index = _lowercase_index()
    result = set()
    for lower in folded:
        if _sre.unicode_tolower(lower) == lower:
            result.add(lower)
        result.update(index.get(lower, ()))
    return result


@lru_cache(maxsize=1)
def _lowercase_index():
    index = {}
    for code in range(MAX_CHAR + 1):
        lower = _sre.unicode_tolower(code)
        if lower != code:
            index.setdefault(lower, []).append(code)
    return index


@cache
def _category(category):
    test = CATEGORIES[category]
    return frozenset(code for code in range(MAX_CHAR + 1) if test(chr(code)))


@cache
def _lowered_category(category):
    members = _category(category)
    return frozenset(code for code in range(MAX_CHAR + 1) if _sre.unicode_tolower(code) in members)


def _has_anchor(items):
    for op, arg in items:
        if op == parser.AT:
            return True
        if op == parser.SUBPATTERN and _has_anchor(arg[3]):
            return True
        if op == parser.BRANCH and any(_has_anchor(branch) for branch in arg[1]):
            return True
        if op in {parser.MAX_REPEAT, parser.MIN_REPEAT} and _has_anchor(arg[2]):
            return True
    return False


def _ranges(codes):
    ranges = []
    for code in sorted(codes):
        if ranges and code == ranges[-1][1] + 1:
            ranges[-1][1] = code
        else:
            ranges.append([code, code])
    return ranges


def _concat(parts):
    return z3.Concat(*parts) if len(parts) > 1 else parts[0] if parts else z3.Re("")


def _union(parts):
    return z3.Union(*parts) if len(parts) > 1 else parts[0]
