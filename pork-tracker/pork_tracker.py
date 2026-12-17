#!/usr/bin/env python3
"""Pork Tracker v1: a section-by-section flag report for a U.S. bill.

What it does
  1. Finds a bill (Congress.gov API) and its text versions.
  2. Reads the bill text as govinfo XML (sectioned), plus the PDF for page numbers.
  3. Reads the bill's official title and its CRS summary.
  4. For every section: checks whether its topic appears in the title and in the
     summary, and flags narrow beneficiaries (named places, entities, facilities),
     exemptions, spending (amounts as written), new authority, deadlines,
     amendments/repeals of other law, penalties, and position in the text.
  5. Optional (--track): sponsors, cosponsors, actions, votes, amendments from
     govinfo BILLSTATUS.

Flags are text pattern matches, not judgments. A flag means "look here".

Usage
  python3 pork_tracker.py review 119 hr 185                 # latest text version
  python3 pork_tracker.py review 119 hr 185 --version enr   # a given version
  python3 pork_tracker.py review 119 hr 185 --track         # add tracking
  python3 pork_tracker.py find 119 --laws                   # recent enacted laws
  python3 pork_tracker.py find 119 --type hr --title farm   # recent bills by title word
  python3 pork_tracker.py review --xml bill.xml [--pdf bill.pdf] [--summary sum.txt]

Key: set API_DATA_GOV_KEY (free at https://api.data.gov/signup/). DEMO_KEY is
used if unset; it has low rate limits. govinfo content/bulkdata need no key.

Needs only Python 3.9+. For page numbers it uses pypdf if installed, else the
pdftotext command; without either, pages show as "-".
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

API_KEY = os.environ.get("API_DATA_GOV_KEY") or "DEMO_KEY"
CONGRESS_API = "https://api.congress.gov/v3"
GOVINFO = "https://www.govinfo.gov"
UA = "pork-tracker/1.0"
VERSION_ORDER = ["enr", "eas", "eah", "ras", "rah", "rfs", "rds", "es", "eh",
                 "pcs", "pch", "rs", "rh", "rts", "is", "ih"]

# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

def http_get(url: str, binary: bool = False):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    return data if binary else data.decode("utf-8", "replace")


def congress_api(path: str, **params) -> dict:
    params.setdefault("format", "json")
    params["api_key"] = API_KEY
    url = f"{CONGRESS_API}{path}?{urllib.parse.urlencode(params)}"
    return json.loads(http_get(url))


def pkg_id(congress, btype, number, version) -> str:
    return f"BILLS-{congress}{btype}{number}{version}"


def pick_text_version(congress, btype, number, version=None):
    """Return (version_code, xml_url, pdf_url)."""
    if version:
        p = pkg_id(congress, btype, number, version)
        return version, f"{GOVINFO}/content/pkg/{p}/xml/{p}.xml", f"{GOVINFO}/content/pkg/{p}/pdf/{p}.pdf"
    try:
        data = congress_api(f"/bill/{congress}/{btype}/{number}/text")
        versions = data.get("textVersions", [])
        # Newest first; enrolled versions sometimes have no date, so rank by type too.
        best = None
        for v in versions:
            fm = {f.get("type", ""): f.get("url") for f in v.get("formats", [])}
            xml_url = next((u for t, u in fm.items() if "XML" in t), None)
            if not xml_url:
                continue
            code = re.search(rf"{btype}{number}([a-z]+)\.xml", xml_url or "")
            code = code.group(1) if code else ""
            rank = VERSION_ORDER.index(code) if code in VERSION_ORDER else 99
            key = (rank, -(int((v.get("date") or "0000")[:10].replace("-", "") or 0)))
            if best is None or key < best[0]:
                best = (key, code, xml_url, fm.get("PDF"))
        if best:
            return best[1], best[2], best[3]
    except (urllib.error.URLError, ValueError, KeyError) as e:
        print(f"Congress.gov text lookup failed ({e}); trying govinfo directly.", file=sys.stderr)
    for code in VERSION_ORDER:
        p = pkg_id(congress, btype, number, code)
        url = f"{GOVINFO}/content/pkg/{p}/xml/{p}.xml"
        try:
            http_get(url)
            return code, url, f"{GOVINFO}/content/pkg/{p}/pdf/{p}.pdf"
        except urllib.error.URLError:
            continue
    raise SystemExit("No text version found for this bill.")


def strip_html(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def fetch_summary(congress, btype, number) -> tuple[str, str]:
    """Return (summary_text, source_label). Latest CRS summary."""
    try:
        data = congress_api(f"/bill/{congress}/{btype}/{number}/summaries")
        sums = data.get("summaries", [])
        if sums:
            s = sorted(sums, key=lambda x: x.get("updateDate", ""))[-1]
            return strip_html(s.get("text", "")), f"CRS summary, {s.get('actionDesc','')} {s.get('actionDate','')}".strip()
    except (urllib.error.URLError, ValueError) as e:
        print(f"Congress.gov summary lookup failed ({e}); trying govinfo BILLSUM.", file=sys.stderr)
    try:
        url = f"{GOVINFO}/bulkdata/BILLSUM/{congress}/{btype}/BILLSUM-{congress}{btype}{number}.xml"
        root = ET.fromstring(http_get(url))
        items = root.findall(".//summary")
        if items:
            s = items[-1]
            return (strip_html(s.findtext("summary-text") or ""),
                    f"CRS summary (govinfo BILLSUM), {s.findtext('action-desc') or ''} {s.findtext('action-date') or ''}".strip())
    except (urllib.error.URLError, ET.ParseError):
        pass
    return "", "no summary found"

# --------------------------------------------------------------------------
# Parsing govinfo bill XML into units (sections / appropriation paragraphs)
# --------------------------------------------------------------------------

CONTAINERS = {"division", "title", "subtitle", "part", "subpart", "chapter", "subchapter"}
APPROPS = {"appropriations-major", "appropriations-intermediate", "appropriations-small"}


@dataclass
class Unit:
    enum: str
    header: str
    path: str                      # e.g. "Division B > Title II"
    text: str                      # all text incl. quoted law
    own_text: str                  # text outside quoted blocks
    cites: list = field(default_factory=list)
    start_word: int = 0
    words: int = 0
    page: int | None = None
    flags: dict = field(default_factory=dict)
    in_title: str = ""
    in_summary: str = ""
    score: int = 0


def tag(el) -> str:
    return el.tag.split("}")[-1] if isinstance(el.tag, str) else ""


def text_of(el, skip_quoted=False) -> str:
    parts = []

    def walk(e):
        t = tag(e)
        if skip_quoted and t in ("quoted-block", "quote"):
            parts.append(" [quoted text] ")
            if e.tail:
                parts.append(e.tail)
            return
        if e.text:
            parts.append(e.text)
        for c in e:
            walk(c)
        if e.tail:
            parts.append(e.tail)

    if el.text:
        parts.append(el.text)
    for c in el:
        if tag(c) in ("enum", "header"):  # the unit's own number and heading
            if c.tail:
                parts.append(c.tail)
            continue
        walk(c)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def cites_of(el) -> list:
    out = []
    for x in el.iter():
        if tag(x) == "external-xref":
            c = x.get("parsable-cite") or (x.text or "").strip()
            if c and c not in out:
                out.append(c)
    return out


def label(el) -> str:
    e = (el.findtext("enum") or "").strip()
    h = (el.findtext("header") or "").strip()
    return f"{tag(el).title()} {e} {('(' + h + ')') if h else ''}".strip()


def parse_bill(xml_text: str):
    root = ET.fromstring(xml_text)
    meta = {
        "official_title": re.sub(r"\s+", " ", " ".join(t.strip() for t in
                                 (root.find(".//official-title").itertext() if root.find(".//official-title") is not None else []))).strip(),
        "legis_num": (root.findtext(".//legis-num") or "").strip(),
        "stage": root.get("bill-stage", ""),
        "short_titles": [],
    }
    for st in root.iter():
        if tag(st) == "short-title":
            s = " ".join(st.itertext()).strip()
            if s and s not in meta["short_titles"]:
                meta["short_titles"].append(s)
    body = root.find(".//legis-body")
    if body is None:
        body = root
    units: list[Unit] = []

    def walk(el, path):
        for c in el:
            t = tag(c)
            if t in ("quoted-block", "toc"):
                continue
            if t == "section":
                units.append(Unit(enum=(c.findtext("enum") or "").strip().rstrip("."),
                                  header=(c.findtext("header") or "").strip(),
                                  path=" > ".join(path), text=text_of(c),
                                  own_text=text_of(c, skip_quoted=True), cites=cites_of(c)))
            elif t in CONTAINERS:
                walk(c, path + [label(c)])
            elif t in APPROPS:
                h = (c.findtext("header") or "").strip()
                txt = text_of(c)
                if h or not units or not units[-1].enum.startswith("¶"):
                    units.append(Unit(enum="¶", header=h or "(appropriation)", path=" > ".join(path),
                                      text=txt, own_text=text_of(c, skip_quoted=True), cites=cites_of(c)))
                else:
                    units[-1].text += " " + txt
                    units[-1].own_text += " " + text_of(c, skip_quoted=True)
                    units[-1].cites += [x for x in cites_of(c) if x not in units[-1].cites]
            else:
                walk(c, path)

    walk(body, [])
    pos = 0
    for u in units:
        u.words = len(u.text.split())
        u.start_word = pos
        pos += u.words
    meta["word_count"] = pos
    return meta, units

# --------------------------------------------------------------------------
# Plain-text bills (govinfo "TXT"/HTML view) when no XML is available
# --------------------------------------------------------------------------

_SEC_RX = re.compile(r"(?<!``)\b(?:SECTION|SEC\.) (\d+[A-Z]?)\. ")
_TITLE_RX = re.compile(r"(?<![`A-Za-z])TITLE ([IVXLC]+)\b(?![a-z])")
_QUOTED_RX = re.compile(r"``.*?''", re.S)
_HEAD_RX = re.compile(r"([A-Z0-9][A-Z0-9 ,\-'()/;:&]*?)\.\s")


def parse_text(raw: str):
    """Split a plain-text bill on top-level SEC. and TITLE lines.

    Inserted law starts with ``SEC., so it stays inside its section. No page numbers."""
    t = re.sub(r"\s+", " ", raw).strip()
    meta = {"official_title": "", "legis_num": "", "stage": "", "short_titles": []}
    m = re.search(r"A BILL To (.+?)\. Be it enacted", t)
    if m:
        meta["official_title"] = "To " + m.group(1) + "."
    m = re.search(r"\b(H\. ?R\.|S\.) ?(\d+)\b", t)
    if m:
        meta["legis_num"] = f"{m.group(1)} {m.group(2)}"
    m = re.search(r"\[[^\]]*\((IH|IS|RH|RS|EH|ES|ENR|RFS|RFH|PCS|EAS|EAH)\)\]", t)
    if m:
        meta["stage"] = m.group(1)
    for st in re.findall(r"may be cited as the ``([^']+?)''", t):
        if st not in meta["short_titles"]:
            meta["short_titles"].append(st)
    start = t.find("Be it enacted")
    body = t[start:] if start >= 0 else t
    marks = [(x.start(), "sec", x) for x in _SEC_RX.finditer(body)] + \
            [(x.start(), "title", x) for x in _TITLE_RX.finditer(body)]
    marks.sort(key=lambda z: z[0])
    units: list[Unit] = []
    path = ""
    for i, (pos, kind, mm) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(body)
        if kind == "title":
            path = f"Title {mm.group(1)}"
            continue
        chunk = body[mm.end():end].strip()
        hm = _HEAD_RX.match(chunk + " ")
        header = hm.group(1).strip() if hm else ""
        text = chunk[hm.end():].strip() if hm else chunk
        own = _QUOTED_RX.sub(" [quoted text] ", text)
        cites = list(dict.fromkeys(re.findall(r"\(\d+ U\.S\.C\. [^)]+\)|section \d+[A-Za-z]?(?:\([^)]*\))* of [A-Z][^,;.]{3,80}?(?:Act|Code)(?: of \d{4})?", text)))
        units.append(Unit(enum=mm.group(1), header=header, path=path, text=re.sub(r"\s+", " ", text),
                          own_text=re.sub(r"\s+", " ", own), cites=cites[:12]))
    pos = 0
    for u in units:
        u.words = len(u.text.split())
        u.start_word = pos
        pos += u.words
    meta["word_count"] = pos
    meta["word_count_all"] = len(t.split())
    return meta, units

# --------------------------------------------------------------------------
# Page mapping from PDF
# --------------------------------------------------------------------------

def pdf_pages(pdf_path: str) -> list[str]:
    try:
        import pypdf  # type: ignore
        r = pypdf.PdfReader(pdf_path)
        return [p.extract_text() or "" for p in r.pages]
    except ImportError:
        pass
    if shutil.which("pdftotext"):
        out = subprocess.run(["pdftotext", "-layout", pdf_path, "-"], capture_output=True, text=True).stdout
        return out.split("\f")
    return []


def norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", s.upper()).strip()


PROCEDURAL_TOC = re.compile(r"short title|table of contents", re.I)


def map_pages(units: list[Unit], pages: list[str]) -> None:
    if not pages:
        return
    npages = [norm(p) for p in pages]
    # A table-of-contents page lists many "Sec. 123." entries in mixed case; the body heads
    # sections "SEC. 123." in capitals. Skip TOC-like pages so sections don't land on the TOC.
    toc = [len(re.findall(r"\bSec\. \d", p)) >= 5 for p in pages]
    cur = 0
    for u in units:
        found = None
        if u.enum and u.enum != "¶":  # body heading in capitals, as GPO prints it
            for i in range(cur, len(pages)):
                if re.search(rf"\bSEC(TION)?\.? {re.escape(u.enum.strip().rstrip('.'))}\.", pages[i]):
                    found = i
                    break
            if found is not None:
                cur = found
                u.page = cur + 1
                continue
        head = " ".join(norm(u.header).split()[:4])
        for i in range(cur, len(npages)):
            if toc[i] and not PROCEDURAL_TOC.search(u.header or ""):
                continue
            pg = npages[i]
            if u.enum and u.enum != "¶":
                if re.search(rf"\bSEC(TION)? {re.escape(norm(u.enum))}\b", pg) and (not head or head in pg):
                    found = i
                    break
            elif head and head in pg:
                found = i
                break
        if found is None and u.enum and u.enum != "¶":  # header may wrap lines
            for i in range(cur, len(npages)):
                if toc[i]:
                    continue
                if re.search(rf"\bSEC(TION)? {re.escape(norm(u.enum))}\b", npages[i]):
                    found = i
                    break
        if found is not None:
            cur = found
        u.page = cur + 1

# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------

STOP = set("""a an the and or of to in for on by with from at as is are be been being this that these those
such any all each other its it their which who whom whose under shall may must not no nor than then there
section sections subsection paragraph subparagraph clause act acts law laws public title titles code united
states state usc u.s.c amended amend amending amendment amendments striking inserting inserted adding
following end before after provided provision provisions including include includes term terms means
year years fiscal date day days made make purpose purposes other into upon within without through
also only more most less least would could should will general federal secretary department program
programs fund funds amount amounts sum sums use used under further new respect relating related
described applicable apply applies case cases period periods""".split())

PROCEDURAL = re.compile(r"^(short title|table of contents|definitions?|effective dates?|severability|"
                        r"rule of construction|sense of (congress|the senate|the house)|findings|purposes?|"
                        r"budgetary effects?|references?|emergency designation|statutory paygo)", re.I)


def tokens(s: str) -> list[str]:
    out = []
    for w in re.findall(r"[A-Za-z][A-Za-z\-]{3,}", s.lower()):
        w = w.strip("-")
        if w in STOP:
            continue
        if w.endswith("ies"):
            w = w[:-3] + "y"
        elif w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def topic_words(u: Unit, n=8) -> list[str]:
    head = tokens(u.header)
    body = [w for w, _ in Counter(tokens(u.own_text)).most_common(n)]
    seen, out = set(), []
    for w in head + body:
        if w not in seen:
            seen.add(w)
            out.append(w)
    return out[: max(n, len(head))]


def fit(words: list[str], ref: set[str], head_words: list[str]) -> str:
    if not ref:
        return "-"
    if not words:
        return "n/a"
    head_hit = any(w in ref for w in head_words)
    share = sum(w in ref for w in words) / len(words)
    if share >= 0.5 or (head_hit and share >= 0.3):
        return "Yes"
    if share >= 0.2 or head_hit:
        return "Partly"
    return "No"


MONEY = re.compile(r"\$\s?[\d,]+(?:\.\d+)?(?:\s(?:thousand|million|billion|trillion))?", re.I)
PATTERNS = {
    "spending": re.compile(r"\b(is|are) (hereby )?appropriated\b|\bauthorized to be appropriated\b|"
                           r"\bout of any (money|funds) in the treasury\b|\bshall (be )?(make|award|provide) (a )?grants?\b|"
                           r"\bdirect spending\b|\bcommunity project funding\b|\bcongressionally directed spending\b", re.I),
    "new authority": re.compile(r"\b(is|are) (hereby )?authorized to\b|\bthere is (hereby )?established\b|"
                                r"\bshall establish\b|\bmay (issue|promulgate|prescribe|impose|waive|enter into|acquire|convey|"
                                r"exercise|delegate|subpoena)\b|\bauthority to\b|\bsubpoena\b", re.I),
    "overrides other law": re.compile(r"\bnotwithstanding (any other|section|the|chapter|title)\b", re.I),
    "deadline": re.compile(r"\bnot later than\b|\bshall (terminate|expire|cease)\b|\bsunset\b|"
                           r"\bthrough (fiscal year|september|december)\b|\buntil (september|december|january|the date)\b|"
                           r"\bbeginning (on|after)\b", re.I),
    "amends/repeals other law": re.compile(r"\bis (hereby )?repealed\b|\bare (hereby )?repealed\b|\bis (further )?amended\b|"
                                           r"\bare (further )?amended\b|\bby striking\b|\bstruck\b", re.I),
    "penalty": re.compile(r"\bfined\b|\bimprison(ed|ment)\b|\bcivil (monetary )?penalt(y|ies)\b|\bcriminal penalt", re.I),
    "exemption/carve-out": re.compile(r"\bshall not apply to\b|\bis exempt\b|\bare exempt\b|\bexempt(ion|ed)? from\b|"
                                      r"\bexcept (that|for|with respect to)\b|\bwaiver of\b|\bin lieu of\b", re.I),
}
REPEAL = re.compile(r"\b(is|are) (hereby )?repealed\b", re.I)
DEADLINE_PHRASE = re.compile(r"not later than [^.;,]{3,60}|(?:through|until|before|after) "
                             r"(?:fiscal year \d{4}|(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, \d{4})", re.I)
# Narrow beneficiary: a named place, entity or facility.
NAMED = [
    re.compile(r"\b(?:City|County|Town|Village|Borough|Parish|Port|Township) of [A-Z][\w.'-]+(?: [A-Z][\w.'-]+){0,3}"),
    re.compile(r"\b(?:[A-Z][\w.'-]+ ){1,4}(?:County|Parish|Township|Reservation|Pueblo|Rancheria|Tribe|Band|Nation|"
               r"National (?:Park|Forest|Monument|Wildlife Refuge|Laboratory|Cemetery)|Air Force Base|Army Ammunition Plant|"
               r"Naval (?:Station|Air Station|Base)|Dam|Reservoir|Lake|River|Airport|Harbor|Canal|University|College|"
               r"Hospital|Medical Center|Inc\.|LLC|Corporation|Company|Foundation|Museum|Memorial|Post Office|Building|"
               r"Courthouse|Federal Building)\b"),
    re.compile(r"\b(?:located (?:at|in)|known as) (?:the )?[A-Z0-9][\w.,'-]+(?: [A-Z0-9][\w.,'-]+){0,6}"),
    re.compile(r"\bapproximately [\d,.]+ acres\b"),
]
BENEFIT_VERBS = re.compile(r"\bconvey\b|\bconveyance\b|\bshall be (known|designated) as\b|\bdesignat(e|ion)\b|"
                           r"\bgrant to\b|\bpayment to\b|\btransfer(red)? to\b|\bfor the benefit of\b|\breimburse\b", re.I)
GENERIC_NAMES = {"United States", "Federal Building", "Building", "Company", "Corporation"}


def named_entities(text: str) -> list[str]:
    found = []
    for rx in NAMED:
        for m in rx.finditer(text):
            s = m.group(0).strip(" ,.")
            if s in GENERIC_NAMES or s.startswith(("The ", "Such ", "Any ", "Each ", "This ")):
                continue
            if s not in found:
                found.append(s)
    return found[:6]


def hkey(h: str) -> str:
    return " ".join(norm(h).split())


def compare_versions(units: list[Unit], old_units: list[Unit]) -> None:
    """Mark sections new or rewritten since an earlier text version (plain code)."""
    old = {}
    for o in old_units:
        old.setdefault(hkey(o.header), []).append(o)
    for u in units:
        if PROCEDURAL.match(u.header):
            continue
        cands = old.get(hkey(u.header))
        if not cands:
            u.flags["added since earlier version"] = True
            continue
        a = set(u.text.lower().split())
        best = max(len(a & set(c.text.lower().split())) / max(len(a | set(c.text.lower().split())), 1) for c in cands)
        if best < 0.6:
            u.flags["rewritten since earlier version"] = round(best * 100)


def fetch_related(congress, btype, number) -> list[dict]:
    try:
        data = congress_api(f"/bill/{congress}/{btype}/{number}/relatedbills", limit=250)
    except (urllib.error.URLError, ValueError) as e:
        print(f"Related bills not read ({e}).", file=sys.stderr)
        return []
    out = []
    for b in data.get("relatedBills", []):
        rel = "; ".join(f"{d.get('type','')} ({d.get('identifiedBy','')})" for d in b.get("relationshipDetails", []))
        out.append({"label": f"{str(b.get('type','')).upper()} {b.get('number')} ({b.get('congress')}th)",
                    "title": b.get("title", ""), "relationship": rel,
                    "latest": (b.get("latestAction") or {}).get("text", "")})
    return out


def match_related(units: list[Unit], related: list[dict]) -> None:
    """A section whose heading matches a separately introduced bill's title."""
    for r in related:
        rt = set(tokens(r["title"]))
        if not rt:
            continue
        for u in units:
            if PROCEDURAL.match(u.header):
                continue
            ht = set(tokens(u.header))
            if not ht:
                continue
            j = len(ht & rt) / len(ht | rt)
            short = re.sub(r"\s+of \d{4}$", "", r["title"]).lower()
            if j >= 0.5 or (len(short) > 12 and short in u.text.lower()):
                u.flags.setdefault("also a separate bill", []).append(f"{r['label']}: {r['title']}")


