"""缺陷注入矩阵（trainAI）：14 类故障 × 8 个离线测试文件。

    python bench_inject.py                 # 跑全矩阵
    python bench_inject.py --faults F10,F14
    python bench_inject.py --json out.json

判定口径：某故障一旦让任意一个测试文件"变红"（退出码非 0 或出现失败数 > 0），
就算被这个套件抓到。全绿说明测试对这个实现错误是盲的。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
SUITES = [
    "test_watch.py",
    "test_decide.py",
    "test_policy.py",
    "test_route.py",
    "test_store.py",
    "test_watch_worker.py",
    "test_geo.py",
    "test_push.py",
]
_FAIL_RE = re.compile(r"失败\s*[:：]?\s*(\d+)")
_PASS_RE = re.compile(r"通过\s*[:：]?\s*(\d+)")


def _fault_ids() -> list[str]:
    sys.path.insert(0, str(BASE))
    import inject
    return list(inject.FAULTS)


def run_one(fault: str, suite: str, timeout: int = 300) -> dict:
    cmd = [sys.executable, str(BASE / "inject.py"), "run", fault, suite]
    started = time.time()
    proc = subprocess.run(cmd, cwd=str(BASE), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)
    out = (proc.stdout or "") + (proc.stderr or "")
    fails = max([int(m) for m in _FAIL_RE.findall(out)] or [0])
    passes = max([int(m) for m in _PASS_RE.findall(out)] or [0])
    # 只认退出码：测试脚本自己在末尾 sys.exit(0/1)，比正文里的"失败"字样可靠
    caught = proc.returncode != 0
    first_fail = ""
    for line in out.splitlines():
        if "FAIL" in line or "Traceback" in line or "AssertionError" in line:
            first_fail = line.strip()[:160]
            break
    if not first_fail and caught:
        tail = [l for l in out.splitlines() if l.strip()][-3:]
        first_fail = " / ".join(t.strip() for t in tail)[:160]
    return {
        "fault": fault,
        "suite": suite,
        "caught": caught,
        "exit": proc.returncode,
        "passes": passes,
        "fails": fails,
        "seconds": round(time.time() - started, 2),
        "first_fail": first_fail,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--faults", default="")
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    ids = [f.strip() for f in args.faults.split(",") if f.strip()] or _fault_ids()
    print(f"注入矩阵：{len(ids)} 类故障 × {len(SUITES)} 个测试文件\n")

    results = []
    for fid in ids:
        hit_suite, hit_fail = "", ""
        for suite in SUITES:
            r = run_one(fid, suite)
            results.append(r)
            if r["caught"] and not hit_suite:
                hit_suite, hit_fail = suite, r["first_fail"]
            if r["caught"]:
                break                      # 抓到一个就够，不必跑完
        mark = "✅" if hit_suite else "❌ 漏"
        print(f"{fid} {mark:<4} {hit_suite or '（全绿，测试对此无感）'}  {hit_fail[:80]}")

    caught = sum(1 for f in dict.fromkeys(r["fault"] for r in results)
                 if any(r["caught"] and r["fault"] == f for r in results))
    total = len(ids)
    print(f"\n抓取率：{caught}/{total} = {caught / total:.0%}")
    print(f"总执行 {len(results)} 次，耗时 {sum(r['seconds'] for r in results):.0f} 秒")

    if args.json:
        Path(args.json).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"明细已写入 {args.json}")
    return 0 if caught == total else 1


if __name__ == "__main__":
    sys.exit(main())
