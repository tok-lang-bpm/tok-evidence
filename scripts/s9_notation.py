"""S9: tok as a notational system (PROTOCOL-S9.md).

Measures, on the frozen files of S1 and with the released program tok 1.0.4, the properties of the
notation that the theory of notation in knowledge organization names: synonymy (Q1), unambiguity
across two implementations (Q2), the planes of the characters of a model (Q3), the layout outside
the scheme (Q4), hospitality in array and in chain (Q5), mnemonics of the vocabulary (Q6) and
decision tables as classification (Q7). Writes results/S9/tables/*.csv, results/S9/s9-summary.json
and results/S9/SUMMARY.md.

    .venv/Scripts/python scripts/s9_notation.py            # all questions
    .venv/Scripts/python scripts/s9_notation.py --q 1 3    # some questions
    .venv/Scripts/python scripts/s9_notation.py --limit 20 # a test of the harness on 20 models per corpus
"""

import argparse
import difflib
import hashlib
import itertools
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
from lxml import etree

from common import RESULTS, ROOT, read_jsonl, write_json

TOK = ROOT / "tools" / "bin" / "tok-1.0.4-windows-x86_64" / "tok.exe"
TOK_SRC = ROOT.parent / "tok"
REF_SRC = TOK_SRC / "python" / "src"
RUST_SRC = TOK_SRC / "rust" / "tok-core" / "src"
SPEC = TOK_SRC / "docs" / "spec.md"
VAR = RESULTS / "S1" / "variants"
OUT = RESULTS / "S9"
TABLES = OUT / "tables"
WORK = RESULTS / "scratch" / "S9"
SEED = 20261109
WORKERS = 8

os.environ["TOK_ENGINE"] = "python"
sys.path.insert(0, str(REF_SRC))
import tok.api as ref  # noqa: E402  (the Python reference implementation, in process)
from tok import lexer as L  # noqa: E402

BPMNDI = "http://www.omg.org/spec/BPMN/20100524/DI"
DMNDI = "https://www.omg.org/spec/DMN/20191111/DMNDI/"
DC = "http://www.omg.org/spec/DD/20100524/DC"

EVENT_KINDS = ("start", "end", "catch", "throw", "boundary")
TASK_KINDS = ("task", "user", "service", "manual", "script", "rule", "send", "receive", "call")
SUB_KINDS = ("sub", "eventsub", "adhoc", "transaction")
GATEWAY_KINDS = ("xor", "and", "or", "eventgw", "complex")
NODE_KINDS = set(EVENT_KINDS + TASK_KINDS + SUB_KINDS + GATEWAY_KINDS)
REF_HEAD = ("flow", "message")          # identifiers joined by arrows
PAIR_HEAD = ("reads", "writes")         # two identifiers
NO_ID = ("simulate", "element", "text")  # statements without an identifier of their own

# Q3: the plane of an attribute value, by key
KEYS_ID = {"on", "decision", "form", "process", "requires", "by", "id", "task", "operation", "choreography",
           "collaboration", "members", "pools", "messages", "from", "to", "invoke", "object", "input",
           "output", "map", "bkm"}
KEYS_VERBAL = {"doc", "name", "message", "signal", "error", "escalation", "question", "answers", "link",
               "process-name", "in", "out", "reply", "result", "assignee", "candidate-users",
               "candidate-groups", "label", "title"}
KEYS_EXPR = {"when", "expr", "condition", "while", "activation", "until", "active", "collection",
             "output-item", "correlation", "with", "default", "allowed", "path", "query", "body",
             "headers-in", "child-vars", "parent-vars", "business-id"}
KEYS_ENUM = {"hit", "kind", "method", "target", "aggregation", "binding", "type-of"}
PLANES = ["notation", "whitespace", "identifiers", "verbal", "expressions", "values", "comments", "layout"]


# ------------------------------------------------------------------ the program and the files

def run(args, timeout=120):
    p = subprocess.run([str(TOK), *map(str, args)], capture_output=True, timeout=timeout,
                       env={**os.environ, "TOK_LANG": "en", "TOK_ENGINE": ""})
    # the console of Windows ends lines with CR LF; the texts compared here end lines with LF
    return (p.returncode, p.stdout.decode("utf-8", "replace").replace("\r\n", "\n"),
            p.stderr.decode("utf-8", "replace").replace("\r\n", "\n"))


def tmpdir():
    WORK.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=WORK))


def write(path, text):
    Path(path).write_text(text, encoding="utf-8", newline="\n")


def models(limit=None):
    out, per = [], Counter()
    for r in read_jsonl(RESULTS / "S1" / "raw" / "files.jsonl"):
        if r["status"] != "ok":
            continue
        if limit and per[r["corpus"]] >= limit:
            continue
        per[r["corpus"]] += 1
        d = VAR / r["corpus"] / r["name"]
        out.append({"corpus": r["corpus"], "name": r["name"], "dir": d})
    return out


def text_of(m):
    return (m["dir"] / "tok").read_text(encoding="utf-8")


def fmt(text):
    d = tmpdir()
    try:
        write(d / "model.tok", text)
        rc, out, err = run(["fmt", d / "model.tok"])
        return rc, out
    finally:
        shutil.rmtree(d, ignore_errors=True)


def check(path):
    rc, out, err = run(["check", path, "--json"])
    try:
        j = json.loads(out)
    except json.JSONDecodeError:
        return None
    return j.get("diagnostics", [])


def strip_di(data):
    root = etree.fromstring(data, etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True))
    for el in list(root.iter()):
        if el.tag is etree.Comment or not isinstance(el.tag, str):
            continue
        ns = etree.QName(el).namespace
        if ns in (BPMNDI, DMNDI) and el.getparent() is not None and etree.QName(el.getparent()).namespace not in (BPMNDI, DMNDI):
            el.getparent().remove(el)
    return etree.tostring(root, encoding="UTF-8")


def di_only(data):
    root = etree.fromstring(data, etree.XMLParser(huge_tree=True, resolve_entities=False, no_network=True))
    parts = [etree.tostring(el) for el in root.iter() if isinstance(el.tag, str)
             and etree.QName(el).namespace in (BPMNDI, DMNDI) and el.getparent() is not None
             and etree.QName(el.getparent()).namespace not in (BPMNDI, DMNDI)]
    return b"".join(parts)


def export_files(text, layout=None, sidecar=False):
    """{file name: bytes} of the BPMN and DMN files `tok export` writes for the text."""
    d = tmpdir()
    try:
        write(d / "model.tok", text)
        if layout is not None:
            write(d / "model.tok.layout", layout)
        args = ["export", d / "model.tok", "-o", d / "out"]
        if not sidecar:
            args.append("--no-sidecar")
        run(args)
        files = {}
        if (d / "out").exists():
            for f in sorted((d / "out").iterdir()):
                if f.suffix in (".bpmn", ".dmn"):
                    files[f.name] = f.read_bytes()
        return files
    finally:
        shutil.rmtree(d, ignore_errors=True)


def semantic(files):
    if not files:
        return None
    return b"\n".join(b"--" + n.encode() + b"\n" + strip_di(v) for n, v in sorted(files.items()))


def _sort_el(el):
    kids = [c for c in el if isinstance(c.tag, str)]
    for c in kids:
        _sort_el(c)
    kids.sort(key=lambda c: (c.tag, c.get("id") or "", c.get("name") or "", (c.text or "").strip(),
                             etree.tostring(c)))
    for c in list(el):
        el.remove(c)
    for c in kids:
        el.append(c)


