"""期货龙虎榜入库测试：python -m pytest tests/test_lhb.py -q

覆盖：存储层（建表 / 净持仓口径 / 替换 / 台账 / 删除）、东财取数（合约代码方言 / 区间抓取 / 跳过已抓 / 失败降级）、
以及导入流程接入（单文件上传、压缩包批量导入只抓本次实际入库的交易日、龙虎榜失败不影响行情导入、删合约清理龙虎榜）。
全部不联网：conftest 已把 lhb_service._query_range 屏蔽为空，这里按需换成假数据。
"""
import io
import os
import sys
import time
import zipfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from backend import app as backend  # noqa: E402
from backend.core import lhb_store  # noqa: E402
from backend.services import lhb_service, tick_store  # noqa: E402

client = backend.app.test_client()


# ----------------------------------------------------------------------------
# 假的东财数据
# ----------------------------------------------------------------------------
def em_row(day, member, lp=None, lc=None, sp=None, sc=None, typ="0", volume=None, settle=4000):
    return {"TYPE": typ, "TRADE_DATE": f"{day} 00:00:00", "MEMBER_NAME_ABBR": member,
            "VOLUME": volume, "VOLUME_CHANGE": None,
            "LONG_POSITION": lp, "LP_CHANGE": lc, "SHORT_POSITION": sp, "SP_CHANGE": sc,
            "SETTLE_PRICE": settle}


def fake_em(calls=None, rows_by_day=None):
    """返回一个替换 _query_range 的函数：按区间过滤 rows_by_day，并记录调用参数。"""
    rows_by_day = rows_by_day or {}

    def fn(code, start, end):
        if calls is not None:
            calls.append((code, start, end))
        out = []
        for d, rows in rows_by_day.items():
            if start <= d <= end:
                out += rows
        return out
    return fn


DAY_ROWS = {
    "2026-11-02": [
        em_row("2026-11-02", "国泰君安", lp=9873, lc=-1032, sp=14466, sc=2177, volume=100),
        em_row("2026-11-02", "中信期货", lp=7881, lc=-85, sp=5532, sc=-1412),
        em_row("2026-11-02", "本日合计", lp=1, typ="5"),            # 汇总行：必须忽略
    ],
    "2026-11-03": [
        em_row("2026-11-03", "国泰君安", lp=9000, lc=-873, sp=14000, sc=-466),
    ],
}


# ----------------------------------------------------------------------------
# 存储层
# ----------------------------------------------------------------------------
def test_save_day_computes_net_position_and_change():
    rows = [
        {"member": "国泰君安", "long_position": 9873, "long_change": -1032, "short_position": 14466,
         "short_change": 2177},
        {"member": "徽商期货", "long_position": 1778, "long_change": 277},                 # 只在多头榜：空侧按 0
        {"member": "国联期货", "short_position": 2254, "short_change": -1814},             # 只在空头榜：多侧按 0
    ]
    assert lhb_store.save_day("FU2701", "2026-12-03", rows, "SHFE")
    got = {r["member"]: r for r in lhb_store.query("fu2701", "2026-12-03", "2026-12-03")}
    assert got["国泰君安"]["net_position"] == -4593 and got["国泰君安"]["net_change"] == -3209
    assert got["徽商期货"]["net_position"] == 1778 and got["徽商期货"]["net_change"] == 277
    assert got["国联期货"]["net_position"] == -2254 and got["国联期货"]["net_change"] == 1814
    assert got["徽商期货"]["short_position"] is None          # 不在榜内是 NULL，不是 0
    assert got["国泰君安"]["symbol"] == "fu2701" and got["国泰君安"]["exchange"] == "SHFE"


def test_save_day_replaces_that_day_and_keeps_others():
    lhb_store.save_day("fu2701", "2026-11-02", [{"member": "A", "long_position": 1}])
    lhb_store.save_day("fu2701", "2026-11-03", [{"member": "B", "long_position": 2}])
    lhb_store.save_day("fu2701", "2026-11-02", [{"member": "C", "long_position": 3}])   # 重抓：整天替换
    got = lhb_store.query("fu2701")
    assert [(r["trade_date"], r["member"]) for r in got] == [("2026-11-02", "C"), ("2026-11-03", "B")]


def test_save_day_dedups_member_and_records_empty_day():
    lhb_store.save_day("fu2701", "2026-11-02",
                       [{"member": "A", "long_position": 1}, {"member": "A", "long_position": 99}, {"member": " "}])
    assert [r["long_position"] for r in lhb_store.query("fu2701")] == [1]
    # 空列表：登记「抓过了，没有数据」
    assert lhb_store.save_day("fu2701", "2026-11-04", [])
    assert lhb_store.fetched_days("fu2701") == {"2026-11-02": 1, "2026-11-04": 0}


