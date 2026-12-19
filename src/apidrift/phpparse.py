"""Find Stripe calls in PHP and read their array arguments into dotted field paths.

Two call styles are read: static resource classes (``\\Stripe\\PaymentIntent::create([...])``, also through
``use Stripe\\PaymentIntent;``) and ``StripeClient`` services (``$stripe->checkout->sessions->create([...])``,
``$this->owner->stripe()->subscriptions->update($id, [...])``). A static call counts only when its class is
in the ``Stripe`` namespace, because ``Customer::create([...])`` is just as often an Eloquent model. A
service call counts only when the services are properties (``->invoices()->create`` is a relation) and the
thing they hang off is a Stripe client by name, by type, or by ``new StripeClient``.

stripe-php argument order is fixed: one id per ``{placeholder}`` in the path, then the parameters, then
the request options, which are never read as parameters.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import phpdispatch, phpflow, phpinstance, phpvendor
from .jsparse import Fields, Found, Span
from .phpchain import Seg, display, walk_back  # noqa: F401  the chain reader (re-exported)
from .phplex import OPENERS, STRING, Lex, lex
from .phpscope import WRITE, Bindings, Scopes
from .sdkmap import Resolved, without_id

VERB = re.compile(r"(\?->|->|::)\s*([A-Za-z_]\w*)\s*\(")
USE_HEAD = re.compile(r"use(?<![\w$>:\\]use)\s+(?!function\b|const\b)")
USE_STOP = re.compile(r"[;(){}]")
NAMESPACE_DECL = re.compile(r"namespace(?<![\w$>:\\]namespace)\s+([A-Za-z_][\w\\]*)\s*[;{]")
NAMESPACE_OPEN = re.compile(r"(?<![\w$>:\\])namespace(?:\s+[a-z_\x80-\U0010ffff][\w\\\x80-\U0010ffff]*)?\s*\{\Z")
USE_AS = re.compile(r"\s+as\s+", re.I)
USE_REACH = 4000  # an import statement longer than this is not read
CLIENT = re.compile(
    r"(?:\$this\s*->\s*|\$)([A-Za-z_]\w*+)\s*=\s*new\s+(\\?[A-Za-z_][\w\\]*)"  # $stripe = new StripeClient(
    r"|(?<![\w\\])(\\?[A-Za-z_][\w\\]*+)\s+\$([A-Za-z_]\w*)"  # a typed property or parameter: StripeClient $stripe
)
MERGE = re.compile(r"(?:array_merge|array_replace|array_merge_recursive|array_replace_recursive|array_filter)\s*\(")
VARIABLE = re.compile(r"\$([A-Za-z_]\w*)")
PLAIN_KEY = re.compile(r"'([A-Za-z_]\w*)'|\"([A-Za-z_]\w*)\"")
INTEGER = re.compile(r"\d+")
CLIENT_CLASSES = {"Stripe\\StripeClient", "Stripe\\StripeClientInterface", "Stripe\\BaseStripeClient"}


@dataclass(frozen=True)
class Element:
    """One element of an array literal: ``key => value`` or a positional value."""

    start: int
    arrow: int  # index of its top-level ``=>``; -1 for a positional element
    value: int  # first token of the value
    end: int  # end of the last token of the value
    stop: int  # the comma after it, or the array's closing bracket


@dataclass
class Call:
    """One resolved SDK call before its arguments are read: what the fixer walks to find edit sites."""

    line: int
    call: str
    resolved: Resolved
    pos: int  # index of the call's ``(``
    spans: list[tuple[int, int]]
    params: int | None  # which argument holds the request parameters
    start: int = -1  # where the call's chain starts
    saved: tuple[str, int] | None = None  # ``$sub->save()``: (variable, where its tracking starts), see phpinstance
    hidden_by: str = ""  # what may change the parameters after the call site (a dispatch wrapper): never edited
    extra: tuple[str, ...] = ()  # key paths a dispatch wrapper adds to the parameters (phpdispatch)


@dataclass
class Parsed:
    src: Lex
    scopes: Scopes
    bindings: Bindings
    calls: list[Call]
    unresolved: list[tuple[int, str]]
    memo: dict = field(default_factory=dict)  # per-parse caches of the modules that read it (phpinstance)


def extract(text: str, resolve, table=None, rel: str = "") -> tuple[list[Found], list[tuple[int, str]]]:
    """Stripe SDK calls in a PHP source, plus (line, call) pairs that look like Stripe but match no endpoint.
    ``table`` (:mod:`crosstable`): wrappers followed across files, for the file at ``rel``."""
    from . import phpcross
    from .phphelpers import PhpHelpers, Via  # builds on this module

    parsed = parse(text, resolve)
    found, helpers = [], PhpHelpers(parsed)
    for c in parsed.calls:
        fields, via = Fields(), Via(helpers)
        try:
            collect(parsed, c, fields, via)
        except RecursionError:  # arguments nested too deeply to read: the call, with nothing visible
            fields = Fields(complete=False, hidden={""})
        if c.saved is not None and fields.complete and not fields.paths:
            continue  # ``save()`` with nothing assigned sends no request
        found.append(Found(c.line, c.call + via.suffix, c.resolved, fields))
        callers = helpers.callers_of(c)  # calls of a same-file wrapper that forwards its parameter here
        for f in callers:  # what the dispatch wrapper writes or adds reaches them too
            if c.hidden_by:
                f.fields.hide("")
            for path in c.extra:
                phpflow.add_path(f.fields, path)
        found += callers
    return phpcross.extend(parsed, helpers, table, rel, found), parsed.unresolved


def parse(text: str, resolve) -> Parsed:
    src = lex(text)
    scopes = Scopes(src)
    parsed = Parsed(src, scopes, Bindings(src, scopes), [], [])
    uses = _uses(src)
    clients = _clients(src, uses)
    other: dict[int, tuple[int, str]] = {}  # chain start -> a Stripe-looking call that matched no endpoint
    resolved_at: dict[int, Call] = {}
    pending = phpdispatch.calls(src)  # ``wrapper('PaymentIntent', 'create', $p)``, read in text order with the rest
    chains, shown = parsed.memo.setdefault("chains", {}), parsed.memo.setdefault("shown", {})  # a chain is walked once
    for m in VERB.finditer(src.code):
        while pending and pending[0][0] < m.start():
            phpdispatch.add(parsed, pending.pop(0), resolve, resolved_at, other)
        walked = walk_back(src, m.start(), chains)
        if walked is None:
            continue
        start, segs, root = walked
        verb, chain = m.group(2), _names(segs, root, uses)
        static = m.group(1) == "::" and root == "class" and len(segs) == 1
        owner, on_object = None, None
        if root == "var" and segs[0].name != "this" and not any(s.called for s in segs):
            owner = phpinstance.resource(
                parsed, segs[0].name, start, resolved_at, uses, lambda n, v: _static(n, v, resolve),
            )
        if static:
            resolved = phpinstance.account(_static(chain[0], verb, resolve), src, src.args(m.end() - 1), verb, resolve)
        elif owner is not None:  # a Stripe object: only its own methods and collections (phpinstance)
            on_object = phpinstance.instance(owner, [s.name for s in segs[1:]], verb, resolve)
            resolved = on_object[0] if on_object else None
        else:
            resolved = _service(chain, verb, clients, resolve)
            if resolved is None and root == "var" and segs[0].name != "this":
                resolved = next((r for c in _aliased(parsed, segs, start, uses) if (r := _service(c, verb, clients, resolve))), None)
        call = display(src, start, m.end(2), shown)
        if resolved is None:
            if any("stripe" in n.lower() for n in chain[0] + [verb]) or chain[0][0] in clients:
                other[start] = (src.line(start), call)
            continue
        spans = src.args(m.end() - 1)
        ids = resolved.path.count("{")
        if not on_object and (not spans or src.text[spans[0][0] : spans[0][1]].strip().lower() == "null"):
            resolved = without_id(resolve, resolved)  # Balance::retrieve(): the singleton (sdkmap.without_id)
        if on_object:
            params, saved = on_object[1], None
            if params is not None and params >= len(spans):
                params = None
            if verb == "save":
                saved = (segs[0].name, phpinstance.since(parsed, segs[0].name, start))
        else:
            params, saved = _params(src, spans, ids, id_only=static and verb == "retrieve" and ids == 1), None
        resolved_at[start] = Call(src.line(start), call, resolved, m.end() - 1, spans, params, start, saved)
        parsed.calls.append(resolved_at[start])
    for item in pending:
        phpdispatch.add(parsed, item, resolve, resolved_at, other)
    if "?" in uses:
        for c in parsed.calls:
            c.hidden_by = c.hidden_by or f"another import of {uses['?'][0]}"
    # ``$owner->stripe()`` on the way to ``->subscriptions->update(`` is that call's receiver, not another call
    parsed.unresolved = [entry for start, entry in sorted(other.items()) if start not in resolved_at]
    return parsed


# --- call chains ---------------------------------------------------------------------


def _uses(src: Lex) -> dict[str, list[str]]:
    """``use Stripe\\Checkout\\Session;`` / ``use Stripe\\{A, B as C};``: local name -> namespace parts. Names
    are lower case, as PHP compares them. Under "?": the names imported twice for different classes, one of
    them Stripe's (two namespaces in one file); the Stripe one is kept, and no call of the file is edited."""
    out: dict[str, list[str]] = {}
    code = src.code
    for m in USE_HEAD.finditer(src.words):
        block = src.enclosing(m.start())
        if block >= 0 and not NAMESPACE_OPEN.search(src.words, max(0, block - 300), block + 1):
            continue  # a class's ``use SomeTrait;``: PHP imports only at the top level or directly in a namespace
        stop = USE_STOP.search(code, m.end(), m.end() + USE_REACH)
        if stop is None or stop.group(0) not in ";{":
            continue  # a closure's ``use (...)``, or not a statement this reader follows
        items = code[m.end() : stop.start()].split(",")
        if stop.group(0) == "{":  # use Stripe\{Customer, PaymentIntent as PI};
            close = USE_STOP.search(code, stop.end(), stop.end() + USE_REACH)
            if close is None or close.group(0) != "}" or code[src.skip_space(close.end()) : src.skip_space(close.end()) + 1] != ";":
                continue
            items = [items[0].strip() + part.strip() for part in code[stop.end() : close.start()].split(",") if part.strip()] if len(items) == 1 else []
        for item in items:
            name, alias = (USE_AS.split(item.strip(), 1) + [""])[:2]
            parts = [p for p in name.strip().split("\\") if p]
            if parts and all(re.fullmatch(r"\w+", p) for p in parts):
                local = (alias.strip() or parts[-1]).lower()
                if out.get(local, parts) != parts:
                    stripe = [p for p in (out[local], parts) if phpvendor.unprefix(p)[:1] == ["Stripe"]]
                    if len(stripe) == 1:
                        out.setdefault("?", []).append(local)
                        parts = stripe[0]
                out[local] = parts
    spaces = {code[m.start(1) : m.end(1)] for m in NAMESPACE_DECL.finditer(src.words)}
    if spaces:  # under "": the file's namespace, which a name no ``use`` covers is relative to
        out[""] = [p for p in spaces.pop().split("\\") if p] if len(spaces) == 1 else ["?"]
    return out


