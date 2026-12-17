"""Self-test for pork_tracker.py on a made-up sample bill (not a real bill).
Run: python3 -I tests/run_tests.py   (from the pork-tracker folder or anywhere)"""
import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import pork_tracker as pt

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
out = os.path.join(tempfile.gettempdir(), "pork-tracker-sample-report.md")
open(out, "w").write(rep)
print("All checks passed. Sample report:", out)