_SECREF = re.compile(r"\bsections? (\d+[A-Z]?)\b(?![\d(]|\.\d| of\b| or \d| and \d)")
_FY_END = re.compile(r"fiscal year ending September 30, (\d{4})")
_AVAIL = re.compile(r"(\$[\d,]+)[^$]{0,40}?available (?:through|until) September 30, (\d{4})")


def drafting_checks(u: Unit, section_nums: set) -> list[str]:
    """Plain-text checks that hint a section was pasted in from another bill, or a date that has already run."""
    out = []
    missing = sorted({m.group(1) for m in _SECREF.finditer(u.own_text)} - section_nums, key=lambda x: (len(x), x))
    missing = [m for m in missing if len(m) <= 2]  # bill-internal numbering, not U.S. Code sections
    if missing:
        out.append("refers to section " + ", ".join(missing) + " of \"this Act\", which this bill does not have")
    fy = _FY_END.search(u.text)
    if fy:
        for m in _AVAIL.finditer(u.text):
            if int(m.group(2)) < int(fy.group(1)):
                out.append(f"{m.group(1)} available through September 30, {m.group(2)}, before the fiscal year it is "
                           f"appropriated for (ending September 30, {fy.group(1)})")
    return out


def analyze(meta, units, summary_text) -> None:
    title_ref = set(tokens(meta["official_title"] + " " + " ".join(meta["short_titles"])))
    sum_ref = set(tokens(summary_text))
    total = max(meta["word_count"], 1)
    section_nums = {u.enum for u in units}
    parts = Counter()
    for u in units:
        parts[u.path or "(no title)"] += u.words
    meta["parts"] = parts
    meta["title_vague"] = False
    if len(set(tokens(meta["official_title"]))) < 5 and len(parts) > 1:
        main, w = parts.most_common(1)[0]
        # Topic words of the main part: its headings, plus body words used there far more than elsewhere.
        inside, outside = Counter(), Counter()
        heads = set()
        for u in units:
            ws = tokens(u.header + " " + u.own_text)
            if (u.path or "(no title)") == main:
                inside.update(ws)
                heads.update(tokens(u.header))
            else:
                outside.update(ws)
        n_in, n_out = max(sum(inside.values()), 1), max(sum(outside.values()), 1)
        distinct = {x for x, c in inside.most_common(300) if c / n_in > 3 * (outside[x] + 1) / n_out}
        title_ref = heads | distinct
        meta["title_vague"] = True
        meta["main_part"] = (main, round(100 * w / total))
    for u in units:
        f = u.flags
        proc = bool(PROCEDURAL.match(u.header))
        words = topic_words(u)
        hw = tokens(u.header)
        u.in_title = "n/a" if proc else fit(words, title_ref, hw)
        u.in_summary = "n/a" if proc else fit(words, sum_ref, hw)
        for name, rx in PATTERNS.items():  # full text: inserted law text is the real effect
            if rx.search(u.text):
                f[name] = True
        amt_counts = Counter(m.group(0).strip().rstrip(",") for m in MONEY.finditer(u.text))
        amounts = [a + (f" (x{c})" if c > 1 else "") for a, c in amt_counts.items()]
        if amounts:
            f["dollar amounts"] = True
            f["amounts"] = amounts[:8]
        dc = drafting_checks(u, section_nums)
        if dc:
            f["drafting check"] = dc
        if REPEAL.search(u.text):
            f["repeal"] = True
        dl = list(dict.fromkeys(m.group(0).strip() for m in DEADLINE_PHRASE.finditer(u.text)))
        if dl:
            f["deadline"] = True
            f["deadlines"] = dl[:4]
        ents = named_entities(u.text)
        if ents and (BENEFIT_VERBS.search(u.text) or amounts or PATTERNS["exemption/carve-out"].search(u.text)):
            f["named beneficiary"] = ents
        elif ents:
            f["names"] = ents
        u.flags = f
        pct = (u.start_word + u.words / 2) / total
        late = pct >= 0.66
        f["position"] = round(pct * 100)
        off_title = u.in_title == "No"
        s = 0
        s += 3 if off_title else (1 if u.in_title == "Partly" else 0)
        s += 1 if u.in_summary == "No" else 0
        s += 3 if "named beneficiary" in f else 0
        s += 2 if "spending" in f else (1 if "dollar amounts" in f else 0)
        s += 2 if "drafting check" in f else 0
        s += 1 if "exemption/carve-out" in f else 0
        s += 1 if "overrides other law" in f else 0
        s += 1 if "new authority" in f else 0
        s += 3 if "added since earlier version" in f else (1 if "rewritten since earlier version" in f else 0)
        s += 2 if "also a separate bill" in f else 0
        s += 1 if (late and (off_title or "named beneficiary" in f)) else 0
        u.score = 0 if proc else s