def _qualify(name: str, uses: dict[str, list[str]]) -> list[str]:
    """Namespace parts of a class name as written, through the file's ``use`` imports; a copy of stripe-php
    vendored under a prefix (``EDD\\Vendor\\Stripe\\...``) reads as ``Stripe\\...`` (:mod:`phpvendor`)."""
    parts = [p for p in name.split("\\") if p]
    if name.startswith("\\") or not parts:
        return phpvendor.unprefix(parts)
    if parts[0].lower() in uses:
        return phpvendor.unprefix(uses[parts[0].lower()] + parts[1:])
    return phpvendor.unprefix(uses.get("", []) + parts)  # ``namespace App; Stripe\X`` is App\Stripe\X


def _clients(src: Lex, uses: dict[str, list[str]]) -> set[str]:
    """Variable and property names that hold a ``StripeClient``: assigned ``new StripeClient(...)`` or typed so."""
    out: set[str] = set()
    for m in CLIENT.finditer(src.code):
        name, cls = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
        if "\\".join(_qualify(cls, uses)) in CLIENT_CLASSES:
            out.add(name)
    return out


Chain = tuple[list[str], list[bool], list[bool]]  # names, which are calls, which calls mention stripe


def _names(segs: list[Seg], root: str, uses: dict[str, list[str]]) -> Chain:
    """Chain names with the class at its root spelled out through ``use`` imports."""
    head = _qualify(segs[0].name, uses) if root in ("class", "new") else [segs[0].name]
    pad = [False] * (len(head) - 1)
    return (
        head + [s.name for s in segs[1:]], pad + [s.called for s in segs], pad + [s.hint for s in segs],
    )


