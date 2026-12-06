"""全部测试共用的隔离：绝不允许测试读写真实用户的本地数据。

跟单引擎的配置 / 运行日志 / 记住的账号凭据都放在 %LOCALAPPDATA%\\futures-quantitative 下。
如果某个测试没有单独隔离（或在 fixture 之外被单独运行），引擎的 log() 会把测试产生的日志
（例如看门狗测试里的「跟单已自动暂停」）写进真实的 copy_logs.db，污染用户的运行日志。

这里用 autouse fixture 兜底：每个测试都把 LOCALAPPDATA 指向独立的临时目录，
并在前后重置 log_store 的模块级连接缓存，避免连接继续指向上一个测试（或真实）的数据库。
各测试文件里自己的 monkeypatch.setenv 仍然可以覆盖它，互不冲突。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.core import (lhb_seat_store, lhb_store, log_store, recent_store, record_store,  # noqa: E402
                          review_store, settings_store)


def _reset_sqlite_stores():
    """关闭并丢弃各 SQLite 存储缓存的模块级连接，下次使用时按当前 LOCALAPPDATA 重新建立。"""
    for store in (log_store, recent_store, record_store, review_store, settings_store, lhb_store,
                  lhb_seat_store):
        with store._lock:
            if store._conn is not None:
                try:
                    store._conn.close()
                except Exception:  # noqa: BLE001
                    pass
            store._conn = None
            store._conn_path = None


@pytest.fixture(autouse=True)
def _isolate_local_appdata(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path_factory.mktemp("localappdata")))
    _reset_sqlite_stores()
    yield
    _reset_sqlite_stores()


@pytest.fixture(autouse=True)
def _no_leaked_engine_threads():
    """每个测试结束后，让引擎遗留的后台线程（委托追踪 _track）全部结束，再进入下一个测试。

    背景：_track 会一直等到委托结束（平仓单最长 30 秒）。如果某个测试在委托还挂着时就结束了，
    这个线程会活到后面的测试里，读到别的测试换上的假连接状态，并往别人的数据库里写记录 / 日志，
    表现为「单独跑没事、整套跑偶发失败」。
    做法：测试结束时若还有追踪线程，就停掉引擎，并让 ctp_service.my_order 对任何委托都返回「已结束」，
    线程下一轮轮询（0.3 秒）看到后就会收尾退出；最多等 5 秒确认。my_order 由 monkeypatch 之外的各测试替换，
    所以这里在 yield 之后（它们的还原之前不一定发生）直接覆盖，并在结束后还原。"""
    yield
    import threading
    import time
    from backend.core import copy_trading, ctp_service

    def tracking():
        return [t for t in threading.enumerate() if t is not threading.main_thread() and "_track" in t.name]

    if not tracking():
        return
    original = ctp_service.my_order
    try:
        copy_trading.engine.stop("测试结束")
    except Exception:  # noqa: BLE001
        pass
    ctp_service.my_order = lambda oid: {"vt_orderid": oid, "active": False, "traded": 0, "status": "已撤销"}
    try:
        deadline = time.time() + 5
        while tracking() and time.time() < deadline:
            time.sleep(0.05)
    finally:
        ctp_service.my_order = original

@pytest.fixture(autouse=True)
def _no_lhb_network(monkeypatch):
    """龙虎榜：导入行情会顺带联网抓东方财富，测试里一律不联网（返回空数据）。
    要验证抓取逻辑的测试自己 monkeypatch lhb_service._query_range 返回假数据。"""
    from backend.services import lhb_exchange, lhb_service
    monkeypatch.setattr(lhb_service, "_query_range", lambda code, start, end: [])
    # 交易所官网（上期所 / 能源中心 / 郑商所）同理：默认当天休市（None），测试要数据时自己替换 _download
    monkeypatch.setattr(lhb_exchange, "_download", lambda exchange, trade_date: None)
    monkeypatch.setattr(lhb_exchange, "REQUEST_GAP", 0)
    lhb_exchange.clear_cache()


@pytest.fixture(autouse=True)
def _isolate_trading_calendar(tmp_path_factory, monkeypatch):
    """交易日历：缓存文件指到临时目录，联网拉取默认直接失败（测试绝不访问网络、不写真实缓存）。
    要用日历的测试自己 monkeypatch calendar_service._fetch 返回假数据。"""
    from backend.services import calendar_service

    def no_network():
        raise OSError("tests must not hit the network")

    monkeypatch.setenv("TRADING_CALENDAR_FILE", str(tmp_path_factory.mktemp("calendar") / "cal.json"))
    monkeypatch.setattr(calendar_service, "_fetch", no_network)
    calendar_service.reset_memory()
    yield
    calendar_service.reset_memory()


@pytest.fixture
def as_account(monkeypatch):
    """假装交易账号已登录：跟单记录 / 运行日志按交易账号区分，未登录时界面什么都不显示。

    用法：as_account()                 -> 登录 (simnow, u1)
          as_account("b", "u2")        -> 换成别的账号（中途再调一次就是「换号登录」）"""
    from backend.core import ctp_service
    current = {"acc": None}
    monkeypatch.setattr(ctp_service, "current_user", lambda: current["acc"])

    def login(broker="simnow", username="u1"):
        current["acc"] = (broker, username)
        return current["acc"]

    return login
