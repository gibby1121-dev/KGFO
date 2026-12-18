"""Self-test for bill_audit.py on a made-up sample bill (not a real bill).
Run: python3 -I tests/run_tests.py   (from the bill-audit folder or anywhere)"""
import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import bill_audit as pt

xml = open(os.path.join(HERE, "sample_bill.xml")).read()
meta, units = pt.parse_bill(xml)
assert [u.enum for u in units] == ["1", "2", "3", "4", "5", "6"], [u.enum for u in units]
assert meta["short_titles"] == ["Rural Broadband for Farms Act"]
assert units[3].path.startswith("Division B")

# page mapping on fake PDF page text
pages = ["H.R. 9999 SECTION 1. SHORT TITLE. SEC. 2. RURAL BROADBAND GRANTS.", "SEC. 3. REPORT ON BROADBAND COVERAGE.",
         "DIVISION B SEC. 4. LAND CONVEYANCE, EXAMPLE COUNTY, IOWA.", "SEC. 5. EXEMPTION FOR CERTAIN VESSEL OPERATORS. SEC. 6. REPEAL OF REPORTING REQUIREMENT."]
pt.map_pages(units, pages)
assert [u.page for u in units] == [1, 1, 2, 3, 4, 4], [u.page for u in units]

# version compare: division B is new since the introduced text
_, old = pt.parse_bill(open(os.path.join(HERE, "sample_bill_introduced.xml")).read())
pt.compare_versions(units, old)
assert all("added since earlier version" in u.flags for u in units[3:])
assert not any("added since earlier version" in u.flags for u in units[:3])

# related bill trace
pt.match_related(units, [{"label": "H.R. 1111 (119th)", "title": "Example County Iowa Land Conveyance Act",
                          "relationship": "Related bill (CRS)", "latest": ""}])
assert "also a separate bill" in units[3].flags

summary = open(os.path.join(HERE, "sample_summary.txt")).read()
pt.analyze(meta, units, summary)
by = {u.enum: u for u in units}
assert by["2"].flags["amounts"] == ["$50,000,000"]
assert "named beneficiary" in by["4"].flags and "overrides other law" in by["4"].flags
assert "exemption/carve-out" in by["5"].flags and "named beneficiary" in by["5"].flags
assert "repeal" in by["6"].flags
assert by["1"].in_title == "n/a" and by["4"].in_title == "No" and by["2"].in_title in ("Yes", "Partly")
top = pt.top_units(units)
assert top[0].enum == "4", [u.enum for u in top]
rep = pt.build_report(meta, units, summary, "sample", "H.R. 9999 (sample)", "enr", 4, ["sample"], "", "introduced", [])
assert "What to look at first" in rep and "4 pages" in rep
# --- programs, "amends" tags, long-section split, search by program, show ---
import contextlib, io, json
filler = " ".join(["farmland"] * 2100)
long_xml = f"""<bill><legis-body>
<section><enum>1.</enum><header>Short title</header><text>This Act may be cited as the Sample Farm Act.</text></section>
<section><enum>2101.</enum><header>Conservation reserve</header>
<subsection><enum>(a)</enum><header>In general</header><text>Section 1231(a) of the Food Security Act of 1985 (16 U.S.C. 3831(a)) is amended by striking 2023 and inserting 2031. {filler}</text></subsection>
<subsection><enum>(b)</enum><header>Easements</header><text>Section 1265B of the Food Security Act of 1985 (16 U.S.C. 3865b) is amended by adding at the end the following: <quoted-block><paragraph><enum>(9)</enum><text>Land under section 1116 of the Agricultural Act of 2014 is not eligible.</text></paragraph></quoted-block>. {filler}</text></subsection>
</section>
<section><enum>11005.</enum><header>Limitation on farm program participation</header><text>The Federal Crop Insurance Act (7 U.S.C. 1501 et seq.) is amended— (1) in section 508B(f), by striking 2019 and inserting 2027; and (2) in section 457.8 of title 7, Code of Federal Regulations, nothing.</text></section>
</legis-body></bill>"""
long_xml = long_xml.replace("</legis-body>", f"""<section><enum>2701.</enum><header>Forest conservation easement program</header>
<text>Title XII of the Food Security Act of 1985 (16 U.S.C. 3801 et seq.) is amended— (1) by redesignating subtitle I as subtitle J; and (2) by inserting after subtitle H the following: <quoted-block><subtitle><enum>I</enum><header>Forest Conservation Easement Program</header>
<section><enum>1267.</enum><header>Establishment and purposes</header><text>The Secretary shall establish a program. {filler}</text></section>
<section><enum>1267A.</enum><header>Definitions</header><text>In this subtitle: {filler}</text></section>
</subtitle><after-quoted-block>.</after-quoted-block></quoted-block>.</text></section>
</legis-body>""")
_, lu = pt.parse_bill(long_xml)
pt.tag_amends(lu)
lb = {u.enum: u for u in lu}
assert lb["2101"].amends == ["Food Security Act of 1985 sec. 1231 (CRP)", "Food Security Act of 1985 sec. 1265B (ACEP)"], lb["2101"].amends
assert lb["11005"].amends == ["Federal Crop Insurance Act sec. 508B (Crop insurance, STAX)"], lb["11005"].amends
assert lb["2101"].words > pt.SPLIT_WORDS and [p["enum"] for p in lb["2101"].parts] == ["a", "b"]
rows = pt.section_rows(lu)
labels = [r["label"] for r in rows]
assert labels == ["Sec. 1", "Sec. 2101", "Sec. 2101(a)", "Sec. 2101(b)", "Sec. 11005",
                  "Sec. 2701", "Sec. 2701(lead)", "Sec. 2701(1267)", "Sec. 2701(1267A)"], labels
