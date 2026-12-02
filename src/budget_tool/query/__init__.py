"""查询功能的统一入口。

`query flow` 按预算科目/账户查流水；`query snapshot` 查任意日期的预算
科目分布；`query balance` 查跨周期累计余额；`query mismatches` 查两侧
预算科目不一致的资产转移；`query securities` 查证券成本批次与盈亏。

所有查询都复用 `engine.compute`，不各写一套公式；待审时只返回待审原因。
"""

from .balance import (
    BalanceAccountRow,
    BalanceMonthRow,
    BalanceResult,
    BalanceTotalRow,
    balance_to_dict,
    query_balance,
    render_balance_text,
    run_balance_query,
)
from .common import compute_until, is_pending, month_of, parse_day
from .flow import (
    QueryFlowResult,
    QueryFlowRow,
    query_flow,
    render_flow_text,
    result_to_dict,
    run_flow_query,
)
from .mismatches import (
    MismatchResult,
    MismatchRow,
    mismatches_to_dict,
    query_mismatches,
    render_mismatches_text,
    run_mismatches_query,
)
from .securities import (
    LotFlowRow,
    RealizedRow,
    RemainingLotRow,
    SecurityQueryResult,
    query_securities,
    render_securities_text,
    run_securities_query,
    securities_to_dict,
)
from .snapshot import (
    SnapshotResult,
    SnapshotRow,
    SnapshotSubjectRow,
    query_snapshot,
    render_snapshot_text,
    run_snapshot_query,
    snapshot_to_dict,
)

__all__ = [
    "BalanceAccountRow",
    "BalanceMonthRow",
    "BalanceResult",
    "BalanceTotalRow",
    "LotFlowRow",
    "MismatchResult",
    "MismatchRow",
    "QueryFlowResult",
    "QueryFlowRow",
    "RealizedRow",
    "RemainingLotRow",
    "SecurityQueryResult",
    "SnapshotResult",
    "SnapshotRow",
    "SnapshotSubjectRow",
    "balance_to_dict",
    "compute_until",
    "is_pending",
    "mismatches_to_dict",
    "month_of",
    "parse_day",
    "query_balance",
    "query_flow",
    "query_mismatches",
    "query_securities",
    "query_snapshot",
    "render_balance_text",
    "render_flow_text",
    "render_mismatches_text",
    "render_securities_text",
    "render_snapshot_text",
    "result_to_dict",
    "run_balance_query",
    "run_flow_query",
    "run_mismatches_query",
    "run_securities_query",
    "run_snapshot_query",
    "securities_to_dict",
    "snapshot_to_dict",
]