def order_free(sem):
    if sem is None:
        return None
    out = []
    for part in sem.split(b"\n--"):
        head, _, body = part.partition(b"\n")
        root = etree.fromstring(body, etree.XMLParser(remove_blank_text=True, huge_tree=True))
        for el in root.iter():
            if el.tail is not None and not el.tail.strip():
                el.tail = None
            if isinstance(el.tag, str) and len(el) and el.text is not None and not el.text.strip():
                el.text = None
        _sort_el(root)
        out.append(head + b"\n" + etree.tostring(root, method="c14n"))
    return b"\n".join(out)


# ------------------------------------------------------------------ statements of a text

def render_tok(t):
    if t.kind == L.STRING:
        return '"' + t.value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
    return t.value


class Stmt:
    """A statement line split into head tokens, a label and attribute groups."""

    def __init__(self, line):
        self.line = line
        toks = line.tokens
        self.kw = toks[0].value if toks and toks[0].kind == L.WORD else None
        self.head, self.label, self.groups, self.ok = [toks[0]] if toks else [], None, [], bool(toks)
        i, n = 1, len(toks)

        def eq_next(k):
            return k + 1 < n and toks[k + 1].kind == L.EQUALS

        if self.kw in REF_HEAD:
            if i < n and toks[i].kind == L.WORD and not eq_next(i):
                self.head.append(toks[i]); i += 1
                while i + 1 < n and toks[i].kind == L.ARROW:
                    self.head += [toks[i], toks[i + 1]]; i += 2
        elif self.kw in PAIR_HEAD:
            for _ in range(2):
                if i < n and toks[i].kind == L.WORD and not eq_next(i):
                    self.head.append(toks[i]); i += 1
        elif self.kw == "tok":
            if i < n and toks[i].kind in (L.NUMBER, L.WORD):
                self.head.append(toks[i]); i += 1
        elif self.kw in NO_ID:
            pass
        elif i < n and toks[i].kind in (L.WORD, L.NUMBER) and not eq_next(i):
            self.head.append(toks[i]); i += 1
        if i < n and toks[i].kind == L.STRING:
            self.label = toks[i]; i += 1
        while i < n:
            t = toks[i]
            if t.kind == L.WORD and eq_next(i) and i + 2 < n and toks[i + 2].kind in (L.WORD, L.NUMBER, L.STRING):
                self.groups.append([t, toks[i + 1], toks[i + 2]]); i += 3
            elif t.kind == L.WORD:
                self.groups.append([t]); i += 1
            else:
                self.ok = False; self.groups.append([t]); i += 1

    @property
    def ident(self):
        if self.kw in REF_HEAD + PAIR_HEAD + NO_ID or self.kw == "tok" or len(self.head) < 2:
            return None
        return self.head[1].value

    def ids(self):
        """Identifiers in the head (the own identifier or the ends of a flow)."""
        return [t.value for t in self.head[1:] if t.kind != L.ARROW] if self.kw != "tok" else []

    def render(self, sep=None, groups=None):
        parts = [render_tok(t) for t in self.head]
        if self.label is not None:
            parts.append(render_tok(self.label))
        for g in (self.groups if groups is None else groups):
            parts.append("".join(render_tok(t) for t in g))
        sep = sep or (lambda: " ")
        s = " " * self.line.indent + parts[0] + "".join(sep() + p for p in parts[1:])
        if self.line.comment is not None:
            s += " # " + self.line.comment if self.line.comment else " #"
        return s


def parse_lines(text):
    """[(raw line, kind, Stmt or None)] for every physical line; kinds: blank, comment, row, stmt."""
    raw = text.split("\n")
    if raw and raw[-1] == "":
        raw.pop()
    lines, _ = L.tokenize(text)
    by_no = {ln.number: ln for ln in lines}
    out = []
    for k, r in enumerate(raw, start=1):
        ln = by_no.get(k)
        if ln is None:
            out.append((r, "blank", None))
        elif ln.standalone:
            out.append((r, "comment", None))
        elif ln.tokens and ln.tokens[0].kind == L.ROW:
            out.append((r, "row", None))
        else:
            out.append((r, "stmt", Stmt(ln)))
    return out


def header_version(text):
    for r, kind, st in parse_lines(text):
        if kind == "stmt":
            if st.kw == "tok" and len(st.head) > 1:
                return st.head[1].value
            return None
    return None


def units(entries, start, end, indent):
    """Children of a block between start and end at the given indent: (first, last) line spans,
    each with its preceding comment lines and its deeper lines."""
    spans, k, pending = [], start, None
    while k < end:
        r, kind, st = entries[k]
        ind = len(r) - len(r.lstrip(" "))
        if kind == "blank":
            k += 1
            continue
        if kind == "comment" and ind == indent:
            pending = k if pending is None else pending
            k += 1
            continue
        if ind != indent or kind != "stmt":
            k += 1
            pending = None
            continue
        first = pending if pending is not None else k
        pending = None
        j = k + 1
        while j < end:
            r2, kind2, _ = entries[j]
            if kind2 == "blank":
                j += 1
                continue
            if len(r2) - len(r2.lstrip(" ")) > indent:
                j += 1
                continue
            break
        last = j - 1
        while last > k and entries[last][1] == "blank":
            last -= 1
        spans.append((first, last, k))
        k = last + 1
    return spans


# ------------------------------------------------------------------ Q1 variants

def variant_spacing(text, rng):
    out = []
    for r, kind, st in parse_lines(text):
        if kind == "stmt" and st.ok:
            out.append(st.render(sep=lambda: " " * rng.randint(2, 4)) + "  ")
            out.append("")
        elif kind == "row":
            out.append(_collapse_row(r))
        else:
            out.append(r)
    return "\n".join(out) + "\n"


def _collapse_row(r):
    res, in_str, prev_space, k = [], False, False, 0
    while k < len(r):
        c = r[k]
        if in_str:
            res.append(c)
            if c == "\\" and k + 1 < len(r):
                res.append(r[k + 1]); k += 2; continue
            if c == '"':
                in_str = False
            k += 1
            continue
        if c == '"':
            in_str = True
        if c == " ":
            if not prev_space or not res or k < len(r) - len(r.lstrip(" ")):
                res.append(c)
            prev_space = True
        else:
            prev_space = False
            res.append(c)
        k += 1
    return "".join(res)


def variant_attr_order(text, rng):
    out = []
    for r, kind, st in parse_lines(text):
        if kind == "stmt" and st.ok and len(st.groups) > 1:
            order, by = [], defaultdict(list)
            for g in st.groups:
                if g[0].value not in by:
                    order.append(g[0].value)
                by[g[0].value].append(g)
            groups = [g for key in reversed(order) for g in by[key]]
            out.append(st.render(groups=groups))
        else:
            out.append(r)
    return "\n".join(out) + "\n"


def variant_quoting(text, rng):
    out = []
    for r, kind, st in parse_lines(text):
        if kind == "stmt" and st.ok and any(len(g) == 3 and g[2].kind == L.WORD for g in st.groups):
            groups = []
            for g in st.groups:
                if len(g) == 3 and g[2].kind == L.WORD:
                    g = [g[0], g[1], L.Token(L.STRING, g[2].value, g[2].col)]
                groups.append(g)
            out.append(st.render(groups=groups))
        else:
            out.append(r)
    return "\n".join(out) + "\n"


def variant_flow_position(text, rng):
    entries = parse_lines(text)
    top = units(entries, 0, len(entries), 0)
    moved, keep_lines, header_end = [], set(), None
    for first, last, k in top:
        st = entries[k][2]
        if st.kw == "tok" and header_end is None:
            header_end = last
        if st.kw in REF_HEAD:
            lines = [entries[j][0] for j in range(first, k)]
            if st.kw == "flow" and st.ok and st.label is None and not st.groups and len(st.ids()) > 2:
                ids = st.ids()
                lines += ["flow %s -> %s" % (a, b) for a, b in zip(ids, ids[1:])]
            else:
                lines.append(entries[k][0])
            moved += lines
            keep_lines.update(range(first, last + 1))
    if header_end is None:
        return text
    out = []
    for j, (r, kind, st) in enumerate(entries):
        if j in keep_lines:
            continue
        out.append(r)
        if j == header_end:
            out += [""] + moved + [""]
    return "\n".join(out) + "\n"