def _aliased(parsed: Parsed, segs: list[Seg], at: int, uses) -> list[Chain]:
    """``$customers = static::stripe()->customers; $customers->create(...)``: the chain with the variable
    replaced by what every binding that reaches it holds, when they all hold the same chain."""
    src = parsed.src
    found: set[tuple[tuple, tuple, tuple]] = set()
    for binding in parsed.bindings.reaching(segs[0].name, at):
        end = src.skip_scalar(binding.value, ";") if binding.value >= 0 else -1
        walked = walk_back(src, end, parsed.memo.setdefault("chains", {})) if end > binding.value >= 0 and binding.literal is None else None
        if walked is None or walked[0] != binding.value:
            return []
        names, called, hints = _names(walked[1], walked[2], uses)
        rest = segs[1:]
        found.add((
            tuple(names + [s.name for s in rest]), tuple(called + [s.called for s in rest]),
            tuple(hints + [s.hint for s in rest]),
        ))
    return [(list(n), list(c), list(h)) for n, c, h in found] if len(found) == 1 else []


def _lookup(names: list[str], verb: str, resolve) -> Resolved | None:
    resolved = resolve(names + [verb])
    if resolved is None and verb.startswith("all") and (len(verb) == 3 or verb[3].isupper()):
        resolved = resolve(names + ["list" + verb[3:]])  # stripe-php calls list ``all``
    return resolved


