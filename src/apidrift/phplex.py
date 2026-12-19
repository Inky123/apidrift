"""One pass over a PHP file: what is code, and which brackets pair up.

Strings (with ``{$x["k"]}`` interpolation), heredocs and nowdocs, ``//``, ``#`` and ``/* */`` comments
and the HTML outside ``<?php ... ?>`` become opaque spans; the brackets left over are paired. Everything
else in the PHP reader walks these tables instead of re-reading characters, so a quote or bracket inside
a string can never be taken for code. Nothing is executed and no PHP binary is involved.

``uncertain`` is set when the pass cannot be sure it read the file the way PHP would: an unterminated
string or comment, or a heredoc whose closing line differs between PHP before and after 7.3. The fixer
refuses such a file. :func:`same_structure` is the fixer's before/after check: an edit must leave every
span and every bracket pair outside itself exactly where it was.

:meth:`Lex.html_certain` answers the same question for the HTML of one stretch: whether every span read as
HTML there is text under every PHP setting and version, and ends where PHP's own code begins. It is false
for ``<?`` short tags, ``<%`` and ``<script language="php">``, which are code or text depending on the server.

In ``code``, the blanked text, a ``?>`` leaves a ``;``: PHP ends the statement there, so nothing before the
tag (``namespace App ?>``) can be read together with what follows the HTML.
"""

from __future__ import annotations

import bisect
import functools
import re

from . import textpos

OPEN_TAG = re.compile(r"<\?(?:php(?=\s|$)|=)", re.I)
TAG_SPACE = " \t\r\n"  # what PHP itself accepts after ``<?php`` (``\s`` above also takes a form feed or a no-break space)
NAME_CHAR = r"[\w\x80-\U0010ffff]"  # PHP names may hold any character past ASCII
LINE_END = re.compile(r"\?>|\r|\n")  # what ends a ``//`` comment, a lone carriage return included
XML_TAG = re.compile(r"<\?(?:xml|xml-stylesheet|mso-application)\s++[a-z_][\w:.-]*+\s*+=", re.I)  # a syntax error where
# short tags are on (two names in a row), so in a file that runs it is text
HIDES = re.compile(r"/\*|<<<|['\"`]|__halt_compiler|^\s*(?:use|namespace)\s", re.I)  # in a short tag run as code: may
# swallow what follows it, or change what its names mean
DOUBTFUL_TAG = re.compile(r"<\?(?!php\s|=)|<%|<script\s++language\s*+=\s*+[\"']?php[\"']?\s*+>", re.I)
TAG_ENDS = {"<?": "?>", "<%": "%>", "<s": "</script", "<S": "</script"}
ASCII_LOWER = {c: c + 32 for c in range(65, 91)}
OLD_TAG = re.compile(r"<%|<script\s++language\s*+=\s*+[\"']?php", re.I)  # code before PHP 7, text since
LABEL = r"[A-Za-z_\x80-\U0010ffff][\w\x80-\U0010ffff]*"
HEREDOC = re.compile(rf"<<<[ \t]*(?:\"({LABEL})\"|'({LABEL})'|({LABEL}))[ \t]*(?:\r\n?|\n)")
INTERESTING = re.compile(r"[?#/'\"`<()\[\]{}]")
ARRAY = re.compile(r"array\s*\(", re.I)
NOT_NEWLINE = re.compile(r"[^\n]")
OPENERS = {"(": ")", "[": "]", "{": "}"}
CLOSERS = set(OPENERS.values())
HTML, STRING, COMMENT, HEREDOC_KIND = "html", "string", "comment", "heredoc"


