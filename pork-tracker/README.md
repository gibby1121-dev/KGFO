# Pork Tracker (v1, built Dec 17, 2026)

Section-by-section flag report for a U.S. bill. Plain Python code does the fetching, splitting, counting and flagging. No AI model reads anything unless you choose to hand it the flagged sections.

## Run it

Needs Python 3.9 or newer. Page numbers need `pip install pypdf` (or the `pdftotext` command).

```
python3 pork_tracker.py review 119 hr 185
```

Useful options:
- `--version enr` picks a text version (default: the latest one).
- `--track` adds sponsors, cosponsors, votes, amendments and recent actions. Off by default.
- `--compare ih` picks the earlier version to compare with (default: the introduced version). `--no-compare` skips it.
- `--no-related` skips the related-bills check.
- `--flagged-text` also writes the full text of the top flagged sections to a second file, for reading.
- `--json` also writes the data as JSON.

To find bills: `python3 pork_tracker.py find 119 --laws` or `python3 pork_tracker.py find 119 --type hr --title farm`.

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
- `pork_tracker.py`: the tool.
- `tests/`: a made-up sample bill (not a real bill) and `run_tests.py`, which checks parsing, page mapping, version compare, related-bill matching and flags.

## Usage gates (added Dec 17, 2026 at Kent's ask)

- **Download gate:** if the bill can't be downloaded by code, the tool stops (exit 3). Never copy a bill by hand.
- **Reading gate:** before any model reading, the tool prints the flagged-text size. Above `--max-read-words` (default 10,000 words; H.R. 185 was 3,381) it stops (exit 4) and writes no flagged-text file. Pass it only on Kent's yes, with `--allow-over` or a higher limit.
- **One bill per fresh conversation**, follow-up questions grouped in one message, so the conversation stays short.

## Running it on GitHub (the download route)

Cloud Claude sessions can't reach congress.gov or govinfo.gov, so the download runs on GitHub's own machines.

- Workflow: `.github/workflows/pork-tracker.yml` (manual trigger only, nothing runs on a schedule).
- Inputs: congress, type, number, and an optional text version.
- Output: `pork-tracker/runs/<bill>/` with `report.md`, `report-flagged-text.md`, `report.json`, `log.txt` and `exit_code.txt` (0 ok, 3 download gate, 4 reading gate).
- Start it from the repo's Actions tab, or: `gh api -X POST repos/gibby1121-dev/kgfo/actions/workflows/pork-tracker.yml/dispatches -f ref=main -f inputs[congress]=119 -f inputs[type]=hr -f inputs[number]=185`
- Uses `DEMO_KEY` unless a repo secret `API_DATA_GOV_KEY` is set.

## Asking questions about a bill

Each GitHub run also writes `report-sections.jsonl`, the full text of every section. `search` finds the sections that answer a question and prints only those, so a model reads a few sections instead of the whole bill.

```bash
python3 pork_tracker.py search runs/119hr7567eh/report-sections.jsonl 'crop insurance premium subsidy' --list-only
python3 pork_tracker.py search runs/119hr7567eh/report-sections.jsonl '"SNAP" work requirements'
```

- Exact phrases go in double quotes.
- Usage gate: prints at most 4,000 words of text (`--max-words`). Over that it stops and says so. Raise it only on Kent's yes.
- `--list-only` shows section, page and word count without the text.