def _static(names: list[str], verb: str, resolve) -> Resolved | None:
    """``\\Stripe\\Checkout\\Session::create``: the whole class name below ``Stripe`` must be the resource."""
    if len(names) < 2 or names[0] != "Stripe":
        return None
    resolved = _lookup(names, verb, resolve)
    return resolved if resolved is not None and resolved.key.count(".") == len(names) - 1 else None


def _service(chain: Chain, verb: str, clients: set[str], resolve) -> Resolved | None:
    """``<client>->checkout->sessions->create``: services are properties, and they hang off a Stripe client."""
    names, called, hints = chain
    resolved = _lookup(names, verb, resolve)
    if resolved is None:
        return None
    first = len(names) - resolved.key.count(".")
    if first < 1 or any(called[first:]):
        return None
    c = first - 1
    while c > 0 and names[c] in ("v1", "v2") and not called[c]:
        c -= 1
    owner = names[c]
    # evidence: ``new StripeClient`` or a StripeClient type on it, ``app('stripe')``, or a name that says client
    # and nothing else (``$stripe_customer->sources`` is a Customer's collection, not the client's ``sources``)
    is_client = phpinstance.client_name(owner) or hints[c] or (owner in clients and (c == 0 or names[c - 1] == "this"))
    return resolved if is_client else None


# --- arguments -----------------------------------------------------------------------


def _params(src: Lex, spans: list[tuple[int, int]], ids: int, *, id_only: bool = False) -> int | None:
    """Index of the parameters argument: after one id per path placeholder, or an earlier array written
    where an id would go (the legacy ``retrieve(['id' => ..., 'expand' => [...]])``). ``id_only``: the
    static ``Resource::retrieve($id, $opts)`` takes no parameters after the id, only request options."""
    for k in range(min(ids, len(spans))):
        i = src.skip_space(spans[k][0])
        if src.array_open(i) is not None or MERGE.match(src.text, i):
            return k
    return ids if ids < len(spans) and not id_only else None


