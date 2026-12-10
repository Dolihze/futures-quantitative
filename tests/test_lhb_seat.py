"""龙虎榜席位 CSV 导入测试：python -m pytest tests/test_lhb_seat.py -q

覆盖：CSV 解析（表头 / 日期 / 代码 / 空值 / 编码）、整体校验（有坏行则一行都不入库）、入库与台账、
重复导入 409 + 覆盖、品种汇总 / 合约明细、删除、与 futures_lhb 互不影响、备份导出导入带上新库。
"""
import io
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from backend import app as backend  # noqa: E402
from backend.core import lhb_seat_store, lhb_store  # noqa: E402
from backend.services import lhb_seat_service as svc  # noqa: E402

client = backend.app.test_client()

HEAD = "交易日期,交易所,品种代码,合约代码,席位,是否汇总,数据粒度,多头持仓,多头变动,空头持仓,空头变动,净持仓"
SAMPLE = "\n".join([
    HEAD,
    "20200318,CZCE,MA.CZCE,MA004.CZCE,东方汇金期货,0,合约级,2,0,0,0,2",
    "20200318,CZCE,MA.CZCE,MA004.CZCE,广州期货,0,合约级,1,0,0,0,1",
    "20200318,CZCE,MA.CZCE,MA004.CZCE,建信期货,0,合约级,0,0,9,0,-9",
    "20200318,CZCE,MA.CZCE,MA005.CZCE,一德期货,0,合约级,14181,0,8290,0,5891",
    "20200318,CZCE,MA.CZCE,MA005.CZCE,东吴期货,0,合约级,24507,0,20784,0,3723",
    "20200319,CZCE,MA.CZCE,MA005.CZCE,东海期货,0,合约级,15961,0,,,15961",
]) + "\n"


def upload(text, name="lhb.csv", overwrite=False, encoding="utf-8-sig"):
    data = {"file": (io.BytesIO(text.encode(encoding)), name)}
    if overwrite:
        data["overwrite"] = "1"
    return client.post("/api/lhb-seat/upload", data=data, content_type="multipart/form-data")


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------
def test_parse_sample():
    rows = svc.parse(SAMPLE.encode("utf-8-sig"))
    assert len(rows) == 6
    r = rows[0]
    assert (r["trade_date"], r["exchange"], r["product"], r["contract"]) == ("2020-03-18", "CZCE", "MA", "MA2004")
    assert (r["seat"], r["is_total"], r["granularity"]) == ("东方汇金期货", 0, "合约级")
    assert r["long_position"] == 2 and r["net_position"] == 2
    assert rows[2]["net_position"] == -9
    # 空值存 None，和 0 区分
    assert rows[5]["short_position"] is None and rows[5]["short_change"] is None
    assert rows[0]["short_position"] == 0


def test_parse_gbk_and_column_order():
    cols = HEAD.split(",")
    shuffled = ",".join(reversed(cols)) + "\n" + ",".join(reversed(
        "20200318,CZCE,MA.CZCE,MA004.CZCE,东方汇金期货,0,合约级,2,0,0,0,2".split(","))) + "\n"
    rows = svc.parse(shuffled.encode("gbk"))
    assert rows[0]["seat"] == "东方汇金期货" and rows[0]["trade_date"] == "2020-03-18"


@pytest.mark.parametrize("day,expected", [
    ("20200318", "2020-03-18"), ("2020-03-18", "2020-03-18"), ("2020/3/8", "2020-03-08"),
    ("20200318.0", "2020-03-18"), ("2020-03-18 00:00:00", "2020-03-18"),
    ("20201318", None), ("abc", None), ("", None),
])
def test_date_formats(day, expected):
    assert svc._date(day) == expected


@pytest.mark.parametrize("contract,exchange,day,expected", [
    ("MA004", "CZCE", "2020-03-18", "MA2004"),
    ("MA005", "CZCE", "2020-03-18", "MA2005"),
    ("MA707", "CZCE", "2026-11-04", "MA2707"),      # 截图里的 MA707：2027 年 7 月
    ("MA611", "CZCE", "2026-06-01", "MA2611"),      # 同年稍后的月份仍是本年
    ("MA701", "CZCE", "2026-03-13", "MA2701"),
    ("MA012", "CZCE", "2020-12-31", "MA2012"),      # 交割月 = 交易日所在月，仍有效
    ("MA001", "CZCE", "2020-12-31", "MA3001"),      # 2020-01 已到期 -> 下一个十年
    ("MA901", "CZCE", "2019-06-03", "MA2901"),
    ("MA009", "CZCE", "2019-09-10", "MA2009"),      # 跨十年：2019 年看 9 月合约 = 2020 年 9 月
    ("MA001", "CZCE", "2029-12-28", "MA3001"),
    ("CF001", "CZCE", "2020-03-18", "CF3001"),      # 其它郑商所品种同样处理
    ("MA2707", "CZCE", "2026-11-04", "MA2707"),     # 已是 4 位：原样
    ("FU2707", "SHFE", "2026-11-04", "FU2707"),     # 其它交易所本来就是 4 位：不动
    ("I707", "DCE", "2026-11-04", "I707"),          # 非郑商所即使是 3 位也不猜
    ("", "CZCE", "2026-11-04", ""),                 # 品种级汇总行没有合约
    ("MA799", "CZCE", "2026-11-04", "MA799"),       # 月份非法（脏数据）：不猜
    ("MA700", "CZCE", "2026-11-04", "MA700"),
])
def test_czce_contract_expanded_to_four_digits(contract, exchange, day, expected):
    assert svc._full_contract(contract, exchange, day) == expected


