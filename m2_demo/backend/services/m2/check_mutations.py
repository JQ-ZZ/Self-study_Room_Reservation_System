"""M2 的故障注入验收：故意破坏实现，确认测试真的能发现。

只替换本进程内的函数对象，不改源码文件，用法与 m3/check_mutations.py 一致。
每个变异都对应 M2 一条不该被破坏的业务不变量：

  skip-room-conflict   去掉同教室时段冲突检查   → 两份申请可以占用同一间教室
  skip-sync-record     审批通过后不写 outbox    → 教室永远不会被真正占用
  ignore-sync-failure  同步失败也标成功         → 审批结果谎报成"已占用"

如果某个变异跑完测试仍然全绿，说明对应的断言是恒真的，测试没有保护这条不变量。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import pytest

SERVICE_ROOT = Path(__file__).resolve().parent

MUTATIONS = ("skip-room-conflict", "skip-sync-record", "ignore-sync-failure")


def _apply(mutation: str) -> str:
    """施加变异，返回应当因此失败的测试节点 ID。"""
    if str(SERVICE_ROOT) not in sys.path:
        sys.path.insert(0, str(SERVICE_ROOT))
    # 先切换到服务根目录，测试路径与 conftest 的定位都以此为准。
    os.chdir(SERVICE_ROOT)

    from app import worker
    from app.routers import applications as router

    if mutation == "skip-room-conflict":
        router._find_conflict = lambda db, app: None
        return "tests/test_m2_flow.py::test_conflict_rejected_at_second_approval"

    if mutation == "skip-sync-record":
        router._sync_record = lambda db, app, action: None
        return "tests/test_m2_flow.py::test_full_two_level_approval_occupies_room"

    if mutation == "ignore-sync-failure":
        original = worker._mark

        def always_succeeded(rec_id, session_factory, *, status, last_error, next_retry_at, attempts_delta=0):
            return original(
                rec_id, session_factory,
                status="SUCCEEDED", last_error=None, next_retry_at=None,
                attempts_delta=attempts_delta,
            )

        worker._mark = always_succeeded
        return "tests/test_m2_flow.py::test_sync_failure_is_visible_and_retryable"

    raise SystemExit(f"未知的故障注入：{mutation}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mutation", choices=MUTATIONS)
    args = parser.parse_args()

    target = _apply(args.mutation)
    result = pytest.main([target, "-q", "--tb=no", "-p", "no:cacheprovider"])

    if result == pytest.ExitCode.TESTS_FAILED:
        print(f"[ok] 故障注入被测试捕获：{args.mutation}")
        return 0
    print(
        f"[FAIL] 故障注入未被捕获：{args.mutation}"
        f"（pytest exit={int(result)}；测试仍然通过说明对应断言没有真正校验该不变量）"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