def elements(src: Lex, opener: int) -> list[Element]:
    """The elements of the array literal whose opening bracket is at ``opener``."""
    text, close, out = src.text, src.pairs[opener], []
    i = opener + 1
    while True:
        i = src.skip_space(i)
        if i >= close:
            return out
        if text[i] == ",":
            i += 1
            continue
        start, arrow, last, j = i, -1, i, i
        while j < close:
            j = src.skip_space(j)
            if j >= close or text[j] == ",":
                break
            end = src.masked(j)
            if end:
                j = end
            elif text[j] in OPENERS:
                j = src.pairs.get(j, close - 1) + 1
            elif arrow < 0 and text.startswith("=>", j):
                arrow = j
                j += 2
                continue
            else:
                j += 1
            last = j
        value = src.skip_space(arrow + 2) if arrow >= 0 else start
        out.append(Element(start, arrow, min(value, j), max(last, min(value, j)), j))
        i = j


def literal_key(src: Lex, el: Element) -> tuple[str, int] | None:
    """(key, end of its string token) when the element's key is one plain string literal."""
    span = src.span_at(el.start)
    if el.arrow < 0 or span is None or span[2] != STRING or span[0] != el.start or src.back_space(el.arrow) != span[1]:
        return None
    m = PLAIN_KEY.fullmatch(src.text, el.start, span[1])
    return ((m.group(1) or m.group(2)), span[1]) if m else None


def read_array(src: Lex, opener: int, path: str, out: Fields) -> None:
    """Field paths of an array literal. ``'k' => v`` is a field of ``path``; a positional array inside it is
    an element of a list (``path[]``). A spread or a key that is not a plain string hides this array only."""
    text = src.text
    prefix = path + "." if path else ""
    for el in elements(src, opener):
        if text.startswith("...", el.start):
            _hide(out, path)
            continue
        key = literal_key(src, el)
        positional = el.arrow < 0 or INTEGER.fullmatch(text, el.start, src.back_space(el.arrow)) is not None
        if key is None and not positional:
            _hide(out, path)  # a constant, a variable, a concatenation: any key could be meant
            continue
        if key is None and not path:
            out.hide("")  # the parameters themselves are a list: not something this reader understands
            continue
        child = prefix + key[0] if key else path + "[]"
        if key:
            out.add(child, Span(el.start, key[1], el.stop, "rocket_quoted"))
        inner = src.array_open(el.value)
        if inner is not None:
            read_array(src, inner, child, out)
            if src.pairs[inner] + 1 != el.end:
                _hide(out, child)  # ``[...] + $more``: the literal is only part of the value


def _hide(out: Fields, path: str) -> None:
    out.hide(path + "." if path else "")
    if path:
        out.hide(path + "[].")


def collect(parsed: Parsed, call: Call, out: Fields, helper=None) -> None:
    """Read the request fields of ``call`` into ``out``."""
    src, text = parsed.src, parsed.src.text
    if call.saved is not None:  # ``$sub->save()``: the properties assigned to the object
        phpinstance.saved_fields(parsed, call.saved[0], call.saved[1], call.start, out)
    if call.hidden_by:
        out.hide("")
    for path in call.extra:
        phpflow.add_path(out, path)
    if call.params is None:
        return
    if any(text.startswith("...", src.skip_space(a)) for a, _ in call.spans[: call.params + 1]):
        out.hide("")  # argument unpacking: which argument is which is not visible
        return
    a, b = call.spans[call.params]
    i = src.skip_space(a)
    opener = src.array_open(i)
    if opener is not None:
        read_array(src, opener, "", out)
        if src.skip_space(src.pairs[opener] + 1) < b:
            out.hide("")
        return
    if MERGE.match(text, i):  # array_merge([...], $options): visible only when every argument is (phpflow)
        phpflow.merge_fields(parsed, i, b, out)
        return
    if helper is not None and helper(i, b, out):
        return  # a same-file helper's array (phphelpers)
    m = VARIABLE.match(text, i)
    if m is None or m.group(1) == "this" or src.skip_space(m.end()) < b:
        out.hide("")
        return
    variable_fields(parsed, m.group(1), i, out)


def variable_fields(parsed: Parsed, name: str, at: int, out: Fields) -> None:
    """Fields of the array literals a variable can hold at the call, plus keys written into it before it."""
    phpflow.variable_fields(parsed, name, at, out)
