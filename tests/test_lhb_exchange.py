"""交易所官网龙虎榜（services/lhb_exchange.py + lhb_service 的选源）：python -m pytest tests/test_lhb_exchange.py -q

样例数据的字段和格式取自真实官网文件（上期所 pm20261020.dat、能源中心 pm20250820.dat、
郑商所 FutureDataHolding.txt），数值是手编的小例子。全部不联网：conftest 把 lhb_exchange._download 默认屏蔽成休市，
这里按需替换成假数据。
"""
import os
import sys

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from backend.core import lhb_store  # noqa: E402
from backend.services import lhb_exchange, lhb_service  # noqa: E402

# conftest 的 autouse fixture 会把 lhb_exchange._download 换成「休市」；导入时先留一份真函数给下载层用例（它们替换的是 _get）
_download_real = lhb_exchange._download


def sh_row(inst, rank, n1="", c1=0, d1=0, n2="", c2=0, d2=0, n3="", c3=0, d3=0):
    """上期所 / 能源中心 o_cursor 的一行：一个合约的一个名次，并排三张榜。"""
    return {"INSTRUMENTID": inst, "RANK": rank,
            "PARTICIPANTABBR1": n1, "CJ1": c1, "CJ1_CHG": d1,
            "PARTICIPANTABBR2": n2, "CJ2": c2, "CJ2_CHG": d2,
            "PARTICIPANTABBR3": n3, "CJ3": c3, "CJ3_CHG": d3}


SHFE_PAYLOAD = {"o_cursor": [
    {"INSTRUMENTID": "fuall", "RANK": -1, "PARTICIPANTABBR1": "期货公司会员", "CJ1": 999, "CJ2": 999, "CJ3": 999},   # 品种汇总：丢
    {"INSTRUMENTID": "fuall", "RANK": 0, "PARTICIPANTABBR1": "非期货公司会员", "CJ1": 1, "CJ2": 1, "CJ3": 1},
    # 老文件的合约字段是定长空格填充；会员名两端有空白
    sh_row("fu2701          ", 1, "中信期货  ", 1000, 10, "中信期货  ", 500, 5, "国泰君安  ", 700, -7),
    sh_row("fu2701          ", 2, "东方财富  ", 300, -3, "国泰君安  ", 400, 4, "东方财富  ", 5050, 768),
    sh_row("fu2701          ", 999, "", 5000, 50, "", 4000, 40, "", 6000, 60),                                 # 合计：丢
    sh_row("fu2611", 1, "中信期货", 10, 1, "", "", "", "永安期货", 20, 2),                                      # 多头榜空缺：CJ2 为空串
]}


# ----------------------------------------------------------------------------
# 解析：上期所 / 能源中心
# ----------------------------------------------------------------------------
def test_parse_shfe_merges_three_boards_per_member_and_drops_summary_rows():
    got = lhb_exchange.parse_shfe_like(SHFE_PAYLOAD)
    assert set(got) == {"fu2701", "fu2611"}                      # fuall 汇总行被丢；合约字段去空白
    by = {m["member"]: m for m in got["fu2701"]}
    assert set(by) == {"中信期货", "国泰君安", "东方财富"}         # 合计行(999)没有产生会员；会员名去空白
    assert by["中信期货"] == {"member": "中信期货", "volume": 1000.0, "volume_change": 10.0,
                           "long_position": 500.0, "long_change": 5.0}
    # 国泰君安：多头榜第 2 名、空头榜第 1 名，没进成交量榜 -> 没有 volume 字段
    assert by["国泰君安"]["long_position"] == 400.0 and by["国泰君安"]["short_position"] == 700.0
    assert by["国泰君安"]["short_change"] == -7.0 and "volume" not in by["国泰君安"]
    # 东方财富：成交量榜 + 空头榜，不在多头榜 -> 没有 long_* （落库后是 NULL，不是 0）
    assert by["东方财富"]["short_position"] == 5050.0 and by["东方财富"]["short_change"] == 768.0
    assert "long_position" not in by["东方财富"]


def test_parse_shfe_blank_number_means_not_on_that_board():
    by = {m["member"]: m for m in lhb_exchange.parse_shfe_like(SHFE_PAYLOAD)["fu2611"]}
    assert set(by) == {"中信期货", "永安期货"}                    # 多头榜那一格是空串且没有会员名：不产生会员
    assert by["永安期货"] == {"member": "永安期货", "short_position": 20.0, "short_change": 2.0}