def test_query_range_member_and_summary_and_remove():
    for d in ("2026-11-02", "2026-11-03", "2026-11-04"):
        lhb_store.save_day("fu2701", d, [{"member": "A", "long_position": 1}, {"member": "B", "long_position": 2}])
    lhb_store.save_day("rb2701", "2026-11-02", [{"member": "A", "long_position": 5}])
    assert len(lhb_store.query("fu2701", "2026-11-03", "2026-11-04")) == 4        # 区间含两端
    assert [r["member"] for r in lhb_store.query("fu2701", member="B")] == ["B", "B", "B"]
    s = {x["symbol"]: x for x in lhb_store.summary()}
    assert s["fu2701"] == {"symbol": "fu2701", "days": 3, "start": "2026-11-02", "end": "2026-11-04", "rows": 6}
    assert lhb_store.remove_symbol("FU2701") == 6
    assert lhb_store.query("fu2701") == [] and lhb_store.fetched_days("fu2701") == {}
    assert len(lhb_store.query("rb2701")) == 1                                    # 别的合约不受影响


def test_store_survives_reconnect_and_creates_schema_version():
    lhb_store.save_day("fu2701", "2026-11-02", [{"member": "A", "long_position": 1}])
    with lhb_store._lock:
        lhb_store._conn.close()
        lhb_store._conn = None
        lhb_store._conn_path = None
    assert len(lhb_store.query("fu2701")) == 1
    with lhb_store._lock:
        assert lhb_store._connect().execute("PRAGMA user_version").fetchone()[0] == len(lhb_store.MIGRATIONS)


def test_store_errors_do_not_raise(monkeypatch):
    def boom():
        raise OSError("disk gone")
    monkeypatch.setattr(lhb_store, "_connect", boom)
    assert lhb_store.save_day("fu2701", "2026-11-02", [{"member": "A"}]) is False
    assert lhb_store.query("fu2701") == [] and lhb_store.fetched_days("fu2701") == {}
    assert lhb_store.summary() == [] and lhb_store.remove_symbol("fu2701") == 0


# ----------------------------------------------------------------------------
# 东财取数
# ----------------------------------------------------------------------------
@pytest.mark.parametrize("symbol,exchange,code", [
    ("fu2701", "SHFE", "FU2701"),        # 上期所 / 大商所 / 中金所：大写
    ("i2701", "DCE", "I2701"),
    ("IF2701", "CFFEX", "IF2701"),
    ("lu2701", "INE", "lu2701"),         # 上期能源 / 广期所：小写
    ("SI2701", "GFEX", "si2701"),
    ("SHFE.fu2701", "SHFE", "FU2701"),   # 带交易所前缀
])
def test_eastmoney_code_dialects(symbol, exchange, code):
    assert lhb_service.eastmoney_code(symbol, exchange) == code


def test_eastmoney_code_czce_pads_year_to_four_digits():
    from datetime import date
    assert lhb_service._czce_full_ym("701", date(2026, 12, 3)) == "2701"
    assert lhb_service._czce_full_ym("612", date(2026, 12, 3)) == "2612"
    assert lhb_service._czce_full_ym("001", date(2026, 12, 3)) == "3001"     # 个位年份已过，是下一个十年
    assert lhb_service.eastmoney_code("MA2701", "CZCE") == "MA2701"          # 已是 4 位：不动
    assert lhb_service.eastmoney_code("ma701", "CZCE") == "MA2701"
    assert lhb_service.eastmoney_code("rubbish", "SHFE") == ""


def test_exchange_of_uses_trading_sessions_table():
    assert lhb_service.exchange_of("fu2701") == "SHFE"
    assert lhb_service.exchange_of("m2701") == "DCE"
    assert lhb_service.exchange_of("si2701") == "GFEX"
    assert lhb_service.exchange_of("zz9999") == ""                           # 未收录品种


def test_fetch_range_stores_members_ignores_summary_rows(monkeypatch):
    calls = []
    monkeypatch.setattr(lhb_service, "_query_range", fake_em(calls, DAY_ROWS))
    r = lhb_service.fetch_range("fu2701", ["2026-11-02", "2026-11-03"])
    assert r["status"] == "ok" and r["exchange"] == "SHFE"
    assert (r["requested"], r["fetched"], r["withData"], r["rows"]) == (2, 2, 2, 3)
    assert calls == [("FU2701", "2026-11-02", "2026-11-03")]                  # 一次请求覆盖整段区间
    got = lhb_store.query("fu2701")
    assert [(x["trade_date"], x["member"]) for x in got] == [
        ("2026-11-02", "中信期货"), ("2026-11-02", "国泰君安"), ("2026-11-03", "国泰君安")]
    assert "本日合计" not in {x["member"] for x in got}


