#!/usr/bin/env python3
"""Woolworths eReceipt parser.

Line-items every product in a Woolworths (Everyday Rewards) PDF eReceipt into
spreadsheet-ready rows.

Text is extracted with `pdftotext -layout` (poppler-utils): layout mode preserves
the right-aligned price column, which the parser depends on.

Usage:
    woolies_parser.py RECEIPT.pdf [MORE.pdf ...] [-o out.csv] [--validate]

    -o/--output FILE   write CSV to FILE (otherwise CSV goes to stdout)
    --validate         print the per-receipt reconciliation report to stderr

Schema (one row per item):
    source, date, store, line_no, type, name, qty, weight_kg, unit,
    unit_price, line_price, promo, taxable, raw
where type in {item, weighed, multibuy, discount}.

Stdlib + pdftotext only.
"""

import argparse
import csv
import io
import re
import subprocess
import sys
from dataclasses import dataclass, asdict, field


# --- regexes -----------------------------------------------------------------

# Trailing price: last token matching -?\d+\.\d{2} at end of line. Product names
# contain literal "$" and "&", so we anchor on the END of the line, never split.
PRICE_RE = re.compile(r"(-?\d+\.\d{2})\s*$")

# Weighed continuation, e.g. "0.897 kg NET @ $3.90/kg   3.50"
WEIGHED_RE = re.compile(
    r"^\s*(?P<weight>\d+\.\d+)\s*kg\s+NET\s*@\s*\$?(?P<unit_price>\d+\.\d+)\s*/\s*kg\s+"
    r"(?P<line_price>-?\d+\.\d{2})\s*$"
)

# Multibuy continuation, e.g. "Qty 5 @ $1.00 each   5.00"
MULTIBUY_RE = re.compile(
    r"^\s*Qty\s+(?P<qty>\d+)\s*@\s*\$?(?P<unit_price>\d+\.\d+)\s+each\s+"
    r"(?P<line_price>-?\d+\.\d{2})\s*$"
)

# Item block boundaries.
DESC_HEADER_RE = re.compile(r"^\s*Description\b.*\$\s*$")
SUBTOTAL_RE = re.compile(r"^\s*(?P<count>\d+)\s+SUBTOTAL\s+\$?(?P<amount>-?\d+\.\d{2})\s*$")

# Legend to skip (sits just above SUBTOTAL).
PROMO_LEGEND_RE = re.compile(r"^\s*\^Promotional Price\s*$")

# EFTPOS date/time: DD/MM/YY HH:MM
EFTPOS_DATE_RE = re.compile(r"\b(\d{2})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2})\b")


@dataclass
class Row:
    source: str
    date: str
    store: str
    line_no: int
    type: str
    name: str
    qty: int
    weight_kg: str
    unit: str
    unit_price: str
    line_price: str
    promo: bool
    taxable: bool
    raw: str


@dataclass
class Receipt:
    source: str
    date: str
    store: str
    rows: list = field(default_factory=list)
    subtotal_count: int = None
    subtotal_amount: float = None
    warnings: list = field(default_factory=list)


FIELDS = [
    "source", "date", "store", "line_no", "type", "name", "qty",
    "weight_kg", "unit", "unit_price", "line_price", "promo", "taxable", "raw",
]


def extract_text(pdf_path):
    """Run pdftotext -layout and return the text."""
    try:
        out = subprocess.run(
            ["pdftotext", "-layout", pdf_path, "-"],
            capture_output=True, check=True,
        )
    except FileNotFoundError:
        sys.exit("error: pdftotext not found. Install poppler-utils.")
    except subprocess.CalledProcessError as e:
        sys.exit(f"error: pdftotext failed on {pdf_path}: {e.stderr.decode(errors='replace')}")
    return out.stdout.decode("utf-8", errors="replace")


def parse_price(line):
    """Return the trailing price as float, or None if the line has no price."""
    m = PRICE_RE.search(line)
    return float(m.group(1)) if m else None


