"""What a PHP value may hold, for the migrations that rewrite values (``rename_first``, ``wrap_type``).

A variable or property is rewritten without knowing what it holds, which is right for a value of the old shape
and wrong for one that already has the new shape, or one the old field never took. These checks follow the
value as far as the code shows it, and say no wherever it shows such a value.
"""

from __future__ import annotations

import re

from . import phpparse
from .phpscope import OPAQUE, VAR, WRITE

BARE_VARIABLE = re.compile(r"\$([A-Za-z_]\w*)")
CAST = re.compile(r"\(\s*(string|binary|int|integer|float|double|bool|boolean|array|object)\s*\)", re.I)
BAD_TYPES = {  # parameter types that cannot hold the value the old field took
    "wrap_type": re.compile(r"\b(?:array|iterable|int|float|bool)\b", re.I),
    "rename_first": re.compile(r"\b(?:string|int|float|bool)\b", re.I),
}
BAD_HEAD = re.compile(r"-?\.?\d|(?:null|true|false|new)\b", re.I)
PROPERTY = re.compile(r"\$[A-Za-z_]\w*(?:\??->[A-Za-z_]\w*)*?\??->([A-Za-z_]\w*)")
ASSIGNED = re.compile(r"\$[A-Za-z_]\w*\s*=(?![=>])")
MODIFIER = re.compile(r"\b(?:public|protected|private|var|readonly|static)\b", re.I)
RETURNS = re.compile(r"(?<![\w$>:\\])return\b")
MAX_FOLLOWED = 25  # values followed from one to the next (``$a = $b``, nested ternaries): past it, refused


