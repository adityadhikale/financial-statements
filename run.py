"""
Batch run: every bank statement in input/ -> one Excel workbook in output/.

    python run.py
    python run.py --input input --output output --currency INR --no-dayfirst

Optional files in the input folder:
    opening_balances.json  positions the statements do not show (see opening_balances.example.json)
    fx_rates.json          {"base": "INR", "rates": {"USD": 83.2}} for a combined view in one currency
"""
import argparse
import os
import subprocess
import sys


def _use_project_venv() -> None:
    """
    The packages are installed in the project's .venv. When run.py is started with another
    Python (for example plain `python run.py`), run it again with the .venv one.
    """
    root = os.path.dirname(os.path.abspath(__file__))
    for rel in (os.path.join(".venv", "Scripts", "python.exe"), os.path.join(".venv", "bin", "python")):
        venv_python = os.path.join(root, rel)
        if os.path.exists(venv_python):
            if os.path.normcase(os.path.abspath(sys.prefix)) != os.path.normcase(os.path.join(root, ".venv")):
                sys.exit(subprocess.call([venv_python, os.path.abspath(__file__), *sys.argv[1:]]))
            return


if __name__ == "__main__":
    _use_project_venv()

from backend import pipeline  # noqa: E402
from backend.categorization import household  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Bank statements in input/ -> P&L and Balance Sheet in output/")
    ap.add_argument("--input", default=pipeline.INPUT_DIR, help="folder with the statements (default: input/)")
    ap.add_argument("--output", default=pipeline.OUTPUT_DIR, help="folder for the workbook (default: output/)")
    ap.add_argument("--profile", default="individual", choices=["individual", "business", "household"],
                    help="individual (people, families) or business; household = individual")
    ap.add_argument("--method", default="rules", choices=["rules", "gemini"],
                    help="categorization: offline rules (default) or Gemini on redacted text")
    ap.add_argument("--currency", default="INR",
                    help="currency for statements where none is detected (default: INR)")
    ap.add_argument("--no-dayfirst", action="store_true", help="dates are MM/DD/YYYY (default: DD/MM/YYYY)")
    ap.add_argument("--with-balance-sheet", action="store_true",
                    help="also build the Schedule III Balance Sheet sheets (the P&L is always built)")
    ap.add_argument("--learn", metavar="WORKBOOK",
                    help="remember the 'Your category' choices on a workbook's Payees sheet, then exit")
    args = ap.parse_args(argv)
    dayfirst = not args.no_dayfirst

    if args.learn:
        job, shared = pipeline.learn_from_workbook(args.learn)
        print(f"Remembered {job} payee categor{'y' if job == 1 else 'ies'} for this job "
              f"({household.JOB_PAYEES_PATH}); {shared} merchant(s) added to {household.SHARED_MERCHANTS_PATH}.")
        print("Run python run.py again to rebuild the reports with them.")
        return 0

    files = pipeline.statement_files(args.input)
    if not files:
        print(f"No statements found in {args.input}. Put PDF, CSV or Excel files there and run again.")
        return 1

    accounts, problems, holders = [], [], []
    print(f"Reading {len(files)} file(s) from {args.input}\n")
    for path in files:
        name = os.path.basename(path)
        try:
            result = pipeline.read_statement(path, name, dayfirst)
        except Exception as e:  # one bad file should not stop the others
            problems.append(f"{name}: could not be read ({e})")
            print(f"  [skip] {name}: {e}")
            continue
        if result.get("no_transactions"):
            problems.append(f"{name}: no transactions in this statement (an empty period, or a scanned PDF)")
            print(f"  [none] {name}: no transactions in this statement (an empty period, or a scanned PDF)")
            continue
        if result["missing"]:
            problems.append(f"{name}: columns not found: {', '.join(result['missing'])}. "
                            f"Columns seen: {', '.join(result['headers'])}")
            print(f"  [skip] {name}: columns not found ({', '.join(result['missing'])})")
            continue
        info = result["parser_info"] or {}
        how = info.get("method_detail") or info.get("method")
        if not result["count"]:
            problems.append(f"{name}: no transactions found (read by {how})")
            print(f"  [skip] {name}: no transactions found (read by {how})")
            continue
        for name_ in info.get("holders") or []:
            if name_.lower() not in (h.lower() for h in holders):
                holders.append(name_)
        for section in result["sections"]:
            if not section["transactions"]:
                continue
            currency = (section["currency"] or args.currency).upper()
            key = info.get("account_number")
            accounts.append({"name": section["name"], "currency": currency, "transactions": section["transactions"],
                             "account_key": f"{key}:{currency}" if key else None})
            detected = "" if section["currency"] else f" (currency not found, using {currency})"
            print(f"  [ok]   {name}: {len(section['transactions'])} transactions, {currency}{detected}, "
                  f"read by {how}")
            for w in section["warnings"]:
                print(f"         - {w}")

    if not accounts:
        print("\nNothing could be read. See the messages above.")
        return 1

    # Categorize once every file is read: a transfer naming the account holder found in any
    # statement is a movement between the holder's own accounts.
    print(f"\nAccount holder(s): {', '.join(holders) or 'not found'}")
    print(f"Personal rules: {household.rules_path() if os.path.exists(household.rules_path()) else 'none'}")
    for acc in accounts:
        acc["transactions"] = pipeline.categorize(acc["transactions"], acc["currency"], args.method,
                                                  args.profile, own_names=holders)

    opening = pipeline.load_json(os.path.join(args.input, pipeline.OPENING_FILE))
    fx = pipeline.load_json(os.path.join(args.input, pipeline.FX_FILE)) or {}
    consolidated, content = pipeline.build_report(
        accounts, profile=args.profile, fx_rates=fx.get("rates"), base=str(fx.get("base") or args.currency),
        opening_balances=opening, with_balance_sheet=args.with_balance_sheet)
    path = pipeline.save_report(content, args.output)

    print(f"\nProfit & Loss ({household.normalize_profile(args.profile)}, cash basis)")
    for ccy, data in consolidated["currencies"].items():
        h = data["pnl"]["heads"]
        t = h["totals"]
        diff = sum(h["check"].values())
        line = (f"  {ccy}: income {t['income']:,.2f} | expenses {t['expense']:,.2f}")
        if h["layout"]["individuals"]:
            line += f" | net to individuals {t['individuals']:,.2f}"
        line += f" | result {t['result']:,.2f} | outside the P&L (memo) {t['memo']:,.2f}"
        print(line)
        print(f"        {h['classified_share']:.0%} of spending classified automatically; "
              f"check against bank movement: {'OK' if abs(diff) < 0.01 else f'DIFFERENCE {diff:,.2f}'}; "
              f"{len(data['review'])} item(s) to review")
        unclassified: dict = {}
        for tx in data["transactions"]:
            if tx.get("pnl_head") in ("Other expenses", household.HEAD_UNCLASSIFIED) and tx.get("debit"):
                key = tx.get("counterparty") or tx.get("description", "")[:40]
                unclassified[key] = unclassified.get(key, 0.0) + float(tx["debit"])
        top = sorted(unclassified.items(), key=lambda kv: -kv[1])[:10]
        if top:
            print("        largest unclassified payees (set them on the Payees sheet, then run --learn):")
            for name_, amount in top:
                print(f"          {amount:>14,.2f}  {name_}")
    for item in consolidated.get("excluded", []):
        print(f"  Left out: {item['name']} - {item['reason']}")
    for p in problems:
        print(f"  Problem: {p}")
    print(f"\nSaved: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