def _reverse_children(entries, start, end, indent, kinds):
    """Line order with the children of the given kinds reversed, recursively in their blocks."""
    spans = units(entries, start, end, indent)
    blocks = []
    for first, last, k in spans:
        st = entries[k][2]
        inner = _reverse_children(entries, k + 1, last + 1, indent + 2, kinds) if last > k else []
        lines = list(range(first, k + 1)) + inner
        blocks.append((st.kw, lines))
    sel = [i for i, (kw, _) in enumerate(blocks) if kw in kinds]
    rev = [blocks[i] for i in reversed(sel)]
    for i, b in zip(sel, rev):
        blocks[i] = b
    order = []
    covered = set()
    for first, last, k in spans:
        covered.update(range(first, last + 1))
    # lines of the region not inside a unit (blank lines, rows of the parent) stay at their place
    it = iter(blocks)
    k = start
    span_starts = {first: (first, last) for first, last, _ in spans}
    while k < end:
        if k in span_starts:
            order += next(it)[1]
            k = span_starts[k][1] + 1
        else:
            order.append(k)
            k += 1
    return order


def variant_decl_order(text, rng):
    entries = parse_lines(text)
    order = _reverse_children(entries, 0, len(entries), 0, NODE_KINDS | {"lane", "pool"})
    return "\n".join(entries[j][0] for j in order) + "\n"


def variant_flow_order(text, rng):
    entries = parse_lines(text)
    top = units(entries, 0, len(entries), 0)
    out = [None] * len(entries)
    for kw in REF_HEAD:
        spans = [(f, l) for f, l, k in top if entries[k][2].kw == kw]
        for (f, l), (f2, l2) in zip(spans, reversed(spans)):
            out[f] = [entries[j][0] for j in range(f2, l2 + 1)]
            for j in range(f + 1, l + 1):
                out[j] = []
    lines = []
    for j, (r, kind, st) in enumerate(entries):
        lines += [r] if out[j] is None else out[j]
    return "\n".join(lines) + "\n"


VARIANTS = {
    "a-spacing": variant_spacing,
    "b-attribute-order": variant_attr_order,
    "c-quoting": variant_quoting,
    "d-flow-position": variant_flow_position,
    "e-declaration-order": variant_decl_order,
    "f-flow-order": variant_flow_order,
}


def stable_seed(*parts):
    return int(hashlib.sha256("|".join(map(str, (SEED,) + parts)).encode()).hexdigest()[:12], 16)


def base(m):
    """Canonical text and semantic model of a model (cached on disk for the questions that reuse them)."""
    key = hashlib.sha256((m["corpus"] + "/" + m["name"]).encode()).hexdigest()[:20]
    cache = WORK / "base" / key
    if (cache / "canonical.tok").exists():
        c0 = (cache / "canonical.tok").read_text(encoding="utf-8")
        sem = (cache / "semantic.xml").read_bytes() if (cache / "semantic.xml").exists() else None
        files = json.loads((cache / "files.json").read_text(encoding="utf-8"))
        return c0, sem, {k: v.encode("utf-8") for k, v in files.items()}
    rc, c0 = fmt(text_of(m))
    files = export_files(c0)
    sem = semantic(files)
    cache.mkdir(parents=True, exist_ok=True)
    write(cache / "canonical.tok", c0)
    if sem is not None:
        (cache / "semantic.xml").write_bytes(sem)
    write(cache / "files.json", json.dumps({k: v.decode("utf-8") for k, v in files.items()}))
    return c0, sem, files


def q1_model(m):
    c0, s0, _ = base(m)
    o0 = order_free(s0)
    rows = []
    for name, fn in VARIANTS.items():
        rng = random.Random(stable_seed(m["corpus"], m["name"], name))
        try:
            v = fn(c0, rng)
        except Exception as ex:  # a rewriting the text does not allow
            rows.append({"corpus": m["corpus"], "model": m["name"], "variant": name, "applicable": False,
                         "note": "rewriting failed: %s" % ex})
            continue
        if v == c0:
            rows.append({"corpus": m["corpus"], "model": m["name"], "variant": name, "applicable": False})
            continue
        d = tmpdir()
        try:
            write(d / "model.tok", v)
            diags = check(d / "model.tok") or []
            rc, c1 = run(["fmt", d / "model.tok"])[:2]
        finally:
            shutil.rmtree(d, ignore_errors=True)
        s1 = semantic(export_files(v))
        rows.append({
            "corpus": m["corpus"], "model": m["name"], "variant": name, "applicable": True,
            "base_exported": s0 is not None,
            "errors": sum(1 for x in diags if x.get("severity") == "error"),
            "canonical_equal": c1 == c0,
            "semantic_equal": (s1 == s0) if s0 is not None else None,
            "semantic_equal_up_to_order": ((s1 is not None and order_free(s1) == o0) if s0 is not None else None),
        })
    return rows


def q1(ms, summary):
    with ThreadPoolExecutor(WORKERS) as ex:
        rows = [r for rs in ex.map(q1_model, ms) for r in rs]
    df = pd.DataFrame(rows)
    df.to_csv(TABLES / "q1-variants-by-model.csv", index=False)
    app = df[df["applicable"] == True]  # noqa: E712
    agg = []
    for (corpus, variant), g in itertools.chain(app.groupby(["corpus", "variant"]),
                                                (( ("all", v), g) for v, g in app.groupby("variant"))):
        e = g[g["base_exported"] == True]  # noqa: E712
        agg.append({"corpus": corpus, "variant": variant, "applicable": len(g),
                    "with_errors": int((g["errors"] > 0).sum()),
                    "canonical_equal": int(g["canonical_equal"].sum()),
                    "canonical_equal_share": g["canonical_equal"].mean(),
                    "exported": len(e),
                    "semantic_equal": int(e["semantic_equal"].astype(bool).sum()),
                    "semantic_equal_share": e["semantic_equal"].astype(bool).mean() if len(e) else None,
                    "semantic_equal_up_to_order": int(e["semantic_equal_up_to_order"].astype(bool).sum()),
                    "semantic_equal_up_to_order_share": (e["semantic_equal_up_to_order"].astype(bool).mean()
                                                         if len(e) else None)})
    pd.DataFrame(agg).to_csv(TABLES / "q1-synonymy.csv", index=False)
    summary["q1"] = {"models": len(ms), "variants_generated": len(df), "applicable": int(len(app)),
                     "not_applicable": int((df["applicable"] == False).sum())}  # noqa: E712


# ------------------------------------------------------------------ Q2 two implementations

def q2_rust(m):
    text = text_of(m)
    v = header_version(text)
    if v not in ("0.1", "0.3"):
        return {"corpus": m["corpus"], "model": m["name"], "version": v, "covered": False}
    d = tmpdir()
    try:
        write(d / "model.tok", text)
        diags = check(d / "model.tok") or []
        rc, c = run(["fmt", d / "model.tok"])[:2]
    finally:
        shutil.rmtree(d, ignore_errors=True)
    files = export_files(text)
    bpmn = files.get("model.bpmn")
    return {"corpus": m["corpus"], "model": m["name"], "version": v, "covered": True,
            "rs_errors": sum(1 for x in diags if x.get("severity") == "error"),
            "rs_fmt": c, "rs_bpmn": strip_di(bpmn) if bpmn else None,
            "rs_diags": sorted((x["code"], x.get("line")) for x in diags)}