assert rows[-1]["header"] == "Forest conservation easement program: new sec. 1267A, Definitions", rows[-1]["header"]
assert rows[2]["programs"] == ["CRP"] and rows[3]["programs"] == ["ACEP"], (rows[2]["programs"], rows[3]["programs"])
sf = os.path.join(tempfile.gettempdir(), "bill-audit-sample-sections.jsonl")
with open(sf, "w") as fh:
    for r in rows:
        fh.write(json.dumps(r) + "\n")

def run(*args):
    buf, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
        try:
            pt.main(list(args))
        except SystemExit as e:
            code = e.code or 0
    return code, buf.getvalue(), err.getvalue()

code, out, _ = run("search", sf, "What changed in CRP?", "--list-only")
assert code == 0 and "Program: CRP = Food Security Act of 1985 sec. 1231-1235A" in out, out
assert "- Sec. 2101(a)" in out and "amends CRP" in out and "- Sec. 2101," not in out, out
code, out, _ = run("search", sf, "ARC payments", "--list-only")
assert "Program: ARC" in out and "No section of this bill amends it." in out and "Sec. 2101(b)" not in out, out  # 1116 sits inside quoted text: not an amendment
code, out, err = run("show", sf, "2101")
assert code == 4 and "Sec. 2101(a)" in out and "GATE" in err, (code, out[:300], err)
code, out, err = run("show", sf, "Sec. 2101(a)")
assert code == 0 and "Section 1231(a)" in out and "Amends: Food Security Act of 1985 sec. 1231 (CRP)" in out, out[:400]
code, out, err = run("show", sf, "2701")
assert code == 4 and "- Sec. 2701(1267A)" in out, out[:500]
code, out, err = run("show", sf, "2701(1267A)")
assert code == 0 and "In this subtitle" in out
code, out, _ = run("search", sf, "forest easement definitions", "--list-only")
assert "Sec. 2701(1267A)" in out and "- Sec. 2701," not in out, out
code, out, err = run("show", sf, "11005")
assert code == 0 and "508B" in out
out = os.path.join(tempfile.gettempdir(), "bill-audit-sample-report.md")
open(out, "w").write(rep)
print("All checks passed. Sample report:", out)