class Lex:
    """Opaque spans and bracket pairs of one PHP source, plus the cursor moves built on them."""

    def __init__(self, text: str, *, fragment: bool = False) -> None:
        self.text, self.n = text, len(text)
        self.fragment = fragment  # a piece of PHP code with no open tag, read as code from its first character
        self.spans: list[tuple[int, int, str]] = []  # (start, end, kind), in order, never overlapping
        self.pairs: dict[int, int] = {}  # opening bracket -> its closer
        self.back: dict[int, int] = {}  # closing bracket -> its opener
        self.parent: dict[int, int] = {}  # paired opening bracket -> the paired bracket around it (-1 at top level)
        self.balanced = True
        self.uncertain = False
        self._old_closers: dict[str, int] = {}  # heredoc marker -> start of its last pre-7.3 closing line
        self._newlines: list[int] | None = None  # for :meth:`line`, found once
        self._known: dict[int, bool] = {}  # HTML span -> whether every tag in it is certain
        self._words: str | None = None  # for :attr:`words`, made once
        self._data = self.n  # where the data after ``__halt_compiler();`` starts
        self._run()
        self.starts = [s[0] for s in self.spans]
        self.opens = sorted(self.pairs)
        # The same text with every opaque span blanked out, offsets unchanged: what the patterns that look
        # for code are run on, so a word inside a string or comment is never matched (or even scanned).
        pieces, last = [], 0
        for a, b, kind in self.spans:
            blank = NOT_NEWLINE.sub(" ", text[a:b])
            pieces += [text[last:a], ";" + blank[1:] if kind == HTML and text.startswith("?>", a) else blank]
            last = b
        self.code = "".join(pieces) + text[last:]

    @property
    def words(self) -> str:
        """``code`` in lower case, offsets unchanged: PHP's keywords and function names (not its variables)
        mean the same in any case, so ``EXTRACT($x)`` and ``ENDIF`` are looked for here."""
        if self._words is None:
            low = self.code.lower()
            self._words = low if len(low) == self.n else self.code.translate(ASCII_LOWER)
        return self._words

    # --- the pass ---------------------------------------------------------------------

    def _run(self) -> None:
        text, n = self.text, self.n
        stack: list[int] = []
        around: dict[int, int] = {}  # every opening bracket -> the one open when it was read
        i = 0 if self.fragment else self._html(0)
        halts, attribute = "__halt_compiler" in text.lower(), -1
        while i < n:
            m = INTERESTING.search(text, i)
            if m is None:
                break
            i, c = m.start(), m.group(0)
            if halts and c == "(" and (halt := self._halt(i)):
                self.pairs[i], self.back[halt[0]] = halt[0], i
                around[i] = stack[-1] if stack else -1
                self._data = halt[1]
                if self._data < n:
                    self.spans.append((self._data, n, HTML))
                break
            if c == "#" and text.startswith("#[", i):  # an attribute for PHP 8, a comment to the line's end for PHP 7
                m = LINE_END.search(text, i)
                attribute, i = (m.start() if m else n), i + 1
                continue
            before = i
            if c == "?":
                i = self._html(i) if text.startswith("?>", i) else i + 1
            elif c == "#" or text.startswith("//", i):
                i = self._add(i, self._line_comment(i), COMMENT)
            elif text.startswith("/*", i):
                end = text.find("*/", i + 2)
                self.uncertain = self.uncertain or end < 0
                i = self._add(i, n if end < 0 else end + 2, COMMENT)
            elif c in "'\"`":
                i = self._add(i, self._string(i), STRING)
            elif c == "<":
                h = HEREDOC.match(text, i)
                i = self._add(i, self._heredoc(h), HEREDOC_KIND) if h else i + 1
            elif c in OPENERS:
                around[i] = stack[-1] if stack else -1
                stack.append(i)
                i += 1
            elif c in CLOSERS:
                if stack and OPENERS[text[stack[-1]]] == c:
                    opener = stack.pop()
                    self.pairs[opener], self.back[i] = i, opener
                else:
                    self.balanced = False
                i += 1
            else:
                i += 1
            if before < attribute < i:
                self.uncertain = True  # a string or comment opened in the attribute's line runs past it
        if stack:
            self.balanced = False
        for opener in self.pairs:  # in an unbalanced file a bracket that never closes is not anyone's parent
            up = around[opener]
            while up >= 0 and up not in self.pairs:
                up = around[up]
            self.parent[opener] = up

    def _halt(self, i: int) -> tuple[int, int] | None:
        """``__halt_compiler();`` whose ``(`` is at ``i``: (its ``)``, where the data PHP never reads starts).
        Comments may stand between its tokens; a method or variable of that name is not it."""
        text, p, k = self.text, i, len(self.spans)
        while True:
            p = len(text[max(0, p - 4000) : p].rstrip()) + max(0, p - 4000)
            if not k or self.spans[k - 1][1] < p:
                break
            if self.spans[k - 1][2] != COMMENT:
                return None
            k, p = k - 1, self.spans[k - 1][0]
        if text[max(0, p - 15) : p].lower() != "__halt_compiler":
            return None
        before = text[max(0, p - 60) : p - 15]
        if re.search(rf"(?:{NAME_CHAR}|\$)\Z", before) or before.rstrip().endswith(("->", "::", "function")):
            return None
        close = self._past_comments(i + 1)
        if text[close : close + 1] != ")":
            return None
        end = self._past_comments(close + 1)
        return (close, end + 1) if text.startswith(";", end) else (close, end + 2) if text.startswith("?>", end) else None

    def _past_comments(self, i: int) -> int:
        """``skip_space`` while the spans are still being made."""
        text = self.text
        while i < self.n:
            if text[i].isspace():
                i += 1
            elif text.startswith("/*", i):
                end = text.find("*/", i + 2)
                i = self.n if end < 0 else end + 2
            elif text.startswith("//", i) or (text[i] == "#" and not text.startswith("#[", i)):
                i = self._line_comment(i)
            else:
                break
        return i

    def _add(self, start: int, end: int, kind: str) -> int:
        self.spans.append((start, end, kind))
        return end

    def _html(self, i: int) -> int:
        """From ``i`` outside PHP mode (the start of the file, or a ``?>``): the index just past the next open tag."""
        m = OPEN_TAG.search(self.text, i)
        end = m.end() if m else self.n
        if end > i:
            self.spans.append((i, end, HTML))
        return end

    def html_certain(self, lo: int, hi: int) -> bool:
        """Every HTML span that overlaps ``[lo, hi)`` is text whatever the server's settings, and the tag that
        ends it is one PHP always takes: ``<?=``, or ``<?php`` before a space, tab or line end. A span with any
        other ``<?`` in it (``<? if ($x): ?>``, ``<?phpx``), a ``<%`` or a ``<script language="php">`` is code
        with ``short_open_tag`` or ``asp_tags`` on, or before PHP 7, and text otherwise: this pass read it as
        text and cannot know. Such a tag before ``lo`` matters only when the code in it could also swallow
        what follows (a comment, a string or a heredoc opened there)."""
        for a, b, kind in self.spans:
            if a >= hi:
                break
            if kind == HTML and not self._certain(a, b) and (b > lo or self._hides(a, b)):
                return False
        return True

    def _hides(self, a: int, b: int) -> bool:
        text = self.text
        while m := DOUBTFUL_TAG.search(text, a, b):
            xml = XML_TAG.match(text, m.start())
            end = text.find(TAG_ENDS[m.group(0)[:2]], m.end(), b)
            end = b if end < 0 else end
            if xml is None and HIDES.search(text[m.end() : end]):
                return True
            a = end
        return False

    def _certain(self, a: int, b: int) -> bool:
        if a not in self._known:
            self._known[a] = self._read_tags(a, b)
        return self._known[a]

    def _read_tags(self, a: int, b: int) -> bool:
        text = self.text
        if a >= self._data:
            return True  # never read by PHP at all
        if OLD_TAG.search(text, a, b):
            return False
        first = text.find("<?", a, b)
        while first >= 0 and (xml := XML_TAG.match(text, first)):
            first = text.find("<?", xml.end(), b)
        if first < 0:
            return b == self.n  # no tag at all: the file ends in HTML
        tag = text[first:b].lower()  # anything longer than a tag means an earlier ``<?`` that did not open PHP
        return tag == "<?=" or (tag == "<?php" and (b == self.n or text[b] in TAG_SPACE))

    def _line_comment(self, i: int) -> int:
        m = LINE_END.search(self.text, i)
        return m.start() if m else self.n

    def _string(self, i: int) -> int:
        text, quote = self.text, self.text[i]
        j = i + 1
        while j < self.n:
            c = text[j]
            if c == "\\":
                j += 2
            elif c == quote:
                return j + 1
            elif quote != "'" and (text.startswith("{$", j) or text.startswith("${", j)):
                j = self._interpolation(j if c == "{" else j + 1)
            else:
                j += 1
        self.uncertain = True
        return self.n

    def _interpolation(self, j: int) -> int:
        """From the ``{`` of ``{$x['k']}`` or ``${x}``: just past its ``}`` (quotes inside are skipped)."""
        text, depth = self.text, 0
        while j < self.n:
            c = text[j]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return j + 1
            elif c in "'\"":
                k = j + 1
                while k < self.n and text[k] != c:
                    k += 2 if text[k] == "\\" else 1
                j = k
            j += 1
        return self.n

    def _heredoc(self, m: re.Match[str]) -> int:
        marker = m.group(1) or m.group(2) or m.group(3)
        close = re.compile(rf"(?<=[\r\n])[ \t]*{marker}(?!{NAME_CHAR})").search(self.text, m.end())
        if close is None:
            self.uncertain = True
            return self.n
        # Before PHP 7.3 the closing marker had to start its line and end it (``EOT;``). When the line found
        # here is not of that form and a later one is, the two rules end the heredoc in different places.
        old = re.compile(rf"(?<=[\r\n]){marker};?(?=[\r\n]|\Z)")
        if marker not in self._old_closers:  # found once per marker, so many heredocs do not rescan the file
            self._old_closers[marker] = max((m.start() for m in old.finditer(self.text, close.start())), default=-1)
        if not old.match(self.text, close.start()) and self._old_closers[marker] > close.end():
            self.uncertain = True
        return close.end()

    # --- lookups ----------------------------------------------------------------------

    def span_at(self, pos: int) -> tuple[int, int, str] | None:
        k = bisect.bisect_right(self.starts, pos) - 1
        return self.spans[k] if k >= 0 and pos < self.spans[k][1] else None

    def masked(self, pos: int) -> int:
        """End of the string, comment, heredoc or HTML that holds ``pos``; 0 when ``pos`` is code."""
        span = self.span_at(pos)
        return span[1] if span else 0

    def kinds_in(self, lo: int, hi: int) -> set[str]:
        """Kinds of the opaque spans that overlap ``[lo, hi)``."""
        k = max(0, bisect.bisect_right(self.starts, lo) - 1)
        out: set[str] = set()
        while k < len(self.spans) and self.spans[k][0] < hi:
            if self.spans[k][1] > lo:
                out.add(self.spans[k][2])
            k += 1
        return out

    def enclosing(self, pos: int) -> int:
        """The innermost opening bracket whose pair holds ``pos`` (-1 at top level)."""
        k = bisect.bisect_left(self.opens, pos) - 1
        opener = self.opens[k] if k >= 0 else -1
        while opener >= 0 and self.pairs[opener] < pos:
            opener = self.parent[opener]
        return opener

    def line(self, pos: int) -> int:
        if self._newlines is None:
            self._newlines = textpos.newlines(self.text)
        return textpos.line_of(self._newlines, pos)

    # --- cursor moves -----------------------------------------------------------------

    def skip_space(self, i: int) -> int:
        text = self.text
        while i < self.n:
            if text[i].isspace():
                i += 1
                continue
            span = self.span_at(i) if text[i] in "#/" else None
            if span is None or span[2] != COMMENT:
                break
            i = span[1]
        return i

    def back_space(self, i: int) -> int:
        """The index just past the last code character before ``i`` (whitespace and comments skipped)."""
        text = self.text
        while i > 0:
            if text[i - 1].isspace():
                i -= 1
                continue
            span = self.span_at(i - 1)
            if span is None or span[2] != COMMENT:
                break
            i = span[0]
        return i

    def skip_scalar(self, i: int, stops: str = ",") -> int:
        """The next stop character or closing bracket at this nesting level (not consumed)."""
        text = self.text
        while i < self.n:
            i = self.skip_space(i)
            if i >= self.n:
                break
            c = text[i]
            end = self.masked(i)
            if end:
                i = end
            elif c in stops or c in CLOSERS:
                return i
            elif c in OPENERS:
                i = self.pairs.get(i, self.n - 1) + 1
            else:
                i += 1
        return i

    def args(self, open_idx: int) -> list[tuple[int, int]]:
        """Spans of the top-level arguments of the call whose ``(`` is at ``open_idx``."""
        close = self.pairs.get(open_idx)
        if close is None:
            return []
        out, start = [], open_idx + 1
        while True:
            stop = min(self.skip_scalar(start), close)
            if self.skip_space(start) < stop:
                out.append((start, stop))
            if stop >= close:
                return out
            start = stop + 1

    def array_open(self, i: int) -> int | None:
        """The opening bracket of an array literal that starts at ``i``: its ``[``, or the ``(`` of ``array(``."""
        if i < self.n and self.text[i] == "[":
            return i if i in self.pairs else None
        m = ARRAY.match(self.text, i)
        return m.end() - 1 if m and (m.end() - 1) in self.pairs else None