def q2(ms, summary):
    with ThreadPoolExecutor(WORKERS) as ex:
        rs = list(ex.map(q2_rust, ms))
    rows = []
    for m, r in zip(ms, rs):
        if not r["covered"]:
            rows.append({k: r[k] for k in ("corpus", "model", "version", "covered")})
            continue
        text = text_of(m)
        p_diags = sorted((x["code"], x.get("line")) for x in ref.check(text))
        has_errors = r["rs_errors"] > 0
        p_fmt = p_bpmn = None
        note = ""
        if not has_errors:  # a document with errors has no canonical form and no export: diagnostics only
            try:
                p_fmt = ref.fmt(text)
                pf = ref.export(text)
                p_bpmn = pf.get("model.bpmn")
                if isinstance(p_bpmn, str):
                    p_bpmn = p_bpmn.encode("utf-8")
                p_bpmn = strip_di(p_bpmn) if p_bpmn else None
            except Exception as ex:  # the reference refuses the document
                note = "%s: %s" % (type(ex).__name__, ex)
        eq_order = (r["rs_bpmn"] is not None and p_bpmn is not None
                    and order_free(b"--m\n" + r["rs_bpmn"]) == order_free(b"--m\n" + p_bpmn))
        rows.append({"corpus": r["corpus"], "model": r["model"], "version": r["version"], "covered": True,
                     "has_errors": has_errors, "reference_error": note,
                     "fmt_identical": (p_fmt == r["rs_fmt"]) if not has_errors else None,
                     "bpmn_identical": (p_bpmn is not None and p_bpmn == r["rs_bpmn"]) if not has_errors else None,
                     "bpmn_equal_up_to_order": eq_order if not has_errors else None,
                     "diagnostics_identical": p_diags == r["rs_diags"]})
    df = pd.DataFrame(rows)
    df.to_csv(TABLES / "q2-implementations-by-model.csv", index=False)
    cov = df[df["covered"] == True]  # noqa: E712
    agg = []
    for corpus, g in itertools.chain(df.groupby("corpus"), [("all", df)]):
        c = g[g["covered"] == True]  # noqa: E712
        v = c[c["has_errors"] == False] if len(c) else c  # noqa: E712
        agg.append({"corpus": corpus, "models": len(g), "covered": len(c),
                    "diagnostics_identical": int(c["diagnostics_identical"].astype(bool).sum()) if len(c) else 0,
                    "with_errors": int(c["has_errors"].astype(bool).sum()) if len(c) else 0,
                    "valid": len(v),
                    "reference_refused": int((v["reference_error"].fillna("") != "").sum()) if len(v) else 0,
                    "fmt_identical": int(v["fmt_identical"].astype(bool).sum()) if len(v) else 0,
                    "bpmn_identical": int(v["bpmn_identical"].astype(bool).sum()) if len(v) else 0,
                    "bpmn_equal_up_to_order": int(v["bpmn_equal_up_to_order"].astype(bool).sum()) if len(v) else 0})
    pd.DataFrame(agg).to_csv(TABLES / "q2-implementations.csv", index=False)
    summary["q2"] = {"models": len(df), "covered": int(len(cov)),
                     "versions_not_covered": dict(Counter(df[df["covered"] == False]["version"].astype(str)))}  # noqa: E712


# ------------------------------------------------------------------ Q3 planes

def string_span(raw, start):
    """Length of the string token starting at raw[start] == '"'."""
    k = start + 1
    while k < len(raw):
        if raw[k] == "\\":
            k += 2
            continue
        if raw[k] == '"':
            return k - start + 1
        k += 1
    return len(raw) - start


def value_plane(key):
    if key in KEYS_ID:
        return "identifiers"
    if key in KEYS_VERBAL:
        return "verbal"
    if key in KEYS_EXPR:
        return "expressions"
    if key in KEYS_ENUM:
        return "notation"
    return "values"


def split_cells(body):
    """Cells of a table row with their offsets in the body: [(offset, text)] and separator offsets."""
    cells, seps, in_str, cur = [], [], False, 0
    k = 0
    while k < len(body):
        c = body[k]
        if in_str:
            if c == "\\":
                k += 2
                continue
            if c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "|":
            seps.append(k)
            cells.append((cur, body[cur:k]))
            cur = k + 1
        k += 1
    cells.append((cur, body[cur:]))
    return cells, seps


def plane_row(raw, header, counts):
    indent = len(raw) - len(raw.lstrip(" "))
    counts["whitespace"] += indent
    body = raw[indent:]
    comment = ""
    cut = _row_comment_cut(body)
    if cut is not None:
        comment, body = body[cut:], body[:cut]
    counts["comments"] += len(comment)
    cells, seps = split_cells(body)
    counts["notation"] += len(seps)
    section = 0  # 0 inputs, 1 outputs, 2 annotations
    prev_empty_sep = False
    for idx, (off, cell) in enumerate(cells):
        if idx > 0 and cell == "" and idx < len(cells) - 1:
            section += 1  # '||' starts the next section
            continue
        stripped = cell.strip(" ")
        counts["whitespace"] += len(cell) - len(stripped)
        if not stripped:
            continue
        if section >= 2:
            counts["verbal"] += len(stripped)
        elif header:
            name, colon, rest = _split_header(stripped)
            counts["verbal"] += len(name.strip())
            counts["whitespace"] += len(name) - len(name.strip())
            if colon:
                counts["notation"] += 1
                typ, eq, allowed = rest.partition("=")
                counts["values"] += len(typ.strip()) + len(allowed.strip())
                counts["whitespace"] += (len(typ) - len(typ.strip())) + (len(allowed) - len(allowed.strip()))
                counts["notation"] += len(eq)
        else:
            counts["expressions"] += len(stripped)


def _row_comment_cut(body):
    in_str, k = False, 0
    while k < len(body):
        c = body[k]
        if c == "\\" and in_str:
            k += 2
            continue
        if c == '"':
            in_str = not in_str
        elif c == "#" and not in_str:
            j = k
            while j > 0 and body[j - 1] == " ":
                j -= 1
            return j
        k += 1
    return None


def _split_header(cell):
    in_str = False
    for k, c in enumerate(cell):
        if c == '"':
            in_str = not in_str
        elif c == ":" and not in_str:
            return cell[:k], ":", cell[k + 1:]
    return cell, "", ""


def planes(text):
    counts, statements = Counter(), 0
    entries = parse_lines(text)
    prev_row = False
    for r, kind, st in entries:
        if kind == "blank":
            counts["whitespace"] += len(r)
            prev_row = False
            continue
        if kind == "comment":
            ind = len(r) - len(r.lstrip(" "))
            counts["whitespace"] += ind
            counts["comments"] += len(r) - ind
            continue
        if kind == "row":
            plane_row(r, header=not prev_row, counts=counts)
            prev_row = True
            statements += 1
            continue
        prev_row = False
        statements += 1
        assigned = 0
        ln = st.line
        counts["whitespace"] += ln.indent
        assigned += ln.indent
        roles = []
        for t in st.head:
            if t is st.head[0] or (st.kw == "tok") or t.kind == L.ARROW:
                roles.append((t, "notation"))
            else:
                roles.append((t, "identifiers"))
        if st.label is not None:
            roles.append((st.label, "values" if st.kw == "variable" else "verbal"))
        for g in st.groups:
            if len(g) == 3:
                roles += [(g[0], "notation"), (g[1], "notation"), (g[2], value_plane(g[0].value))]
            else:
                roles.append((g[0], "notation"))
        for t, plane in roles:
            start = t.col - 1
            if t.kind == L.STRING:
                n = string_span(r, start)
                counts["notation"] += 2
                counts[plane] += n - 2
            elif t.kind == L.ROW:
                n = len(t.value)
                counts[plane] += n
            else:
                n = len(t.value)
                counts[plane] += n
            assigned += n
        rest = len(r) - assigned
        if ln.comment is not None:
            cpos = _stmt_comment_pos(r)
            if cpos is not None:
                counts["comments"] += len(r) - cpos
                rest -= len(r) - cpos
        counts["whitespace"] += rest
    return counts, statements


