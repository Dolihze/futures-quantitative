"""补抓龙虎榜：对本机行情库里【已经导入】的合约，按各自已导入的交易日补抓东方财富龙虎榜并入库。

背景：数据库管理导入行情时会顺带抓龙虎榜，但在这个功能之前导入的合约没有抓过。本脚本一次性补上。
数据只读行情库的台账（不加载 tick），写入 %LOCALAPPDATA%\\futures-quantitative\\futures_lhb.db。

数据源：上期所 / 能源中心 / 郑商所读交易所官网的排名文件（过期合约也有）；大商所等仍走东方财富（见 lhb_service）。

用法：
    python scripts/backfill_lhb.py                      # 全部合约（可中断，重跑会跳过已抓过的交易日）
    python scripts/backfill_lhb.py fu bu                # 只补指定品种
    python scripts/backfill_lhb.py fu2701 sc2701        # 只补指定合约
    python scripts/backfill_lhb.py --dry-run            # 只看会抓什么，不联网、不写库
    python scripts/backfill_lhb.py --refetch-empty      # 把台账里「0 个会员」的天用官网重抓（以前东财对过期合约返回空）

说明：
- 已抓过的交易日（含「抓过但交易所没披露」的）由台账 futures_lhb_days 记录，重跑不会重复联网；
  加 --refetch-empty 后，官网来源的合约里登记为 0 个会员的天会重新抓一次（官网下载按交易日缓存，一个文件覆盖该所全部合约）。
- 联网失败的合约不登记台账，重跑时会重试。
- 每个合约一次区间请求，请求之间有间隔，避免被东财限流。
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from backend.core import lhb_store, trading_sessions  # noqa: E402
from backend.services import depth_service, lhb_service  # noqa: E402

REQUEST_GAP = 0.3      # 秒：两个合约之间的间隔


def covered_days(contract):
    """行情库台账里该合约已导入的全部交易日（升序）。"""
    days = set()
    for f in contract["files"]:
        days.update(f.get("days") or [])
    return sorted(days)


def select(contracts, wanted):
    """按命令行参数筛选：参数是品种代码（fu）或合约代码（fu2701），都不区分大小写。"""
    if not wanted:
        return contracts
    want = {w.lower() for w in wanted}
    out = []
    for c in contracts:
        sym = lhb_store.normalize_symbol(c["symbol"])
        if sym in want or trading_sessions.product_code(sym) in want:
            out.append(c)
    return out


def main():
    ap = argparse.ArgumentParser(description="补抓行情库已导入合约的龙虎榜")
    ap.add_argument("targets", nargs="*", help="品种或合约代码，缺省 = 全部")
    ap.add_argument("--dry-run", action="store_true", help="只统计，不联网不写库")
    ap.add_argument("--refetch-empty", action="store_true",
                    help="官网来源的合约（上期所 / 能源中心 / 郑商所）里台账登记为 0 个会员的天重新抓取")
    a = ap.parse_args()

    contracts, _bad = depth_service.scan(migrate="none")
    todo = select(contracts, a.targets)
    if not todo:
        print("没有匹配的合约（行情库里没有导入，或参数拼写不对）")
        return 1
    print(f"行情库 {depth_service.depth_files_dir()}")
    print(f"龙虎榜库 {lhb_store.db_path()}")
    print(f"待处理 {len(todo)} 个合约")

    totals = {"ok": 0, "skipped": 0, "error": 0, "partial": 0}
    rows_total = days_total = 0
    t0 = time.time()
    for i, c in enumerate(todo, 1):
        sym = lhb_store.normalize_symbol(c["symbol"])
        days = covered_days(c)
        if a.dry_run:
            have = lhb_store.fetched_days(sym, days[0], days[-1]) if days else {}
            if a.refetch_empty and lhb_service.official_supported(sym):
                have = {d: n for d, n in have.items() if n > 0}
            miss = [d for d in days if d not in have]
            print(f"[{i}/{len(todo)}] {sym:8s} {lhb_service.exchange_of(sym) or '?':5s} "
                  f"交易日 {len(days)}，已抓 {len(days) - len(miss)}，待抓 {len(miss)}")
            continue
        r = lhb_service.fetch_range(sym, days, refetch_empty=a.refetch_empty)
        totals[r["status"]] = totals.get(r["status"], 0) + 1
        rows_total += r["rows"]
        days_total += r["withData"]
        print(f"[{i}/{len(todo)}] {sym:8s} {r['exchange'] or '?':5s} {r['status']:7s} "
              f"新抓 {r['fetched']:3d} 天（有数据 {r['withData']:3d}，{r['rows']:5d} 条）"
              f"已有 {r['cached']:3d} 天  {'' if r['status'] == 'ok' else r['message']}", flush=True)
        if r["fetched"]:
            time.sleep(REQUEST_GAP)

    if a.dry_run:
        return 0
    print(f"\n完成，用时 {time.time() - t0:.0f} 秒：成功 {totals['ok']}，跳过 {totals['skipped']}，"
          f"失败 {totals['error'] + totals['partial']}；本次新增 {days_total} 个合约-交易日、{rows_total} 条会员记录")
    for s in lhb_store.summary()[:0]:
        print(s)
    return 1 if totals["error"] or totals["partial"] else 0


if __name__ == "__main__":
    sys.exit(main())