def test_fetch_range_registers_days_without_data_and_skips_them_next_time(monkeypatch):
    calls = []
    monkeypatch.setattr(lhb_service, "_query_range", fake_em(calls, DAY_ROWS))
    days = ["2026-11-02", "2026-11-03", "2026-11-04"]                        # 11-04 东财没有数据
    r = lhb_service.fetch_range("fu2701", days)
    assert (r["fetched"], r["withData"]) == (3, 2) and "未披露" in r["message"]
    assert lhb_store.fetched_days("fu2701")["2026-11-04"] == 0
    calls.clear()
    r2 = lhb_service.fetch_range("fu2701", days)                             # 全部已抓过：不联网
    assert calls == [] and r2["cached"] == 3 and r2["fetched"] == 0 and r2["status"] == "ok"


def test_fetch_range_only_fetches_missing_days(monkeypatch):
    calls = []
    monkeypatch.setattr(lhb_service, "_query_range", fake_em(calls, DAY_ROWS))
    lhb_service.fetch_range("fu2701", ["2026-11-02"])
    calls.clear()
    r = lhb_service.fetch_range("fu2701", ["2026-11-02", "2026-11-03"])
    assert calls == [("FU2701", "2026-11-03", "2026-11-03")]                 # 只请求没抓过的那天
    assert r["cached"] == 1 and r["fetched"] == 1


def test_fetch_range_degrades_without_raising(monkeypatch):
    import requests

    def offline(code, start, end):
        raise requests.ConnectionError("no network")
    monkeypatch.setattr(lhb_service, "_query_range", offline)
    r = lhb_service.fetch_range("fu2701", ["2026-11-02"])
    assert r["status"] == "error" and "龙虎榜获取失败" in r["message"]
    assert lhb_store.fetched_days("fu2701") == {}                            # 失败不登记台账，下次还会重试

    monkeypatch.setattr(lhb_service, "_query_range", lambda *a: (_ for _ in ()).throw(RuntimeError("bug")))
    assert lhb_service.fetch_range("fu2701", ["2026-11-02"])["status"] == "error"   # 意外异常也不外抛


def test_fetch_range_skips_unknown_product_and_empty_days(monkeypatch):
    called = []
    monkeypatch.setattr(lhb_service, "_query_range", fake_em(called, DAY_ROWS))
    r = lhb_service.fetch_range("zz9999", ["2026-11-02"])
    assert r["status"] == "skipped" and "未收录" in r["message"] and called == []
    r = lhb_service.fetch_range("fu2701", [])
    assert r["status"] == "skipped" and called == []
    r = lhb_service.fetch_range("fu2701", ["not-a-date"])
    assert r["status"] == "skipped" and called == []


# ----------------------------------------------------------------------------
# 导入流程接入
# ----------------------------------------------------------------------------
FU_HEADER = "InstrumentID,TradingTime,BS,LastPrice,Volume"


def fu_csv(symbol, day):
    rows = [f"{symbol},{day} 9:00:00,多开,3000,10", f"{symbol},{day} 9:00:01,空平,3001,12"]
    return ("\n".join([FU_HEADER] + rows)).encode("utf-8")


@pytest.fixture
def depth_dir(tmp_path, monkeypatch):
    """行情库指到本用例独占的临时目录（用 monkeypatch，不污染其它测试模块依赖的全局环境变量）。"""
    monkeypatch.setenv("DEPTH_FILES_DIR", str(tmp_path / "depth_files"))
    tick_store.reset_state()
    yield
    tick_store.reset_state()


def upload(content, name="t.csv", overwrite=True):
    data = {"file": (io.BytesIO(content), name)}
    if overwrite:
        data["overwrite"] = "1"
    return client.post("/api/depth/upload", data=data, content_type="multipart/form-data")


def inner_zip(csv, csv_name):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(csv_name, csv)
    return buf.getvalue()