def _stmt_comment_pos(r):
    in_str, k = False, 0
    while k < len(r):
        c = r[k]
        if c == "\\" and in_str:
            k += 2
            continue
        if c == '"':
            in_str = not in_str
        elif c == "#" and not in_str:
            return k
        k += 1
    return None


def q3(ms, summary):
    rows = []
    for m in ms:
        text = text_of(m)
        counts, statements = planes(text)
        lay = 0
        p = m["dir"] / "tok+layout"
        if m["corpus"] in ("V", "R", "C") and p.exists():
            both = p.read_text(encoding="utf-8")
            idx = both.find("\ntok-layout 1")
            if idx >= 0:
                lay = sum(len(x) for x in both[idx + 1:].split("\n"))
        counts["layout"] = lay
        total_text = sum(len(x) for x in text.split("\n"))
        row = {"corpus": m["corpus"], "model": m["name"], "statements": statements, "text_chars": total_text}
        row.update({p_: counts.get(p_, 0) for p_ in PLANES})
        row["assigned_text_chars"] = sum(counts.get(p_, 0) for p_ in PLANES if p_ != "layout")
        rows.append(row)
    df = pd.DataFrame(rows)
    df.to_csv(TABLES / "q3-planes-by-model.csv", index=False)
    agg = []
    for corpus, g in itertools.chain(df.groupby("corpus"), [("all", df)]):
        tot = g[PLANES].sum()
        stored = tot.sum()
        text_only = stored - tot["layout"]
        rec = {"corpus": corpus, "models": len(g), "statements": int(g["statements"].sum()),
               "chars_stored": int(stored), "chars_text": int(text_only)}
        for p_ in PLANES:
            rec[p_ + "_share_of_text"] = (tot[p_] / text_only) if p_ != "layout" and text_only else None
            share = g[p_] / (g["text_chars"].where(g["text_chars"] > 0))
            rec[p_ + "_median_share_of_text"] = float(share.median()) if p_ != "layout" else None
        rec["layout_share_of_stored"] = tot["layout"] / stored if stored else None
        rec["notation_chars_per_statement"] = tot["notation"] / g["statements"].sum()
        rec["notation_and_whitespace_chars_per_statement"] = (tot["notation"] + tot["whitespace"]) / g["statements"].sum()
        agg.append(rec)
    pd.DataFrame(agg).to_csv(TABLES / "q3-planes.csv", index=False)
    summary["q3"] = {"models": len(df), "unassigned_models": int((df["assigned_text_chars"] != df["text_chars"]).sum())}


# ------------------------------------------------------------------ Q4 layout

def split_layout(both):
    idx = both.find("\ntok-layout 1")
    return both[: idx + 1], both[idx + 1:]


def perturb_layout(layout, rng):
    out = []
    for k, line in enumerate(layout.split("\n")):
        if k == 0 or not line.strip() or line.lstrip().startswith("#"):
            out.append(line)
            continue
        parts = line.split(" ")
        out.append(" ".join([parts[0]] + [str(int(x) + rng.randint(1, 9)) if re.fullmatch(r"-?\d+", x) else x
                                          for x in parts[1:]]))
    return "\n".join(out)


def q4_model(m):
    p = m["dir"] / "tok+layout"
    if not p.exists():
        return {"corpus": m["corpus"], "model": m["name"], "has_layout": False}
    both = p.read_text(encoding="utf-8")
    if "\ntok-layout 1" not in both:
        return {"corpus": m["corpus"], "model": m["name"], "has_layout": False}
    text, layout = split_layout(both)
    rng = random.Random(stable_seed("q4", m["corpus"], m["name"]))
    f0 = export_files(text, layout, sidecar=True)
    f1 = export_files(text, perturb_layout(layout, rng), sidecar=True)
    b0, b1 = f0.get("model.bpmn"), f1.get("model.bpmn")
    if b0 is None or b1 is None:
        return {"corpus": m["corpus"], "model": m["name"], "has_layout": True, "exported": False}
    return {"corpus": m["corpus"], "model": m["name"], "has_layout": True, "exported": True,
            "semantic_identical": strip_di(b0) == strip_di(b1), "diagram_changed": di_only(b0) != di_only(b1)}


def q4(ms, summary):
    sel = [m for m in ms if m["corpus"] in ("V", "R", "C")]
    with ThreadPoolExecutor(WORKERS) as ex:
        rows = list(ex.map(q4_model, sel))
    df = pd.DataFrame(rows)
    df.to_csv(TABLES / "q4-layout-by-model.csv", index=False)
    agg = []
    for corpus, g in itertools.chain(df.groupby("corpus"), [("all", df)]):
        e = g[g.get("exported", pd.Series(False, index=g.index)) == True]  # noqa: E712
        agg.append({"corpus": corpus, "models": len(g), "with_layout": int(g["has_layout"].sum()),
                    "exported": len(e), "semantic_identical": int(e["semantic_identical"].sum()),
                    "diagram_changed": int(e["diagram_changed"].sum())})
    pd.DataFrame(agg).to_csv(TABLES / "q4-layout.csv", index=False)
    summary["q4"] = {"models": len(df)}


# ------------------------------------------------------------------ Q5 hospitality

def shapes(bpmn):
    root = etree.fromstring(bpmn)
    out = {}
    for sh in root.iter("{%s}BPMNShape" % BPMNDI):
        b = sh.find("{%s}Bounds" % DC)
        if b is not None:
            out[sh.get("bpmnElement")] = (float(b.get("x")), float(b.get("y")))
    return out


def all_ids(sem):
    ids = set()
    for part in sem.split(b"\n--"):
        body = part.partition(b"\n")[2]
        root = etree.fromstring(body)
        ids |= {el.get("id") for el in root.iter() if isinstance(el.tag, str) and el.get("id")}
    return ids


def declared(entries):
    """identifier -> (line index of the statement, last line of its unit, indent, Stmt)."""
    out = {}

    def walk(start, end, indent):
        for first, last, k in units(entries, start, end, indent):
            st = entries[k][2]
            if st.ident:
                out[st.ident] = (k, last, indent, st)
            if last > k:
                walk(k + 1, last + 1, indent + 2)
    walk(0, len(entries), 0)
    return out


def in_choreography(entries, k):
    ind = len(entries[k][0]) - len(entries[k][0].lstrip(" "))
    j = k - 1
    while j >= 0 and ind > 0:
        r, kind, st = entries[j]
        i2 = len(r) - len(r.lstrip(" "))
        if kind == "stmt" and i2 < ind:
            if st.kw in ("choreography", "subchoreo"):
                return True
            ind = i2
        j -= 1
    return False


def edit_array(c0, a, b, flow_k, entries, decl, new_id):
    lines = [e[0] for e in entries]
    st = entries[flow_k][2]
    ids = st.ids()
    pos = next(i for i in range(len(ids) - 1) if ids[i] == a and ids[i + 1] == b)
    ids = ids[: pos + 1] + [new_id] + ids[pos + 1:]
    lines[flow_k] = "flow " + " -> ".join(ids)
    k, last, indent, _ = decl[a]
    lines.insert(last + 1, " " * indent + 'task %s "New step"' % new_id)
    return "\n".join(lines) + "\n"


