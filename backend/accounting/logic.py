from collections import OrderedDict
from typing import Any, Dict, List, Optional

from backend.categorization import household


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def group_by_account(transactions: List[Dict[str, Any]]) -> "OrderedDict[str, List[Dict[str, Any]]]":
    """Split transactions by their 'account' name, keeping each account's statement order."""
    groups: "OrderedDict[str, List[Dict[str, Any]]]" = OrderedDict()
    for txn in transactions:
        groups.setdefault(str(txn.get('account') or 'Account'), []).append(txn)
    return groups


def account_balances(transactions: List[Dict[str, Any]]) -> Dict[str, Dict[str, float]]:
    """
    Opening and closing bank balance for each account, with the movement in between.

    Statements with a running balance: opening is the balance before the first row and
    closing is the last row's balance. Statements without one: opening is 0 and closing is
    the net of all cash movements.

    "unreconciled" is closing - (opening + credits - debits). It is zero when every movement
    is listed. It is not zero when the bank moved money without listing it (for example a
    Wio "Space" transfer), and the Balance Sheet shows it as its own line.
    """
    result = {}
    for name, rows in group_by_account(transactions).items():
        has_balances = any(_num(t.get('balance')) != 0 for t in rows)
        credits = sum(_num(t.get('credit')) for t in rows)
        debits = sum(_num(t.get('debit')) for t in rows)
        if has_balances:
            first, last = rows[0], rows[-1]
            opening = _num(first.get('balance')) - _num(first.get('credit')) + _num(first.get('debit'))
            closing = _num(last.get('balance'))
        else:
            opening = 0.0
            closing = credits - debits
        result[name] = {
            "opening": opening, "closing": closing, "credits": credits, "debits": debits,
            "unreconciled": closing - (opening + credits - debits), "has_balance": has_balances,
        }
    return result


def bs_head(category: str) -> str:
    """Balance Sheet line an asset or liability category is reported on."""
    return household.BS_HEADS.get(category, category)


def normalize_opening(opening: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, float]]:
    """{'assets': {head: amount}, 'liabilities': {head: amount}} with numbers only."""
    opening = opening or {}
    out: Dict[str, Dict[str, float]] = {"assets": {}, "liabilities": {}}
    for side in out:
        for head, value in (opening.get(side) or {}).items():
            amount = _num(value)
            if amount:
                out[side][str(head)] = amount
    return out