def strip_flags(text):
    """Split leading ^ / # flags from a description.

    Returns (clean_name, promo, taxable). Flags are glued to the first
    non-space char ("^", "#", "^#"); everything else is the name.
    """
    s = text.lstrip()
    promo = taxable = False
    while s and s[0] in "^#":
        if s[0] == "^":
            promo = True
        else:
            taxable = True
        s = s[1:]
    return s.strip(), promo, taxable


def parse_date(text):
    """Extract the EFTPOS date (DD/MM/YY HH:MM) as ISO YYYY-MM-DD, or ''."""
    m = EFTPOS_DATE_RE.search(text)
    if not m:
        return ""
    dd, mm, yy = m.group(1), m.group(2), m.group(3)
    return f"20{yy}-{mm}-{dd}"


def parse_store(text):
    """First non-empty header line, with the trailing 'PH:...' stripped."""
    for line in text.splitlines():
        if line.strip():
            return re.split(r"\s+PH:", line.strip(), maxsplit=1)[0].strip()
    return ""


def find_item_block(text):
    """Return the list of raw lines strictly between Description header and SUBTOTAL,
    plus the parsed (count, amount) from the SUBTOTAL line. Raises if not found."""
    lines = text.splitlines()
    start = end = None
    sub_count = sub_amount = None
    for i, line in enumerate(lines):
        if start is None and DESC_HEADER_RE.match(line):
            start = i
            continue
        if start is not None:
            m = SUBTOTAL_RE.match(line)
            if m:
                end = i
                sub_count = int(m.group("count"))
                sub_amount = float(m.group("amount"))
                break
    if start is None:
        raise ValueError("could not find 'Description' header line")
    if end is None:
        raise ValueError("could not find 'NN SUBTOTAL' line")
    return lines[start + 1:end], sub_count, sub_amount


def parse_receipt(pdf_path):
    text = extract_text(pdf_path)
    source = pdf_path.rsplit("/", 1)[-1]
    receipt = Receipt(source=source, date=parse_date(text), store=parse_store(text))

    block, receipt.subtotal_count, receipt.subtotal_amount = find_item_block(text)

    line_no = 0
    pending = None  # buffered no-price description line (raw)

    def new_row(**kw):
        nonlocal line_no
        line_no += 1
        base = dict(
            source=source, date=receipt.date, store=receipt.store, line_no=line_no,
            qty=1, weight_kg="", unit="", unit_price="", line_price="",
            promo=False, taxable=False,
        )
        base.update(kw)
        receipt.rows.append(Row(**base))

    def flush_pending_as_item():
        """Best-effort: emit an unmatched buffered description as a plain item with
        no price. The dollar-sum reconciliation will then fail loudly."""
        nonlocal pending
        name, promo, taxable = strip_flags(pending)
        receipt.warnings.append(
            f"buffered description had no weighed/multibuy continuation; "
            f"emitted as best-effort item: {name!r}"
        )
        new_row(type="item", name=name, line_price="", promo=promo, taxable=taxable,
                raw=pending)
        pending = None

    for raw in block:
        if not raw.strip():
            continue
        if PROMO_LEGEND_RE.match(raw):
            continue

        price = parse_price(raw)

        if price is None:
            # No trailing price -> a description (header for weighed/multibuy, or
            # a wrapped name). If we were already holding one, it never found a
            # continuation: flush it best-effort.
            if pending is not None:
                flush_pending_as_item()
            pending = raw
            continue

        # This line has a price.
        if pending is not None:
            wm = WEIGHED_RE.match(raw)
            mm = MULTIBUY_RE.match(raw)
            if wm:
                name, promo, taxable = strip_flags(pending)
                new_row(type="weighed", name=name,
                        weight_kg=wm.group("weight"), unit="kg",
                        unit_price=wm.group("unit_price"),
                        line_price=wm.group("line_price"),
                        promo=promo, taxable=taxable,
                        raw=f"{pending.strip()} | {raw.strip()}")
                pending = None
                continue
            if mm:
                name, promo, taxable = strip_flags(pending)
                new_row(type="multibuy", name=name, qty=int(mm.group("qty")),
                        unit_price=mm.group("unit_price"),
                        line_price=mm.group("line_price"),
                        promo=promo, taxable=taxable,
                        raw=f"{pending.strip()} | {raw.strip()}")
                pending = None
                continue
            # Robust disambiguation: the priced line does NOT match the kg/Qty
            # grammar, so the buffered line was not a weighed/multibuy header.
            # Flush the buffer best-effort and process this line on its own.
            flush_pending_as_item()
            # fall through to handle the current priced line below

        # Standalone priced line: discount (negative) or standard item.
        if price < 0:
            name, promo, taxable = strip_flags(raw[:PRICE_RE.search(raw).start()])
            new_row(type="discount", name=name, qty=0,
                    line_price=f"{price:.2f}", promo=promo, taxable=taxable, raw=raw)
        else:
            name, promo, taxable = strip_flags(raw[:PRICE_RE.search(raw).start()])
            new_row(type="item", name=name,
                    line_price=f"{price:.2f}", promo=promo, taxable=taxable, raw=raw)

    if pending is not None:
        flush_pending_as_item()

    return receipt