def edit_chain(c0, t, entries, decl):
    lines = [e[0] for e in entries]
    k, last, indent, st = decl[t]
    label = (" " + render_tok(st.label)) if st.label is not None else ""
    pad = " " * (indent + 2)
    block = [" " * indent + "sub %s%s" % (t, label), pad + "start %s_s9s" % t, pad + "%s %s_s9t%s" % (st.kw, t, label),
             pad + "end %s_s9e" % t, pad + "flow %s_s9s -> %s_s9t -> %s_s9e" % (t, t, t)]
    lines[k: k + 1] = block
    return "\n".join(lines) + "\n"


def changed_lines(c0, c1):
    a, b = c0.split("\n"), c1.split("\n")
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    changed = added = 0
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op in ("replace", "delete"):
            changed += i2 - i1
        if op in ("replace", "insert"):
            added += j2 - j1
    return changed, added


def drawing(text):
    files = export_files(text)
    return files.get("model.bpmn")


def q5_edit(m, kind, target, text1, c0, s0, sh0, node_ids, replaced=()):
    d = tmpdir()
    try:
        write(d / "model.tok", text1)
        diags = check(d / "model.tok") or []
        c1 = run(["fmt", d / "model.tok"])[1]
    finally:
        shutil.rmtree(d, ignore_errors=True)
    errors = sum(1 for x in diags if x.get("severity") == "error")
    row = {"corpus": m["corpus"], "model": m["name"], "edit": kind, "target": target, "errors": errors}
    if errors:
        return row
    changed, added = changed_lines(c0, c1)
    files = export_files(c1)
    s1 = semantic(files)
    ids1 = all_ids(s1)
    ids0 = all_ids(s0)
    sh1 = shapes(files["model.bpmn"])
    nodes = [i for i in node_ids if i in sh0]
    moved = [i for i in nodes if i in sh1 and sh1[i] != sh0[i]]
    disp = [math.dist(sh0[i], sh1[i]) for i in moved]
    row.update({"changed_lines": changed, "added_lines": added,
                "node_ids_missing": len([i for i in node_ids if i not in ids1]),
                "other_ids_missing": len([i for i in ids0 - ids1 if i not in node_ids and i not in replaced]),
                "replaced_flow_ids": len(replaced),
                "node_shapes": len(nodes), "node_shapes_moved": len(moved),
                "median_displacement": float(np.median(disp)) if disp else 0.0})
    return row


def flow_ids(sem, a, b):
    """Identifiers of the sequence flows from a to b: the flow the array edit replaces by two."""
    out = set()
    for part in sem.split(b"\n--"):
        root = etree.fromstring(part.partition(b"\n")[2])
        for el in root.iter():
            if (isinstance(el.tag, str) and etree.QName(el).localname == "sequenceFlow"
                    and el.get("sourceRef") == a and el.get("targetRef") == b):
                out.add(el.get("id"))
    return out


def q5_model(m):
    c0, s0, files0 = base(m)
    if s0 is None or "model.bpmn" not in files0:
        return []
    entries = parse_lines(c0)
    decl = declared(entries)
    node_ids = [i for i, (k, last, ind, st) in decl.items() if st.kw in NODE_KINDS]
    sh0 = shapes(files0["model.bpmn"])
    rng = random.Random(stable_seed("q5", m["corpus"], m["name"]))
    rows = []
    # array: segments of unlabeled top-level flows without attributes
    segs = []
    for k, (r, kind, st) in enumerate(entries):
        if kind == "stmt" and st.kw == "flow" and st.line.indent == 0 and st.ok and st.label is None and not st.groups:
            ids = st.ids()
            for a, b in zip(ids, ids[1:]):
                if a in decl and b in decl and decl[a][3].kw in NODE_KINDS and not in_choreography(entries, decl[a][0]):
                    segs.append((a, b, k))
    new_id = "s9new"
    while new_id in decl:
        new_id += "x"
    for a, b, k in rng.sample(segs, min(5, len(segs))):
        t1 = edit_array(c0, a, b, k, entries, decl, new_id)
        rows.append(q5_edit(m, "array", "%s->%s" % (a, b), t1, c0, s0, sh0, node_ids, flow_ids(s0, a, b)))
    # chain: tasks without attributes and without references to them outside flows
    refs = Counter()
    for r, kind, st in entries:
        if kind == "stmt" and st.kw not in ("flow",):
            for t in (st.ids() if st.kw in ("message",) + PAIR_HEAD else []):
                refs[t] += 1
            for g in st.groups:
                if len(g) == 3:
                    for w in re.findall(r"[A-Za-z_][A-Za-z0-9_-]*", g[2].value):
                        refs[w] += 1
        elif kind == "row":
            pass
    cands = [i for i, (k, last, ind, st) in decl.items()
             if st.kw in TASK_KINDS and st.ok and not st.groups and refs[i] == 0 and last == k
             and not in_choreography(entries, k) and not any(x in decl for x in (i + "_s9s", i + "_s9t", i + "_s9e"))]
    for t in rng.sample(sorted(cands), min(5, len(cands))):
        t1 = edit_chain(c0, t, entries, decl)
        rows.append(q5_edit(m, "chain", t, t1, c0, s0, sh0, node_ids))
    return rows


def q5(ms, summary):
    sel = [m for m in ms if m["corpus"] == "N"]
    with ThreadPoolExecutor(WORKERS) as ex:
        rows = [r for rs in ex.map(q5_model, sel) for r in rs]
    df = pd.DataFrame(rows)
    df.to_csv(TABLES / "q5-hospitality-by-edit.csv", index=False)
    agg = []
    for edit, g in df.groupby("edit"):
        ok = g[g["errors"] == 0]
        moved_share = ok["node_shapes_moved"] / ok["node_shapes"].where(ok["node_shapes"] > 0)
        agg.append({"edit": edit, "edits": len(g), "models": g["model"].nunique(),
                    "with_errors": int((g["errors"] > 0).sum()), "measured": len(ok),
                    "changed_lines_median": float(ok["changed_lines"].median()),
                    "changed_lines_max": int(ok["changed_lines"].max()),
                    "changed_lines_eq_1": int((ok["changed_lines"] == 1).sum()),
                    "added_lines_median": float(ok["added_lines"].median()),
                    "node_ids_missing_total": int(ok["node_ids_missing"].sum()),
                    "other_ids_missing_total": int(ok["other_ids_missing"].sum()),
                    "edits_with_other_ids_missing": int((ok["other_ids_missing"] > 0).sum()),
                    "node_shapes_total": int(ok["node_shapes"].sum()),
                    "node_shapes_moved_total": int(ok["node_shapes_moved"].sum()),
                    "moved_share_pooled": ok["node_shapes_moved"].sum() / ok["node_shapes"].sum(),
                    "moved_share_median": float(moved_share.median()),
                    "edits_with_any_moved": int((ok["node_shapes_moved"] > 0).sum()),
                    "median_displacement_of_moved": float(ok.loc[ok["node_shapes_moved"] > 0, "median_displacement"].median())})
    pd.DataFrame(agg).to_csv(TABLES / "q5-hospitality.csv", index=False)
    summary["q5"] = {"models": len(sel), "edits": len(df)}


# ------------------------------------------------------------------ Q6 mnemonics