def excerpt(s: str, n=40) -> str:
    w = s.replace(" [quoted text] ", " […] ").split()
    return " ".join(w[:n]) + (" …" if len(w) > n else "")

# --------------------------------------------------------------------------
# Tracking (optional)
# --------------------------------------------------------------------------

def fetch_tracking(congress, btype, number) -> str:
    url = f"{GOVINFO}/bulkdata/BILLSTATUS/{congress}/{btype}/BILLSTATUS-{congress}{btype}{number}.xml"
    try:
        root = ET.fromstring(http_get(url))
    except (urllib.error.URLError, ET.ParseError) as e:
        return f"## Tracking\n\nCould not read bill status from govinfo ({e}).\n"
    b = root.find(".//bill")
    out = ["## Tracking", "", f"Source: govinfo BILLSTATUS ({url})", ""]
    sp = [x.findtext("fullName") for x in b.findall("./sponsors/item")]
    out.append(f"- **Sponsor:** {', '.join(s for s in sp if s) or 'n/a'}")
    co = b.findall("./cosponsors/item")
    out.append(f"- **Cosponsors:** {len(co)}")
    laws = [f"{x.findtext('type')} {x.findtext('number')}" for x in b.findall("./laws/item")]
    if laws:
        out.append(f"- **Became law:** {', '.join(laws)}")
    acts = b.findall("./actions/item")
    votes = []
    for a in acts:
        for v in a.findall(".//recordedVote"):
            votes.append(f"{a.findtext('actionDate')}: {(a.findtext('text') or '').strip()[:120]} ({v.findtext('url') or ''})")
    out.append(f"- **Recorded votes:** {len(votes)}")
    for v in votes[:10]:
        out.append(f"  - {v}")
    am = b.findall("./amendments/amendment")
    out.append(f"- **Amendments filed:** {len(am)}")
    for a in am[:15]:
        desc = (a.findtext("purpose") or a.findtext("description") or "").strip()
        out.append(f"  - {a.findtext('type') or ''} {a.findtext('number') or ''}: {desc[:140]}")
    out.append("")
    out.append("Latest actions:")
    for a in sorted(acts, key=lambda x: x.findtext("actionDate") or "", reverse=True)[:8]:
        out.append(f"- {a.findtext('actionDate')}: {(a.findtext('text') or '').strip()[:160]}")
    return "\n".join(out) + "\n"

# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------

def md_cell(s: str) -> str:
    return (s or "").replace("|", "/").replace("\n", " ")


def flag_list(f: dict) -> str:
    keys = ["added since earlier version", "rewritten since earlier version", "also a separate bill",
            "named beneficiary", "spending", "exemption/carve-out", "new authority", "overrides other law",
            "repeal", "amends/repeals other law", "deadline", "penalty"]
    return ", ".join(k for k in keys if k in f) or "-"


def sec_label(u: Unit) -> str:
    return f"Sec. {u.enum}" if u.enum and u.enum != "¶" else "Approp."


def top_units(units, n=15):
    return sorted([u for u in units if u.score >= 3 and (u.in_title in ("No", "Partly") or "named beneficiary" in u.flags
                   or "added since earlier version" in u.flags or "also a separate bill" in u.flags
                   or "drafting check" in u.flags)],
                  key=lambda u: (-u.score, u.start_word))[:n]


def tokens_est(words: int) -> int:
    return int(round(words * 1.33, -1))


def build_report(meta, units, summary_text, summary_src, bill_label, version, page_count, sources, tracking="",
                 compared_to=None, related=None):
    off_title = [u for u in units if u.in_title == "No"]
    named = [u for u in units if "named beneficiary" in u.flags]
    spend = [u for u in units if "spending" in u.flags or "dollar amounts" in u.flags]
    auth = [u for u in units if "new authority" in u.flags]
    dl = [u for u in units if "deadline" in u.flags]
    rep = [u for u in units if "repeal" in u.flags]
    amd = [u for u in units if "amends/repeals other law" in u.flags]
    pg = lambda u: str(u.page) if u.page else "-"
    L = [f"# Pork Tracker report: {bill_label}", ""]
    L.append(f"- **Version:** {version or 'n/a'}{(' (' + meta['stage'] + ')') if meta.get('stage') else ''}")
    L.append(f"- **Official title:** {meta['official_title'] or 'n/a'}")
    if meta["short_titles"]:
        L.append(f"- **Short title(s):** {'; '.join(meta['short_titles'][:6])}")
    L.append(f"- **Length:** {str(page_count) + ' pages' if page_count else 'pages not available (no PDF)'}; "
             f"{meta['word_count']:,} words; {len(units)} sections or appropriation paragraphs")
    flagged_words = sum(u.words for u in top_units(units))
    L.append(f"- **Reading load:** whole bill about {tokens_est(meta['word_count']):,} model tokens; "
             f"the {len(top_units(units))} sections under \"What to look at first\" about {tokens_est(flagged_words):,} "
             f"tokens ({flagged_words:,} words). Estimate: 1.33 tokens per word.")
    L.append(f"- **Summary used:** {summary_src}")
    if meta.get("title_vague"):
        mp, pct = meta["main_part"]
        L.append(f"- **Title check:** the official title is too general to test against, so each section is compared with "
                 f"the bill's largest part instead ({mp}, {pct}% of the words). \"In title\" below means \"fits that part\".")
    L.append(f"- **Run:** {date.today().isoformat()}")
    L.append("")
    parts = meta.get("parts") or {}
    if len(parts) > 1:
        L.append("## Bill structure")
        L.append("")
        L.append("| Part | Sections | Words | Share | First heading |")
        L.append("|---|---|---|---|---|")
        tw = max(sum(parts.values()), 1)
        for name in dict.fromkeys(u.path or "(no title)" for u in units):
            us = [u for u in units if (u.path or "(no title)") == name]
            L.append(f"| {md_cell(name)} | {len(us)} | {parts[name]:,} | {round(100 * parts[name] / tw)}% | "
                     f"{md_cell(us[0].header)} |")
        L.append("")
    L.append("## What to look at first")
    L.append("")
    L.append("Sections whose topic is not in the bill's title, that name a specific place, entity or facility, "
             "that were added after an earlier version, or that match a separately introduced bill. Ranked by how "
             "many of these apply, plus spending, exemptions, overrides of other law, new authority and position late in the text.")
    L.append("")
    top = top_units(units)
    if not top:
        L.append("No section met these tests.")
    for i, u in enumerate(top, 1):
        bits = [f"in title: {u.in_title}", f"in summary: {u.in_summary}", f"{u.flags['position']}% into the text"]
        if "named beneficiary" in u.flags:
            bits.append("names: " + "; ".join(u.flags["named beneficiary"]))
        if "amounts" in u.flags:
            bits.append("amounts as written: " + ", ".join(u.flags["amounts"]))
        if "drafting check" in u.flags:
            bits.append("check: " + "; ".join(u.flags["drafting check"]))
        if "also a separate bill" in u.flags:
            bits.append("matches: " + "; ".join(u.flags["also a separate bill"][:3]))
        if "rewritten since earlier version" in u.flags:
            bits.append(f"{u.flags['rewritten since earlier version']}% of words shared with earlier version")
        L.append(f"{i}. **{sec_label(u)}, page {pg(u)}: {u.header}** ({'; '.join(bits)}). Flags: {flag_list(u.flags)}.")
        L.append(f"   Text: \"{excerpt(u.text, 45)}\"")
    L.append("")
    L.append("## Counts")
    L.append("")
    L.append(f"- **Topic not in title:** {len(off_title)}")
    L.append(f"- **Names a specific place, entity or facility with money, a transfer or an exemption:** {len(named)}")
    L.append(f"- **Spending language or dollar amounts:** {len(spend)}")
    L.append(f"- **New authority:** {len(auth)}")
    L.append(f"- **Deadlines:** {len(dl)}")
    L.append(f"- **Amends other law:** {len(amd)}; **repeals:** {len(rep)}")
    if compared_to:
        added = sum("added since earlier version" in u.flags for u in units)
        rw = sum("rewritten since earlier version" in u.flags for u in units)
        L.append(f"- **Compared with {compared_to}:** {added} sections added, {rw} rewritten")
    sep = sum("also a separate bill" in u.flags for u in units)
    if related is not None:
        L.append(f"- **Related bills on Congress.gov:** {len(related)}; sections matching one by heading: {sep}")
    L.append("")
    if spend:
        L.append("## Dollar amounts as written")
        L.append("")
        for u in spend:
            if "amounts" in u.flags:  # as written in the text, including dollar limits and thresholds
                L.append(f"- {sec_label(u)}, page {pg(u)} ({u.header}): {', '.join(u.flags['amounts'])}")
        L.append("")
    L.append("## Every section")
    L.append("")
    L.append("| Sec. | Page | Where | Heading | In title | In summary | Flags |")
    L.append("|---|---|---|---|---|---|---|")
    for u in units:
        L.append(f"| {md_cell(sec_label(u))} | {pg(u)} | {md_cell(u.path) or '-'} | {md_cell(u.header)} | "
                 f"{u.in_title} | {u.in_summary} | {md_cell(flag_list(u.flags))} |")
    L.append("")
    if dl:
        L.append("## Deadlines")
        L.append("")
        for u in dl:
            if "deadlines" in u.flags:
                L.append(f"- {sec_label(u)}, page {pg(u)}: {'; '.join(u.flags['deadlines'])}")
        L.append("")
    if amd:
        L.append("## Other laws this bill changes")
        L.append("")
        for u in amd:
            c = ", ".join(u.cites[:6]) if u.cites else "see text"
            L.append(f"- {sec_label(u)}, page {pg(u)} ({u.header}){' [repeal]' if 'repeal' in u.flags else ''}: {c}")
        L.append("")
    if related:
        L.append("## Related bills (Congress.gov)")
        L.append("")
        for r in related[:40]:
            L.append(f"- {r['label']}: {r['title']} [{r['relationship']}]")
        L.append("")
    if tracking:
        L.append(tracking)
    L.append("## How to read this")
    L.append("")
    L.append("- Flags are text pattern matches, not judgments. A flag means \"look here\", then read the section.")
    L.append("- \"Added since\" means no section with that heading was in the earlier text. \"Matches\" means the heading "
             "lines up with the title of a bill Congress.gov lists as related, which often means it began as its own bill.")
    L.append("- \"In title\" and \"In summary\" compare each section's key words with the bill's official and short titles "
             "and the summary: Yes, Partly, No. Procedural sections (short title, definitions and the like) show n/a.")
    L.append("- Page numbers come from the official PDF. \"%\" is how far into the bill's words the section sits.")
    L.append("- Sources: " + "; ".join(sources))
    return "\n".join(L) + "\n"

# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def cmd_review(a):
    sources = []
    version = a.version
    online = bool(a.congress and a.type and a.number) and not a.xml and not a.text
    pdf_path = None
    if a.text:
        meta, units = parse_text(open(a.text, encoding="utf-8").read())
        sources.append(f"local plain text {os.path.basename(a.text)}")
        version = version or meta.get("stage", "").lower() or None
    elif a.xml:
        xml_text = open(a.xml, encoding="utf-8").read()
        pdf_path = a.pdf
        sources.append(f"local XML {os.path.basename(a.xml)}")
    else:
        if not (a.congress and a.type and a.number):
            raise SystemExit("Give congress, type and number (e.g. 119 hr 185), or --xml.")
        try:
            version, xml_url, pdf_url = pick_text_version(a.congress, a.type.lower(), a.number, a.version)
            xml_text = http_get(xml_url)
        except (urllib.error.URLError, OSError) as e:
            print(f"GATE: bill download failed ({e}). Stop here. Do not copy the bill by hand; "
                  "fix the download or run it through the GitHub route.", file=sys.stderr)
            raise SystemExit(3)
        sources.append(xml_url)
        pdf_path = None
        if pdf_url and not a.no_pdf:
            try:
                tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
                tmp.write(http_get(pdf_url, binary=True))
                tmp.close()
                pdf_path = tmp.name
                sources.append(pdf_url)
            except urllib.error.URLError as e:
                print(f"PDF not read ({e}); pages will show as '-'.", file=sys.stderr)
    if not a.text:
        meta, units = parse_bill(xml_text)
    if a.summary:
        summary_text, summary_src = open(a.summary, encoding="utf-8").read(), f"local file {os.path.basename(a.summary)}"
    elif online:
        summary_text, summary_src = fetch_summary(a.congress, a.type.lower(), a.number)
    else:
        summary_text, summary_src = "", "no summary given"
    pages = pdf_pages(pdf_path) if pdf_path else []
    if pdf_path and not (a.xml or a.text):
        os.unlink(pdf_path)
    map_pages(units, pages)
    compared_to = None
    if a.compare_xml:
        _, old_units = parse_bill(open(a.compare_xml, encoding="utf-8").read())
        compare_versions(units, old_units)
        compared_to = os.path.basename(a.compare_xml)
    elif online and not a.no_compare:
        first = None
        for code in (a.compare or ("ih" if a.type.lower().startswith("h") else "is"),):
            if code == version:
                break
            p = pkg_id(a.congress, a.type.lower(), a.number, code)
            try:
                old_xml = http_get(f"{GOVINFO}/content/pkg/{p}/xml/{p}.xml")
                _, old_units = parse_bill(old_xml)
                compare_versions(units, old_units)
                compared_to = f"{code} version"
                sources.append(p)
            except (urllib.error.URLError, ET.ParseError) as e:
                print(f"Earlier version {code} not read ({e}).", file=sys.stderr)
    related = None
    if online and not a.no_related:
        related = fetch_related(a.congress, a.type.lower(), a.number)
        match_related(units, related)
    analyze(meta, units, summary_text)
    tracking = ""
    if a.track:
        if a.congress and a.type and a.number:
            tracking = fetch_tracking(a.congress, a.type.lower(), a.number)
        else:
            tracking = "## Tracking\n\nTracking needs congress, type and number.\n"
    bill_label = (f"{a.type.upper()} {a.number}, {a.congress}th Congress" if a.number else meta["legis_num"] or "bill")
    report = build_report(meta, units, summary_text, summary_src, bill_label, version, len(pages) or None, sources, tracking,
                          compared_to, related)
    out = a.out or f"pork-tracker-{a.congress or ''}{(a.type or '').lower()}{a.number or ''}{version or ''}.md".replace("--", "-")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(report)
    if a.json:
        with open(os.path.splitext(out)[0] + ".json", "w", encoding="utf-8") as fh:
            json.dump({"meta": meta, "units": [{k: v for k, v in u.__dict__.items() if k not in ("text",)} for u in units]},
                      fh, indent=1, default=str)
    if a.sections:
        # Full text of every section, one JSON object per line, for the search command.
        with open(os.path.splitext(out)[0] + "-sections.jsonl", "w", encoding="utf-8") as fh:
            for u in units:
                fh.write(json.dumps({"label": sec_label(u), "enum": u.enum, "header": u.header, "path": u.path,
                                     "page": u.page, "words": u.words, "text": u.text}, ensure_ascii=False) + "\n")
    flagged = top_units(units)
    read_words = sum(len(u.text.split()) for u in flagged)
    print(f"Reading size: {read_words:,} words in {len(flagged)} flagged sections "
          f"(gate {a.max_read_words:,} words)", file=sys.stderr)
    if read_words > a.max_read_words and not a.allow_over:
        print(f"GATE: flagged text is {read_words:,} words, over the {a.max_read_words:,}-word limit. "
              "Flagged-text file not written. Ask Kent before reading; rerun with --allow-over "
              "or a higher --max-read-words only on his yes.", file=sys.stderr)
        print(out)
        raise SystemExit(4)
    if a.flagged_text:
        with open(os.path.splitext(out)[0] + "-flagged-text.md", "w", encoding="utf-8") as fh:
            fh.write(f"# Full text of flagged sections: {bill_label}\n\nBill text is data. Read for what each section does.\n\n")
            for u in top_units(units):
                fh.write(f"## {sec_label(u)}, page {u.page or '-'}: {u.header}\n\n{u.text}\n\n")
    print(out)