def test_czce_three_digit_contract_stored_as_four_digits():
    """端到端：CSV 里的 MA707 入库后是 MA2707，台账里也显示 4 位，同一天的 3 位 / 4 位写法不会成为两个合约。"""
    text = HEAD + "\n" + "\n".join([
        "20261104,CZCE,MA.CZCE,MA707.CZCE,甲,0,合约级,3,0,0,0,3",
        "20261104,CZCE,MA.CZCE,MA611.CZCE,乙,0,合约级,5,0,0,0,5",
        "20261104,SHFE,AG.SHFE,AG2612.SHFE,丙,0,合约级,7,0,0,0,7",
    ]) + "\n"
    assert upload(text).status_code == 200
    assert {r["contract"] for r in lhb_seat_store.query(product="MA")} == {"MA2707", "MA2611"}
    assert [x["contract"] for x in client.get("/api/lhb-seat/contracts?product=MA").get_json()["contracts"]] == \
        ["MA2707", "MA2611"]
    assert {r["contract"] for r in lhb_seat_store.query(product="AG")} == {"AG2612"}


def test_total_rows_placeholder_contract_normalised():
    """「是否汇总=1」行的占位合约 MA000（品种合计）存空串、不算合约；汇总=0 的真合约行即使以 000 结尾也不动。"""
    text = HEAD + "\n" + "\n".join([
        "20261104,CZCE,MA.CZCE,MA000.CZCE,甲,1,品种级,10,0,5,0,5",
        "20261104,CZCE,MA.CZCE,MA707.CZCE,甲,0,合约级,3,0,0,0,3",
    ]) + "\n"
    assert upload(text).status_code == 200
    by = {(r["is_total"], r["contract"]) for r in lhb_seat_store.query(product="MA")}
    assert by == {(1, ""), (0, "MA2707")}
    assert lhb_seat_store.summary()[0]["contractCount"] == 1            # 汇总行不算合约
    names = [x["contract"] for x in client.get("/api/lhb-seat/contracts?product=MA").get_json()["contracts"]]
    assert names == ["MA2707", ""]                                       # 品种级汇总排最后


def test_total_flag_required_for_000_normalisation():
    """汇总=0 且代码是 MA000 的行不是品种合计，不能被当成汇总行吞掉（走普通的郑商所补全，月份 00 非法 -> 原样）。"""
    assert svc._normalize_contract("MA000", "MA", "CZCE", 0, "2026-11-04") == "MA000"
    assert svc._normalize_contract("MA000", "MA", "CZCE", 1, "2026-11-04") == ""
    assert svc._normalize_contract("AG000", "AG", "SHFE", 1, "2026-11-04") == ""


