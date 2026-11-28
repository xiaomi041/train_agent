"""稳定性长跑（trainAI）：用假时钟把 24 小时压缩成几秒，检查"盯一整天"会不会变形。

关注四件事（单测覆盖不到的组合行为）：
  1. 退避会不会收敛（间隔有上限，不会越退越远直到"等于不盯"）
  2. 命中之后会不会重复通知（页面与 worker 同时判定命中）
  3. 长时间跑事件会不会无限增长（裁剪是否真的生效）
  4. 数据源连续异常（网络 / 数据缺失）会不会把任务搞死

    python bench_stability.py            # 默认 24 小时、3 个任务
    python bench_stability.py --hours 6
"""
from __future__ import annotations

import argparse
import os
import shutil
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

_tmp = Path(tempfile.mkdtemp(prefix="stability-"))
os.environ["WATCH_DB"] = str(_tmp / "watch.db")

import notify  # noqa: E402
import watch  # noqa: E402
import watch_worker  # noqa: E402

import logging  # noqa: E402

# 长跑会打几百条"继续盯"的日志，跑基准时只想看结果
for _name in ("watch_worker", "watch", "decider", "policy", "notify"):
    logging.getLogger(_name).setLevel(logging.ERROR)

notify.QUEUE_FILE = _tmp / "notifications.jsonl"


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_goal(idx: int, interval: int) -> watch.Goal:
    return watch.Goal(
        id=f"stab-{idx}",
        origin="北京", dest="上海", date="2026-12-01",
        budget=1000.0, max_minutes=900,
        seat_prefs=["二等座"], allow_transfer=True,
        interval_sec=interval, owner="stability",
    )


def scheme(seat: str = "二等座") -> watch.Scheme:
    return watch.Scheme(
        train_no="G1", dep_station="北京南", arr_station="上海虹桥",
        dep_time="08:00", arr_time="12:30", duration_min=270,
        price=553.0, seat=seat, date="2026-12-01", kind="直达",
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=24.0)
    ap.add_argument("--step", type=float, default=60.0)
    args = ap.parse_args()

    store = watch.Store(_tmp / "watch.db")
    goals = [make_goal(1, 300), make_goal(2, 600), make_goal(3, 300)]
    for g in goals:
        store.save_goal(g)

    clock = Clock()
    sent: list[str] = []
    ticks = {"n": 0}
    seen = {"stab-2": 0}

    def fetcher(g: watch.Goal):
        ticks["n"] += 1
        hour = (clock.now - 1_800_000_000.0) / 3600.0
        if g.id == "stab-1":
            return []                                   # 永远没票：观察退避上限
        if g.id == "stab-2":
            # 第 2 小时后有票；之后即使再被检查到，也必须只通知一次
            return [scheme()] if hour >= 2 else []
        # stab-3：先网络异常，再数据缺失，再没票，最后命中
        if hour < 1:
            raise watch.FetchError("连接超时")
        if hour < 2:
            raise watch.DataError("返回体缺字段")
        if hour < 4:
            return []
        return [scheme(seat="二等座")]

    w = watch_worker.WatchWorker(
        store=store, fetcher=fetcher, notifier=lambda text, **kw: sent.append(text) or {"ok": True},
        clock=clock,
    )

    print(f"长跑：{args.hours:g} 小时，步长 {args.step:g} 秒，3 个任务\n")
    started = time.perf_counter()
    steps = int(args.hours * 3600 / args.step)
    intervals: dict[str, list] = {"stab-1": [], "stab-3": []}
    for _ in range(steps):
        brief = w.run_once()
        for item in brief or []:
            gid = item.get("id", "")
            if gid in intervals and item.get("interval"):
                intervals[gid].append(item["interval"])
        clock.advance(args.step)
        if "stab-2" in seen and seen["stab-2"] == 0:
            pass
    elapsed = time.perf_counter() - started

    st = {g.id: store.load_goal(g.id) for g in goals}
    events = store.event_count()
    size = store.db_bytes()
    hit_notifications = [s for s in sent if "命中" in s]

    print("--- 结果 ---")
    print(f"tick 次数            {ticks['n']}")
    print(f"墙钟耗时             {elapsed:.2f} s（压缩比 {args.hours * 3600 / max(elapsed, 1e-9):.0f}×）")
    print(f"任务终态             " + "，".join(f"{k}={v.status}" for k, v in st.items()))
    print(f"通知条数             {len(sent)}（其中命中 {len(hit_notifications)}）")
    print(f"事件条数             {events}")
    print(f"库大小               {size / 1024:.1f} KB")
    for gid, xs in intervals.items():
        if xs:
            print(f"{gid} 间隔            min {min(xs):.0f}s / max {max(xs):.0f}s / 样本 {len(xs)}")

    ok = True

    def check(cond: bool, label: str) -> None:
        nonlocal ok
        ok = ok and cond
        print(f"{'PASS' if cond else 'FAIL'}  {label}")

    print("--- 断言 ---")
    check(len(hit_notifications) <= 2, "命中通知不超过 2 条（三个任务里最多两个会命中）")
    check(st["stab-1"].status == "active", "持续无票的任务仍在盯（没被误判为放弃）")
    mx1 = max(intervals.get("stab-1") or [0])
    check(mx1 <= 300 * watch_worker.BACKOFF_MAX + 1, f"退避有上限（最大间隔 {mx1:.0f}s）")
    check(st["stab-2"].status == "done", "有票的任务已命中并置 done")
    check(st["stab-3"].status in ("done", "active"), "连续异常的任务没被搞死")
    check(events <= 4000, f"事件裁剪生效（{events} 条，未无限增长）")
    check(size < 4 * 1024 * 1024, f"库未膨胀（{size / 1024:.0f} KB）")

    shutil.rmtree(_tmp, ignore_errors=True)
    print("\n" + ("全部通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
