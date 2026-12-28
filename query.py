"""A small boolean query language for listings.

Examples::

    ((beds == 1 AND has(den, office, "dining room")) OR beds == 2)
      AND (has in-unit_laundry OR has in-house_laundry) AND has(dishwasher)

    (@one_bed_plus OR @two_bed) AND @laundry AND price <= 3800
    has(in_unit_laundry) XOR has(building_laundry)
    neighborhood in ("Astoria", "Greenpoint") AND NOT has(doorman)

Precedence (high to low): NOT, AND, XOR, OR.  Evaluation is three-valued: a condition can be
True, False or None ("unknown", e.g. a listing whose description has not been downloaded yet).
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import features as F


class QueryError(Exception):
    def __init__(self, message: str, pos: Optional[int] = None, end: Optional[int] = None):
        super().__init__(message)
        self.message = message
        self.pos = pos
        self.end = end

    def to_dict(self) -> dict:
        return {"message": self.message, "pos": self.pos, "end": self.end}


# ------------------------------------------------------------------------- fields

FIELD_DEFS: List[Tuple[str, str, str, List[str]]] = [
    ("beds", "num", "Bedrooms (studio = 0)", ["bed", "beds", "bedroom", "bedrooms", "br", "bd", "bdr", "bdrm", "bdrms", "num_beds"]),
    ("baths", "num", "Bathrooms", ["bath", "baths", "bathroom", "bathrooms", "ba", "num_baths"]),
    ("price", "num", "Monthly rent in $", ["price", "rent", "cost", "monthly_rent"]),
    ("sqft", "num", "Square feet (when listed)", ["sqft", "sq_ft", "size", "square_feet", "footage"]),
    ("commute", "num", "Door-to-door minutes by public transit to your commute address",
     ["commute", "commute_time", "commute_mins", "commute_minutes", "transit", "transit_time", "travel_time"]),
    ("photos", "num", "Number of photos", ["photos", "photo", "photo_count", "num_photos", "pictures", "pics", "images"]),
    ("floorplans", "num", "Number of floor plan images", ["floorplans", "floor_plans", "floorplan_count", "layouts", "num_floorplans"]),
    ("days", "num", "Days since listed (or first seen)", ["days", "days_listed", "days_on_market", "dom", "age", "age_days"]),
    ("borough", "str", "Brooklyn or Queens", ["borough", "boro"]),
    ("neighborhood", "str", "Neighborhood name", ["neighborhood", "neighbourhood", "hood", "nabe", "area"]),
    ("source", "str", "Site of the listing shown: streeteasy, zillow or redfin", ["source", "site"]),
    ("sites", "str", "All sites the apartment is listed on", ["sites", "sources", "listed_on"]),
    ("address", "str", "Street address", ["address", "street", "addr"]),
    ("zip", "str", "ZIP code", ["zip", "zipcode", "zip_code", "postal", "postal_code"]),
    ("unit", "str", "Unit / apartment number", ["unit", "apt"]),
    ("description", "str", "Full listing text (use ~ for 'contains')", ["description", "desc", "text"]),
    ("no_fee", "bool", "No broker fee", ["no_fee", "nofee", "no_broker_fee"]),
    ("has_floorplan", "bool", "Has at least one floor plan image", ["has_floorplan", "has_floor_plan", "floorplan", "floor_plan", "layout"]),
    ("favorite", "bool", "You starred it", ["favorite", "favourite", "fav", "starred", "saved"]),
    ("new", "bool", "First seen in the last 48 hours", ["new", "is_new"]),
    ("details_loaded", "bool", "Full description has been downloaded", ["details_loaded", "details"]),
]
FIELDS: Dict[str, Tuple[str, str]] = {}
for _canon, _typ, _desc, _aliases in FIELD_DEFS:
    for _a in _aliases:
        FIELDS[_a] = (_canon, _typ)

HAS_FUNCS = {
    "has": ("any", False), "has_any": ("any", False), "hasany": ("any", False), "any": ("any", False),
    "has_all": ("all", False), "hasall": ("all", False), "all": ("all", False),
    "lacks": ("none", False), "has_none": ("none", False), "hasnone": ("none", False), "none": ("none", False),
    "mentions": ("any", True), "mentions_any": ("any", True), "mentions_all": ("all", True),
}
KEYWORDS = {"and", "or", "xor", "not", "in", "between", "true", "false"}

# ------------------------------------------------------------------------- tokens

_TOKEN_RE = re.compile(
    r"""
     (?P<ws>[\s\#]+)
    |(?P<str>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|“[^”]*”|‘[^’]*’)
    |(?P<op>&&|\|\||!=|<>|==|>=|<=|=>|=<|[(),&|^!=<>~])
    |(?P<num>\$?\s?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s?[kK])?(?![\w]))
    |(?P<ref>@[^\W\d][\w\-]*)
    |(?P<word>[^\W\d][\w\-/'’.]*|\d+[^\W\d_][\w\-/'’.]*)
    """,
    re.X,
)


@dataclass
class Tok:
    kind: str
    value: Any
    pos: int
    end: int
    raw: str


def tokenize(text: str) -> List[Tok]:
    toks: List[Tok] = []
    i = 0
    while i < len(text):
        m = _TOKEN_RE.match(text, i)
        if not m:
            raise QueryError(f"Unexpected character {text[i]!r}", i, i + 1)
        kind = m.lastgroup
        raw = m.group(0)
        if kind == "str":
            body = raw[1:-1]
            if raw[0] in "\"'":
                body = re.sub(r"\\(.)", r"\1", body)
            toks.append(Tok("STR", body, m.start(), m.end(), raw))
        elif kind == "op":
            toks.append(Tok("OP", raw, m.start(), m.end(), raw))
        elif kind == "num":
            s = raw.replace("$", "").replace(",", "").replace(" ", "")
            mult = 1
            if s[-1:] in "kK":
                mult, s = 1000, s[:-1]
            val = float(s) * mult
            toks.append(Tok("NUM", int(val) if val == int(val) else val, m.start(), m.end(), raw))
        elif kind == "ref":
            toks.append(Tok("REF", raw[1:], m.start(), m.end(), raw))
        elif kind == "word":
            word = raw.rstrip(".") if not re.fullmatch(r"[A-Za-z]{1,3}\.", raw) else raw
            toks.append(Tok("WORD", word, m.start(), m.start() + len(word), word))
            if len(word) < len(raw):
                i = m.start() + len(word)
                continue
        i = m.end()
    toks.append(Tok("EOF", None, len(text), len(text), ""))
    return toks


# ------------------------------------------------------------------------- AST


@dataclass
class Node:
    text: str = ""
    origin: str = ""  # name of the saved filter this node came from ("" = main query)


@dataclass
class Const(Node):
    value: bool = True


@dataclass
class And(Node):
    items: List[Node] = field(default_factory=list)


@dataclass
class Or(Node):
    items: List[Node] = field(default_factory=list)


@dataclass
class Xor(Node):
    items: List[Node] = field(default_factory=list)


@dataclass
class Not(Node):
    item: Optional[Node] = None


@dataclass
class Ref(Node):
    name: str = ""
    item: Optional[Node] = None


@dataclass
class Term:
    raw: str
    feature: Optional[F.Feature]
    phrase: Any
    label: str

    def find(self, description: str, amenities: Sequence[str], tags: Sequence[str], title: str = ""):
        if self.feature is not None:
            return F.find_feature(self.feature, description, amenities, tags, title)
        return F.find_phrase(self.phrase, self.label, description, amenities, title)


@dataclass
class Has(Node):
    terms: List[Term] = field(default_factory=list)
    mode: str = "any"  # any | all | none


@dataclass
class Cmp(Node):
    field: str = ""
    ftype: str = "num"
    op: str = "=="
    value: Any = None


@dataclass
class BoolField(Node):
    field: str = ""


def make_term(raw: str, text_only: bool = False) -> Term:
    raw = raw.strip()
    feat = None if text_only else F.lookup(raw)
    return Term(raw=raw, feature=feat, phrase=None if feat else F.phrase_regex(raw), label=feat.label if feat else raw)


# ------------------------------------------------------------------------- parser

_CMP_OPS = {"==": "==", "=": "==", "!=": "!=", "<>": "!=", "<": "<", "<=": "<=", "=<": "<=", ">": ">", ">=": ">=", "=>": ">=", "~": "~"}


class _Parser:
    def __init__(self, text: str, filters: Dict[str, str], stack: Tuple[str, ...] = (), origin: str = ""):
        self.text = text
        self.filters = {k.lower(): (k, v) for k, v in (filters or {}).items()}
        self.stack = stack
        self.origin = origin
        self.toks = tokenize(text)
        self.i = 0

    # helpers
    def peek(self, k: int = 0) -> Tok:
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self) -> Tok:
        t = self.toks[self.i]
        self.i = min(self.i + 1, len(self.toks) - 1)
        return t

    def is_kw(self, t: Tok, *words: str) -> bool:
        return t.kind == "WORD" and t.value.lower() in words

    def is_op(self, t: Tok, *ops: str) -> bool:
        return t.kind == "OP" and t.value in ops

    def error(self, msg: str, t: Optional[Tok] = None) -> QueryError:
        t = t or self.peek()
        return QueryError(msg, t.pos, max(t.end, t.pos + 1))

    def span(self, start_tok: Tok, end_tok: Tok) -> str:
        return self.text[start_tok.pos:end_tok.end].strip()

    def node(self, cls, start_tok: Tok, **kw):
        end_tok = self.toks[max(self.i - 1, 0)]
        return cls(text=self.span(start_tok, end_tok), origin=self.origin, **kw)

    # grammar
    def parse(self) -> Node:
        if self.peek().kind == "EOF":
            return Const(text="(everything)", origin=self.origin, value=True)
        n = self.parse_or()
        t = self.peek()
        if t.kind != "EOF":
            if self.is_op(t, ")"):
                raise self.error("Unmatched ')'", t)
            raise self.error(f"Unexpected {t.raw!r}. Did you forget AND / OR / XOR?", t)
        return n

    def _starts_primary(self, t: Tok) -> bool:
        if t.kind in ("STR", "REF"):
            return True
        if t.kind == "OP" and t.value in ("(", "!"):
            return True
        if t.kind == "WORD" and t.value.lower() not in ("and", "or", "xor", "in", "between"):
            return True
        return False

    def _binary(self, cls, sub, words: Tuple[str, ...], ops: Tuple[str, ...]):
        start = self.peek()
        items = [sub()]
        while self.is_kw(self.peek(), *words) or self.is_op(self.peek(), *ops):
            op = self.next()
            if self.peek().kind == "EOF":
                raise self.error(f"Expected a condition after {op.raw!r}", op)
            items.append(sub())
        return items[0] if len(items) == 1 else self.node(cls, start, items=items)

    def parse_or(self) -> Node:
        return self._binary(Or, self.parse_xor, ("or",), ("||", "|"))

    def parse_xor(self) -> Node:
        return self._binary(Xor, self.parse_and, ("xor",), ("^",))

    def parse_and(self) -> Node:
        start = self.peek()
        items = [self.parse_not()]
        while True:
            t = self.peek()
            if self.is_kw(t, "and") or self.is_op(t, "&&", "&"):
                self.next()
                if self.peek().kind == "EOF":
                    raise self.error(f"Expected a condition after {t.raw!r}", t)
                items.append(self.parse_not())
            elif self._starts_primary(t):
                raise self.error(f"Missing AND / OR / XOR before {t.raw!r}", t)
            else:
                break
        return items[0] if len(items) == 1 else self.node(And, start, items=items)

    def parse_not(self) -> Node:
        t = self.peek()
        if self.is_kw(t, "not") or self.is_op(t, "!"):
            self.next()
            if self.peek().kind == "EOF":
                raise self.error("Expected a condition after NOT", t)
            inner = self.parse_not()
            return self.node(Not, t, item=inner)
        return self.parse_primary()

    def parse_primary(self) -> Node:
        t = self.peek()
        if self.is_op(t, "("):
            self.next()
            if self.is_op(self.peek(), ")"):
                raise self.error("Empty parentheses", self.peek())
            inner = self.parse_or()
            if not self.is_op(self.peek(), ")"):
                raise self.error("Missing ')'", self.peek() if self.peek().kind != "EOF" else t)
            self.next()
            return inner
        if t.kind == "REF":
            self.next()
            return self.resolve_ref(t)
        if t.kind == "STR":
            self.next()
            return self.node(Has, t, terms=[make_term(t.value)], mode="any")
        if t.kind == "NUM":
            raise self.error(f"Unexpected number {t.raw!r}. Compare a field, e.g. beds == {t.raw}", t)
        if t.kind == "EOF":
            raise self.error("Expected a condition", t)
        if t.kind == "OP":
            raise self.error(f"Unexpected {t.raw!r}", t)
        word = t.value.lower()
        if word in ("true", "false"):
            self.next()
            return self.node(Const, t, value=(word == "true"))
        if word in HAS_FUNCS:
            return self.parse_has()
        key = F.norm_name(word)
        nxt = self.peek(1)
        is_cmp_next = (nxt.kind == "OP" and nxt.value in _CMP_OPS) or self.is_kw(nxt, "in", "between", "not")
        if key in FIELDS and is_cmp_next:
            return self.parse_cmp()
        if key in FIELDS and FIELDS[key][1] == "bool":
            self.next()
            return self.node(BoolField, t, field=FIELDS[key][0])
        if key in FIELDS:
            raise self.error(f"'{t.value}' needs a comparison, e.g. {t.value} == 2", nxt if nxt.kind != "EOF" else t)
        feat = F.lookup(word)
        if feat is not None:
            self.next()
            return self.node(Has, t, terms=[make_term(t.value)], mode="any")
        if word in KEYWORDS:
            raise self.error(f"Unexpected {t.value.upper()}", t)
        known = list(FIELDS.keys()) + [f.name for f in F.FEATURES] + list(HAS_FUNCS.keys())
        close = difflib.get_close_matches(key, known, n=2, cutoff=0.75)
        hint = f" Did you mean {' or '.join(close)}?" if close else ""
        raise self.error(f"Unknown word '{t.value}'.{hint} To search the listing text use has(\"{t.value}\").", t)

    def parse_has(self) -> Node:
        start = self.next()
        mode, text_only = HAS_FUNCS[start.value.lower()]
        terms: List[Term] = []
        if self.is_op(self.peek(), "("):
            self.next()
            while True:
                parts: List[Tok] = []
                while True:
                    t = self.peek()
                    if t.kind == "EOF":
                        raise self.error("Missing ')' after has(...)", start)
                    if self.is_op(t, ",", ")"):
                        break
                    if t.kind in ("WORD", "NUM", "STR"):
                        parts.append(self.next())
                    elif self.is_op(t, "&"):  # e.g. washer & dryer
                        parts.append(self.next())
                    else:
                        raise self.error(f"Unexpected {t.raw!r} inside {start.value}(...)", t)
                if not parts:
                    raise self.error(f"Empty keyword in {start.value}(...)", self.peek())
                if len(parts) == 1 and parts[0].kind == "STR":
                    raw = parts[0].value
                else:
                    raw = self.text[parts[0].pos:parts[-1].end]
                    raw = raw.strip("\"'“”‘’")
                terms.append(make_term(raw, text_only))
                sep = self.next()
                if sep.value == ")":
                    break
        else:
            t = self.peek()
            if t.kind in ("WORD", "STR") and not (t.kind == "WORD" and t.value.lower() in KEYWORDS):
                self.next()
                terms.append(make_term(t.value, text_only))
            else:
                raise self.error(f"{start.value} needs a keyword, e.g. {start.value}(den, office) or {start.value} dishwasher", t)
        return self.node(Has, start, terms=terms, mode=mode)

    def _value(self, ftype: str, canon: str) -> Any:
        t = self.next()
        if t.kind == "NUM":
            return str(t.raw).strip() if ftype == "str" else t.value
        if t.kind in ("STR", "WORD"):
            v = t.value
            lv = v.lower()
            if ftype == "num":
                if canon == "beds" and lv in ("studio", "studios"):
                    return 0
                raise QueryError(f"{canon} needs a number, got '{v}'", t.pos, t.end)
            if ftype == "bool":
                if lv in ("true", "yes", "1"):
                    return True
                if lv in ("false", "no", "0"):
                    return False
                raise QueryError(f"{canon} is true or false, got '{v}'", t.pos, t.end)
            return v
        raise QueryError("Expected a value", t.pos, max(t.end, t.pos + 1))

    def parse_cmp(self) -> Node:
        ft = self.next()
        canon, ftype = FIELDS[F.norm_name(ft.value)]
        t = self.next()
        negate = False
        if self.is_kw(t, "not"):
            negate = True
            t = self.next()
            if not self.is_kw(t, "in"):
                raise QueryError("Expected IN after NOT", t.pos, t.end)
        if self.is_kw(t, "in"):
            if not self.is_op(self.peek(), "("):
                raise self.error("Expected '(' after IN, e.g. beds in (1, 2)")
            self.next()
            vals = [self._value(ftype, canon)]
            while self.is_op(self.peek(), ","):
                self.next()
                vals.append(self._value(ftype, canon))
            if not self.is_op(self.peek(), ")"):
                raise self.error("Missing ')' after IN list")
            self.next()
            n = self.node(Cmp, ft, field=canon, ftype=ftype, op="in", value=vals)
            return self.node(Not, ft, item=n) if negate else n
        if self.is_kw(t, "between"):
            if ftype != "num":
                raise QueryError(f"BETWEEN only works with numbers, not {canon}", t.pos, t.end)
            lo = self._value(ftype, canon)
            if not self.is_kw(self.peek(), "and"):
                raise self.error("Expected AND in BETWEEN, e.g. price between 2500 and 3500")
            self.next()
            hi = self._value(ftype, canon)
            return self.node(Cmp, ft, field=canon, ftype=ftype, op="between", value=(min(lo, hi), max(lo, hi)))
        op = _CMP_OPS.get(t.value) if t.kind == "OP" else None
        if op is None:
            raise QueryError(f"Expected a comparison after {ft.value}", t.pos, max(t.end, t.pos + 1))
        if ftype == "str" and op in ("<", "<=", ">", ">="):
            raise QueryError(f"{canon} is text; use ==, != or ~ (contains)", t.pos, t.end)
        if ftype == "bool" and op not in ("==", "!="):
            raise QueryError(f"{canon} is true/false; use == or !=", t.pos, t.end)
        if self.peek().kind == "EOF":
            raise self.error("Expected a value")
        val = self._value(ftype, canon)
        return self.node(Cmp, ft, field=canon, ftype=ftype, op=op, value=val)

    def resolve_ref(self, t: Tok) -> Node:
        name = t.value.lower()
        if name not in self.filters:
            names = ", ".join("@" + k for _, (k, _) in sorted(self.filters.items())) or "none yet"
            raise QueryError(f"No saved filter named @{t.value} (saved filters: {names})", t.pos, t.end)
        if name in self.stack:
            raise QueryError(f"@{t.value} refers to itself", t.pos, t.end)
        real, expr = self.filters[name]
        try:
            expr, _ = _autoclose(expr)
            sub = _Parser(expr, {k: v for k, v in self.filters.values()}, self.stack + (name,), origin=real).parse()
        except QueryError as e:
            raise QueryError(f"In saved filter @{real}: {e.message}", t.pos, t.end)
        return Ref(text="@" + real, origin=self.origin, name=real, item=sub)


# ------------------------------------------------------------------------- evaluation


def _cmp_interval(iv: Tuple[float, float], op: str, v: Any) -> Optional[bool]:
    lo, hi = iv
    if op == "==":
        if lo == hi == v:
            return True
        return False if (v < lo or v > hi) else None
    if op == "!=":
        r = _cmp_interval(iv, "==", v)
        return None if r is None else not r
    if op == "<":
        return True if hi < v else (False if lo >= v else None)
    if op == "<=":
        return True if hi <= v else (False if lo > v else None)
    if op == ">":
        return True if lo > v else (False if hi <= v else None)
    if op == ">=":
        return True if lo >= v else (False if hi < v else None)
    if op == "between":
        a, b = v
        if lo >= a and hi <= b:
            return True
        return False if (hi < a or lo > b) else None
    if op == "in":
        if lo == hi:
            return lo in v
        inside = [x for x in v if lo <= x <= hi]
        if not inside:
            return False
        if float(lo).is_integer() and float(hi).is_integer() and hi - lo <= 20:
            if all(x in v for x in range(int(lo), int(hi) + 1)):
                return True
        return None
    return None


def _cmp_str(s: Optional[str], op: str, v: Any) -> Optional[bool]:
    if s is None:
        return None
    a = s.lower().strip()
    if op == "in":
        return any(a == str(x).lower().strip() for x in v)
    if op == "~":
        return str(v).lower().strip() in a
    if op == "==":
        return a == str(v).lower().strip()
    if op == "!=":
        return a != str(v).lower().strip()
    return None


class Query:
    def __init__(self, text: str, root: Node, warnings: Optional[List[str]] = None):
        self.text = text
        self.root = root
        self.warnings = warnings or []

    @property
    def is_empty(self) -> bool:
        return isinstance(self.root, Const) and self.root.value is True

    def evaluate(self, subject) -> Optional[bool]:
        return _eval(self.root, subject, None)

    def explain(self, subject) -> List[dict]:
        trace: List[dict] = []
        _eval(self.root, subject, trace)
        return trace

    def terms(self) -> List[Term]:
        out: List[Term] = []
        _collect_terms(self.root, out)
        return out

    def fields(self) -> set:
        """Names of the fields the query compares, e.g. {'beds', 'commute'} (saved filters included)."""
        out: set = set()
        stack: List[Node] = [self.root]
        while stack:
            n = stack.pop()
            if isinstance(n, (And, Or, Xor)):
                stack.extend(n.items)
            elif isinstance(n, (Not, Ref)):
                stack.append(n.item)
            elif isinstance(n, (Cmp, BoolField)):
                out.add(n.field)
        return out


def _collect_terms(n: Optional[Node], out: List[Term]) -> None:
    if n is None:
        return
    if isinstance(n, Has):
        if n.mode != "none":
            out.extend(n.terms)
    elif isinstance(n, (And, Or, Xor)):
        for c in n.items:
            _collect_terms(c, out)
    elif isinstance(n, (Not, Ref)):
        if isinstance(n, Ref) or not isinstance(n.item, Has):
            _collect_terms(n.item, out)


def _record(trace, node: Node, value: Optional[bool], evidence=None) -> None:
    if trace is not None:
        trace.append({
            "text": node.text, "origin": node.origin, "value": value,
            "evidence": [e.to_dict() for e in (evidence or [])][:4],
        })


def _eval(n: Node, s, trace) -> Optional[bool]:
    full = trace is not None
    if isinstance(n, Const):
        return n.value
    if isinstance(n, And):
        res: Optional[bool] = True
        for c in n.items:
            v = _eval(c, s, trace)
            if v is False:
                res = False
                if not full:
                    return False
            elif v is None and res is not False:
                res = None
        return res
    if isinstance(n, Or):
        res = False
        for c in n.items:
            v = _eval(c, s, trace)
            if v is True:
                res = True
                if not full:
                    return True
            elif v is None and res is not True:
                res = None
        return res
    if isinstance(n, Xor):
        acc = False
        unknown = False
        for c in n.items:
            v = _eval(c, s, trace)
            if v is None:
                unknown = True
            else:
                acc = acc != v
        return None if unknown else acc
    if isinstance(n, Not):
        v = _eval(n.item, s, trace)
        return None if v is None else not v
    if isinstance(n, Ref):
        return _eval(n.item, s, trace)
    if isinstance(n, Has):
        results = []
        evidence = []
        for term in n.terms:
            v, ev = s.has_term(term)
            results.append(v)
            evidence.extend(ev)
        if n.mode == "any":
            val = True if any(r is True for r in results) else (None if any(r is None for r in results) else False)
        elif n.mode == "all":
            val = False if any(r is False for r in results) else (None if any(r is None for r in results) else True)
        else:  # none
            val = False if any(r is True for r in results) else (None if any(r is None for r in results) else True)
        _record(trace, n, val, evidence)
        return val
    if isinstance(n, Cmp):
        if n.ftype == "num":
            iv = s.num(n.field)
            val = None if iv is None else _cmp_interval(iv, n.op, n.value)
        elif n.ftype == "str":
            val = _cmp_str(s.text_field(n.field), n.op, n.value)
        else:
            b = s.boolean(n.field)
            if b is None:
                val = None
            elif n.op == "in":
                val = b in n.value
            else:
                val = (b == n.value) if n.op == "==" else (b != n.value)
        _record(trace, n, val)
        return val
    if isinstance(n, BoolField):
        val = s.boolean(n.field)
        _record(trace, n, val)
        return val
    raise TypeError(f"unknown node {n!r}")


_CACHE: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], Query] = {}


def _autoclose(text: str) -> Tuple[str, int]:
    """Append ')' for parentheses left open at the end of the text (a common typo)."""
    depth = 0
    for t in tokenize(text):
        if t.kind == "OP" and t.value == "(":
            depth += 1
        elif t.kind == "OP" and t.value == ")":
            depth -= 1
            if depth < 0:
                return text, 0  # unmatched ')' is reported by the parser
    return (text.rstrip() + ")" * depth, depth) if depth > 0 else (text, 0)


def compile_query(text: str, filters: Optional[Dict[str, str]] = None) -> Query:
    key = (text or "", tuple(sorted((filters or {}).items())))
    q = _CACHE.get(key)
    if q is None:
        fixed, added = _autoclose(text or "")
        warnings = [f"Added {added} missing ')' at the end of the query."] if added else []
        root = _Parser(fixed, filters or {}).parse()
        q = Query(text or "", root, warnings)
        if len(_CACHE) > 200:
            _CACHE.clear()
        _CACHE[key] = q
    return q


def validate_filter_name(name: str) -> Optional[str]:
    if not re.fullmatch(r"[^\W\d][\w\-]{0,40}", name or ""):
        return "Filter names must start with a letter and use only letters, numbers, - and _"
    if name.lower() in KEYWORDS or name.lower() in HAS_FUNCS:
        return f"'{name}' is a reserved word"
    return None


def help_info() -> dict:
    return {
        "fields": [{"name": c, "type": t, "description": d, "aliases": [a for a in al if a != c]} for c, t, d, al in FIELD_DEFS],
        "features": F.catalog(),
        "functions": sorted(HAS_FUNCS.keys()),
    }
