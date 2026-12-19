"""The loops of a PHP file: which stretch of code can run again before a given call does.

A loop is its whole statement, not only its braces: ``while ($r = send($p)) $p = next($r);`` sends again
after the body has changed ``$p``, and so does ``do { ... } while (send($p));``. What PHP evaluates once, the
array of a ``foreach`` and the first part of a ``for``, is not in it. ``if: ... endif`` syntax is not read
here (:data:`phpscope.ALT_SYNTAX` gives up on it).
"""

from __future__ import annotations

import re
from typing import NamedTuple

from .phplex import Lex

LOOP = re.compile(r"(?<![\w$>\\])(?<!::)(?:(foreach|for|while)\s*\(|do\b)")
STEP = re.compile(r"[;(\[{)\]}]")
WORD = re.compile(r"[a-z_]\w*")
AS = re.compile(r"(?<![\w$>\\])as(?!\w)")
MAX_NESTING = 60  # brace-less ``if`` inside ``if``: past this the statement is taken to run to the end of the file


class Loop(NamedTuple):
    start: int  # the first code that runs on every pass
    body: int  # where its head ends
    end: int


def loops(src: Lex) -> list[Loop]:
    out: list[Loop] = []
    ends: dict[int, int] = {}  # a loop's first character -> its last, for the statements around it
    for m in reversed(list(LOOP.finditer(src.words))):
        if m.group(1) is None:  # do ... while (...)
            end = _statement_end(src, m.end(), ends)
            k = src.skip_space(end + 1)
            paren = src.skip_space(k + 5) if src.words.startswith("while", k) else -1
            ends[m.start()] = src.pairs.get(paren, end)
            out.append(Loop(m.start(), m.end(), ends[m.start()]))
            continue
        paren = m.end() - 1
        close = src.pairs.get(paren)
        if close is None:
            continue
        ends[m.start()] = _statement_end(src, close + 1, ends)
        out.append(Loop(_again(src, m.group(1), m.start(), paren, close), close, ends[m.start()]))
    return out


def _again(src: Lex, kind: str, start: int, paren: int, close: int) -> int:
    if kind == "foreach":
        return next((m.start() for m in AS.finditer(src.words, paren, close) if src.enclosing(m.start()) == paren), start)
    if kind == "for":
        return min(src.skip_scalar(paren + 1, ";"), close)
    return start


def _statement_end(src: Lex, i: int, ends: dict[int, int], depth: int = 0) -> int:
    """The last character of the statement at ``i``: the ``}`` of a block, all of an ``if ... else ...`` or
    ``try ... catch``, else its ``;``."""
    while True:
        i = src.skip_space(i)
        if i in ends:
            return ends[i]
        if i >= src.n or depth > MAX_NESTING:
            return src.n
        if src.code[i] == "{":
            return src.pairs.get(i, src.n)
        m = WORD.match(src.words, i)
        word = m.group(0) if m else ""
        if word in ("if", "elseif", "switch"):
            close = src.pairs.get(src.skip_space(m.end()))
            if close is None or src.code.startswith(":", src.skip_space(close + 1)):
                return _simple_end(src, i)
            end = _statement_end(src, close + 1, ends, depth + 1)
            k = src.skip_space(end + 1)
            after = WORD.match(src.words, k)
            if word == "switch" or after is None or after.group(0) not in ("else", "elseif"):
                return end
            i = k if after.group(0) == "elseif" else after.end()
            continue
        if word == "try":
            end = src.pairs.get(src.skip_space(m.end()), src.n)
            while (after := WORD.match(src.words, src.skip_space(end + 1))) and after.group(0) in ("catch", "finally"):
                k = src.skip_space(after.end())
                if src.code[k : k + 1] == "(":
                    k = src.skip_space(src.pairs.get(k, src.n) + 1)
                end = src.pairs.get(k, src.n)
            return end
        return _simple_end(src, i)


def _simple_end(src: Lex, i: int) -> int:
    while True:
        m = STEP.search(src.code, i)
        if m is None:
            return src.n
        if m.group(0) in ";)]}":
            return m.start()
        i = src.pairs.get(m.start(), src.n) + 1
