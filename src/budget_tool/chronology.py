"""同一天交易的依赖排序。

Beancount 的 `entry_sortkey` 只按日期、指令类型和行号排序；跨文件时行号
会重复，实际顺序取决于 include 顺序。真实账本里出现过同一天的资金链：

    工商银行 -> 支付宝小荷包 -> 支付宝余额 -> 建设银行

如果“余额 -> 建设银行”恰好排在“小荷包 -> 余额”前面，余额会短暂缺少
用途，被误判成自愿调减为负。这里只对同一天、且写了显式 fund 的资产腿
做依赖排序：先提供某个账户/用途的交易，后消费它的交易。

没有显式 fund 的交易不参与排序；有 `budget-order` 的同日组也不自动
重排，避免覆盖用户明确指定的顺序。
"""

from collections import defaultdict
import heapq
from decimal import Decimal

from .ledger import Transaction
from .tags import parse_tag


def order_same_day(transactions: tuple[Transaction, ...]) -> tuple[Transaction, ...]:
    """按同日资金依赖稳定排序；无法排序时保留原顺序。"""

    groups: dict[object, list[Transaction]] = defaultdict(list)
    order: list[object] = []
    for transaction in transactions:
        if transaction.date not in groups:
            order.append(transaction.date)
        groups[transaction.date].append(transaction)

    result: list[Transaction] = []
    for day in order:
        group = groups[day]
        if len(group) < 2:
            result.extend(group)
            continue
        if any("budget-order" in item.meta for item in group):
            # 用户显式指定了同日顺序，完全按 budget-order 排；
            # 没有写的交易按 0 处理，稳定排序保留源顺序。
            result.extend(sorted(group, key=_order_value))
            continue
        result.extend(_order_group(group))
    return tuple(result)


def _order_value(transaction: Transaction) -> Decimal:
    """读取 budget-order；非法值交给引擎报待审，这里先按 0 排。"""

    value = transaction.meta.get("budget-order")
    if isinstance(value, bool):
        return Decimal("0")
    if isinstance(value, Decimal):
        return value if value.is_finite() else Decimal("0")
    if isinstance(value, int):
        return Decimal(value)
    return Decimal("0")


def _order_group(group: list[Transaction]) -> list[Transaction]:
    providers: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    consumers: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    liability_providers: dict[tuple[str, str], list[int]] = defaultdict(list)
    liability_consumers: dict[tuple[str, str], list[int]] = defaultdict(list)

    for index, transaction in enumerate(group):
        for posting in transaction.postings:
            if posting.number == 0:
                continue
            if posting.root == "Liabilities":
                key = (posting.account, posting.currency)
                target = (
                    liability_providers if posting.number < 0 else liability_consumers
                )
                target[key].append(index)
                continue
            if posting.root != "Assets":
                continue
            raw = posting.meta.get("fund")
            if not isinstance(raw, str) or not raw.strip() or raw.strip() == "-":
                continue
            try:
                slices = parse_tag(raw, "fund", abs(posting.number))
            except ValueError:
                continue
            for item in slices:
                key = (posting.account, posting.currency, item.name)
                target = providers if posting.number > 0 else consumers
                target[key].append(index)

    edges: dict[int, set[int]] = defaultdict(set)
    for key, consumer_indices in consumers.items():
        for provider_index in providers.get(key, []):
            for consumer_index in consumer_indices:
                if provider_index != consumer_index:
                    edges[provider_index].add(consumer_index)
    for key, consumer_indices in liability_consumers.items():
        for provider_index in liability_providers.get(key, []):
            for consumer_index in consumer_indices:
                if provider_index != consumer_index:
                    edges[provider_index].add(consumer_index)

    if not edges:
        return group

    indegree = {index: 0 for index in range(len(group))}
    for targets in edges.values():
        for target in targets:
            indegree[target] += 1

    ready = [index for index, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    ordered: list[int] = []
    while ready:
        index = heapq.heappop(ready)
        ordered.append(index)
        for target in sorted(edges.get(index, ())):
            indegree[target] -= 1
            if indegree[target] == 0:
                heapq.heappush(ready, target)

    if len(ordered) != len(group):
        # 依赖成环时不做猜测，保留源顺序。
        return group
    return [group[index] for index in ordered]