# keywords whose statements write no BPMN or DMN element of their own identifier
OUTSIDE_XML = {"tok": "document header", "form": "form (Camunda form JSON)", "field": "form (Camunda form JSON)",
               "text": "form (Camunda form JSON)", "simulate": "simulation", "variable": "simulation",
               "reads": "association (no identifier of its own)", "writes": "association (no identifier of its own)",
               "prop": "correlation property (identifier derived from its name)",
               "entry": "line of a boxed expression (no identifier of its own)",
               "result": "line of a boxed expression (no identifier of its own)",
               "element": "line of a boxed expression (no identifier of its own)"}


def rust_literals(src, name):
    m = re.search(r"const %s: &\[&str\] = &\[(.*?)\];" % name, src, re.S)
    return re.findall(r'"([^"]+)"', m.group(1)) if m else []


def vocabulary():
    model = (RUST_SRC / "model.rs").read_text(encoding="utf-8")
    parser = (RUST_SRC / "parser.rs").read_text(encoding="utf-8")
    kws = {"tok"}
    for n in ("EVENT_KINDS", "TASK_KINDS", "SUB_KINDS", "GATEWAY_KINDS", "CHOREO_KINDS", "CONVERSATION_KINDS",
              "KEYWORDS_07"):
        kws |= set(rust_literals(model, n))
    kws |= set(rust_literals(parser, "NODE_LIKE_EXTRA"))
    body = re.search(r"fn allowed\(ctx: &str, kw: &str\) -> bool \{(.*?)\n\}", parser, re.S).group(1)
    kws |= set(re.findall(r'"([a-z]+)"', body)) - {"top", "box", "itemdef"}
    tables = {}
    for n in re.findall(r"pub const ([A-Z0-9_]+_(?:KEYS|FLAGS)): &\[&str\]", model):
        tables[n] = rust_literals(model, n)
    return sorted(kws), tables


def camel_words(name):
    return [w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", name)]


def mnemonic_class(kw, element):
    words = camel_words(element)
    joined = "".join(words)
    if kw == joined:
        return "identical"
    if kw in words:
        return "word of the name"
    if any(kw == "".join(words[:k]) for k in range(2, len(words) + 1)):
        return "word of the name"
    if len(words) > 1 and kw == "".join(w[0] for w in words):
        return "initialism"
    it = iter(joined)
    if kw and kw[0] == joined[0] and all(ch in it for ch in kw):
        return "contraction"
    return "other"


def q6(ms, summary):
    kws, tables = vocabulary()
    seen = defaultdict(Counter)
    for m in ms:
        c0, s0, files = base(m)
        id2el = {}
        for n, data in files.items():
            root = etree.fromstring(strip_di(data))
            for el in root.iter():
                if isinstance(el.tag, str) and el.get("id"):
                    id2el.setdefault(el.get("id"), etree.QName(el).localname)
        for r, kind, st in parse_lines(c0):
            if kind != "stmt" or not st.ok:
                continue
            i = st.ident
            if st.kw in REF_HEAD:
                g = [g for g in st.groups if len(g) == 3 and g[0].value == "id"]
                i = g[0][2].value if g else None
            if i and i in id2el:
                seen[st.kw][id2el[i]] += 1
    rows = []
    for kw in kws:
        if kw in OUTSIDE_XML:
            rows.append({"keyword": kw, "element": "", "statements": 0, "element_share": None, "other_elements": "",
                         "class": OUTSIDE_XML[kw]})
            continue
        if seen[kw]:
            el, n = seen[kw].most_common(1)[0]
            rows.append({"keyword": kw, "element": el, "statements": sum(seen[kw].values()), "element_share": n / sum(seen[kw].values()),
                         "other_elements": ";".join("%s:%d" % x for x in seen[kw].most_common()[1:]),
                         "class": mnemonic_class(kw, el)})
        else:
            rows.append({"keyword": kw, "element": "", "statements": 0, "element_share": None, "other_elements": "",
                         "class": "no element identified in the corpora"})
    df = pd.DataFrame(rows)
    df.to_csv(TABLES / "q6-keywords.csv", index=False)
    keycount = Counter()
    for n, vals in tables.items():
        for v in set(vals):
            keycount[(v, "flag" if n.endswith("FLAGS") else "key")] += 1
    kr = pd.DataFrame([{"name": k, "kind": t, "tables": c} for (k, t), c in sorted(keycount.items(), key=lambda x: (-x[1], x[0]))])
    kr.to_csv(TABLES / "q6-attribute-keys.csv", index=False)
    cls = df[df["statements"] > 0]["class"].value_counts().to_dict()
    summary["q6"] = {"keywords": len(kws), "keywords_with_element": int((df["statements"] > 0).sum()),
                     "classes": cls, "attribute_tables": len(tables),
                     "distinct_keys": int((kr["kind"] == "key").sum()), "distinct_flags": int((kr["kind"] == "flag").sum()),
                     "keys_in_two_or_more_tables": int(((kr["kind"] == "key") & (kr["tables"] >= 2)).sum()),
                     "flags_in_two_or_more_tables": int(((kr["kind"] == "flag") & (kr["tables"] >= 2)).sum())}


# ------------------------------------------------------------------ Q7 decision tables

ONE_CLASS = ("unique", "first", "priority", "any")
NUM = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])")


def tables_of(text):
    entries = parse_lines(text)
    names = set()
    for r, kind, st in entries:
        if kind == "stmt" and st.kw in ("decision", "bkm"):
            for g in st.groups:
                if len(g) == 3 and g[0].value == "name":
                    names.add(g[2].value)
            if st.label is not None:
                names.add(st.label.value)
    out = []
    for k, (r, kind, st) in enumerate(entries):
        if kind != "stmt" or st.kw not in ("decision", "bkm", "entry", "result", "element"):
            continue
        rows, j = [], k + 1
        while j < len(entries) and entries[j][1] in ("row", "comment", "blank") and (
                entries[j][1] != "row" or len(entries[j][0]) - len(entries[j][0].lstrip(" ")) > st.line.indent):
            if entries[j][1] == "row":
                rows.append(entries[j][0].strip())
            j += 1
        if not rows or "||" not in rows[0]:
            continue
        attrs = {g[0].value: g[2].value for g in st.groups if len(g) == 3}
        out.append({"kw": st.kw, "id": st.ident, "line": k + 1, "hit": attrs.get("hit", "unique"),
                    "has_default": "default" in attrs, "header": rows[0], "rules": rows[1:], "decision_names": names,
                    "top": st.line.indent == 0})
    return out


def row_sections(row):
    body = row
    cut = _row_comment_cut(body)
    if cut is not None:
        body = body[:cut]
    cells, _ = split_cells(body)
    cells = [c for _, c in cells][1:-1] if body.endswith("|") else [c for _, c in cells][1:]
    secs, cur = [], []
    for c in cells:
        if c == "":
            secs.append(cur)
            cur = []
        else:
            cur.append(c.strip())
    secs.append(cur)
    return secs


def literals(cell):
    return re.findall(r'"((?:[^"\\]|\\.)*)"', cell)