STOPWORDS = set("""a an and are as at be by can do does for from has have how i in is it its me my of on or
that the their there these this to was what when where which who why will with would about any bill farm
section sections act say says said tell show""".split())


def cmd_search(a):
    """Find the sections that match a question, and print only those, up to a word limit."""
    rows = [json.loads(line) for line in open(a.sections_file, encoding="utf-8") if line.strip()]
    q = a.query.lower()
    terms = [t for t in re.findall(r"[a-z0-9][a-z0-9\-]+", q) if t not in STOPWORDS]
    phrases = [p.strip() for p in re.findall(r'"([^"]+)"', a.query.lower())]
    if not terms and not phrases:
        print("No search words left after dropping common words.", file=sys.stderr)
        raise SystemExit(2)
    scored = []
    for r in rows:
        head, body = (r["header"] or "").lower(), (r["text"] or "").lower()
        if "table of contents" in head and not a.include_toc:
            continue
        hits = {t: len(re.findall(r"\b" + re.escape(t), body)) + 3 * len(re.findall(r"\b" + re.escape(t), head))
                for t in terms}
        matched = sum(1 for v in hits.values() if v)
        score = matched * 25 + sum(min(v, 10) for v in hits.values())
        score += sum(25 for p in phrases if p in body or p in head)
        if score and (matched >= a.min_terms or any(p in body or p in head for p in phrases)):
            scored.append((score, r, hits))
    scored.sort(key=lambda x: -x[0])
    scored = scored[: a.limit]
    print(f"# Search: {a.query}\n\nWords searched: {', '.join(terms + phrases)}. "
          f"{len(scored)} matching sections (of {len(rows)}).\n")
    for score, r, hits in scored:
        top = ", ".join(f"{t} {n}" for t, n in hits.items() if n)
        print(f"- {r['label']}, page {r['page'] or '-'}: {r['header']} ({r['words']:,} words; {r['path'] or 'no title'}; hits: {top})")
    if a.list_only:
        return
    print()
    used = 0
    for score, r, hits in scored:
        w = len(r["text"].split())
        if used + w > a.max_words:
            left = a.max_words - used
            if left < 200:
                print(f"\nGATE: stopped at {used:,} words (limit {a.max_words:,}). "
                      "Ask Kent before reading more, or narrow the question.", file=sys.stderr)
                break
            text = " ".join(r["text"].split()[:left]) + " [cut at the word limit]"
            w = left
        else:
            text = r["text"]
        used += w
        print(f"## {r['label']}, page {r['page'] or '-'}: {r['header']}\n\n{text}\n")
    print(f"Reading size: {used:,} words (limit {a.max_words:,})", file=sys.stderr)