def test_migration_v2_normalises_existing_rows():
    """升级：v1 时期入库的 3 位郑商所合约 / MA000 汇总行，打开库时自动规整，行数和数值不变。"""
    import sqlite3
    from backend.core import db
    path = lhb_seat_store.db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    lhb_seat_store._v1(conn)
    conn.execute("PRAGMA user_version = 1")
    ins = ("INSERT INTO lhb_seat (trade_date, exchange, product, contract, seat, is_total, granularity,"
           " long_position, long_change, short_position, short_change, net_position)"
           " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?)")
    conn.executemany(ins, [
        ("2026-11-04", "CZCE", "MA", "MA707", "甲", 0, "合约级", 3, 3),
        ("2020-03-18", "CZCE", "MA", "MA004", "甲", 0, "合约级", 2, 2),
        ("2026-11-04", "CZCE", "MA", "MA000", "甲", 1, "品种级", 9, 9),
        ("2026-11-04", "CZCE", "MA", "MA2707", "乙", 0, "合约级", 4, 4),        # 已是 4 位的不动
        ("2026-11-04", "SHFE", "AG", "AG2612", "丙", 0, "合约级", 7, 7),         # 其它交易所不动
        ("2026-11-04", "CZCE", "MA", "MA611", "甲", 0, "合约级", 1, 1),
        ("2026-11-04", "CZCE", "MA", "MA2611", "甲", 0, "合约级", 5, 5),        # 与上一行改名后撞主键：保留一行
    ])
    conn.commit()
    conn.close()

    rows = lhb_seat_store.query()                      # 打开库 -> 触发迁移
    got = {(r["product"], r["contract"], r["seat"], r["is_total"]): r["long_position"] for r in rows}
    assert got[("MA", "MA2707", "甲", 0)] == 3
    assert got[("MA", "MA2004", "甲", 0)] == 2
    assert got[("MA", "", "甲", 1)] == 9
    assert got[("MA", "MA2707", "乙", 0)] == 4
    assert got[("AG", "AG2612", "丙", 0)] == 7
    assert ("MA", "MA611", "甲", 0) not in got and ("MA", "MA000", "甲", 1) not in got
    assert len(rows) == 6                              # 7 行 - 1 行主键撞车
    assert lhb_seat_store._connect().execute("PRAGMA user_version").fetchone()[0] == len(lhb_seat_store.MIGRATIONS)
    names = {r[0] for r in lhb_seat_store._connect().execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='lhb_seat'")}
    assert {"idx_lhb_seat_product_day", "idx_lhb_seat_contract_day"} <= names


def test_migration_v2_noop_when_nothing_to_change():
    import sqlite3
    path = lhb_seat_store.db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    lhb_seat_store._v1(conn)
    conn.execute("PRAGMA user_version = 1")
    conn.execute("INSERT INTO lhb_seat VALUES ('2026-11-04','SHFE','AG','AG2612','丙',0,'合约级',1,0,0,0,1)")
    conn.commit()
    conn.close()
    assert len(lhb_seat_store.query()) == 1
    assert lhb_seat_store._connect().execute("PRAGMA user_version").fetchone()[0] == len(lhb_seat_store.MIGRATIONS)


def test_backup_import_upgrades_old_snapshot(tmp_path):
    """旧版（v1）导出包里的 3 位合约 / MA000 汇总行，导入时先规整，不会把旧写法写回本机库。"""
    import sqlite3
    from backend.services import backup_service as bs

    snap = str(tmp_path / "old.db")
    c = sqlite3.connect(snap)
    lhb_seat_store._v1(c)
    c.execute("PRAGMA user_version = 1")
    c.execute("INSERT INTO lhb_seat VALUES ('2026-11-04','CZCE','MA','MA707','甲',0,'合约级',3,0,0,0,3)")
    c.execute("INSERT INTO lhb_seat VALUES ('2026-11-04','CZCE','MA','MA000','甲',1,'品种级',9,0,0,0,9)")
    c.commit()
    c.close()
    bs._import_one_db("lhb_seat.db", snap, bs.MERGE)
    assert {(r["contract"], r["is_total"]) for r in lhb_seat_store.query()} == {("MA2707", 0), ("", 1)}


def test_czce_three_and_four_digit_same_row_is_duplicate():
    """MA707 和 MA2707 是同一个合约：文件里同一天同一席位各写一行，补全后主键相同，按重复拒绝。"""
    text = HEAD + "\n" + "\n".join([
        "20261104,CZCE,MA.CZCE,MA707.CZCE,甲,0,合约级,3,0,0,0,3",
        "20261104,CZCE,MA.CZCE,MA2707.CZCE,甲,0,合约级,3,0,0,0,3",
    ]) + "\n"
    r = upload(text)
    assert r.status_code == 400 and "重复" in r.get_json()["message"]


def test_parse_missing_columns():
    with pytest.raises(svc.SeatParseError, match="缺少必需的列：.*净持仓"):
        svc.parse("交易日期,交易所,品种代码,合约代码,席位,是否汇总,数据粒度,多头持仓,多头变动,空头持仓,空头变动\n".encode())


def test_parse_empty():
    with pytest.raises(svc.SeatParseError):
        svc.parse(b"")
    with pytest.raises(svc.SeatParseError, match="没有数据行"):
        svc.parse((HEAD + "\n").encode())


def test_parse_reports_all_bad_rows_and_dupes():
    text = "\n".join([
        HEAD,
        "20200318,CZCE,MA.CZCE,MA004.CZCE,甲,0,合约级,1,0,0,0,1",
        "2020xx18,CZCE,MA.CZCE,MA004.CZCE,乙,0,合约级,1,0,0,0,1",
        "20200318,CZCE,MA.CZCE,MA004.CZCE,丙,2,合约级,1,0,0,0,1",
        "20200318,CZCE,MA.CZCE,MA004.CZCE,丁,0,合约级,abc,0,0,0,1",
        "20200318,CZCE,MA.CZCE,MA004.CZCE,甲,0,合约级,1,0,0,0,1",
    ])
    with pytest.raises(svc.SeatParseError) as e:
        svc.parse(text.encode())
    msg = str(e.value)
    assert "4 处问题" in msg and "第 3 行" in msg and "交易日期" in msg
    assert "第 4 行" in msg and "是否汇总" in msg
    assert "第 5 行" in msg and "多头持仓" in msg
    assert "第 6 行：与第 2 行重复" in msg


# ---------------------------------------------------------------------------
# 导入接口
# ---------------------------------------------------------------------------
def test_upload_and_summary():
    r = upload(SAMPLE)
    assert r.status_code == 200, r.get_json()
    d = r.get_json()
    assert d["success"] and d["rows"] == 6 and d["days"] == 2
    assert d["start"] == "2020-03-18" and d["end"] == "2020-03-19" and d["products"] == ["MA"]

    s = client.get("/api/lhb-seat/summary").get_json()
    assert s["totalRows"] == 6 and s["size"] > 0
    p = s["products"][0]
    assert (p["product"], p["exchange"], p["contractCount"], p["days"], p["rows"], p["seatCount"]) == \
        ("MA", "CZCE", 2, 2, 6, 6)
    assert "files" not in s                     # 不再有导入记录

    c = client.get("/api/lhb-seat/contracts?product=ma").get_json()
    assert [x["contract"] for x in c["contracts"]] == ["MA2005", "MA2004"]    # 新合约在前；郑商所 3 位年月已补成 4 位
    assert c["contracts"][1]["rows"] == 3


def test_ranking_by_date_and_product():
    other = HEAD + "\n20200319,SHFE,AG.SHFE,AG2006.SHFE,国泰君安,0,合约级,10,1,5,1,5\n"
    upload(SAMPLE, name="a.csv")
    upload(other, name="b.csv")

    # 缺省 = 最新交易日、全部品种
    d = client.get("/api/lhb-seat/ranking").get_json()
    assert d["success"] and d["date"] == "2020-03-19"
    assert d["dates"] == ["2020-03-19", "2020-03-18"]
    assert [(p["product"], p["exchange"]) for p in d["products"]] == [("AG", "SHFE"), ("MA", "CZCE")]
    assert {(r["product"], r["seat"]) for r in d["rows"]} == {("AG", "国泰君安"), ("MA", "东海期货")}
    assert d["rows"][0]["short_position"] == 5 and d["rows"][1]["short_position"] is None

    # 指定日期 + 品种（品种大小写不敏感），同合约内按多头持仓降序
    d = client.get("/api/lhb-seat/ranking?date=2020-03-18&product=ma").get_json()
    assert d["date"] == "2020-03-18" and d["product"] == "MA"
    assert [r["seat"] for r in d["rows"] if r["contract"] == "MA2005"] == ["东吴期货", "一德期货"]
    assert len(d["rows"]) == 5 and {r["trade_date"] for r in d["rows"]} == {"2020-03-18"}

    # 只选品种：取该品种最新有数据的交易日
    assert client.get("/api/lhb-seat/ranking?product=AG").get_json()["date"] == "2020-03-19"
    assert client.get("/api/lhb-seat/ranking?product=MA").get_json()["date"] == "2020-03-19"

    # 当天没有的品种 / 没有数据的日期 -> 空结果，不报错
    assert client.get("/api/lhb-seat/ranking?date=2020-03-18&product=AG").get_json()["rows"] == []
    assert client.get("/api/lhb-seat/ranking?date=1999-01-01").get_json()["rows"] == []


def test_ranking_unlisted_side_is_null():
    """某一侧持仓为 0 视为未上榜：该侧持仓和变动一起为 null；持仓不为 0 则都照常。不再返回净持仓，净持仓变动任一侧为 null 即为 null。"""
    text = "\n".join([
        HEAD,
        "20200318,SHFE,AG.SHFE,AG2006.SHFE,双侧,0,合约级,100,10,60,-5,40",       # 两侧都上榜
        "20200318,SHFE,AG.SHFE,AG2006.SHFE,只多,0,合约级,200,-20,0,0,200",       # 空头未上榜
        "20200318,SHFE,AG.SHFE,AG2006.SHFE,只空,0,合约级,0,0,80,7,-80",          # 多头未上榜
        "20200318,SHFE,AG.SHFE,AG2006.SHFE,清仓,0,合约级,0,-30,50,0,-50",        # 多头持仓 0 但变动非 0：同样按持仓 0 处理
    ]) + "\n"
    assert upload(text).status_code == 200
    rows = {r["seat"]: r for r in client.get("/api/lhb-seat/ranking?product=AG").get_json()["rows"]}
    assert all("net_position" not in r for r in rows.values())

    both = rows["双侧"]
    assert (both["long_position"], both["long_change"], both["short_position"], both["short_change"]) == (100, 10, 60, -5)
    assert both["net_change"] == 15

    only_long = rows["只多"]
    assert only_long["long_position"] == 200 and only_long["long_change"] == -20
    assert only_long["short_position"] is None and only_long["short_change"] is None
    assert only_long["net_change"] is None

    only_short = rows["只空"]
    assert only_short["long_position"] is None and only_short["long_change"] is None
    assert only_short["short_position"] == 80 and only_short["short_change"] == 7
    assert only_short["net_change"] is None

    cleared = rows["清仓"]
    assert cleared["long_position"] is None and cleared["long_change"] is None     # 持仓为 0：变动也不展示
    assert cleared["short_position"] == 50 and cleared["net_change"] is None

    # 库里的原始数据不改（口径只在展示层）
    raw = {r["seat"]: r for r in lhb_seat_store.query(product="AG")}
    assert raw["只多"]["short_position"] == 0 and raw["只多"]["net_position"] == 200
    assert raw["清仓"]["long_change"] == -30


class _CountingConn:
    """包一层真实连接，统计 execute 次数（sqlite3.Connection 的属性是只读的，不能直接 monkeypatch execute）。"""

    def __init__(self, conn):
        self._conn = conn
        self.calls = 0

    def execute(self, *a, **kw):
        self.calls += 1
        return self._conn.execute(*a, **kw)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _count_queries(monkeypatch):
    """让 lhb_seat_store 的连接统计 SQL 次数，返回计数器（.calls）。先触发一次建连，再包装。"""
    real = lhb_seat_store._connect()
    counter = _CountingConn(real)
    counter._conn_factory = lambda: real            # 需要真实连接时（写库）用它还原 _connect
    monkeypatch.setattr(lhb_seat_store, "_connect", lambda: counter)
    return counter


def _derived_matches_base():
    """派生小表必须与 lhb_seat 全表聚合的结果完全一致（这是方案的正确性底线）。"""
    conn = lhb_seat_store._connect()
    base_c = conn.execute(
        "SELECT product, exchange, contract, COUNT(DISTINCT trade_date), MIN(trade_date), MAX(trade_date), COUNT(*)"
        " FROM lhb_seat GROUP BY product, exchange, contract ORDER BY 1, 2, 3").fetchall()
    der_c = conn.execute(
        "SELECT product, exchange, contract, days, start_date, end_date, rows FROM lhb_seat_contract"
        " ORDER BY 1, 2, 3").fetchall()
    base_d = conn.execute("SELECT DISTINCT product, exchange, trade_date FROM lhb_seat ORDER BY 1, 2, 3").fetchall()
    der_d = conn.execute("SELECT product, exchange, trade_date FROM lhb_seat_day ORDER BY 1, 2, 3").fetchall()
    base_m = conn.execute("SELECT DISTINCT product, exchange, seat FROM lhb_seat ORDER BY 1, 2, 3").fetchall()
    der_m = conn.execute("SELECT product, exchange, seat FROM lhb_seat_member ORDER BY 1, 2, 3").fetchall()
    return base_c == der_c and base_d == der_d and base_m == der_m


def test_summary_reads_only_derived_tables(monkeypatch):
    """页面汇总 / 合约明细 / 筛选项只读派生小表，不能再对 lhb_seat 大表做全表聚合（那是几秒的操作）。"""
    import re

    upload(SAMPLE, name="a.csv")
    counter = _count_queries(monkeypatch)
    seen = []
    real_execute = counter.execute

    def spy(sql, *a, **kw):
        seen.append(sql)
        return real_execute(sql, *a, **kw)

    counter.execute = spy

    s = lhb_seat_store.summary()
    c = lhb_seat_store.contracts_of("MA", "CZCE")
    o = lhb_seat_store.ranking_options()
    assert client.get("/api/lhb-seat/summary").status_code == 200
    assert s[0]["rows"] == 6 and c and o["dates"] == ["2020-03-19", "2020-03-18"]
    assert seen
    for sql in seen:
        assert not re.search(r"\blhb_seat\b", sql), sql          # 只允许 lhb_seat_contract / _day / _member

    # 接口层的 ranking 只多取当天明细那一条（走主键索引，毫秒级）
    seen.clear()
    assert client.get("/api/lhb-seat/ranking").status_code == 200
    assert sum(1 for q in seen if re.search(r"\bFROM lhb_seat WHERE\b", q)) == 1


def test_derived_tables_follow_import_overwrite_and_delete():
    """导入 / 覆盖导入 / 删除之后，汇总、合约明细、筛选项都立刻是最新的，且与大表聚合完全一致。"""
    upload(SAMPLE, name="a.csv")
    assert _derived_matches_base()
    assert lhb_seat_store.ranking_options()["dates"] == ["2020-03-19", "2020-03-18"]
    first = lhb_seat_store.summary()[0]
    assert (first["rows"], first["days"]) == (6, 2)

    # 追加导入：新交易日、新合约
    more = HEAD + "\n20200401,CZCE,MA.CZCE,MA006.CZCE,一德期货,0,合约级,1,0,0,0,1\n"
    assert upload(more, name="b.csv").status_code == 200
    s = lhb_seat_store.summary()[0]
    assert s["rows"] == 7 and s["days"] == 3 and s["end"] == "2020-04-01"
    assert s["contractCount"] == first["contractCount"] + 1
    assert [x["contract"] for x in lhb_seat_store.contracts_of("MA", "CZCE")][0] == "MA2006"
    assert _derived_matches_base()

    # 覆盖导入：把 MA2004 在 03-18 的席位换掉，被换掉的席位别处没有就要从席位数里消失
    new = HEAD + "\n20200318,CZCE,MA.CZCE,MA004.CZCE,东方汇金期货,0,合约级,5,1,0,0,5\n"
    assert upload(new, name="new.csv", overwrite=True).status_code == 200
    assert _derived_matches_base()
    assert lhb_seat_store.summary()[0]["rows"] == 5

    # 新日子出现在筛选项里（覆盖只替换文件里出现的「合约 x 交易日」，其它日子不动）
    moved = HEAD + "\n20200320,CZCE,MA.CZCE,MA005.CZCE,东海期货,0,合约级,1,0,1,0,0\n"
    assert upload(moved, name="c.csv", overwrite=True).status_code == 200
    assert _derived_matches_base()
    dates = lhb_seat_store.ranking_options()["dates"]
    assert dates == ["2020-04-01", "2020-03-20", "2020-03-19", "2020-03-18"]

    # 覆盖导入让某个交易日的数据彻底消失：这一天只有 MA2005 一个合约、一个席位，
    # 覆盖后同合约同日期只剩另一个席位，原席位若别处没有就要从席位数里去掉
    seats_before = lhb_seat_store.summary()[0]["seatCount"]
    swap = HEAD + "\n20200319,CZCE,MA.CZCE,MA005.CZCE,全新席位,0,合约级,3,0,0,0,3\n"
    assert upload(swap, name="e.csv", overwrite=True).status_code == 200
    assert _derived_matches_base()
    members = {r[0] for r in lhb_seat_store._connect().execute("SELECT seat FROM lhb_seat_member WHERE product='MA'")}
    assert "全新席位" in members and "东海期货" in members        # 东海期货 03-20 还在
    assert lhb_seat_store.summary()[0]["seatCount"] >= seats_before

    # 删除：别的品种不受影响，派生表里该品种的行一起没了
    other = HEAD + "\n20200401,SHFE,AG.SHFE,AG2006.SHFE,国泰君安,0,合约级,10,1,5,1,5\n"
    assert upload(other, name="d.csv").status_code == 200
    assert client.delete("/api/lhb-seat/products", json={"product": "MA"}).status_code == 200
    assert _derived_matches_base()
    assert [p["product"] for p in lhb_seat_store.summary()] == ["AG"]
    assert lhb_seat_store.contracts_of("MA", "CZCE") == []
    assert lhb_seat_store.ranking_options()["dates"] == ["2020-04-01"]


def test_overwrite_removes_vanished_day_and_seat_from_derived_tables():
    """覆盖导入把某合约某日的席位换掉：该日若因此只剩别的数据，被换掉的席位别处没有就要从席位表里消失。"""
    first = HEAD + "\n20200318,CZCE,MA.CZCE,MA004.CZCE,只在这里,0,合约级,1,0,0,0,1\n"
    assert upload(first, name="a.csv").status_code == 200
    assert lhb_seat_store.summary()[0]["seatCount"] == 1

    swap = HEAD + "\n20200318,CZCE,MA.CZCE,MA004.CZCE,替换席位,0,合约级,2,0,0,0,2\n"
    assert upload(swap, name="b.csv", overwrite=True).status_code == 200
    assert _derived_matches_base()
    members = {r[0] for r in lhb_seat_store._connect().execute("SELECT seat FROM lhb_seat_member")}
    assert members == {"替换席位"}                                   # 「只在这里」已被覆盖掉，不能残留
    assert lhb_seat_store.summary()[0]["seatCount"] == 1


def test_import_failure_rolls_back_derived_tables(monkeypatch):
    """导入中途出错：大表和派生表一起回滚，不会出现两边对不上。"""
    import sqlite3

    upload(SAMPLE, name="a.csv")
    before = lhb_seat_store.summary()

    def boom(*a, **kw):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(lhb_seat_store, "refresh_derived", boom)
    more = HEAD + "\n20200401,CZCE,MA.CZCE,MA006.CZCE,一德期货,0,合约级,1,0,0,0,1\n"
    assert upload(more, name="b.csv").status_code == 400
    assert lhb_seat_store.summary() == before
    assert len(lhb_seat_store.query(product="MA")) == 6                 # 新行没有留下
    assert _derived_matches_base()


def test_migration_v4_backfills_derived_tables(tmp_path):
    """旧库（v3，没有派生表）升级后自动回填：汇总与大表聚合一致。"""
    import sqlite3
    from backend.core import db

    c = sqlite3.connect(tmp_path / "old.db")
    lhb_seat_store._v1(c)
    c.execute("INSERT INTO lhb_seat VALUES ('2020-03-18','CZCE','MA','MA2004','甲',0,'合约级',1,0,0,0,1)")
    c.execute("INSERT INTO lhb_seat VALUES ('2020-03-19','CZCE','MA','MA2004','乙',0,'合约级',2,0,0,0,2)")
    c.execute("INSERT INTO lhb_seat VALUES ('2020-03-19','CZCE','MA','','甲',1,'品种级',9,0,0,0,9)")
    c.execute("PRAGMA user_version = 3")
    c.commit()
    db._migrate_with_explicit_tx(c, lhb_seat_store.MIGRATIONS)
    assert c.execute("PRAGMA user_version").fetchone()[0] == len(lhb_seat_store.MIGRATIONS)
    assert c.execute("SELECT contract, days, start_date, end_date, rows FROM lhb_seat_contract ORDER BY contract"
                     ).fetchall() == [("", 1, "2020-03-19", "2020-03-19", 1),
                                      ("MA2004", 2, "2020-03-18", "2020-03-19", 2)]
    assert c.execute("SELECT COUNT(*) FROM lhb_seat_day").fetchone()[0] == 2
    assert c.execute("SELECT COUNT(*) FROM lhb_seat_member").fetchone()[0] == 2
    c.close()


def test_derived_tables_rebuilt_by_backup_import(tmp_path):
    """备份导入绕过 store 直接写 lhb_seat，导入后派生表必须重建，页面才能看到新数据。"""
    import sqlite3
    from backend.services import backup_service as bs

    upload(SAMPLE, name="a.csv")
    assert [p["product"] for p in lhb_seat_store.summary()] == ["MA"]

    snap = str(tmp_path / "snap.db")
    c = sqlite3.connect(snap)
    lhb_seat_store._v1(c)
    c.execute("PRAGMA user_version = 1")
    c.execute("INSERT INTO lhb_seat VALUES ('2020-05-06','SHFE','AG','AG2612','丙',0,'合约级',1,0,0,0,1)")
    c.commit()
    c.close()
    bs._import_one_db("lhb_seat.db", snap, bs.MERGE)
    assert [p["product"] for p in lhb_seat_store.summary()] == ["AG", "MA"]
    opts = lhb_seat_store.ranking_options()
    assert opts["dates"][0] == "2020-05-06" and {p["product"] for p in opts["products"]} == {"MA", "AG"}
    assert _derived_matches_base()


def test_wal_truncated_after_large_write(monkeypatch):
    """批量写入后 WAL 超过阈值就 TRUNCATE，避免 WAL 膨胀到比主库还大拖慢读取。"""
    import os

    monkeypatch.setattr(lhb_seat_store, "WAL_TRUNCATE_BYTES", 1)
    upload(SAMPLE, name="a.csv")
    wal = lhb_seat_store.db_path() + "-wal"
    assert not os.path.exists(wal) or os.path.getsize(wal) == 0
    assert lhb_seat_store.summary()[0]["rows"] == 6


def test_ranking_empty_db():
    d = client.get("/api/lhb-seat/ranking").get_json()
    assert d == {"success": True, "date": "", "product": "", "rows": [], "dates": [], "products": []}


def test_upload_rejects_bad_file_without_partial_import():
    bad = SAMPLE + "20200320,CZCE,MA.CZCE,MA005.CZCE,坏,0,合约级,x,0,0,0,0\n"
    r = upload(bad)
    assert r.status_code == 400 and "第 8 行" in r.get_json()["message"]
    assert lhb_seat_store.summary() == []


def test_upload_requires_csv_and_file():
    assert client.post("/api/lhb-seat/upload", data={}, content_type="multipart/form-data").status_code == 400
    r = upload(SAMPLE, name="a.xlsx")
    assert r.status_code == 400 and "csv" in r.get_json()["message"]


def test_duplicate_upload_409_then_overwrite():
    assert upload(SAMPLE).status_code == 200
    r = upload(SAMPLE)
    d = r.get_json()
    assert r.status_code == 409 and d["exists"] and d["name"] == "lhb.csv" and "已有" in d["message"]
    assert lhb_seat_store.summary()[0]["rows"] == 6

    r = upload(SAMPLE, overwrite=True)
    assert r.status_code == 200 and r.get_json()["overwritten"] is True
    assert lhb_seat_store.summary()[0]["rows"] == 6          # 覆盖不会让行数翻倍


def test_different_name_same_days_conflicts():
    assert upload(SAMPLE, name="a.csv").status_code == 200
    r = upload(SAMPLE, name="b.csv")
    assert r.status_code == 409 and "已有" in r.get_json()["message"]


def test_overwrite_clears_stale_seats_of_same_contract_day():
    assert upload(SAMPLE).status_code == 200
    # 新文件只含 MA004 在 20200318 的一个席位：覆盖后，MA004 该日的旧席位（广州 / 建信）被清掉，
    # 同一天的 MA005 和 20200319 的数据不受影响
    new = HEAD + "\n20200318,CZCE,MA.CZCE,MA004.CZCE,东方汇金期货,0,合约级,5,1,0,0,5\n"
    assert upload(new, name="new.csv", overwrite=True).status_code == 200
    rows = lhb_seat_store.query(product="MA")
    assert {(r["trade_date"], r["contract"], r["seat"]) for r in rows} == {
        ("2020-03-18", "MA2004", "东方汇金期货"),
        ("2020-03-18", "MA2005", "东吴期货"),
        ("2020-03-18", "MA2005", "一德期货"),
        ("2020-03-19", "MA2005", "东海期货"),
    }
    assert len(rows) == 4
    assert next(r for r in rows if r["contract"] == "MA2004")["long_position"] == 5


def test_overwrite_does_not_wipe_other_contracts_of_same_day():
    """回归：只含部分合约的文件覆盖导入，不能把同一天其它合约（可能来自别的文件）的数据一起删掉。"""
    full = HEAD + "\n" + "\n".join([
        "20200318,CZCE,MA.CZCE,MA004.CZCE,甲,0,合约级,1,0,0,0,1",
        "20200318,CZCE,MA.CZCE,MA005.CZCE,乙,0,合约级,2,0,0,0,2",
    ]) + "\n"
    partial = HEAD + "\n20200318,CZCE,MA.CZCE,MA004.CZCE,丙,0,合约级,9,0,0,0,9\n"
    assert upload(full, name="full_day.csv").status_code == 200
    assert upload(partial, name="partial.csv", overwrite=True).status_code == 200
    got = {(r["contract"], r["seat"]) for r in lhb_seat_store.query(product="MA")}
    assert got == {("MA2004", "丙"), ("MA2005", "乙")}


def test_new_contract_on_existing_day_is_not_a_conflict():
    """同一天补导入另一个合约的数据不算冲突（不会无谓地弹覆盖确认）。"""
    assert upload(HEAD + "\n20200318,CZCE,MA.CZCE,MA004.CZCE,甲,0,合约级,1,0,0,0,1\n", name="a.csv").status_code == 200
    r = upload(HEAD + "\n20200318,CZCE,MA.CZCE,MA005.CZCE,乙,0,合约级,2,0,0,0,2\n", name="b.csv")
    assert r.status_code == 200
    assert {x["contract"] for x in lhb_seat_store.query(product="MA")} == {"MA2004", "MA2005"}


@pytest.mark.parametrize("bad", ["inf", "-inf", "Infinity", "1e999"])
def test_non_finite_numbers_rejected(bad):
    """回归：float() 能解析 inf / 1e999，但它们不是合法持仓，必须整份拒绝。"""
    r = upload(HEAD + f"\n20200318,CZCE,MA.CZCE,MA004.CZCE,甲,0,合约级,{bad},0,0,0,1\n")
    assert r.status_code == 400 and "多头持仓" in r.get_json()["message"]
    assert lhb_seat_store.summary() == []


def test_disjoint_days_append():
    assert upload(SAMPLE, name="a.csv").status_code == 200
    more = HEAD + "\n20200401,CZCE,MA.CZCE,MA005.CZCE,一德期货,0,合约级,1,0,0,0,1\n"
    assert upload(more, name="b.csv").status_code == 200
    s = lhb_seat_store.summary()[0]
    assert s["rows"] == 7 and s["days"] == 3 and s["end"] == "2020-04-01"


def test_multi_product_summary():
    other = HEAD + "\n20200318,SHFE,AG.SHFE,AG2006.SHFE,国泰君安,1,品种级,10,1,5,1,5\n"
    assert upload(SAMPLE, name="a.csv").status_code == 200
    assert upload(other, name="b.csv").status_code == 200
    assert [p["product"] for p in lhb_seat_store.summary()] == ["AG", "MA"]
    assert lhb_seat_store.query(product="AG")[0]["is_total"] == 1


# ---------------------------------------------------------------------------
# 删除
# ---------------------------------------------------------------------------
def test_delete_product():
    other = HEAD + "\n20200318,SHFE,AG.SHFE,AG2006.SHFE,国泰君安,0,合约级,10,1,5,1,5\n"
    upload(SAMPLE, name="a.csv")
    upload(other, name="b.csv")
    r = client.delete("/api/lhb-seat/products", json={"product": "ma"})
    assert r.status_code == 200 and r.get_json()["deleted"] == 6
    assert [p["product"] for p in lhb_seat_store.summary()] == ["AG"]

    again = client.delete("/api/lhb-seat/products", json={"product": "MA"})
    assert again.status_code == 404 and again.get_json()["fileMissing"] is True
    assert client.delete("/api/lhb-seat/products", json={}).status_code == 400

    assert upload(SAMPLE, name="a.csv").status_code == 200      # 回归：删掉后同名文件可以重新导入（不依赖任何台账）

    client.delete("/api/lhb-seat/products", json={"product": "AG"})
    client.delete("/api/lhb-seat/products", json={"product": "MA"})
    assert lhb_seat_store.summary() == []


def test_no_import_ledger():
    """导入记录已移除：没有 files 接口 / 字段，库里也没有 lhb_seat_files 表（v3 迁移删除）。"""
    upload(SAMPLE)
    assert client.delete("/api/lhb-seat/files", json={"name": "lhb.csv"}).status_code in (404, 405)
    assert not hasattr(lhb_seat_store, "files") and not hasattr(lhb_seat_store, "file_imported")
    tables = {r[0] for r in lhb_seat_store._connect().execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "lhb_seat_files" not in tables and "lhb_seat" in tables


def test_migration_v3_drops_legacy_ledger(tmp_path):
    """旧库（v2，带 lhb_seat_files）升级后台账表被删，席位行保留。"""
    import sqlite3
    from backend.core import db

    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    lhb_seat_store._v1(c)
    c.execute("INSERT INTO lhb_seat_files VALUES ('a.csv', 1, 1, '2020-03-18', '2020-03-18', 'MA', 1.0)")
    c.execute("INSERT INTO lhb_seat VALUES ('2020-03-18','CZCE','MA','MA2004','甲',0,'合约级',1,0,0,0,1)")
    c.execute("PRAGMA user_version = 2")
    c.commit()
    db._migrate_with_explicit_tx(c, lhb_seat_store.MIGRATIONS)
    assert c.execute("PRAGMA user_version").fetchone()[0] == len(lhb_seat_store.MIGRATIONS)
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='lhb_seat_files'").fetchone()
    assert c.execute("SELECT COUNT(*) FROM lhb_seat").fetchone()[0] == 1
    c.close()


# ---------------------------------------------------------------------------
# 与自动抓取的 futures_lhb 隔离
# ---------------------------------------------------------------------------
def test_isolated_from_futures_lhb():
    lhb_store.save_day("ma2005", "2020-03-18", [{"member": "甲", "long_position": 1, "short_position": 0}])
    upload(SAMPLE)
    assert len(lhb_store.query("ma2005")) == 1
    client.delete("/api/lhb-seat/products", json={"product": "MA"})
    assert len(lhb_store.query("ma2005")) == 1
    lhb_store.remove_symbol("ma2005")
    upload(SAMPLE, name="again.csv")
    assert lhb_seat_store.summary()[0]["rows"] == 6


# ---------------------------------------------------------------------------
# 备份：新库随整体导出 / 导入走
# ---------------------------------------------------------------------------
def test_backup_roundtrip(tmp_path):
    from backend.services import backup_service as bs

    assert "lhb_seat.db" in bs.BACKUP_DBS and "lhb_seat.db" in bs._PLAN
    upload(SAMPLE)
    pkg = str(tmp_path / "b.zip")
    bs.export_backup(pkg, include_depth=False)
    lhb_seat_store.remove_product("MA")
    assert lhb_seat_store.summary() == []
    bs.import_backup(pkg, mode=bs.MERGE)
    assert lhb_seat_store.summary()[0]["rows"] == 6