def column_domain(name, typ, allowed, cells):
    t = (typ or "").strip()
    if t in ("date", "time", "date and time", "days and time duration", "years and months duration", "list", "context"):
        return None, "type " + t
    for c in cells:
        bare = re.sub(r'"(?:[^"\\]|\\.)*"', "", c)
        if re.search(r"\b(date|time|duration)\s*\(", bare):
            return None, "temporal value in a cell"
        words = set(re.findall(r"[A-Za-z_][A-Za-z_]*", bare)) - {"true", "false", "not", "null"}
        if words:
            return None, "names in a cell"
        if re.search(r"[()]", bare.replace("not(", "")) and "not(" not in bare:
            return None, "expression in a cell"
    if allowed:
        vals = literals(allowed) or [x.strip() for x in allowed.split(",") if x.strip()]
        if literals(allowed):
            return [("s", v) for v in vals], ""
        try:
            return [("n", float(v)) for v in vals], ""
        except ValueError:
            return None, "allowed values"
    is_bool = t == "boolean" or (not t and any(re.fullmatch(r"\s*(true|false)\s*", c) for c in cells))
    if is_bool:
        return [("b", "true"), ("b", "false")], ""
    strs = sorted({v for c in cells for v in literals(c)})
    if t == "string" or (not t and strs):
        return [("s", v) for v in strs] or [("s", "s9-any")], ""
    nums = sorted({float(x) for c in cells for x in NUM.findall(re.sub(r'"(?:[^"\\]|\\.)*"', "", c))})
    if t in ("number", "") or nums:
        if not nums:
            return [("n", 0.0)], ""
        pts = set(nums)
        for x in nums:
            pts |= {x - 0.5, x + 0.5}
        pts |= {min(nums) - 1, max(nums) + 1}
        return [("n", x) for x in sorted(pts)], ""
    return None, "type " + (t or "unknown")


def value_arg(v):
    kind, x = v
    if kind == "n":
        return str(int(x)) if float(x).is_integer() else repr(x)
    return str(x)


def q7_table(m, tb, text):
    rec = {"corpus": m["corpus"], "model": m["name"], "table": tb["id"], "kw": tb["kw"], "hit": tb["hit"],
           "type": "one class" if tb["hit"] in ONE_CLASS else "several classes",
           "rules": len(tb["rules"]), "has_default": tb["has_default"]}
    secs = row_sections(tb["header"])
    inputs = secs[0] if secs else []
    rec["inputs"] = len(inputs)
    if tb["kw"] != "decision" or not tb["top"] or tb["hit"] not in ONE_CLASS:
        rec["grid"] = "not gridded: %s" % ("not a top-level decision" if tb["kw"] != "decision" or not tb["top"]
                                           else "several classes per case")
        return rec
    cols = []
    rule_secs = [row_sections(r) for r in tb["rules"]]
    for ci, h in enumerate(inputs):
        name, colon, rest = _split_header(h)
        typ, eq, allowed = rest.partition("=")
        name = name.strip()
        if not re.fullmatch(r"[A-Za-z_\u00C0-\u024F][\w \u00C0-\u024F-]*", name) or name in tb["decision_names"]:
            rec["grid"] = "not gridded: input %r is an expression or a required decision" % name
            return rec
        cells = [rs[0][ci] if rs and len(rs[0]) > ci else "-" for rs in rule_secs]
        dom, why = column_domain(name, typ, allowed if eq else "", [c for c in cells if c != "-"])
        if dom is None:
            rec["grid"] = "not gridded: " + why
            return rec
        cols.append((name, dom))
    grid = list(itertools.product(*[d for _, d in cols]))
    rec["grid_cases_full"] = len(grid)
    if len(grid) > 5000:
        grid = random.Random(stable_seed("q7", m["name"], tb["id"])).sample(grid, 5000)
    rec["grid_cases"] = len(grid)
    eval_text = text
    if tb["has_default"]:
        lines = text.split("\n")
        k = tb["line"] - 1
        lines[k] = re.sub(r'\sdefault=("(?:[^"\\]|\\.)*"|\S+)', "", lines[k])
        eval_text = "\n".join(lines)
    d = tmpdir()
    write(d / "model.tok", eval_text)
    diags = check(d / "model.tok") or []
    rec["d010"] = sum(1 for x in diags if x["code"] == "D010" and (x.get("id") in (None, tb["id"])))

    def ev(case):
        args = ["eval", d / "model.tok", tb["id"]] + ["%s=%s" % (n, value_arg(v)) for (n, _), v in zip(cols, case)]
        rc, out, err = run(args)
        if rc == 0:
            return "null" if out.strip() == "null" else "value"
        if "all match" in err or "match" in err and "hit policy" in err:
            return "overlap"
        return "error"
    with ThreadPoolExecutor(WORKERS) as ex:
        res = Counter(ex.map(ev, grid))
    shutil.rmtree(d, ignore_errors=True)
    rec["grid"] = "gridded"
    rec["cases_value"] = res["value"]
    rec["cases_overlap"] = res["overlap"]
    rec["cases_error"] = res["error"]
    rec["cases_unclassified"] = res["null"] if not tb["has_default"] else 0
    rec["cases_residual"] = res["null"] if tb["has_default"] else 0
    return rec


def q7(ms, summary):
    rows = []
    for m in ms:
        if m["corpus"] not in ("N", "D"):
            continue
        text = text_of(m)
        tbs = tables_of(text)
        if not tbs:
            continue
        d = tmpdir()
        write(d / "model.tok", text)
        diags = check(d / "model.tok") or []
        shutil.rmtree(d, ignore_errors=True)
        for tb in tbs:
            rec = q7_table(m, tb, text)
            rec["d010_in_document"] = sum(1 for x in diags if x["code"] == "D010" and x.get("line") in range(tb["line"], tb["line"] + len(tb["rules"]) + 2))
            rows.append(rec)
    df = pd.DataFrame(rows)
    df.to_csv(TABLES / "q7-tables.csv", index=False)
    agg = []
    for corpus, g in itertools.chain(df.groupby("corpus"), [("all", df)]):
        uniq = g[g["hit"] == "unique"]
        gr = g[g["grid"] == "gridded"]
        agg.append({"corpus": corpus, "tables": len(g), "one_class": int((g["type"] == "one class").sum()),
                    "several_classes": int((g["type"] == "several classes").sum()),
                    "unique": len(uniq), "unique_with_d010": int((uniq["d010_in_document"] > 0).sum()),
                    "with_default": int(g["has_default"].sum()),
                    "gridded": len(gr), "gridded_with_unclassified": int((gr["cases_unclassified"] > 0).sum()),
                    "gridded_with_overlap_cases": int((gr["cases_overlap"] > 0).sum()),
                    "gridded_with_residual": int((gr["cases_residual"] > 0).sum()),
                    "grid_cases": int(gr["grid_cases"].sum()) if len(gr) else 0,
                    "unclassified_cases": int(gr["cases_unclassified"].sum()) if len(gr) else 0,
                    "residual_cases": int(gr["cases_residual"].sum()) if len(gr) else 0,
                    "overlap_cases": int(gr["cases_overlap"].sum()) if len(gr) else 0,
                    "error_cases": int(gr["cases_error"].sum()) if len(gr) else 0})
    pd.DataFrame(agg).to_csv(TABLES / "q7-classification.csv", index=False)
    hp = df.groupby(["corpus", "hit"]).size().reset_index(name="tables")
    hp.to_csv(TABLES / "q7-hit-policies.csv", index=False)
    summary["q7"] = {"tables": len(df), "not_gridded": dict(Counter(df[df["grid"] != "gridded"]["grid"]))}


# ------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--q", nargs="*", type=int, default=[1, 2, 3, 4, 5, 6, 7])
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    global TABLES, OUT
    if args.limit:
        OUT = WORK / "harness-test"
        TABLES = OUT / "tables"
    TABLES.mkdir(parents=True, exist_ok=True)
    rc, out, err = run(["--version"])
    summary_path = OUT / "s9-summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    summary.update({"tok": out.strip(), "reference": ref.version() if hasattr(ref, "version") else "",
                    "seed": SEED, "corpora": dict(Counter(m["corpus"] for m in models(args.limit)))})
    ms = models(args.limit)
    for q in args.q:
        {1: q1, 2: q2, 3: q3, 4: q4, 5: q5, 6: q6, 7: q7}[q](ms, summary)
        write_json(summary_path, summary)
        print("Q%d done" % q, flush=True)


if __name__ == "__main__":
    main()