def test_parse_shfe_ignores_bad_rank_and_empty_payload():
    assert lhb_exchange.parse_shfe_like({}) == {}
    assert lhb_exchange.parse_shfe_like({"o_cursor": [{"INSTRUMENTID": "fu2701", "RANK": "x"}, {"RANK": 3}]}) == {}


# ----------------------------------------------------------------------------
# 解析：郑商所
# ----------------------------------------------------------------------------
CZCE_TEXT = """\t\t\t\t\t郑州商品交易所期货持仓排名表(2026-10-20)

品种：苹果AP              日期：2026-10-20
名次  |会员简称        |交易量（手）|增减量    |会员简称        |持买仓量  |增减量    |会员简称        |持卖仓量  |增减量
1     |国泰君安（代客）    |59,195      |-11,351   |国泰君安（代客）    |18,057     |878       |国泰君安（代客）    |18,294     |-2,143
合计  |            |328,805     |-36,901   |            |97,616     |-298      |            |102,142    |-3,079

合约：AP701              日期：2026-10-20
名次  |会员简称        |交易量（手）|增减量    |会员简称        |持买仓量  |增减量    |会员简称        |持卖仓量  |增减量
1     |国泰君安（代客）    |52,347      |-9,020    |国泰君安（代客）    |14,185     |220       |国泰君安（代客）    |14,664     |-1,801
2     |东方财富（代客）    |20,741      |499       |-               |-          |-         |东方财富（代客）    |1,200      |-30
合计  |            |328,805     |-36,901   |            |97,616     |-298      |            |102,142    |-3,079

合约：MA705              日期：2026-10-20
名次  |会员简称        |交易量（手）|增减量    |会员简称        |持买仓量  |增减量    |会员简称        |持卖仓量  |增减量
1     |中信期货（代客）    |1,000       |5         |中信期货（代客）    |300        |3         |中信期货（代客）    |400        |4
"""


def test_parse_czce_contract_sections_only_with_thousands_separators():
    got = lhb_exchange.parse_czce(CZCE_TEXT)
    assert set(got) == {"ap701", "ma705"}                          # 「品种：」合计段不算；合约代码保持官网 3 位写法
    by = {m["member"]: m for m in got["ap701"]}
    assert set(by) == {"国泰君安（代客）", "东方财富（代客）"}        # 「合计」行不产生会员；代客后缀原样保留
    gt = by["国泰君安（代客）"]
    assert (gt["volume"], gt["volume_change"]) == (52347.0, -9020.0)   # 千分位逗号、负数
    assert (gt["long_position"], gt["short_position"], gt["short_change"]) == (14185.0, 14664.0, -1801.0)
    em = by["东方财富（代客）"]
    assert "long_position" not in em                                 # 多头榜是 '-' 占位：这一侧没有
    assert (em["short_position"], em["short_change"]) == (1200.0, -30.0)


# ----------------------------------------------------------------------------
# 下载：404 / 格式变动 / 缓存 / 重试
# ----------------------------------------------------------------------------
class FakeResp:
    def __init__(self, status=200, payload=None, content=b""):
        self.status_code, self._payload, self.content = status, payload, content

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


def test_download_404_means_closed_day(monkeypatch):
    monkeypatch.setattr(lhb_exchange, "_get", lambda url: FakeResp(404))
    assert _download_real("SHFE", "2026-10-10") is None


def test_download_shfe_parses_and_urls(monkeypatch):
    urls = []
    monkeypatch.setattr(lhb_exchange, "_get", lambda url: (urls.append(url), FakeResp(200, SHFE_PAYLOAD))[1])
    assert "fu2701" in _download_real("SHFE", "2026-10-20")
    assert _download_real("INE", "2025-08-20") is not None
    assert urls == ["https://www.shfe.com.cn/data/tradedata/future/dailydata/pm20261020.dat",
                    "https://www.ine.cn/data/tradedata/future/dailydata/pm20250820.dat"]


def test_download_czce_checks_title_date(monkeypatch):
    body = CZCE_TEXT.encode("utf-8-sig")
    monkeypatch.setattr(lhb_exchange, "_get", lambda url: FakeResp(200, content=body))
    assert "ap701" in _download_real("CZCE", "2026-10-20")
    with pytest.raises(ValueError):                                   # 标题日期对不上：格式变动 / 取错文件，宁可报错
        _download_real("CZCE", "2026-10-21")


