"""跟单记录数据库（backend/core/record_store.py）。"""
import sqlite3

from backend.core import record_store as rs


def rec(**kw):
    base = {"symbol": "rb2610", "src_action": "开多", "src_volume": 2, "src_price": 3500.0,
            "action": "open_short", "volume": 2, "price": 3502.0, "status": "已委托",
            "message": "委托已提交", "vt_orderids": ["CTP.1"], "traded": 0}
    base.update(kw)
    return base


def add(r=None, ts=1000.0, day="2026-12-01", broker="simnow", username="u1"):
    return rs.add(ts, day, broker, username, r or rec())


def test_add_and_read_back_roundtrip_keeps_value_types():
    rid = add()
    assert isinstance(rid, int)
    (got,) = rs.recent(10)
    assert got["id"] == rid and got["symbol"] == "rb2610" and got["day"] == "2026-12-01"
    assert got["src_volume"] == 2 and isinstance(got["src_volume"], int)      # 整数手数读回仍是 int
    assert got["price"] == 3502.0 and got["vt_orderids"] == ["CTP.1"] and got["cancel_by_close"] is False
    assert (got["broker"], got["username"]) == ("simnow", "u1")


def test_none_price_and_missing_fields_use_defaults():
    add({"symbol": "rb2610", "status": "已跳过", "message": "不在白名单", "price": None})
    (got,) = rs.recent(10)
    assert got["price"] is None and got["action"] == "" and got["volume"] == 0 and got["vt_orderids"] == []


def test_dirty_numbers_do_not_break_insert():
    assert add(rec(src_volume="abc", traded=None, price="x")) is not None
    (got,) = rs.recent(1)
    assert got["src_volume"] == 0 and got["traded"] == 0 and got["price"] is None


def test_update_changes_status_traded_and_message():
    rid = add()
    assert rs.update(rid, rec(status="已成交", traded=2, message="全部成交", cancel_by_close=True))
    (got,) = rs.recent(1)
    assert (got["status"], got["traded"], got["message"], got["cancel_by_close"]) == ("已成交", 2, "全部成交", True)
    assert got["symbol"] == "rb2610" and got["ts"] == 1000.0                 # 不可变字段不动


def test_close_pnl_roundtrip_update_and_null_default():
    rid = add()
    assert rs.recent(1)[0]["close_pnl"] is None                              # 开仓 / 还没算出来：NULL
    assert rs.update(rid, rec(status="已成交", traded=2, close_pnl=-35.5))
    assert rs.recent(1)[0]["close_pnl"] == -35.5
    add(rec(close_pnl=0))                                                     # 0 是有效盈亏，不能当成「没有」
    assert rs.recent(1)[0]["close_pnl"] == 0
    add(rec(close_pnl="x"))                                                   # 脏数据：入库成 NULL，不报错
    assert rs.recent(1)[0]["close_pnl"] is None


def test_old_database_without_close_pnl_column_is_upgraded_in_place():
    """升级前的库（只有 v1 表结构、已有记录）打开后要自动加列，旧记录的平仓盈亏为 NULL，数据不丢。"""
    import os
    path = rs.db_path()                                                       # conftest 已把数据目录隔离到临时目录
    os.makedirs(os.path.dirname(path), exist_ok=True)
    raw = sqlite3.connect(path)
    rs._v1(raw)
    raw.execute("INSERT INTO copy_records (ts, day, symbol, action, volume, status, message) "
                "VALUES (1, '2026-11-30', 'rb2610', 'close_long', 1, '已成交', '老记录')")
    raw.execute("PRAGMA user_version = 1")
    raw.commit()
    raw.close()
    (old,) = rs.recent(10)
    assert old["message"] == "老记录" and old["close_pnl"] is None
    assert rs.update(old["id"], {**old, "close_pnl": 12.0}) and rs.recent(1)[0]["close_pnl"] == 12.0


def test_update_with_unknown_id_or_none_is_safe():
    assert rs.update(None, rec()) is False
    assert rs.update(999, rec()) is True                                      # 没有这一行：UPDATE 影响 0 行，不报错
    assert rs.recent(10) == []


def test_recent_is_newest_first_and_limited():
    for i in range(5):
        add(rec(message=f"m{i}"))
    assert [r["message"] for r in rs.recent(3)] == ["m4", "m3", "m2"]


def test_recent_filters_by_account():
    add(rec(message="a"), broker="simnow", username="u1")
    add(rec(message="b"), broker="simnow", username="u2")
    add(rec(message="c"), broker="citic", username="u1")
    assert [r["message"] for r in rs.recent(10, "simnow", "u1")] == ["a"]
    assert [r["message"] for r in rs.recent(10, "simnow", "u2")] == ["b"]
    assert len(rs.recent(10)) == 3                                            # 不传账号 = 全部


def test_query_paging_total_and_order():
    for i in range(7):
        add(rec(message=f"m{i}"))
    p1 = rs.query(page=1, page_size=3)
    p3 = rs.query(page=3, page_size=3)
    assert p1["total"] == 7 and [r["message"] for r in p1["records"]] == ["m6", "m5", "m4"]
    assert [r["message"] for r in p3["records"]] == ["m0"]
    assert rs.query(page=9, page_size=3)["records"] == []