def archive(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path, data in entries.items():
            z.writestr(path, data)
    return buf.getvalue()


def upload_archive(content, product, overwrite=False):
    data = {"file": (io.BytesIO(content), "all.zip"), "product": product}
    if overwrite:
        data["overwrite"] = "1"
    r = client.post("/api/depth/upload-archive", data=data, content_type="multipart/form-data")
    assert r.status_code == 200, r.get_json()
    tid = r.get_json()["taskId"]
    for _ in range(300):
        t = client.get(f"/api/depth/archive-task?id={tid}").get_json()
        if t["status"] == "done":
            return t["result"]
        assert t["status"] != "error", t["message"]
        time.sleep(0.05)
    raise AssertionError("批量导入任务超时")


def test_single_upload_fetches_lhb_for_imported_day(depth_dir, monkeypatch):
    calls = []
    monkeypatch.setattr(lhb_service, "_query_range", fake_em(calls, DAY_ROWS))
    r = upload(fu_csv("fu2701", "2026-11-02"), "fu.csv")
    assert r.status_code == 200
    j = r.get_json()
    assert j["saved"] is True
    assert j["lhb"]["status"] == "ok" and j["lhb"]["symbol"] == "fu2701" and j["lhb"]["withData"] == 1
    assert calls == [("FU2701", "2026-11-02", "2026-11-02")]                 # 只抓这次导入的交易日
    assert {x["member"] for x in lhb_store.query("fu2701")} == {"国泰君安", "中信期货"}


def test_single_upload_survives_lhb_failure(depth_dir, monkeypatch):
    import requests

    def offline(code, start, end):
        raise requests.ConnectionError("no network")
    monkeypatch.setattr(lhb_service, "_query_range", offline)
    r = upload(fu_csv("fu2701", "2026-11-02"), "fu.csv")
    assert r.status_code == 200                                              # 行情导入照常成功
    j = r.get_json()
    assert j["saved"] is True and j["lhb"]["status"] == "error"
    assert [c["symbol"] for c in client.get("/api/depth/contracts").get_json()["contracts"]] == ["fu2701"]


def test_archive_import_fetches_lhb_per_contract_with_its_days(depth_dir, monkeypatch):
    calls = []
    monkeypatch.setattr(lhb_service, "_query_range", fake_em(calls, DAY_ROWS))
    content = archive({
        "202611/20261102/fu2701.zip": inner_zip(fu_csv("fu2701", "2026-11-02"), "fu2701.csv"),
        "202611/20261103/fu2701.zip": inner_zip(fu_csv("fu2701", "2026-11-03"), "fu2701.csv"),
        "202611/20261102/fu2611.zip": inner_zip(fu_csv("fu2611", "2026-11-02"), "fu2611.csv"),
        "202611/20261102/rb2610.zip": inner_zip(fu_csv("rb2610", "2026-11-02"), "rb2610.csv"),   # 其它品种：不抓
    })
    res = upload_archive(content, "fu")
    assert res["imported"] == 3
    by_symbol = {x["symbol"]: x for x in res["lhb"]}
    assert set(by_symbol) == {"fu2611", "fu2701"} and by_symbol["fu2701"]["requested"] == 2
    assert sorted(calls) == [("FU2611", "2026-11-02", "2026-11-02"), ("FU2701", "2026-11-02", "2026-11-03")]
    assert len(lhb_store.query("fu2701")) == 3                               # 11-02 两个会员 + 11-03 一个


def test_archive_reimport_skips_already_imported_days(depth_dir, monkeypatch):
    calls = []
    monkeypatch.setattr(lhb_service, "_query_range", fake_em(calls, DAY_ROWS))
    content = archive({"202611/20261102/fu2701.zip": inner_zip(fu_csv("fu2701", "2026-11-02"), "fu2701.csv")})
    upload_archive(content, "fu")
    calls.clear()
    res = upload_archive(content, "fu")                                      # 再导一次：行情被跳过，龙虎榜也不抓
    assert res["skipped"] == 1 and res["imported"] == 0
    assert calls == [] and res["lhb"] == []


def test_deleting_contract_removes_its_lhb(depth_dir, monkeypatch):
    monkeypatch.setattr(lhb_service, "_query_range", fake_em(None, DAY_ROWS))
    upload(fu_csv("fu2701", "2026-11-02"), "fu.csv")
    assert lhb_store.query("fu2701")
    r = client.delete("/api/depth/contracts", json={"symbol": "fu2701"})
    assert r.status_code == 200
    assert lhb_store.query("fu2701") == [] and lhb_store.fetched_days("fu2701") == {}


def test_lhb_db_is_in_backup_export():
    from backend.services import backup_service as bs
    assert bs.BACKUP_DBS["futures_lhb.db"][0] is lhb_store
    assert {t for t, _ in bs._PLAN["futures_lhb.db"]} == {"futures_lhb", "futures_lhb_days"}