def test_download_rejects_unexpected_payload(monkeypatch):
    monkeypatch.setattr(lhb_exchange, "_get", lambda url: FakeResp(200, {"o_msg": "ok"}))
    with pytest.raises(ValueError):
        _download_real("SHFE", "2026-10-20")
    monkeypatch.setattr(lhb_exchange, "_get", lambda url: FakeResp(200, None))
    with pytest.raises(ValueError):
        _download_real("SHFE", "2026-10-20")


def test_http_error_other_than_404_raises(monkeypatch):
    monkeypatch.setattr(lhb_exchange, "_get", lambda url: FakeResp(500))
    with pytest.raises(requests.HTTPError):
        _download_real("SHFE", "2026-10-20")


def test_get_retries_connection_errors_then_gives_up(monkeypatch):
    monkeypatch.setattr(lhb_exchange, "RETRY_GAP", 0)
    calls = []

    def flaky(url, **kw):
        calls.append(url)
        if len(calls) < 3:
            raise requests.ConnectionError("reset")
        return FakeResp(200, SHFE_PAYLOAD)
    monkeypatch.setattr(lhb_exchange.requests, "get", flaky)
    assert lhb_exchange._get("http://x").status_code == 200 and len(calls) == 3

    calls.clear()
    monkeypatch.setattr(lhb_exchange.requests, "get", lambda url, **kw: (calls.append(1), (_ for _ in ()).throw(
        requests.Timeout("slow")))[1])
    with pytest.raises(requests.Timeout):
        lhb_exchange._get("http://x")
    assert len(calls) == lhb_exchange.RETRIES


def test_fetch_day_caches_per_exchange_and_day(monkeypatch):
    calls = []
    monkeypatch.setattr(lhb_exchange, "_download", lambda ex, d: (calls.append((ex, d)), {"fu2701": []})[1])
    lhb_exchange.clear_cache()
    lhb_exchange.fetch_day("SHFE", "2026-10-20")
    lhb_exchange.fetch_day("SHFE", "2026-10-20")
    lhb_exchange.fetch_day("INE", "2026-10-20")
    assert calls == [("SHFE", "2026-10-20"), ("INE", "2026-10-20")]
    # 休市日（None）也缓存：同一天多个合约不重复请求
    monkeypatch.setattr(lhb_exchange, "_download", lambda ex, d: (calls.append(("closed", d)), None)[1])
    lhb_exchange.fetch_day("SHFE", "2026-10-10")
    assert lhb_exchange.fetch_day("SHFE", "2026-10-10") is None
    assert calls.count(("closed", "2026-10-10")) == 1


# ----------------------------------------------------------------------------
# lhb_service 选源与入库
# ----------------------------------------------------------------------------
@pytest.fixture
def official(monkeypatch):
    """上期所两天的假官网数据；记录下载调用。其它交易所 / 日期返回休市。"""
    calls = []
    data = {("SHFE", "2026-11-02"): lhb_exchange.parse_shfe_like(SHFE_PAYLOAD),
            ("SHFE", "2026-11-03"): lhb_exchange.parse_shfe_like(SHFE_PAYLOAD)}
    monkeypatch.setattr(lhb_exchange, "_download", lambda ex, d: (calls.append((ex, d)), data.get((ex, d)))[1])
    lhb_exchange.clear_cache()
    return calls


def test_shfe_contract_uses_official_files_not_eastmoney(official, monkeypatch):
    em_calls = []
    monkeypatch.setattr(lhb_service, "_query_range", lambda *a: em_calls.append(a) or [])
    r = lhb_service.fetch_range("fu2701", ["2026-11-02", "2026-11-03"])
    assert r["status"] == "ok" and r["exchange"] == "SHFE"
    assert (r["requested"], r["fetched"], r["withData"], r["rows"]) == (2, 2, 2, 6)
    assert em_calls == []                                             # 上期所合约不再请求东财
    assert official == [("SHFE", "2026-11-02"), ("SHFE", "2026-11-03")]


def test_official_rows_saved_with_net_position_and_null_missing_side(official):
    lhb_service.fetch_range("fu2701", ["2026-11-02"])
    em = lhb_store.query("fu2701", member="东方财富")[0]
    # 东方财富只在空头榜（5050，+768）：多头一侧是 NULL，净持仓 = 0 - 5050，净变化 = 0 - 768
    assert em["long_position"] is None and em["short_position"] == 5050.0
    assert em["net_position"] == -5050.0 and em["net_change"] == -768.0 and em["exchange"] == "SHFE"
    assert em["volume"] == 300.0


