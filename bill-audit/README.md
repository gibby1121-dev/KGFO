# Bill Audit (v1, built Dec 17, 2026)

Section-by-section flag report for a U.S. bill. Plain Python code does the fetching, splitting, counting and flagging. No AI model reads anything unless you choose to hand it the flagged sections.

## Run it

Needs Python 3.9 or newer. Page numbers need `pip install pypdf` (or the `pdftotext` command).

```
python3 bill_audit.py review 119 hr 185
```

Useful options:
- `--version enr` picks a text version (default: the latest one).
- `--track` adds sponsors, cosponsors, votes, amendments and recent actions. Off by default.
- `--compare ih` picks the earlier version to compare with (default: the introduced version). `--no-compare` skips it.
- `--no-related` skips the related-bills check.
- `--flagged-text` also writes the full text of the top flagged sections to a second file, for reading.
- `--json` also writes the data as JSON.

To find bills: `python3 bill_audit.py find 119 --laws` or `python3 bill_audit.py find 119 --type hr --title farm`.

Key: set `API_DATA_GOV_KEY` to a free key from https://api.data.gov/signup/ . Without one it uses `DEMO_KEY`, which has a low hourly limit. govinfo text and PDF downloads need no key.

## What the report shows

1. Bill, version, official and short titles, pages, words, sections, and a reading-load estimate.
2. **What to look at first**: up to 15 sections ranked by these tests: topic not in the bill's title; names a specific place, entity or facility along with money, a transfer or an exemption; added since the introduced version; heading matches a related bill on Congress.gov (often means it began as its own bill); plus spending, exemptions, overrides of other law, new authority, and sitting late in the text.
3. Counts, dollar amounts as written, every section in a table, deadlines, other laws changed, related bills, and tracking if asked.

Flags are text pattern matches, not judgments. The report states what a section does and who it names. It makes no calls on merit.

## Sources
- Bill text: govinfo bill XML (sectioned), plus the PDF for page numbers.
- Summary: CRS summary from Congress.gov, falling back to govinfo BILLSUM.
- Related bills, text versions, bill lists: Congress.gov API.
- Tracking: govinfo BILLSTATUS.

## Files
- `bill_audit.py`: the tool.
- `tests/`: a made-up sample bill (not a real bill) and `run_tests.py`, which checks parsing, page mapping, version compare, related-bill matching, flags, program names, "amends" tags, long-section splits and `show`.

## Usage gates (added Dec 17, 2026 at Kent's ask)

- **Download gate:** if the bill can't be downloaded by code, the tool stops (exit 3). Never copy a bill by hand.
- **Reading gate:** before any model reading, the tool prints the flagged-text size. Above `--max-read-words` (default 10,000 words; H.R. 185 was 3,381) it stops (exit 4) and writes no flagged-text file. Pass it only on Kent's yes, with `--allow-over` or a higher limit.
- **One bill per fresh conversation**, follow-up questions grouped in one message, so the conversation stays short.

## Running it on GitHub (the download route)

Cloud Claude sessions can't reach congress.gov or govinfo.gov, so the download runs on GitHub's own machines.

- Workflow: `.github/workflows/bill-audit.yml` (manual trigger only, nothing runs on a schedule).
- Inputs: congress, type, number, and an optional text version.
- Output: `bill-audit/runs/<bill>/` with `report.md`, `report-flagged-text.md`, `report.json`, `log.txt` and `exit_code.txt` (0 ok, 3 download gate, 4 reading gate).
- Start it from the repo's Actions tab, or: `gh api -X POST repos/gibby1121-dev/kgfo/actions/workflows/bill-audit.yml/dispatches -f ref=main -f inputs[congress]=119 -f inputs[type]=hr -f inputs[number]=185`
- Uses `DEMO_KEY` unless a repo secret `API_DATA_GOV_KEY` is set.

## Asking questions about a bill

Each GitHub run also writes `report-sections.jsonl`, the full text of every section. `search` finds the sections that answer a question and prints only those, so a model reads a few sections instead of the whole bill.

```bash
python3 bill_audit.py search runs/119hr7567/report-sections.jsonl 'crop insurance premium subsidy' --list-only
python3 bill_audit.py search runs/119hr7567/report-sections.jsonl '"SNAP" work requirements'
```

- Exact phrases go in double quotes.
- Usage gate: prints at most 4,000 words of text (`--max-words`). Over that it stops and says so. Raise it only on Kent's yes.
- `--list-only` shows section, page and word count without the text.

### Plain program names, "amends" tags and `show` (added Dec 18, 2026)

- **Program names:** a question can use the names farmers use. `CRP`, `ARC`, `PLC`, `EQIP`, `CSP`, `ACEP`, `RCPP`, `SNAP`, `STAX`, `NAP`, `REAP`, `DMC`, `FSA loans`, `operating loans`, `marketing loans`, `base acres`, `crop insurance` and others map to the law and section that holds the program (for example CRP = Food Security Act of 1985 sec. 1231-1235A; ARC = Agricultural Act of 2014 sec. 1117; FSA farm ownership loans = Consolidated Farm and Rural Development Act secs. 302-305, 310E). The list is `PROGRAMS` in `bill_audit.py`. The search output says how many sections of the bill amend each named program, or that none do.
- **"amends" tag:** every section in `report-sections.jsonl` carries `amends` (which law and section it changes, with the program name) and `programs`. Read from the bill's own text outside quoted law: "Section N of the X Act (...) is amended", and "The X Act (...) is amended— in section N". Search matches on these tags.
- **Long sections:** a section over 4,000 words is also stored in pieces: its top-level subsections (`Sec. 2101(a)`, `Sec. 2101(b)`, ...), or, when it inserts a whole new subtitle of law (like Sec. 2701, the forest conservation easement program), its amending words (`Sec. 2701(lead)`) and each new section it adds (`Sec. 2701(1267)`, `Sec. 2701(1267A)`, ...). Each piece has its own page where the PDF shows it. Search reads the pieces, so a long section is not skipped.
- **`show`:** prints one whole section, or one subsection of a long one. Same 4,000-word gate: over it, `show` lists the subsections and stops (exit 4).

```bash
python3 bill_audit.py search runs/119hr7567/report-sections.jsonl 'CRP' --list-only
python3 bill_audit.py show runs/119hr7567/report-sections.jsonl 2101
python3 bill_audit.py show runs/119hr7567/report-sections.jsonl '2701(1267B)'
```