def validate(receipt):
    """Return (count_ok, qty_sum, amount_ok, amount_sum) reconciliation results."""
    qty_sum = sum(r.qty for r in receipt.rows if r.type != "discount")
    amount_sum = sum(float(r.line_price) for r in receipt.rows if r.line_price != "")
    count_ok = (qty_sum == receipt.subtotal_count)
    amount_ok = abs(amount_sum - receipt.subtotal_amount) <= 0.01
    return count_ok, qty_sum, amount_ok, amount_sum


def write_csv(rows, fh):
    w = csv.DictWriter(fh, fieldnames=FIELDS)
    w.writeheader()
    for r in rows:
        d = asdict(r)
        d["promo"] = "true" if d["promo"] else "false"
        d["taxable"] = "true" if d["taxable"] else "false"
        w.writerow(d)


def main(argv=None):
    p = argparse.ArgumentParser(description="Parse Woolworths PDF eReceipts to CSV.")
    p.add_argument("pdfs", nargs="+", help="receipt PDF files")
    p.add_argument("-o", "--output", help="write CSV here (default: stdout)")
    p.add_argument("--validate", action="store_true",
                   help="print reconciliation report to stderr")
    args = p.parse_args(argv)

    receipts = [parse_receipt(path) for path in args.pdfs]
    all_rows = [r for rec in receipts for r in rec.rows]

    if args.output:
        with open(args.output, "w", newline="", encoding="utf-8") as fh:
            write_csv(all_rows, fh)
    else:
        buf = io.StringIO()
        write_csv(all_rows, buf)
        sys.stdout.write(buf.getvalue())

    if args.validate:
        all_pass = True
        print("=== Reconciliation report ===", file=sys.stderr)
        for rec in receipts:
            count_ok, qty_sum, amount_ok, amount_sum = validate(rec)
            all_pass = all_pass and count_ok and amount_ok
            print(f"\n{rec.source}", file=sys.stderr)
            print(f"  store: {rec.store}   date: {rec.date}   rows: {len(rec.rows)}",
                  file=sys.stderr)
            print(f"  units : {qty_sum} vs SUBTOTAL {rec.subtotal_count}  "
                  f"-> {'PASS' if count_ok else 'FAIL'}", file=sys.stderr)
            print(f"  dollars: {amount_sum:.2f} vs SUBTOTAL {rec.subtotal_amount:.2f}  "
                  f"-> {'PASS' if amount_ok else 'FAIL'}", file=sys.stderr)
            for warn in rec.warnings:
                print(f"  WARNING: {warn}", file=sys.stderr)
        print(f"\n=== Overall: {'ALL PASS' if all_pass else 'FAILURES PRESENT'} ===",
              file=sys.stderr)
        if not all_pass:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