def test_official_day_without_the_contract_is_registered_empty_and_not_refetched(official):
    r = lhb_service.fetch_range("fu2701", ["2026-11-02", "2026-11-04"])      # 11-04 官网休市 / 没有该合约
    assert (r["fetched"], r["withData"]) == (2, 1) and "未披露" in r["message"]
    assert lhb_store.fetched_days("fu2701")["2026-11-04"] == 0
    official.clear()
    r2 = lhb_service.fetch_range("fu2701", ["2026-11-02", "2026-11-04"])
    assert official == [] and r2["cached"] == 2 and r2["fetched"] == 0       # 已登记的天不再联网


def test_refetch_empty_replaces_old_empty_days_from_official_but_default_skips_them(official):
    # 以前由东财抓的空天（东财对过期合约不返回）：台账里是 0 个会员
    lhb_store.save_day("fu2701", "2026-11-02", [], "SHFE")
    lhb_store.save_day("fu2701", "2026-11-03", [{"member": "老数据", "long_position": 1}], "SHFE")
    r = lhb_service.fetch_range("fu2701", ["2026-11-02", "2026-11-03"])             # 默认：都已登记，不联网
    assert official == [] and r["cached"] == 2
    r = lhb_service.fetch_range("fu2701", ["2026-11-02", "2026-11-03"], refetch_empty=True)
    assert official == [("SHFE", "2026-11-02")]                                      # 只重抓空天，有数据的天不动
    assert r["fetched"] == 1 and r["withData"] == 1 and r["cached"] == 1
    assert {x["member"] for x in lhb_store.query("fu2701", "2026-11-02", "2026-11-02")} == {"中信期货", "国泰君安", "东方财富"}
    assert [x["member"] for x in lhb_store.query("fu2701", "2026-11-03", "2026-11-03")] == ["老数据"]


def test_refetch_empty_does_not_touch_eastmoney_sourced_exchanges(monkeypatch):
    calls = []
    monkeypatch.setattr(lhb_service, "_query_range", lambda *a: calls.append(a) or [])
    lhb_store.save_day("jm2701", "2026-11-02", [], "DCE")
    r = lhb_service.fetch_range("jm2701", ["2026-11-02"], refetch_empty=True)       # 大商所走东财：空天不反复联网
    assert calls == [] and r["cached"] == 1
    assert lhb_service.official_supported("fu2701") and not lhb_service.official_supported("jm2701")


def test_official_other_contract_in_same_file_is_not_mixed_in(official):
    lhb_service.fetch_range("fu2611", ["2026-11-02"])
    assert {x["member"] for x in lhb_store.query("fu2611")} == {"中信期货", "永安期货"}
    assert lhb_store.query("fu2701") == []


def test_official_network_failure_degrades_and_does_not_register(monkeypatch):
    def offline(ex, d):
        raise requests.ConnectionError("no network")
    monkeypatch.setattr(lhb_exchange, "_download", offline)
    r = lhb_service.fetch_range("fu2701", ["2026-11-02"])
    assert r["status"] == "error" and "龙虎榜获取失败" in r["message"]
    assert lhb_store.fetched_days("fu2701") == {}                            # 失败不登记，下次重试
    monkeypatch.setattr(lhb_exchange, "_download", lambda ex, d: (_ for _ in ()).throw(ValueError("format changed")))
    assert lhb_service.fetch_range("fu2701", ["2026-11-02"])["status"] == "error"


def test_unrecognized_contract_code_is_skipped_for_official_exchange(official):
    r = lhb_service.fetch_range("fu", ["2026-11-02"])                        # 只有品种没有月份
    assert r["status"] == "skipped" and "格式无法识别" in r["message"] and official == []


def test_exchange_routing_table():
    assert all(lhb_exchange.supports(x) for x in ("SHFE", "INE", "CZCE"))
    assert not any(lhb_exchange.supports(x) for x in ("DCE", "CFFEX", "GFEX", ""))


def test_czce_contract_keeps_three_digit_code(monkeypatch):
    data = {("CZCE", "2026-10-20"): lhb_exchange.parse_czce(CZCE_TEXT)}
    monkeypatch.setattr(lhb_exchange, "_download", lambda ex, d: data.get((ex, d)))
    lhb_exchange.clear_cache()
    r = lhb_service.fetch_range("ap701", ["2026-10-20"])
    assert r["status"] == "ok" and r["exchange"] == "CZCE" and r["withData"] == 1
    assert {x["member"] for x in lhb_store.query("ap701")} == {"国泰君安（代客）", "东方财富（代客）"}
