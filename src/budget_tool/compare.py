"""把新工具和 v6 的月度 JSON 做规范化对比。

只比较两边都明确认证的月份；待审月份只报告状态，不比较数字。
"""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from .export import analysis_to_dict


def _dec(value: str | int | None) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, int):
        return Decimal(value)
    text = str(value)
    if "/" in text:
        fraction = Fraction(text)
        return Decimal(fraction.numerator) / Decimal(fraction.denominator)
    return Decimal(text)


def _diff(section: str, key: str, new: Decimal | None, v6: Decimal | None) -> dict | None:
    if new is None and v6 is None:
        return None
    if new is not None and v6 is not None and new == v6:
        return None
    return {
        "section": section,
        "key": key,
        "new": None if new is None else format(new, "f"),
        "v6": None if v6 is None else format(v6, "f"),
    }


def _v6_owner_names(report: dict) -> dict[str, str]:
    return {
        owner_id: name
        for owner_id, name in (report.get("owner_names") or {}).items()
    }


def compare_reports(new: dict, v6: dict) -> list[dict]:
    report = v6.get("report") or {}
    owners = _v6_owner_names(report)
    diffs: list[dict] = []

    # 1. H 用途余额
    v6_h: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    v6_securities: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    for purpose in (report.get("purpose_balances") or {}).get("purposes", []):
        name = purpose.get("name", "")
        for balance in purpose.get("h_native_balances", []):
            commodity = balance.get("commodity", "")
            value = _dec(balance.get("units"))
            if value is None:
                continue
            if commodity.startswith("SEC_"):
                for account in balance.get("accounts", []):
                    v6_securities[
                        (account.get("account", ""), commodity, name)
                    ] += value
            else:
                v6_h[(name, commodity)] += value
    new_h = {
        (row["subject"], row["currency"]): _dec(row["amount"])
        for row in new.get("purpose_balances", [])
    }
    for key in sorted(set(v6_h) | set(new_h)):
        value = _diff("用途余额", f"{key[0]}/{key[1]}", new_h.get(key), v6_h.get(key))
        if value is not None:
            diffs.append(value)

    # 2. H 账户/用途分布
    v6_accounts: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    for row in (report.get("account_purposes") or {}).get("rows", []):
        account = row.get("account", "")
        name = owners.get(row.get("owner_id", ""), row.get("owner_id", ""))
        commodity = row.get("commodity", "")
        if commodity.startswith("SEC_"):
            continue
        value = _dec(row.get("units"))
        if value is not None:
            v6_accounts[(account, name, commodity)] += value
    new_accounts = {
        (row["account"], row["subject"], row["currency"]): _dec(row["amount"])
        for row in new.get("account_balances", [])
    }
    for key in sorted(set(v6_accounts) | set(new_accounts)):
        value = _diff(
            "账户用途",
            f"{key[0]}/{key[1]}/{key[2]}",
            new_accounts.get(key),
            v6_accounts.get(key),
        )
        if value is not None:
            diffs.append(value)

    # 2.5 证券数量（v6 把证券数量放在 h_native_balances 的 SEC_* 商品里）
    new_securities = {
        (row["account"], row["symbol"], row["fund"]): _dec(row["quantity"])
        for row in new.get("securities", [])
    }
    for key in sorted(set(v6_securities) | set(new_securities)):
        value = _diff(
            "证券数量",
            f"{key[0]}/{key[1]}/{key[2]}",
            new_securities.get(key),
            v6_securities.get(key),
        )
        if value is not None:
            diffs.append(value)

    # 3. K 账面累计
    v6_k: dict[str, Decimal] = defaultdict(Decimal)
    for row in (report.get("k_book_purposes") or {}).get("rows", []):
        value = _dec(row.get("booked_end"))
        if value is not None:
            v6_k[row.get("account", "")] += value
    new_k: dict[str, Decimal] = defaultdict(Decimal)
    for row in new.get("flow_books", []):
        value = _dec(row["amount"])
        if value is not None:
            new_k[row["account"]] += value
    for account in sorted(set(v6_k) | set(new_k)):
        old_value = v6_k.get(account)
        new_value = new_k.get(account)
        if (old_value in (None, Decimal("0"))) and (new_value in (None, Decimal("0"))):
            continue
        value = _diff("K账面", account, new_value, old_value)
        if value is not None:
            diffs.append(value)

    # 4. 增值目标
    v6_targets: dict[str, tuple[Decimal | None, Decimal | None]] = {}
    for row in (report.get("purpose_progress") or {}).get("owners", []):
        if row.get("target_status") != "TARGET":
            continue
        name = owners.get(row.get("owner_id", ""), row.get("owner_id", ""))
        v6_targets[name] = (
            _dec(row.get("target_q")),
            _dec(row.get("actual_g")),
        )
    new_targets = {
        row["subject"]: (_dec(row.get("plan")), _dec(row.get("actual")))
        for row in new.get("allocations", [])
    }
    for name in sorted(v6_targets):
        old_plan, old_actual = v6_targets[name]
        new_plan, new_actual = new_targets.get(name, (None, None))
        value = _diff("增值计划", name, new_plan, old_plan)
        if value is not None:
            diffs.append(value)
        value = _diff("增值实际", name, new_actual, old_actual)
        if value is not None:
            diffs.append(value)

    # 5. 发薪周期目标/已花/最多可花
    salary = report.get("salary_cycle") or {}
    salary_report = salary.get("report") or {}
    v6_cycle: dict[str, tuple[Decimal | None, Decimal | None, Decimal | None]] = {}
    for row in salary_report.get("cycle_targets", []):
        v6_cycle[row.get("category_name", "")] = (
            _dec(row.get("target")),
            _dec(row.get("net_spent")),
            _dec(row.get("remaining")),
        )
    new_limits = {row["subject"]: row for row in new.get("limits", [])}
    for name, (old_target, old_spent, old_remaining) in v6_cycle.items():
        row = new_limits.get(name)
        new_target = _dec(row.get("plan")) if row else None
        new_spent = _dec(row.get("spent")) if row else None
        new_remaining = _dec(row.get("theoretical")) if row else None
        for section, new_value, old_value in (
            ("周期目标", new_target, old_target),
            ("周期已花", new_spent, old_spent),
            ("周期剩余", new_remaining, old_remaining),
        ):
            value = _diff(section, name, new_value, old_value)
            if value is not None:
                diffs.append(value)

    # 6. 最多可花
    max_spendable = report.get("max_spendable") or {}
    if max_spendable.get("category_name") and max_spendable.get("max_spendable") is not None:
        name = max_spendable["category_name"]
        row = new_limits.get(name)
        value = _diff(
            "最多可花",
            name,
            _dec(row.get("max_spendable")) if row else None,
            _dec(max_spendable["max_spendable"]),
        )
        if value is not None:
            diffs.append(value)

    # 7. 原生币种消费净额
    v6_expenses: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for row in (report.get("multicurrency") or {}).get("native_expenses", []):
        value = _dec(row.get("net"))
        if value is not None:
            v6_expenses[(row.get("category_name", ""), row.get("currency", ""))] += value
    new_expenses = {
        (row["subject"], row["currency"]): _dec(row["amount"])
        for row in new.get("expenses", [])
    }
    for key in sorted(set(v6_expenses) | set(new_expenses)):
        value = _diff("消费净额", f"{key[0]}/{key[1]}", new_expenses.get(key), v6_expenses.get(key))
        if value is not None:
            diffs.append(value)

    return diffs


def compare_month(config_path: Path, month: str, v6_path: Path) -> dict:
    from .engine import compute

    v6 = json.loads(v6_path.read_text(encoding="utf-8"))
    v6_status = (
        (v6.get("report") or {}).get("purpose_balances", {}).get("status")
    )
    new_analysis = compute(config_path, month, collect_all=True)
    new = analysis_to_dict(new_analysis)
    if new["status"] != "certified":
        return {
            "month": month,
            "status": "new-pending",
            "new_issues": len(new["issues"]),
            "diffs": [],
        }
    if v6_status != "CERTIFIED":
        return {
            "month": month,
            "status": f"v6-{v6_status or 'unknown'}",
            "new_issues": 0,
            "diffs": [],
        }
    diffs = compare_reports(new, v6)
    return {
        "month": month,
        "status": "ok" if not diffs else "different",
        "new_issues": 0,
        "diffs": diffs,
    }