class ValueChecks:
    """The part of :class:`phpfix.Locator` that judges values."""

    def _bad_binding(self, value: str, at: int, action: str, depth: int = 0) -> bool:
        """The variable or property ``value`` may hold something the action must not rewrite blindly
        (:meth:`_bad_value`), as far as the code shows: in an assignment that can be in force at ``at``, a
        default or type in the parameter list, or the variable a closure imports; or it is filled in some way
        other than a plain assignment (``foreach ... as``, ``global``, ``$v['type'] = ...``) or read by a key.
        One nothing is known about is let through: the new shape is what the documentation gives for any old
        value."""
        if depth > MAX_FOLLOWED:
            return True
        m = BARE_VARIABLE.fullmatch(value)
        if m is None:
            return self._bad_property(value, action, depth)
        name, b, scopes = m.group(1), self.bindings, self.parsed.scopes
        for start, end, names in scopes.arrows:
            if start < at < end and name in names:
                return self._bad_parameter(name, self.src.code.index("(", start), action, depth) or any(
                    u.key is not None for u in b.uses.get(name, ()) if start < u.pos < end
                )
        near = lambda pos: pos < at or b._same_loop(pos, at)  # noqa: E731
        body = scopes.innermost(at)
        bound, first = b.reaching(name, at), -1
        if bound and all(x.value >= 0 for x in bound):
            first = min(x.pos for x in bound)
        else:  # which one is in force cannot be told: every assignment that may have run
            bound = [x for x in b.scoped_binds(name, body) if near(x.pos)]
        if any(u.key is not None or (u.pos > first and near(u.pos) and u.kind in (WRITE, OPAQUE)) for u in b.scoped_uses(name, body)):
            return True
        if any(self._bad_value(x.value, self._value_end(x.value), action, depth + 1) for x in bound):
            return True
        if first >= 0 or body is None or name not in body[2]:
            return False
        src = self.src
        header = max((h for h in scopes.headers if h < body[0] and src.enclosing(h) == src.enclosing(body[0])), default=None)
        if header is not None and any(x == name for x in VAR.findall(src.code, header, src.pairs[header])):
            return self._bad_parameter(name, header, action, depth)
        return self._bad_binding(value, body[0], action, depth + 1)  # imported by ``use``: what it holds where the closure is made

    def _bad_parameter(self, name: str, header: int, action: str, depth: int) -> bool:
        """The type or default of ``name`` in the parameter list at ``header`` shows a value the old field never took."""
        for a, b in self.src.args(header):
            m = re.compile(rf"([^$]*)\${re.escape(name)}(?!\w)\s*(=)?").match(self.src.code, a, b)
            if m:
                return BAD_TYPES[action].search(m.group(1)) is not None or (
                    m.group(2) is not None and self._bad_value(m.end(), b, action, depth + 1)
                )
        return False

    def _bad_property(self, value: str, action: str, depth: int) -> bool:
        """``$this->a`` / ``$plan->a``: judged by every assignment to a property of that name in the file, and
        for ``$this->a`` by its declaration."""
        m, src = PROPERTY.fullmatch(value), self.src
        if m is None:
            return False
        name = re.escape(m.group(1))
        for w in re.finditer(rf"->\s*{name}(?!\w)\s*(?:(=)(?![=>])|(\[))", src.code):
            if w.group(1) is None:
                if src.skip_space(w.end()) < src.n and self.text[src.skip_space(w.end())] in "'\"":
                    return True  # ``->a['type']``: read or written by a key
            elif self._bad_value(w.end(), self._value_end(w.end()), action, depth + 1):
                return True
        if value.count("->") > 1 or not value.startswith("$this"):
            return False
        for d in re.finditer(rf"\${name}(?!\w)\s*(=(?![=>]))?", src.code):
            start = max(src.code.rfind(c, 0, d.start()) for c in ";{}(,") + 1
            before = src.code[start : d.start()]
            if MODIFIER.search(before) and (
                BAD_TYPES[action].search(before)
                or (d.group(1) and self._bad_value(d.end(), src.skip_scalar(d.end(), ";,"), action, depth + 1))
            ):
                return True
        return False

    def _value_end(self, start: int) -> int:
        end = self.src.skip_scalar(start, ";,")
        stop = self.src.code.find(";", start, end)  # ``$a = 5 ?>``
        return end if stop < 0 else stop

    def _bad_value(self, start: int, end: int, action: str, depth: int = 0) -> bool:
        """The expression can be a number or keyword, a keyed array, and for rename_first a string or an empty array."""
        if depth > MAX_FOLLOWED:
            return True
        src, text = self.src, self.text
        start, end = src.skip_space(start), src.back_space(end)
        while text[start : start + 1] == "(" and src.pairs.get(start) == end - 1:
            start, end = src.skip_space(start + 1), src.back_space(end - 1)
        cast = CAST.match(text, start, end)
        if cast:
            return action == "rename_first" or cast.group(1).lower() not in ("string", "binary")
        opener = src.array_open(start)
        if opener is not None:
            els = phpparse.elements(src, opener)
            return action != "rename_first" or not els or els[0].arrow >= 0 or text.startswith("...", els[0].start)
        if BAD_HEAD.match(text, start) or (action == "rename_first" and text[start : start + 1] in ("'", '"', "`", "<")):
            return True
        chained = ASSIGNED.match(src.code, start, end)
        if chained:  # ``$a = $b = ...``
            return self._bad_value(chained.end(), end, action, depth + 1)
        leaves = self._leaves(start, end)
        if leaves is None:
            return True
        if len(leaves) > 1:
            return any(self._bad_value(a, b, action, depth + 1) for a, b in leaves)
        one = text[start:end]
        if BARE_VARIABLE.fullmatch(one) or PROPERTY.fullmatch(one):
            return self._bad_binding(one, start, action, depth + 1)
        if "=>" in src.code[start:end]:
            return True  # a keyed array or a ``match`` somewhere in it: ``array_filter(['type' => $t])``
        return self._bad_result(start, end, action, depth)

    def _bad_result(self, start: int, end: int, action: str, depth: int) -> bool:
        """A call of a function or method of this file, by its declared type and what it returns."""
        from . import fixhelpers

        helpers, _ = fixhelpers._php_reads(self)
        d = helpers.callee(start, end)
        if d is None:
            return False
        src = self.src
        close = max((src.pairs[h] for h in self.parsed.scopes.headers if h < d.open and src.pairs[h] < d.open), default=d.open)
        if BAD_TYPES[action].search(src.code, close, d.open):
            return True
        return any(
            self._bad_value(m.end(), self._value_end(m.end()), action, depth + 1)
            for m in RETURNS.finditer(src.words, d.open, d.close) if helpers.enclosing(m.start()) == d
        )
