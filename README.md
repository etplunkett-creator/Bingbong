# Bingbong

## Woolworths eReceipt parser

`woolies_parser.py` line-items every product in a Woolworths (Everyday Rewards)
PDF eReceipt into spreadsheet-ready rows.

## Requirements
- Python 3 (stdlib only)
- `pdftotext` from poppler-utils (`apt-get install poppler-utils`)

Text is extracted with `pdftotext -layout`; layout mode preserves the
right-aligned price column, which the parser relies on.

## Usage
```sh
./woolies_parser.py receipts/*.pdf -o out.csv     # write CSV
./woolies_parser.py receipts/*.pdf                 # CSV to stdout
./woolies_parser.py receipts/*.pdf -o out.csv --validate   # + reconciliation report
```

## Schema (one row per item)
`source, date, store, line_no, type, name, qty, weight_kg, unit, unit_price,
line_price, promo, taxable, raw` — where `type ∈ {item, weighed, multibuy, discount}`.

## How it works
A state machine runs over the lines between the `Description …$` header and the
`NN SUBTOTAL` line (the `^Promotional Price` legend is skipped). The price is the
last token matching `-?\d+\.\d{2}` at end of line, so literal `$` and `&` in
product names are never mis-split.

- **item** — description + price on one line.
- **weighed** — name line (no price) then `0.897 kg NET @ $3.90/kg  3.50`.
- **multibuy** — name line (no price) then `Qty 5 @ $1.00 each  5.00`.
- **discount** — a standalone line with a negative price (detected by sign, not
  wording); gets its own row and is excluded from the unit count.
- `^` (promo) and `#` (taxable) prefix flags are stripped into boolean columns.

Date comes from the EFTPOS `DD/MM/YY HH:MM` block (→ ISO `YYYY-MM-DD`); store is
the header line with the trailing `PH:…` removed.

## Validation (`--validate`)
Two reconciliation anchors per receipt:
1. **Units** — sum of `qty` (1 per item, N per multibuy, weighed = 1, discounts
   excluded) must equal the `NN` before `SUBTOTAL`.
2. **Dollars** — sum of all `line_price` (including negative discounts) must
   equal the `SUBTOTAL` amount within $0.01.

## The name-wrap caveat
The buffer-flush assumes a no-price line is a weighed/multibuy header. To stay
robust if a description ever wraps to a second line for another reason, a
buffered line is only merged when the *next priced line actually matches* the
`kg NET @` or `Qty N @` grammar. Otherwise the buffered line is flushed as a
best-effort `item` row **and a warning is printed**. Because such a stray row
throws off the unit count, the units reconciliation fails loudly too — so the
error is caught by both the warning and validation rather than silently
corrupting output.

## Horse racing form puller

`punting_form.py` fetches Australian horse racing form data (per-horse last
10 runs, ratings, etc.) from the [Punting Form](https://www.puntingform.com.au/)
API and dumps it as JSON or a flattened, spreadsheet-ready CSV.

### Requirements
- Python 3 (stdlib only)
- A Punting Form API key — the API is available from their Starter plan
  ($59/mo) up; email support@puntingform.com.au to get a key. The free tier
  is web-only and doesn't include API access.

### Usage
```sh
export PUNTINGFORM_API_KEY=your-key-here
./punting_form.py --meeting-id 12345 -o form.csv   # CSV
./punting_form.py --race-id 67890 --json           # raw JSON to stdout
./punting_form.py --date 2026-08-15 --track Randwick
```

### Caveat
Only the `/form/form` endpoint is wired up, and its exact response schema
wasn't verified against live docs (network access to `docs.puntingform.com.au`
wasn't available while writing this). Rather than assume field names, the
CSV export walks the JSON and flattens whichever list of per-record dicts is
largest — so it produces correct spreadsheet rows regardless of the exact
schema, with columns named after whatever keys the API actually returns.
Check [docs.puntingform.com.au](https://docs.puntingform.com.au/reference/form-1)
against the real response once you have a key, in case parameter names
(`meetingId`/`raceId`/`date`/`track`, `apiKey`) need adjusting.