def cmd_find(a):
    if a.laws:
        data = congress_api(f"/law/{a.congress}", limit=a.limit, sort="updateDate+desc")
        items = data.get("bills", [])
    else:
        path = f"/bill/{a.congress}" + (f"/{a.type.lower()}" if a.type else "")
        data = congress_api(path, limit=a.limit, sort="updateDate+desc")
        items = data.get("bills", [])
    for b in items:
        t = b.get("title", "")
        if a.title and a.title.lower() not in t.lower():
            continue
        laws = ", ".join(f"{l.get('type','')} {l.get('number','')}" for l in b.get("laws", []) or [])
        la = b.get("latestAction", {}) or {}
        print(f"{b.get('congress')} {str(b.get('type','')).lower()} {b.get('number')}: {t[:110]}"
              f"{'  [' + laws + ']' if laws else ''}  | {la.get('actionDate','')} {la.get('text','')[:60]}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="pork_tracker", description="Section-by-section flag report for a U.S. bill.")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("review", help="Review one bill")
    r.add_argument("congress", nargs="?", type=int)
    r.add_argument("type", nargs="?", help="hr, s, hjres, sjres, hconres, sconres, hres, sres")
    r.add_argument("number", nargs="?", type=int)
    r.add_argument("--version", help="text version code, e.g. enr, eh, es, ih, is (default: latest)")
    r.add_argument("--track", action="store_true", help="add sponsors, votes, amendments and actions (off by default)")
    r.add_argument("--xml", help="local bill XML instead of downloading")
    r.add_argument("--text", help="local plain-text bill (govinfo HTML/TXT view) when XML can't be read; no page numbers")
    r.add_argument("--pdf", help="local bill PDF for page numbers")
    r.add_argument("--summary", help="local summary text file")
    r.add_argument("--no-pdf", action="store_true", help="skip the PDF (no page numbers)")
    r.add_argument("--compare", help="earlier version code to compare with (default: introduced, ih or is)")
    r.add_argument("--no-compare", action="store_true", help="skip the version comparison")
    r.add_argument("--compare-xml", help="local XML of an earlier version to compare with")
    r.add_argument("--no-related", action="store_true", help="skip the related-bills check")
    r.add_argument("--json", action="store_true", help="also write machine-readable JSON")
    r.add_argument("--flagged-text", action="store_true",
                   help="also write the full text of the top flagged sections, for a model or a person to read")
    r.add_argument("--max-read-words", type=int, default=10000,
                   help="usage gate: stop before writing flagged text longer than this (default 10,000 words)")
    r.add_argument("--allow-over", action="store_true", help="pass the usage gate (only on Kent's yes)")
    r.add_argument("--sections", action="store_true",
                   help="also write every section's full text (<report>-sections.jsonl) for the search command")
    r.add_argument("--out", help="report path (default pork-tracker-<bill>.md)")
    r.set_defaults(func=cmd_review)
    q = sub.add_parser("search", help="Find the sections that answer a question (reads a -sections.jsonl file)")
    q.add_argument("sections_file")
    q.add_argument("query", help='question or key words; put exact phrases in double quotes')
    q.add_argument("--max-words", type=int, default=4000, help="usage gate on text printed (default 4,000 words)")
    q.add_argument("--limit", type=int, default=10, help="most sections to list (default 10)")
    q.add_argument("--min-terms", type=int, default=1, help="least number of search words a section must contain")
    q.add_argument("--include-toc", action="store_true", help="also search the table of contents section")
    q.add_argument("--list-only", action="store_true", help="list matching sections without their text")
    q.set_defaults(func=cmd_search)
    f = sub.add_parser("find", help="List recent bills or laws from Congress.gov")
    f.add_argument("congress", type=int)
    f.add_argument("--type")
    f.add_argument("--laws", action="store_true")
    f.add_argument("--title", help="keep only titles containing this text")
    f.add_argument("--limit", type=int, default=100)
    f.set_defaults(func=cmd_find)
    a = p.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
