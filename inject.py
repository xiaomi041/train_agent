"""故障注入器（trainAI）：故意把盯票 Agent 改坏，看测试套件能不能发现。

    python inject.py list
    python inject.py run <fault_id> <test_file.py>

原则与 PersonalAI 侧一致：
1. 不改生产代码，全部运行时 monkeypatch；
2. 每个故障都对应一类真实可能出现的实现错误（本项目历史上真踩过的坑优先）；
3. 判定只看"测试套件是否变红"。
"""
from __future__ import annotations

import runpy
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


def _mods():
    import decider
    import notify
    import policy
    import route
    import watch
    import watch_worker
    return watch, decider, policy, route, notify, watch_worker


# ---------------------------------------------------------------- 结构性
def f01_check_ignores_budget():
    """约束判定不再看预算：再贵的票都算"可买"，用户被推 ¥2000 的票。"""
    watch, *_ = _mods()
    orig = watch.check

    def patched(scheme, goal):
        bad = [b for b in orig(scheme, goal) if b != watch.VIOLATION_PRICE]
        return bad

    watch.check = patched
    return "check 忽略预算"


def f02_check_ignores_arrive():
    """忽略到达时段：凌晨 3 点到的车也被判定为可买。"""
    watch, *_ = _mods()
    orig = watch.check

    def patched(scheme, goal):
        return [b for b in orig(scheme, goal) if b != watch.VIOLATION_ARRIVE]

    watch.check = patched
    return "check 忽略到达时段"


def f03_rank_reversed():
    """排序反过来：推荐最贵最慢的，而不是最优的。"""
    watch, *_ = _mods()
    orig = watch.rank
    watch.rank = lambda schemes, goal: list(reversed(orig(schemes, goal)))
    return "rank 排序反转"


def f04_decide_never_gives_up():
    """永不放弃：无解也一直"等待"，任务永远占着名额。"""
    watch, *_ = _mods()
    orig = watch.decide
    watch.decide = lambda schemes, goal, decider=None: watch.Decision(
        "等待", getattr(goal, "relax_level", 0), "继续等")
    return "decide 永不放弃"


def f05_relax_order_swapped():
    """放宽顺序改成先放钱：本该先放宽日期/换乘，结果直接抬预算。"""
    watch, *_ = _mods()
    watch.RELAX_ORDER = ["money", "time", "seat", "date", "transfer", "arrive"]
    return "放宽顺序改为先放预算"


# ---------------------------------------------------------------- 隐蔽
def f06_decider_cache_key_ignores_dims():
    """决策缓存键忽略"已放宽维度"：不同局面复用了同一个决策。"""
    decider, *_ = _mods()[1:2]
    orig = decider._situation

    def patched(goal, dims, bad, best):
        return orig(goal, set(), bad, best)

    decider._situation = patched
    return "缓存键忽略已放宽维度"


def f07_decider_quota_off():
    """配额检查失效：模型决策无上限调用，成本失控。"""
    decider = _mods()[1]
    decider._quota_ok = lambda goal_id: True
    return "决策配额失效"


def f08_policy_double_counts():
    """误报被重复计数（JOIN 出重复行的经典错误）：1 次误报被算成 2 次，提前收紧。"""
    policy = _mods()[2]
    orig = policy.wrong_seat_counts

    def patched(store, days=90):
        base = orig(store, days)
        return {k: {"total": v["total"] * 2,
                    "seats": {s: n * 2 for s, n in v["seats"].items()}}
                for k, v in base.items()}

    policy.wrong_seat_counts = patched
    return "误报计数翻倍"


def f09_policy_clears_seats():
    """收紧时把所有席别都清空：任务从此"什么都买不到"。"""
    policy = _mods()[2]
    orig = policy.apply

    def patched(goal, tight):
        dropped = orig(goal, tight)
        goal.seat_prefs = []
        return dropped

    policy.apply = patched
    return "收紧清空席别"


def f10_route_ignores_next_day():
    """跨天时间漏算：两段中转跨两天时，总耗时少算 24 小时。"""
    route = _mods()[3]
    orig = route._chain_times

    def patched(chain, date):
        dep, arr = orig(chain, date)
        from datetime import timedelta
        if arr.date() != dep.date():
            return dep, arr - timedelta(days=1)
        return dep, arr

    route._chain_times = patched
    return "跨天耗时少算 24h"


def f11_route_gap_ignores_min():
    """换乘最短间隔失效：30 分钟的下限不再检查，导出赶不上的换乘。"""
    route = _mods()[3]
    route.MIN_GAP_MIN = 0
    return "换乘最短间隔失效"


def f12_store_prune_off():
    """事件裁剪失效：长跑后库无限膨胀（30 天 86400 行）。"""
    watch = _mods()[0]
    orig = watch.Store.prune_events
    watch.Store.prune_events = lambda self, keep_per_goal=200, keep_days=30: 0
    return "事件裁剪失效"


def f13_worker_backoff_unbounded():
    """退避不封顶：间隔一路放大到几小时，等于停止盯票。"""
    ww = _mods()[5]
    ww.BACKOFF_MAX = 100.0
    return "退避不封顶（上限被改大）"


def f14_notify_dedupe_off():
    """通知去重失效：同一次命中推两条，用户手机响两遍。"""
    notify = _mods()[4]
    notify.DEDUPE_SECONDS = 0.0
    return "通知去重关闭"


FAULTS = {
    "F01": ("check 忽略预算", f01_check_ignores_budget),
    "F02": ("check 忽略到达时段", f02_check_ignores_arrive),
    "F03": ("rank 排序反转", f03_rank_reversed),
    "F04": ("decide 永不放弃", f04_decide_never_gives_up),
    "F05": ("放宽顺序先放预算", f05_relax_order_swapped),
    "F06": ("缓存键忽略放宽维度", f06_decider_cache_key_ignores_dims),
    "F07": ("决策配额失效", f07_decider_quota_off),
    "F08": ("误报计数翻倍", f08_policy_double_counts),
    "F09": ("收紧清空席别", f09_policy_clears_seats),
    "F10": ("跨天耗时少算 24h", f10_route_ignores_next_day),
    "F11": ("换乘最短间隔失效", f11_route_gap_ignores_min),
    "F12": ("事件裁剪失效", f12_store_prune_off),
    "F13": ("退避不封顶", f13_worker_backoff_unbounded),
    "F14": ("通知去重关闭", f14_notify_dedupe_off),
}


def main_cli(argv: list[str]) -> int:
    if not argv or argv[0] == "list":
        print(f"{'ID':<5} 说明")
        for fid, (desc, _) in FAULTS.items():
            print(f"{fid:<5} {desc}")
        return 0
    if argv[0] == "run" and len(argv) >= 3:
        fid, target = argv[1], argv[2]
        if fid != "none":
            desc, fn = FAULTS[fid]
            note = fn()
            print(f"[inject] {fid} 已安装：{note}", flush=True)
        sys.argv = [target]
        try:
            runpy.run_path(str(BASE / target), run_name="__main__")
        except SystemExit as e:
            return int(e.code or 0)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main_cli(sys.argv[1:]))