def test_query_filters_day_range_status_and_keyword():
    add(rec(status="已成交", message="x"), day="2026-11-30")
    add(rec(status="已撤单", message="超时"), day="2026-12-01")
    add(rec(status="已成交", symbol="hc2610", message="100%成交_ok"), day="2026-12-02")
    assert rs.query(start="2026-12-01")["total"] == 2
    assert rs.query(end="2026-12-01")["total"] == 2
    assert rs.query(start="2026-12-01", end="2026-12-01")["total"] == 1
    assert rs.query(status="已成交")["total"] == 2
    assert rs.query(keyword="hc")["records"][0]["symbol"] == "hc2610"
    assert rs.query(keyword="超时")["total"] == 1
    # LIKE 通配符要按字面量匹配
    assert rs.query(keyword="100%")["total"] == 1
    assert rs.query(keyword="%")["total"] == 1
    assert rs.query(keyword="_")["total"] == 1


def test_purge_before_deletes_older_days_only():
    add(day="2026-10-01")
    add(day="2026-11-30")
    add(day="2026-12-01")
    assert rs.purge_before("2026-12-01") == 2
    assert [r["day"] for r in rs.recent(10)] == ["2026-12-01"]
    assert rs.count() == 1


def test_ids_keep_increasing_after_deleting_latest_rows():
    """AUTOINCREMENT：删掉最新几条后 id 不会被复用，重启后编号接着往下排。"""
    a, b = add(), add()
    rs.purge_before("2999-01-01")
    c = add()
    assert c > b > a


def test_database_errors_do_not_propagate(monkeypatch):
    def boom():
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(rs, "_connect", boom)
    assert rs.add(1.0, "2026-12-01", "b", "u", rec()) is None
    assert rs.update(1, rec()) is False
    assert rs.recent(10) == []
    assert rs.query() == {"total": 0, "records": []}
    assert rs.purge_before("2026-12-01") == 0
    assert rs.count() == 0


# ---- 今日统计（stats_since）：直接在库里聚合，不受界面 500 条列表限制 ----

def test_stats_since_counts_orders_closed_and_wins():
    add(rec(action="open_short", status="已成交"), ts=2000.0)                       # 开仓成交：计笔数
    add(rec(action="open_long", status="部分成交"), ts=2000.5)                      # 开仓部分成交：计笔数
    add(rec(action="close_long", status="已成交", close_pnl=100.0), ts=2001.0)      # 盈利
    add(rec(action="close_long", status="已成交", close_pnl=-50.0), ts=2002.0)      # 亏损
    add(rec(action="close_short", status="已成交", close_pnl=0.0), ts=2003.0)       # 持平：算一笔平仓，不算盈利
    add(rec(action="close_long", status="已成交", close_pnl=None), ts=2004.0)       # 算不出盈亏：不参与胜率
    add(rec(action="close_long", status="已跳过"), ts=2005.0)                       # 没下单：不算笔数
    add(rec(action="open_long", status="已撤单"), ts=2006.0)                        # 撤单：不算笔数
    add(rec(action="open_long", status="已拒绝"), ts=2007.0)                        # 拒绝：不算笔数
    add(rec(action="open_long", status="失败"), ts=2008.0)                          # 失败：不算笔数
    add(rec(action="open_long", status="已委托"), ts=2009.0)                        # 未成交：不算笔数
    # 笔数只算开仓成交（2 笔），平仓成交不计笔数；胜率只看平仓
    assert rs.stats_since(2000.0) == {"orders": 2, "closed": 3, "wins": 1}


def test_stats_since_respects_start_boundary_inclusive():
    add(rec(action="open_long", status="已成交"), ts=1999.9)
    add(rec(action="open_long", status="已成交"), ts=2000.0)
    add(rec(action="close_long", status="已成交", close_pnl=10.0), ts=1999.9)
    add(rec(action="close_long", status="已成交", close_pnl=10.0), ts=2000.0)
    assert rs.stats_since(2000.0) == {"orders": 1, "closed": 1, "wins": 1}


def test_stats_since_filters_by_trading_account_and_handles_empty():
    add(rec(action="open_long", status="已成交"), ts=3000.0, username="u1")
    add(rec(action="open_long", status="已成交"), ts=3001.0, username="u2")
    assert rs.stats_since(3000.0, "simnow", "u1")["orders"] == 1
    assert rs.stats_since(3000.0)["orders"] == 2
    assert rs.stats_since(9999.0) == {"orders": 0, "closed": 0, "wins": 0}


def test_stats_since_is_not_capped_at_500_records():
    for i in range(520):
        add(rec(action="open_long", status="已成交"), ts=4000.0 + i)
        add(rec(action="close_long", status="已成交", close_pnl=1.0), ts=4000.0 + i)
    assert rs.stats_since(4000.0) == {"orders": 520, "closed": 520, "wins": 520}


def test_stats_since_database_error_returns_zeros(monkeypatch):
    def boom():
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(rs, "_connect", boom)
    assert rs.stats_since(0) == {"orders": 0, "closed": 0, "wins": 0}