class AccountingEngine:
    def generate_pnl(self, transactions: List[Dict[str, Any]],
                     profile: str = household.PROFILE_NAME) -> Dict[str, Any]:
        """
        Generate the Profit & Loss (cash-flow) statement.

        Income lines are credits less debits, expense lines are debits less credits: a refund
        reduces the expense it refunds, it is not income. `groups` arranges the figures into
        the statement's sections. Capital outlays are assets, so they are reported in
        `capital`, not in the profit figures; `transfers` is the memo of own-account
        transfers that could not be paired.
        """
        income = 0.0
        expenses = 0.0
        breakdown: Dict[str, Dict[str, float]] = {"Income": {}, "Expenses": {}}
        groups: Dict[str, Dict[str, float]] = {}
        capital: Dict[str, float] = {}
        borrowings: Dict[str, float] = {}
        transfers = {"in": 0.0, "out": 0.0, "paired": 0.0}

        for txn in transactions:
            stmt_type = str(txn.get('statement_type') or '').upper()
            acc_type = str(txn.get('account_type') or '').upper()
            category = txn.get('category') or 'Uncategorized'
            credit_amt = _num(txn.get('credit'))
            debit_amt = _num(txn.get('debit'))

            if stmt_type == 'P&L' or acc_type in ('INCOME', 'EXPENSE'):
                group = household.group_of(category, acc_type)
                if acc_type == 'INCOME':
                    amount = credit_amt - debit_amt
                    income += amount
                    side = "Income"
                else:
                    amount = debit_amt - credit_amt
                    expenses += amount
                    side = "Expenses"
                breakdown[side][category] = breakdown[side].get(category, 0.0) + amount
                groups.setdefault(group, {})
                groups[group][category] = groups[group].get(category, 0.0) + amount
            elif acc_type == 'ASSET':
                capital[category] = capital.get(category, 0.0) + debit_amt - credit_amt
            elif acc_type == 'LIABILITY':
                borrowings[category] = borrowings.get(category, 0.0) + credit_amt - debit_amt
            elif category == "Internal Transfer":
                transfers["in"] += credit_amt
                transfers["out"] += debit_amt
            elif category == "Inter-account transfer":
                transfers["paired"] += debit_amt  # one leg of each pair; both legs cancel out

        net_profit = income - expenses
        taxes = sum(groups.get(household.GROUP_TAX, {}).values())

        return {
            "summary": {
                "Total Revenue": income,
                "Total Expenses": expenses,
                "Surplus Before Tax": net_profit + taxes,
                "Taxes": taxes,
                "Net Profit": net_profit,
            },
            "breakdown": breakdown,
            "groups": groups,
            "capital": capital,
            "borrowings": borrowings,
            "transfers": transfers,
            "net_after_capital": net_profit - sum(capital.values()) + sum(borrowings.values()),
            "heads": self.pnl_by_head(transactions, profile),
        }

    @staticmethod
    def pnl_by_head(transactions: List[Dict[str, Any]], profile: str = household.PROFILE_NAME) -> Dict[str, Any]:
        """
        The P&L by head and month (cash basis), with:
          - income heads = money in less reversals; expense heads = money out less refunds
          - 'individuals': payments to and from people, netted per person (sent - received)
          - 'memo': movements that are not income or expense (own transfers, capital, loans),
            as net money in (+) or out (-)
          - 'check': bank movement = income - expenses - individuals + memo; 0 when every
            transaction is reported somewhere
          - 'classified_share': part of the money spent that a rule, a learned payee or the
            user put in a specific head (not 'Other expenses' / 'Unclassified')
        """
        from backend.categorization.engine import pnl_head, pnl_heads  # avoids an import cycle

        layout = pnl_heads(profile)
        kinds = {h: "income" for h in layout["income"]}
        kinds.update({h: "expense" for h in layout["cost"] + layout["expense"]})
        kinds.update({h: "individuals" for h in layout["individuals"]})
        kinds.update({h: "memo" for h in layout["memo"]})

        heads: Dict[str, Dict[str, float]] = {}
        persons: Dict[str, Dict[str, Any]] = {}
        months = set()
        movement: Dict[str, float] = {}
        spent = specific = 0.0
        unspecific = {"Other expenses", household.HEAD_UNCLASSIFIED}
        for t in transactions:
            category = str(t.get("category") or "")
            head = t.get("pnl_head") or pnl_head(category, str(t.get("account_type") or ""), profile)
            kind = kinds.get(head)
            if kind is None:  # a head this profile does not show: by account type
                kind = "income" if str(t.get("account_type") or "").upper() == "INCOME" else "expense"
                kinds[head] = kind
            month = str(t.get("date") or "")[:7] or "undated"
            months.add(month)
            debit, credit = _num(t.get("debit")), _num(t.get("credit"))
            movement[month] = movement.get(month, 0.0) + credit - debit
            value = credit - debit if kind in ("income", "memo") else debit - credit
            heads.setdefault(head, {})
            heads[head][month] = heads[head].get(month, 0.0) + value
            if kind == "individuals":
                key = t.get("counterparty_key") or t.get("counterparty") or "(unknown)"
                p = persons.setdefault(key, {"name": t.get("counterparty") or key, "sent": 0.0, "received": 0.0})
                p["sent"] += debit
                p["received"] += credit
            if kind == "expense":
                spent += debit
                if head not in unspecific:
                    specific += debit

        months_sorted = sorted(months)

        def total(kind: str, month: Optional[str] = None) -> float:
            return sum(v.get(month, 0.0) if month else sum(v.values())
                       for h, v in heads.items() if kinds.get(h) == kind)

        result_by_month = {m: total("income", m) - total("expense", m) - total("individuals", m)
                           for m in months_sorted}
        check = {m: round(movement.get(m, 0.0) - (result_by_month[m] + total("memo", m)), 2)
                 for m in months_sorted}
        for p in persons.values():
            p["net"] = p["sent"] - p["received"]
        return {
            "profile": household.normalize_profile(profile),
            "months": months_sorted,
            "layout": layout,
            "kinds": kinds,
            "lines": heads,
            "totals": {"income": total("income"), "expense": total("expense"),
                       "individuals": total("individuals"), "memo": total("memo"),
                       "result": total("income") - total("expense") - total("individuals")},
            "result_by_month": result_by_month,
            "persons": dict(sorted(persons.items(), key=lambda kv: -abs(kv[1]["net"]))),
            "bank_movement": movement,
            "check": check,
            "classified_share": (specific / spent) if spent else 1.0,
        }

    def generate_balance_sheet(self, transactions: List[Dict[str, Any]],
                               opening: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Balance Sheet for one currency. Bank balances are summed across all accounts in the
        list (each account's own opening and closing balance is used).

        `opening` holds positions the bank statements do not show, as at the start of the
        period: {'assets': {'Property': x, 'Investments': y}, 'liabilities': {'Loans': z}}.
        They enter the Balance Sheet and the opening net worth, so an EMI reduces a loan
        that exists, and a redemption reduces investments that were held.
        """
        opening_pos = normalize_opening(opening)
        assets = liabilities = equity = 0.0
        breakdown: Dict[str, Dict[str, float]] = {"Assets": {}, "Liabilities": {}, "Equity": {}}

        pnl = self.generate_pnl(transactions)
        net_profit = pnl['summary']['Net Profit']

        # Bank balances (assets) and the opening cash that existed before the statements
        balances = account_balances(transactions)
        opening_cash = unreconciled_total = 0.0
        for name, bal in balances.items():
            if bal["has_balance"]:
                label = "Bank Balance" if len(balances) == 1 else f"Bank Balance - {name}"
            else:
                label = f"Net cash movements - {name} (no balance in source)"
            breakdown["Assets"][label] = bal["closing"]
            assets += bal["closing"]
            opening_cash += bal["opening"]
            unreconciled_total += bal["unreconciled"]

        for head, amount in opening_pos["assets"].items():
            breakdown["Assets"][head] = breakdown["Assets"].get(head, 0.0) + amount
            assets += amount
        for head, amount in opening_pos["liabilities"].items():
            breakdown["Liabilities"][head] = breakdown["Liabilities"].get(head, 0.0) + amount
            liabilities += amount

        for txn in transactions:
            acc_type = str(txn.get('account_type') or '').upper()
            category = txn.get('category') or 'Uncategorized'
            debit, credit = _num(txn.get('debit')), _num(txn.get('credit'))
            # Asset: debit increases, credit decreases. Liability and Equity: the reverse.
            if acc_type == 'ASSET':
                head = bs_head(category)
                breakdown["Assets"][head] = breakdown["Assets"].get(head, 0.0) + debit - credit
                assets += debit - credit
            elif acc_type == 'LIABILITY':
                head = bs_head(category)
                breakdown["Liabilities"][head] = breakdown["Liabilities"].get(head, 0.0) + credit - debit
                liabilities += credit - debit
            elif acc_type == 'EQUITY':
                breakdown["Equity"][category] = breakdown["Equity"].get(category, 0.0) + credit - debit
                equity += credit - debit

        opening_net_worth = (opening_cash + sum(opening_pos["assets"].values())
                             - sum(opening_pos["liabilities"].values()))
        equity += opening_net_worth + unreconciled_total + net_profit
        breakdown["Equity"] = {
            "Opening net worth": opening_net_worth,
            **breakdown["Equity"],
            "Unreconciled bank movements": unreconciled_total,
            "Surplus / (deficit) for the period": net_profit,
        }

        negative = {h: v for side in ("Assets", "Liabilities") for h, v in breakdown[side].items()
                    if v < -0.5 and not h.startswith(("Bank Balance", "Net cash movements"))}
        return {
            "summary": {
                "Total Assets": assets,
                "Total Liabilities": liabilities,
                "Total Equity": equity,
            },
            "breakdown": breakdown,
            "opening": {"cash": opening_cash, **opening_pos, "net_worth": opening_net_worth},
            "negative_heads": negative,
            "check": {
                "Assets = Liab + Equity": abs(assets - (liabilities + equity)) < 1.0,
                "Difference": assets - (liabilities + equity),
            },
        }