@functools.lru_cache(maxsize=32)
def lex(text: str, fragment: bool = False) -> Lex:
    """:class:`Lex` of ``text``, the last few kept: the readers, the wrapper surveys, the cross-file passes
    and the fixer's oracle each read the same file, and a Lex is a pure function of its text that nothing
    writes to after construction. (The largest Lex seen, an 850 KB file of string literals, is 10 MB.)"""
    return Lex(text, fragment=fragment)


def mask_spans(text: str) -> list[tuple[int, int]]:
    """Strings, heredocs, comments and inline HTML of a PHP file, for the fixer's token count. Text with no
    open tag is the replacement text of an edit, which is code."""
    return [(a, b) for a, b, _ in lex(text, OPEN_TAG.search(text) is None).spans]


def same_structure(before: str, after: str, edits) -> bool:
    """Both texts read cleanly, and the edits changed nothing about how the rest of the file is read: every
    opaque span and bracket pair that lies outside the edits is found again at its shifted place, and
    anything new sits wholly inside the text an edit wrote. There is no ``php -l`` to ask."""
    a, b = lex(before), lex(after)
    if not (a.balanced and b.balanced) or a.uncertain or b.uncertain:
        return False
    ranges = sorted({(e.start, e.end, len(e.text)) for e in edits})
    placed, shift = [], 0
    for s, e, size in ranges:
        placed.append((s + shift, s + shift + size))
        shift += size - (e - s)

    def inside(lo: int, hi: int) -> bool:
        return any(s <= lo and hi <= e for s, e, _ in ranges)

    def place(p: int) -> int | None:
        moved = 0
        for s, e, size in ranges:
            if p <= s:
                break
            if p < e:
                return None
            moved += size - (e - s)
        return p + moved

    def expect(items):
        """``(lo, hi, tag)`` items of the old text mapped into the new one; None when an edit cuts one."""
        out = set()
        for lo, hi, tag in items:
            if inside(lo, hi):
                continue
            x, y = place(lo), place(hi)
            if x is None or y is None:
                return None
            out.add((x, y, tag))
        return out

    def kept(old, new) -> bool:
        want = expect(old)
        if want is None or not want <= set(new):
            return False
        return all(item in want or any(s <= item[0] and item[1] <= e for s, e in placed) for item in new)

    pairs = lambda lex: [(o, c + 1, "") for o, c in lex.pairs.items()]  # noqa: E731
    return kept(a.spans, b.spans) and kept(pairs(a), pairs(b))
