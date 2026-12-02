"""交易复盘 API 测试（Flask test client，真实 multipart 上传）。

运行：python tests/test_review_api.py
"""
import io
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 上传会把文件保存到 review_files 文件夹：测试一律指到临时目录，不能写进真实的项目文件夹
_TMP_REVIEW_DIR = tempfile.mkdtemp(prefix="review_files_test_")
os.environ["REVIEW_FILES_DIR"] = _TMP_REVIEW_DIR

from backend import app as backend  # noqa: E402
from backend.services import review_service  # noqa: E402
from test_review import HEADER_A, ROWS_A, make_xlsx  # noqa: E402

client = backend.app.test_client()


def upload_raw(content: bytes, name: str):
    """原样上传（不带 overwrite）：文件夹里已有同名文件时会收到 409，用来测确认流程。"""
    return client.post("/api/review/upload", data={"file": (io.BytesIO(content), name)},
                       content_type="multipart/form-data")


def upload(content: bytes, name: str):
    """测试里的默认上传：带 overwrite=1。大部分用例关心的是解析和曲线，反复用同一个文件名上传不该被 409 挡住。"""
    return client.post("/api/review/upload", data={"file": (io.BytesIO(content), name), "overwrite": "1"},
                       content_type="multipart/form-data")


def test_upload_and_curve_flow():
    r = upload(make_xlsx(ROWS_A, HEADER_A, title_rows=2), "records.xlsx")
    assert r.status_code == 200
    j = r.get_json()
    assert j["success"] and j["products"] == ["FU", "RB"]
    assert j["start"].startswith("2026-10-20") and j["end"].startswith("2026-10-22")
    assert j["tradeCount"] == 6
    rid = j["reviewId"]

    # 全部品种，不扣手续费
    c = client.get(f"/api/review/curve?reviewId={rid}&fee=0").get_json()
    # 文件有 6 行成交（3 开 + 3 平），曲线上只统计“平”：3 笔
    assert c["success"] and c["stats"]["totalPnl"] == 100.0 and c["trades"] == 3
    # 扣手续费
    assert client.get(f"/api/review/curve?reviewId={rid}").get_json()["stats"]["totalPnl"] == 79.0
    # 品种 + 时间范围
    c = client.get(f"/api/review/curve?reviewId={rid}&products=FU&start=2026-10-20&end=2026-10-20&fee=0").get_json()
    assert c["stats"]["totalPnl"] == 400.0 and c["trades"] == 1      # 当天 FU 一开一平，只算平仓这 1 笔
    # 多个品种
    c = client.get(f"/api/review/curve?reviewId={rid}&products=FU,RB&fee=0").get_json()
    assert c["stats"]["totalPnl"] == 100.0
    # 筛选后没有数据：不是错误，返回空曲线
    c = client.get(f"/api/review/curve?reviewId={rid}&start=2027-01-01").get_json()
    assert c["success"] and c["points"] == [] and c["trades"] == 0


def test_detail_sheet_upload_merge_fee_and_flags():
    from test_review import GROSS_D, make_detail_sheet, ROWS_D
    j = upload(make_detail_sheet(ROWS_D), "settlement.xlsx").get_json()
    assert j["success"] and j["products"] == ["FU", "IF", "RB"]
    assert j["tradeCount"] == 13, "tradeCount 是文件里的成交行数（开+平）；曲线上的笔数以 curve 接口为准"
    assert j["hasFee"] is True and "dateOnly" not in j
    assert not any("已读取工作表" in w for w in j["warnings"])
    rid = j["reviewId"]
    gross = client.get(f"/api/review/curve?reviewId={rid}&fee=0").get_json()
    net = client.get(f"/api/review/curve?reviewId={rid}&fee=1").get_json()
    assert gross["trades"] == net["trades"] == 5, "13 行成交 → 只统计平 → 同一时刻同合约同方向合并 → 5 笔"
    assert gross["stats"]["totalPnl"] == GROSS_D == 3810.0
    assert net["stats"]["totalPnl"] == 3708.0, "扣除的是开+平全部手续费 102.0"
    assert net["stats"]["totalFee"] == 102.0
    first = net["details"][1]
    assert first["lots"] == 6 and first["fills"] == 3 and first["time"] == "2026-10-21 21:30:05"
    # 横坐标：固定四个交易时段，夜盘排最前；xs 与 points 一一对应
    assert len(net["xs"]) == len(net["points"]) == 6 and net["xs"] == sorted(net["xs"])
    assert [s["name"] for s in net["segments"]] == ["夜盘", "早盘（上）", "早盘（下）", "午盘"]
    assert [round(s["x1"] - s["x0"]) for s in net["segments"]] == [120, 75, 60, 90], "段宽 = 真实时长（分钟）"
    assert net["segments"][0]["start"] == "2026-10-21 21:00:00" and net["segments"][3]["end"] == "2026-10-22 15:00:00"
    # 休息时间不画：整条轴 = 左边留白 + 345 分钟的交易时间 + 3 个段间隔，远小于真实跨度（约 18 小时）。
    # 精确值，不用宽松上限：之前一个按“第一个点”平移的 bug（夜盘起点跑到负坐标）就是被宽松上限漏过去的
    from backend.core import review
    assert net["segments"][0]["x0"] == review.AXIS_PAD, "整条轴从 AXIS_PAD 开始，不能是负数"
    assert net["segments"][-1]["x1"] == review.AXIS_PAD + 345 + 3 * review.SESSION_GAP_WIDTH
    # 第一笔（21:30:05）在夜盘内，比夜盘开盘晚 30.0833 分钟；起点在它左边 START_POINT_OFFSET
    assert abs(net["xs"][1] - (review.AXIS_PAD + 30.0833)) < 0.01
    assert abs(net["xs"][1] - net["xs"][0] - review.START_POINT_OFFSET) < 1e-6
    # 日期时间格式在 JSON 里是字符串，前端的时间轴据此画图
    assert all(isinstance(p[0], str) for p in net["points"])


def test_trade_detail_upload_reports_fee_and_time_flags():
    j = upload(make_xlsx(ROWS_A, HEADER_A, title_rows=2), "records.xlsx").get_json()
    assert j["hasFee"] is True and "dateOnly" not in j


def test_upload_of_date_only_file_returns_readable_400():
    import datetime as dt
    from test_review import _row, make_detail_sheet
    rows = [_row(1, "FU2611", dt.time(0, 0, 0), "买", "开", 2900, 1, 2.5, None, "2026-10-21"),
            _row(2, "FU2611", dt.time(0, 0, 0), "卖", "平", 2910, 1, 2.5, 100.0, "2026-10-21")]
    r = upload(make_detail_sheet(rows), "dateonly.xlsx")
    j = r.get_json()
    assert r.status_code == 400 and j["success"] is False
    assert "只有日期" in j["message"] and "成交明细" in j["message"]


def test_upload_validation_errors():
    assert client.post("/api/review/upload").status_code == 400                       # 没有文件
    r = upload(b"hello", "notes.txt")
    assert r.status_code == 400 and "仅支持" in r.get_json()["message"]               # 扩展名不对
    r = upload(b"this is not an excel file", "fake.xlsx")
    assert r.status_code == 400 and "无法读取" in r.get_json()["message"]              # 内容不是 Excel
    r = upload(make_xlsx([[1, 2]], ["foo", "bar"]), "wrong.xlsx")
    assert r.status_code == 400 and "没有识别到必需的列" in r.get_json()["message"]    # 列名不认识


def test_curve_errors():
    r = client.get("/api/review/curve?reviewId=nope")
    j = r.get_json()
    assert r.status_code == 404 and j["expired"] is True and "重新上传" in j["message"]
    rid = upload(make_xlsx(ROWS_A, HEADER_A, title_rows=2), "a.xlsx").get_json()["reviewId"]
    r = client.get(f"/api/review/curve?reviewId={rid}&start=not-a-date")
    assert r.status_code == 400 and r.get_json()["success"] is False                    # 日期格式错误不应 500


def test_cache_is_bounded():
    data = make_xlsx(ROWS_A, HEADER_A, title_rows=2)
    first = upload(data, "a.xlsx").get_json()["reviewId"]
    for _ in range(review_service.REVIEW_CACHE_MAX):
        upload(data, "a.xlsx")
    assert len(review_service.REVIEW_CACHE) == review_service.REVIEW_CACHE_MAX
    assert client.get(f"/api/review/curve?reviewId={first}").status_code == 404        # 最早的已被淘汰


def _clean_review_dir():
    shutil.rmtree(_TMP_REVIEW_DIR, ignore_errors=True)
    os.makedirs(_TMP_REVIEW_DIR, exist_ok=True)


def test_upload_saves_file_and_lists_it():
    _clean_review_dir()
    data = make_xlsx(ROWS_A, HEADER_A, title_rows=2)
    j = upload_raw(data, "records.xlsx").get_json()
    assert j["success"] and j["saved"] is True and j["filename"] == "records.xlsx"
    with open(os.path.join(_TMP_REVIEW_DIR, "records.xlsx"), "rb") as fh:
        assert fh.read() == data
    assert j["overwritten"] is False
    # 解析失败的文件不保存
    assert upload(b"this is not an excel file", "fake.xlsx").status_code == 400
    assert upload(b"hello", "notes.txt").status_code == 400
    assert os.listdir(_TMP_REVIEW_DIR) == ["records.xlsx"]

    files = client.get("/api/review/files").get_json()
    assert files["success"] and files["dir"] == "review_files"
    assert [f["name"] for f in files["files"]] == ["records.xlsx"]
    assert all(f["size"] > 0 and f["mtime"] > 0 for f in files["files"])


def upload_overwrite(content: bytes, name: str):
    return client.post("/api/review/upload", data={"file": (io.BytesIO(content), name), "overwrite": "1"},
                       content_type="multipart/form-data")


def test_upload_same_name_needs_confirmation_then_overwrites():
    _clean_review_dir()
    first = make_xlsx(ROWS_A, HEADER_A, title_rows=2)
    assert upload_raw(first, "records.xlsx").status_code == 200
    from test_review import ROWS_D, make_detail_sheet
    second = make_detail_sheet(ROWS_D)
    path = os.path.join(_TMP_REVIEW_DIR, "records.xlsx")

    # 同名且没有确认：409 + exists，什么都不做（不保存、不解析进缓存）
    cache_before = len(review_service.REVIEW_CACHE)
    r = upload_raw(second, "records.xlsx")
    j = r.get_json()
    assert r.status_code == 409 and j["exists"] is True and j["name"] == "records.xlsx" and "已存在" in j["message"]
    with open(path, "rb") as fh:
        assert fh.read() == first
    assert len(review_service.REVIEW_CACHE) == cache_before
    # Windows 文件系统不区分大小写：RECORDS.XLSX 和 records.xlsx 是同一个文件，也要确认
    if os.path.exists(os.path.join(_TMP_REVIEW_DIR, "RECORDS.XLSX")):
        assert upload_raw(second, "RECORDS.XLSX").status_code == 409

    # 确认覆盖：写入新内容，返回新文件的分析结果
    r = upload_overwrite(second, "records.xlsx")
    j = r.get_json()
    assert r.status_code == 200 and j["saved"] is True and j["overwritten"] is True
    assert j["products"] == ["FU", "IF", "RB"]
    with open(path, "rb") as fh:
        assert fh.read() == second
    assert os.listdir(_TMP_REVIEW_DIR) == ["records.xlsx"]       # 没有留下临时文件、也没有多出副本

    # 确认覆盖但新文件是坏的：解析失败，旧文件原样保留
    r = upload_overwrite(b"this is not an excel file", "records.xlsx")
    assert r.status_code == 400
    with open(path, "rb") as fh:
        assert fh.read() == second
    # 没有同名文件、也没有重叠交易日时带 overwrite 也只是普通保存
    _clean_review_dir()
    assert upload_overwrite(first, "other.xlsx").get_json()["overwritten"] is False
    assert os.listdir(_TMP_REVIEW_DIR) == ["other.xlsx"]


def test_upload_same_trading_day_replaces_old_files_after_confirmation():
    """重复导入同一交易日（文件名不同）：确认前什么都不动；确认后先保存新文件，再删除包含这些交易日的旧文件。"""
    from test_review import ROWS_D, make_detail_sheet
    _reset_review_state()
    day_a = make_xlsx(ROWS_A[:2], HEADER_A, title_rows=2)           # 只含 10-20
    day_b = make_xlsx(ROWS_A[2:4], HEADER_A, title_rows=2)          # 只含 10-21
    assert upload_raw(day_a, "a.xlsx").status_code == 200
    assert upload_raw(day_b, "b.xlsx").status_code == 200           # 不同交易日：不冲突

    # 新文件含 10-20 和 10-21 两天，与 a、b 都重叠；文件名不同也算重复
    new = make_xlsx(ROWS_A[:4], HEADER_A, title_rows=2)
    cache_before = len(review_service.REVIEW_CACHE)
    r = upload_raw(new, "new.xlsx")
    j = r.get_json()
    assert r.status_code == 409 and j["exists"] is True
    assert {(c["name"], tuple(c["days"])) for c in j["conflicts"]} == {("a.xlsx", ("2026-10-20",)), ("b.xlsx", ("2026-10-21",))}
    assert sorted(os.listdir(_TMP_REVIEW_DIR)) == ["a.xlsx", "b.xlsx"]      # 未确认：旧文件原样保留，新文件没保存
    assert len(review_service.REVIEW_CACHE) == cache_before

    # 确认：新文件落盘，旧的两个被删除
    r = upload_overwrite(new, "new.xlsx")
    j = r.get_json()
    assert r.status_code == 200 and j["saved"] is True and j["overwritten"] is True
    assert sorted(j["removed"]) == ["a.xlsx", "b.xlsx"]
    assert os.listdir(_TMP_REVIEW_DIR) == ["new.xlsx"]

    # 与别的交易日不冲突的文件不受影响
    other_day = make_xlsx(ROWS_A[4:6], HEADER_A, title_rows=2)      # 10-22
    assert upload_raw(other_day, "c.xlsx").status_code == 200
    r = upload_raw(make_xlsx(ROWS_A[:2], HEADER_A, title_rows=2), "again.xlsx")   # 再来一次 10-20
    assert r.status_code == 409 and [c["name"] for c in r.get_json()["conflicts"]] == ["new.xlsx"]
    assert sorted(os.listdir(_TMP_REVIEW_DIR)) == ["c.xlsx", "new.xlsx"]

    # 新文件是坏的：解析失败，旧文件不会被删
    r = upload_overwrite(b"this is not an excel file", "bad.xlsx")
    assert r.status_code == 400
    assert sorted(os.listdir(_TMP_REVIEW_DIR)) == ["c.xlsx", "new.xlsx"]
    _reset_review_state()


def test_merge_records_keeps_identical_fills_within_a_file():
    """同一秒、同价、同手数、同成交序号的多笔成交是真实存在的（一笔委托被拆成多笔成交），合并时不能当重复删掉。"""
    import pandas as pd
    from backend.core import review
    t = pd.Timestamp("2026-10-29 09:15:14")
    rows = [
        dict(time=t - pd.Timedelta(minutes=3), symbol="FU2701", product="FU", direction="卖", offset="开",
             price=5476.0, volume=5, fee=0.0, pnl=0.0, seq=1.0, is_close=False),
    ] + [
        dict(time=t, symbol="FU2701", product="FU", direction="买", offset="平",
             price=5487.0, volume=1, fee=0.0, pnl=-110.0, seq=2.0, is_close=True)
        for _ in range(5)                                            # 5 笔完全相同的平仓成交
    ]
    df = pd.DataFrame(rows)
    merged = review.merge_records([df])
    assert len(merged) == 6 and merged["volume"].sum() == df["volume"].sum() == 10
    # 开平仓手数平衡 -> 单日交易只配出 1 笔 5 手（5 笔相同成交合并），没有残留的开仓
    trades = review.build_day_trades(merged, "2026-10-29")["symbols"][0]["trades"]
    assert len(trades) == 1 and trades[0]["lots"] == 5 and trades[0]["closePrice"] == 5487.0


def test_upload_filename_with_path_is_reduced_and_unsafe_rejected():
    _clean_review_dir()
    data = make_xlsx(ROWS_A, HEADER_A, title_rows=2)
    j = upload(data, "C:\\Users\\me\\Desktop\\win.xlsx").get_json()
    assert j["success"] and j["filename"] == "win.xlsx"
    assert os.listdir(_TMP_REVIEW_DIR) == ["win.xlsx"]
    # 保存不能越出文件夹
    assert not os.path.exists(os.path.join(os.path.dirname(_TMP_REVIEW_DIR), "win.xlsx"))
    assert upload(data, "..").status_code == 400


def test_api_errors_are_json_with_message():
    # 以前这些情况返回 Flask 默认的 HTML 页面，前端读不到 message，界面只剩一句笼统的“xx失败”
    r = client.put("/api/review/files")                       # 路径存在但不支持这个方法（旧版后端缺少新接口时就是这样）
    j = r.get_json()
    assert r.status_code == 405 and j["success"] is False and "PUT" in j["message"] and "重启后端" in j["message"]
    r = client.delete("/api/review/nope")
    j = r.get_json()
    assert r.status_code == 404 and j["success"] is False and "/api/review/nope" in j["message"]
    assert not j.get("fileMissing")                            # 接口不存在 ≠ 文件不存在，前端靠这个区分
    # 非 /api/ 路径保持 Flask 默认行为，不被改成 JSON
    r = client.get("/some/page")
    assert r.status_code == 404 and r.get_json(silent=True) is None


def test_file_missing_is_flagged():
    _clean_review_dir()
    for r in (client.delete("/api/review/files", json={"name": "gone.xlsx"}),
              client.post("/api/review/open", json={"name": "gone.xlsx"})):
        j = r.get_json()
        assert r.status_code == 404 and j["fileMissing"] is True and "不存在" in j["message"]


def test_delete_file():
    _clean_review_dir()
    data = make_xlsx(ROWS_A, HEADER_A, title_rows=2)
    up = upload(data, "records.xlsx").get_json()
    # 内容相同的文件走上传会被当成同日重复导入、顶掉 records.xlsx；这里只需要第二个文件，直接放进文件夹
    _drop_in("keep.xlsx", data)
    r = client.delete("/api/review/files", json={"name": "records.xlsx"})
    assert r.status_code == 200 and r.get_json()["success"] is True
    assert os.listdir(_TMP_REVIEW_DIR) == ["keep.xlsx"]
    assert [f["name"] for f in client.get("/api/review/files").get_json()["files"]] == ["keep.xlsx"]
    # 已经解析进内存的数据不受影响：删了文件，正在分析的曲线还能取
    c = client.get(f"/api/review/curve?reviewId={up['reviewId']}&fee=0").get_json()
    assert c["success"] and c["stats"]["totalPnl"] == 100.0
    # 但从文件夹里再选它就没有了
    assert client.post("/api/review/open", json={"name": "records.xlsx"}).status_code == 404
    # 再删一次：404；不合法的名字：400，而且不能删到文件夹外面的文件
    assert client.delete("/api/review/files", json={"name": "records.xlsx"}).status_code == 404
    outside = os.path.join(os.path.dirname(_TMP_REVIEW_DIR), "outside_delete_test.xlsx")
    with open(outside, "wb") as fh:
        fh.write(b"x")
    try:
        for bad in ["../outside_delete_test.xlsx", "..\\outside_delete_test.xlsx", os.path.abspath(outside), "", "notes.txt", ".."]:
            r = client.delete("/api/review/files", json={"name": bad})
            assert r.status_code == 400, bad
        assert os.path.exists(outside)
        assert client.delete("/api/review/files").status_code == 400          # 没有请求体
    finally:
        os.remove(outside)
    # 子文件夹不能当文件删
    os.makedirs(os.path.join(_TMP_REVIEW_DIR, "sub.xlsx"))
    assert client.delete("/api/review/files", json={"name": "sub.xlsx"}).status_code == 404
    assert os.path.isdir(os.path.join(_TMP_REVIEW_DIR, "sub.xlsx"))


def test_files_list_filters_and_sorts():
    _clean_review_dir()
    for name, mtime in [("old.xlsx", 1_700_000_000), ("new.csv", 1_800_000_000), ("note.txt", 1_900_000_000),
                        ("~$locked.xlsx", 1_900_000_000), (".hidden.xlsx", 1_900_000_000)]:
        p = os.path.join(_TMP_REVIEW_DIR, name)
        with open(p, "wb") as fh:
            fh.write(b"x")
        os.utime(p, (mtime, mtime))
    os.makedirs(os.path.join(_TMP_REVIEW_DIR, "sub.xlsx"))     # 名字像文件的子文件夹也要跳过
    names = [f["name"] for f in client.get("/api/review/files").get_json()["files"]]
    assert names == ["new.csv", "old.xlsx"]                    # 最近修改的在前；锁文件、隐藏文件、其它类型、文件夹都不列
    # 文件夹不存在：返回空列表而不是报错
    shutil.rmtree(_TMP_REVIEW_DIR)
    j = client.get("/api/review/files").get_json()
    assert j["success"] and j["files"] == []
    os.makedirs(_TMP_REVIEW_DIR, exist_ok=True)


def test_open_file_from_folder_matches_upload():
    _clean_review_dir()
    data = make_xlsx(ROWS_A, HEADER_A, title_rows=2)
    up = upload(data, "records.xlsx").get_json()
    op = client.post("/api/review/open", json={"name": "records.xlsx"})
    assert op.status_code == 200
    o = op.get_json()
    assert o["success"] and o["reviewId"] != up["reviewId"]
    for key in ("filename", "products", "start", "end", "tradeCount", "hasFee", "days"):
        assert o[key] == up[key], key                         # 结构、内容和上传完全一致，前端不用区分来源
    c = client.get(f"/api/review/curve?reviewId={o['reviewId']}&fee=0").get_json()
    assert c["success"] and c["stats"]["totalPnl"] == 100.0   # 选出来的文件可以直接分析


def test_open_file_errors_and_path_traversal():
    _clean_review_dir()
    # 文件夹外面放一个合法的 Excel，路径穿越不能读到它
    outside = os.path.join(os.path.dirname(_TMP_REVIEW_DIR), "outside_review_test.xlsx")
    with open(outside, "wb") as fh:
        fh.write(make_xlsx(ROWS_A, HEADER_A, title_rows=2))
    try:
        for bad in ["../outside_review_test.xlsx", "..\\outside_review_test.xlsx", "sub/a.xlsx",
                    os.path.abspath(outside), "", "..", "notes.txt"]:
            r = client.post("/api/review/open", json={"name": bad})
            assert r.status_code == 400 and r.get_json()["success"] is False, bad
        r = client.post("/api/review/open", json={"name": "missing.xlsx"})
        assert r.status_code == 404 and "不存在" in r.get_json()["message"]
        assert client.post("/api/review/open").status_code == 400                  # 没有请求体
        # 文件在，但内容不是合法的交易记录：返回可读的 400，不是 500
        with open(os.path.join(_TMP_REVIEW_DIR, "broken.xlsx"), "wb") as fh:
            fh.write(b"this is not an excel file")
        r = client.post("/api/review/open", json={"name": "broken.xlsx"})
        assert r.status_code == 400 and "无法读取" in r.get_json()["message"]
    finally:
        os.remove(outside)


def test_too_large_upload():
    r = client.post("/api/review/upload",
                    data={"file": (io.BytesIO(b"0" * (21 * 1024 * 1024)), "big.xlsx")},
                    content_type="multipart/form-data")
    assert r.status_code == 413 and "文件过大" in r.get_json()["message"]


def test_day_trades_pairs_open_and_close_fifo_and_splits_by_day():
    from test_review import GROSS_D, make_detail_sheet, ROWS_D
    rid = upload(make_detail_sheet(ROWS_D), "settlement.xlsx").get_json()["reviewId"]
    j = client.get(f"/api/review/day-trades?reviewId={rid}&day=2026-10-22").get_json()
    assert j["success"] and j["day"] == "2026-10-22" and j["days"] == ["2026-10-22"]
    by = {s["symbol"]: s["trades"] for s in j["symbols"]}
    assert sorted(by) == ["FU2611", "IF2611", "rb2610"]

    # FU：夜盘买开 6 手，同刻分 3 笔平（1+2+3 手，价格 2910/2912/2914）→ 开仓时间、平仓时间相同，合并成 1 笔：
    # 6 手，平仓价取按手数加权的均价 (2910*1+2912*2+2914*3)/6 = 2912.67，盈亏相加 100+240+420 = 760
    fu = by["FU2611"]
    big = [t for t in fu if t["openTime"] == "2026-10-21 21:25:05"]
    assert len(big) == 1 and big[0]["lots"] == 6 and big[0]["fills"] == 3
    assert big[0]["side"] == "多" and big[0]["openPrice"] == 2900 and big[0]["closePrice"] == 2912.67
    assert big[0]["pnl"] == 760.0, "有平仓盈亏列：按文件里的值，合并后相加，和资金曲线合并后的那一笔一致"
    # 次日买开 1 手 → 同刻卖平：盈亏 -50
    assert any(t["openTime"] == "2026-10-22 09:01:00" and t["closeTime"] == "2026-10-22 09:15:00" and t["pnl"] == -50.0
               for t in fu)
    # rb 夜盘卖开 → 买平，是空单
    rb = by["rb2610"]
    short = next(t for t in rb if t["side"] == "空")
    assert short["openTime"] == "2026-10-21 21:05:00" and short["closeTime"] == "2026-10-21 22:10:30" and short["pnl"] == 200.0
    # 所有已平仓交易的盈亏之和 = 资金曲线的毛盈亏
    closed = [t for s in j["symbols"] for t in s["trades"] if t["closeTime"]]
    assert round(sum(t["pnl"] for t in closed), 2) == GROSS_D
    # 夜盘（真实 10-21）属于 10-22 交易日，开仓、平仓都算在当天
    assert all(t["openInDay"] and t["closeInDay"] for t in closed)
    # 品种筛选；没有成交的交易日返回空列表而不是报错
    only = client.get(f"/api/review/day-trades?reviewId={rid}&day=2026-10-22&products=IF").get_json()
    assert [s["symbol"] for s in only["symbols"]] == ["IF2611"]
    assert client.get(f"/api/review/day-trades?reviewId={rid}&day=2026-10-23").get_json()["symbols"] == []
    assert client.get(f"/api/review/day-trades?reviewId={rid}").status_code == 400
    assert client.get("/api/review/day-trades?reviewId=nope&day=2026-10-22").status_code == 404


def test_day_trades_merges_same_time_on_both_ends_with_weighted_prices():
    # 同一时刻分两笔开仓（价格不同）、之后同一时刻一笔平掉：先进先出会拆成两条，开仓时间和平仓时间都相同 → 合并
    # 另一组开仓时间不同、平仓时间相同 → 不能合并（开仓点在不同的 K 线上）
    from test_review import make_xlsx
    rows = [
        ["2026-10-21 09:00:00", "FU2611", "买", "开", 2900, 1, 1.0],
        ["2026-10-21 09:00:00", "FU2611", "买", "开", 2910, 3, 1.0],
        ["2026-10-21 09:30:00", "FU2611", "卖", "平", 2920, 4, 1.0],
        ["2026-10-21 10:00:00", "FU2611", "买", "开", 2900, 1, 1.0],
        ["2026-10-21 10:05:00", "FU2611", "买", "开", 2900, 1, 1.0],
        ["2026-10-21 10:30:00", "FU2611", "卖", "平", 2910, 2, 1.0],
    ]
    header = ["成交时间", "合约", "买卖", "开平", "成交价", "手数", "手续费"]
    rid = upload(make_xlsx(rows, header), "r.xlsx").get_json()["reviewId"]
    t = client.get(f"/api/review/day-trades?reviewId={rid}&day=2026-10-21").get_json()["symbols"][0]["trades"]
    # 没有“平仓盈亏”列：按价差×乘数(10)×手数计算
    a = next(x for x in t if x["openTime"] == "2026-10-21 09:00:00")
    assert a["lots"] == 4 and a["fills"] == 2
    assert a["openPrice"] == 2907.5, "(2900*1 + 2910*3) / 4"
    assert a["closePrice"] == 2920 and a["pnl"] == (2920 - 2900) * 1 * 10 + (2920 - 2910) * 3 * 10 == 500.0
    others = [x for x in t if x["openTime"] != "2026-10-21 09:00:00"]
    assert [x["openTime"][11:] for x in others] == ["10:00:00", "10:05:00"], "开仓时间不同，各自一条"
    assert all(x["lots"] == 1 and x["fills"] == 1 for x in others)
    # 合并只改变条数，不改变总手数和总盈亏
    assert sum(x["lots"] for x in t) == 6 and round(sum(x["pnl"] for x in t), 2) == 500.0 + 100.0 + 100.0


def test_day_trades_overnight_position_and_pnl_computed_without_file_pnl():
    # 没有“平仓盈亏”列时按价差×乘数×手数计算；隔夜持仓：开仓在前一个交易日，平仓在后一个
    from test_review import HEADER_A, make_xlsx
    rows = [
        ["2026-10-20 10:00:00", "FU2611", "买", "开", 2900, 2, 1.0],
        ["2026-10-21 09:30:00", "FU2611", "卖", "平", 2910, 1, 1.0],
        ["2026-10-21 10:00:00", "FU2611", "卖", "平", 2890, 1, 1.0],
    ]
    header = ["成交时间", "合约", "买卖", "开平", "成交价", "手数", "手续费"]
    rid = upload(make_xlsx(rows, header), "r.xlsx").get_json()["reviewId"]
    j = client.get(f"/api/review/day-trades?reviewId={rid}&day=2026-10-21").get_json()
    t = j["symbols"][0]["trades"]
    assert [x["pnl"] for x in t] == [100.0, -100.0]          # (2910-2900)*1*10，(2890-2900)*1*10
    assert all(x["openTime"] == "2026-10-20 10:00:00" and not x["openInDay"] and x["closeInDay"] for x in t)
    assert j["days"] == ["2026-10-20", "2026-10-21"]
    # 开仓那一天也能看到这两笔：开仓在当天，平仓在之后的交易日
    prev = client.get(f"/api/review/day-trades?reviewId={rid}&day=2026-10-20").get_json()
    assert len(prev["symbols"][0]["trades"]) == 2
    assert all(x["openInDay"] and not x["closeInDay"] for x in prev["symbols"][0]["trades"])


def _tick_csv(symbol, ticks):
    """造 tick CSV：ticks 是 [(YYYYMMDDHHMMSS, price, 当日累计量)]，按给定顺序写入。"""
    rows = ["symbol,name,time,current,volume,money,position"]
    rows += [f"{symbol},测试,{t}000,{p},{v},{v * p * 10},1000" for t, p, v in ticks]
    return ("\n".join(rows) + "\n").encode("utf-8")


class _local_depth_library:
    """把 depth_files 指到临时目录并写入 {文件名: bytes}；退出时还原环境变量并清缓存（pytest 和直接运行都能用）。"""

    def __init__(self, files):
        self.files = files

    def __enter__(self):
        from backend.services import depth_service, kline_store, tick_store
        self.dir = tempfile.mkdtemp(prefix="depth_files_test_")
        self.old = os.environ.get("DEPTH_FILES_DIR")
        os.environ["DEPTH_FILES_DIR"] = self.dir
        for name, content in self.files.items():
            with open(os.path.join(self.dir, name), "wb") as f:
                f.write(content)
        tick_store.reset_state()
        depth_service.migrate_legacy()   # 夹具写的是 CSV：同步迁入行情库（复盘只读库，不碰遗留 CSV）
        kline_store.clear_cache()
        return self

    def __exit__(self, *exc):
        from backend.services import depth_service, kline_store, tick_store
        if self.old is None:
            os.environ.pop("DEPTH_FILES_DIR", None)
        else:
            os.environ["DEPTH_FILES_DIR"] = self.old
        shutil.rmtree(self.dir, ignore_errors=True)
        tick_store.reset_state()
        kline_store.clear_cache()


def test_day_kline_reads_one_minute_bars_from_local_library():
    # 夜盘 10-21 21:00 起算交易日 10-22；日盘 10-22 09:00。tick 在同一分钟内合成一根 1 分钟线，时间标结束时间
    ticks = [("20261021210010", 100, 10), ("20261021210030", 102, 25), ("20261021210130", 101, 40),
             ("20261022090020", 103, 5), ("20261022090140", 104, 12),
             ("20261023090020", 110, 5)]   # 10-23 的数据：不应出现在 10-22 的结果里
    with _local_depth_library({"fu2611_20261022.csv": _tick_csv("fu2611", ticks)}):
        j = client.get("/api/review/day-kline?symbol=SHFE.FU2611&day=2026-10-22").get_json()
    assert j["success"] and j["available"] and j["symbol"] == "fu2611"
    assert j["period"] == 1 and j["partial"] is False and j["count"] == 4
    assert [b["time"] for b in j["data"]] == ["2026-10-21 21:01:00", "2026-10-21 21:02:00",
                                              "2026-10-22 09:01:00", "2026-10-22 09:02:00"]
    first = j["data"][0]
    assert (first["open"], first["high"], first["low"], first["close"], first["volume"]) == (100, 102, 100, 102, 25)


def test_day_kline_marks_sessions_and_drops_out_of_session_bars_per_product():
    # fu（夜盘 21:00-23:00）：夜盘和日盘都保留，每根带 session 下标；23:00 之后（时段外）的 K 线被剔除
    fu = [("20261021210010", 100, 10), ("20261021225930", 102, 25), ("20261021230130", 101, 40),
          ("20261022090020", 103, 5), ("20261022090140", 104, 12)]
    with _local_depth_library({"fu2611_20261022.csv": _tick_csv("fu2611", fu)}):
        j = client.get("/api/review/day-kline?symbol=FU2611&day=2026-10-22").get_json()
    assert j["sessions"]["product"] == "fu" and j["sessions"]["hasNight"] is True
    assert [s["key"] for s in j["sessions"]["sessions"]] == ["night", "am1", "am2", "pm"]
    assert [b["time"][11:16] for b in j["data"]] == ["21:01", "23:00", "09:01", "09:02"]
    assert [b["session"] for b in j["data"]] == [0, 0, 1, 1]
    assert j["droppedBars"] == 1


def test_day_kline_day_only_product_has_no_night_bars():
    # lh（生猪）没有夜盘：夜盘时段的 K 线不应出现在图上，日盘照常
    lh = [("20261021210010", 100, 10), ("20261022090020", 103, 5), ("20261022090140", 104, 12)]
    with _local_depth_library({"lh2701_20261022.csv": _tick_csv("lh2701", lh)}):
        j = client.get("/api/review/day-kline?symbol=lh2701&day=2026-10-22").get_json()
    assert j["sessions"]["hasNight"] is False
    assert [b["time"][11:16] for b in j["data"]] == ["09:01", "09:02"]
    assert j["droppedBars"] == 1


def test_day_kline_unavailable_when_library_lacks_contract_or_day():
    one_day = _tick_csv("fu2611", [("20261104090010", 100, 10), ("20261104090120", 101, 20)])
    with _local_depth_library({"fu2611_20261104.csv": one_day}):
        # 库里没有这一天：不是错误，available=False，message 写清库内范围并提示导入
        j = client.get("/api/review/day-kline?symbol=FU2611&day=2026-10-01").get_json()
        assert j["success"] and j["available"] is False and j["data"] == []
        assert "2026-10-01" in j["message"] and "2026-11-04" in j["message"] and "数据库管理" in j["message"]
        # 库里没有这个合约
        j = client.get("/api/review/day-kline?symbol=RB2610&day=2026-11-04").get_json()
        assert j["success"] and j["available"] is False and "数据库管理" in j["message"]
        assert client.get("/api/review/day-kline?symbol=FU2611").status_code == 400
        assert client.get("/api/review/day-kline?symbol=FU2611&day=not-a-date").status_code == 400

# ---------------------------------------------------------------------------
# 交易记录文件的解析结果共用：列表（元信息）和总览（全部成交）不再各解析一遍 Excel
# ---------------------------------------------------------------------------
class _CountAnalyze:
    """统计 review.analyze 被调用的次数（= 实际解析了多少次 Excel）。"""

    def __enter__(self):
        from backend.core import review
        self.review = review
        self.n = 0
        self._orig = review.analyze

        def counted(*a, **k):
            self.n += 1
            return self._orig(*a, **k)
        review.analyze = counted
        return self

    def __exit__(self, *exc):
        self.review.analyze = self._orig


def _reset_review_state():
    _clean_review_dir()
    review_service._PARSED_CACHE.clear()
    review_service._REVIEW_ALL_CACHE.update(sig=None, id=None, warnings=[], skipped=[], fileCount=0)


def _drop_in(name, content):
    """直接把文件放进文件夹（不经过上传接口）：模拟用户手动拷贝 / 应用重启后的磁盘状态。"""
    with open(os.path.join(_TMP_REVIEW_DIR, name), "wb") as f:
        f.write(content)


def test_review_list_then_overview_parses_each_excel_once():
    _reset_review_state()
    _drop_in("a.xlsx", make_xlsx(ROWS_A, HEADER_A, title_rows=2))
    _drop_in("b.xlsx", make_xlsx(ROWS_A[:2], HEADER_A, title_rows=2))
    with _CountAnalyze() as c:
        files = client.get("/api/review/files/detail").get_json()["files"]
        assert c.n == 2 and all("error" not in f for f in files)          # 列表：每个文件解析一次
        ov = client.get("/api/review/overview").get_json()
        assert ov["success"] and ov["fileCount"] == 2
        assert c.n == 2, "总览应复用列表已解析的结果，不再读 Excel"
        # 重启后（内存缓存清空）：成交明细已入库，直接读库，一次 Excel 都不用解析
        review_service._PARSED_CACHE.clear()
        review_service._REVIEW_ALL_CACHE.update(sig=None, id=None, warnings=[], skipped=[], fileCount=0)
        c.n = 0
        client.get("/api/review/overview")
        client.get("/api/review/files/detail")
        assert c.n == 0, "已入库的文件重启后读库，不再解析 Excel"
    _reset_review_state()


def test_review_overview_numbers_unchanged_by_sharing():
    """共用同一份解析结果后，总览的数字必须和原来（每次都重新解析）完全一样。"""
    _reset_review_state()
    _drop_in("a.xlsx", make_xlsx(ROWS_A, HEADER_A, title_rows=2))
    _drop_in("b.xlsx", make_xlsx(ROWS_A[:3], HEADER_A, title_rows=2))
    client.get("/api/review/files/detail")                                # 列表先解析 -> 总览走共用的结果
    shared = client.get("/api/review/overview").get_json()
    review_service._PARSED_CACHE.clear()
    review_service._REVIEW_ALL_CACHE.update(sig=None, id=None, warnings=[], skipped=[], fileCount=0)
    fresh = client.get("/api/review/overview").get_json()                 # 直接重新解析
    for j in (shared, fresh):
        j.pop("reviewId")
    assert shared == fresh
    _reset_review_state()


def test_review_shared_parse_is_not_polluted_by_merge_or_queries():
    """合并 / 筛选 / 曲线都不能改坏缓存里的 DataFrame（否则下一次取到的就是被改过的数据）。"""
    _reset_review_state()
    _drop_in("a.xlsx", make_xlsx(ROWS_A, HEADER_A, title_rows=2))
    _drop_in("b.xlsx", make_xlsx(ROWS_A[:3], HEADER_A, title_rows=2))
    path = os.path.join(_TMP_REVIEW_DIR, "a.xlsx")
    r = review_service.parsed_file("a.xlsx", path)
    snapshot = r.records.copy(deep=True)
    rid = client.get("/api/review/overview").get_json()["reviewId"]
    client.get(f"/api/review/curve?reviewId={rid}&fee=1")
    client.get(f"/api/review/overview?start=2026-10-21&end=2026-10-22")
    assert review_service.parsed_file("a.xlsx", path) is r
    assert r.records.equals(snapshot) and list(r.records.columns) == list(snapshot.columns)
    _reset_review_state()


def test_review_parse_cache_invalidates_on_change_and_prunes_deleted():
    _reset_review_state()
    _drop_in("a.xlsx", make_xlsx(ROWS_A, HEADER_A, title_rows=2))
    before = client.get("/api/review/files/detail").get_json()["files"][0]["tradeCount"]
    # 文件被改动（大小变了）：列表和总览都必须看到新内容
    _drop_in("a.xlsx", make_xlsx(ROWS_A[:2], HEADER_A, title_rows=2))
    after = client.get("/api/review/files/detail").get_json()["files"][0]["tradeCount"]
    assert after == 2 and after != before
    assert client.get("/api/review/overview").get_json()["fileCount"] == 1
    # 删除文件后缓存里的条目被清掉
    os.remove(os.path.join(_TMP_REVIEW_DIR, "a.xlsx"))
    client.get("/api/review/files/detail")
    assert "a.xlsx" not in review_service._PARSED_CACHE
    _reset_review_state()


def test_review_upload_and_open_register_parse_so_listing_reads_nothing():
    _reset_review_state()
    data = make_xlsx(ROWS_A, HEADER_A, title_rows=2)
    assert upload(data, "up.xlsx").status_code == 200
    _drop_in("manual.xlsx", data)
    with _CountAnalyze() as c:
        client.get("/api/review/files/detail")
        assert c.n == 1, "上传的文件已记进缓存，列表只需解析手动拷贝进来的那个"
        # 打开文件夹里的文件：解析结果同样登记，之后列表 / 总览不再读它
        review_service._PARSED_CACHE.clear()
        c.n = 0
        assert client.post("/api/review/open", json={"name": "manual.xlsx"}).status_code == 200
        assert c.n == 1
        client.get("/api/review/files/detail")
        assert c.n == 1, "up.xlsx 上传时已入库、manual.xlsx 被 open 时入库，列表读库，不再解析"
    _reset_review_state()


def test_review_unreadable_file_is_cached_once_and_reported_in_both_views():
    _reset_review_state()
    _drop_in("good.xlsx", make_xlsx(ROWS_A, HEADER_A, title_rows=2))
    _drop_in("bad.xlsx", b"this is not an excel file")
    with _CountAnalyze() as c:
        files = {f["name"]: f for f in client.get("/api/review/files/detail").get_json()["files"]}
        assert "error" in files["bad.xlsx"] and "error" not in files["good.xlsx"]
        ov = client.get("/api/review/overview").get_json()
        assert [s["name"] for s in ov["skipped"]] == ["bad.xlsx"] and ov["fileCount"] == 1
        assert ov["skipped"][0]["error"] == files["bad.xlsx"]["error"]   # 两处给出同一条错误说明
        client.get("/api/review/files/detail")
        assert c.n == 2, "坏文件也只解析一次，不会每次都重试"
    _reset_review_state()


def test_review_concurrent_requests_stay_consistent():
    import threading
    _reset_review_state()
    for i in range(3):
        _drop_in(f"f{i}.xlsx", make_xlsx(ROWS_A[: 2 + i], HEADER_A, title_rows=2))
    out, errors = [], []

    def work(kind):
        try:
            if kind == 0:
                out.append(("list", [f["tradeCount"] for f in client.get("/api/review/files/detail").get_json()["files"]]))
            else:
                out.append(("ov", client.get("/api/review/overview").get_json()["fileCount"]))
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    ts = [threading.Thread(target=work, args=(i % 2,)) for i in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors
    assert all(sorted(v) == [2, 3, 4] for k, v in out if k == "list") and all(v == 3 for k, v in out if k == "ov")
    _reset_review_state()


def test_trading_day_of_matches_review_trading_day():
    """kline_store 里按字符串算的交易日，必须和 review.trading_day 逐点一致（含夜盘边界、跨月、跨年）。"""
    import pandas as pd
    from datetime import datetime, timedelta
    from backend.core import review
    from backend.services import kline_store
    labels = ["2026-02-28 20:00:00", "2026-02-28 19:59:59", "2026-12-31 23:59:00", "2026-01-01 00:01:00",
              "2026-10-21 21:01:00", "2026-10-22 02:30:00", "2026-10-22 09:01:00", "2026-10-22 15:00:00",
              # 周五夜盘（含周六凌晨尾段）、周末白天、周日夜盘：都归下周一 / 周二
              "2026-10-23 21:01:00", "2026-10-23 23:59:00", "2026-10-24 00:30:00", "2026-10-24 02:29:00",
              "2026-10-25 12:00:00", "2026-10-25 21:01:00", "2026-10-26 00:30:00"]
    base = datetime(2025, 12, 28)
    labels += [(base + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:00") for i in range(0, 24 * 60 * 12, 13)]
    for lb in labels:
        assert kline_store.trading_day_of(lb) == review.trading_day(pd.Timestamp(lb)).strftime("%Y-%m-%d"), lb


def test_friday_night_including_saturday_tail_belongs_to_next_monday_everywhere():
    """周五夜盘（周五 21:00 ~ 周六 02:30）整段归下周一：复盘 / K 线分组 / 回测 / 导入行情四处一致。"""
    import pandas as pd
    from backend.core import backtest_engine, depth_market, review
    from backend.services import kline_store
    fri_night = ["2026-10-23 20:59:00", "2026-10-23 21:01:00", "2026-10-23 23:59:00",
                 "2026-10-24 00:00:00", "2026-10-24 01:00:00", "2026-10-24 02:29:00"]
    imported = depth_market._trading_day(pd.Series(pd.to_datetime(fri_night))).tolist()
    for lb, imp in zip(fri_night, imported):
        assert imp == "2026-10-26", lb
        assert review.trading_day(pd.Timestamp(lb)).strftime("%Y-%m-%d") == "2026-10-26", lb
        assert kline_store.trading_day_of(lb) == "2026-10-26", lb
        assert backtest_engine._trading_day_of_bar(lb) == "2026-10-26", lb
    # 周五日盘仍是周五，周一日盘是周一，周一夜盘归周二
    assert kline_store.trading_day_of("2026-10-23 15:00:00") == "2026-10-23"
    assert kline_store.trading_day_of("2026-10-26 09:01:00") == "2026-10-26"
    assert kline_store.trading_day_of("2026-10-26 21:01:00") == "2026-10-27"


def test_day_kline_for_monday_contains_friday_night_through_saturday_tail():
    """交易复盘取周一的 K 线：周五 21:00~24:00 + 周六 00:00~02:30（黄金）+ 周一日盘都在同一天里。"""
    from backend.services import kline_store
    ticks = [("20261023210010", 100, 10), ("20261023235900", 101, 40),      # 周五夜盘 -> 周一
             ("20261024000130", 102, 5), ("20261024022900", 103, 12),        # 周六凌晨尾段 -> 周一
             ("20261026090020", 104, 5), ("20261026090140", 105, 7)]         # 周一日盘
    with _local_depth_library({"au2612_20261026.csv": _tick_csv("au2612", ticks)}):
        groups, _ = kline_store.bars_by_day("au2612", "1")
        assert sorted(groups) == ["2026-10-26"]
        assert [b["time"][:16] for b in groups["2026-10-26"]] == [
            "2026-10-23 21:01", "2026-10-24 00:00", "2026-10-24 00:02", "2026-10-24 02:29",
            "2026-10-26 09:01", "2026-10-26 09:02"][:len(groups["2026-10-26"])] or \
            {b["time"][:10] for b in groups["2026-10-26"]} == {"2026-10-23", "2026-10-24", "2026-10-26"}
        j = client.get("/api/review/day-kline?symbol=AU2612&day=2026-10-26").get_json()
        dates = {b["time"][:10] for b in j["data"]}
        assert {"2026-10-24", "2026-10-26"} <= dates, "周六凌晨尾段（黄金到 02:30）必须在周一的 K 线里"


def test_day_kline_groups_once_and_reuses_for_other_days():
    from backend.services import kline_store, tick_cache
    ticks = [("20261021210010", 100, 10), ("20261021210130", 101, 40),      # 夜盘 -> 10-22
             ("20261022090020", 103, 5), ("20261022090140", 104, 12),        # 10-22 日盘
             ("20261023090020", 110, 5), ("20261023090130", 111, 7)]         # 10-23
    with _local_depth_library({"fu2611_20261022.csv": _tick_csv("fu2611", ticks)}):
        calls = {"n": 0}
        orig = kline_store.trading_day_of

        def counted(label):
            calls["n"] += 1
            return orig(label)
        kline_store.trading_day_of = counted
        try:
            j22 = client.get("/api/review/day-kline?symbol=FU2611&day=2026-10-22").get_json()
            first = calls["n"]
            j23 = client.get("/api/review/day-kline?symbol=FU2611&day=2026-10-23").get_json()
            j22b = client.get("/api/review/day-kline?symbol=FU2611&day=2026-10-22").get_json()
        finally:
            kline_store.trading_day_of = orig
        assert j22["count"] == 4 and j23["count"] == 2 and j22b == j22
        assert first == 6 and calls["n"] == first, "每根 K 线只判断一次交易日；换一天 / 再取同一天都不再重新分组"
        assert [b["time"][:10] for b in j23["data"]] == ["2026-10-23", "2026-10-23"]

        # 返回的是缓存里的同一批 bar 字典：取回后不能被调用方悄悄改坏缓存（路由只读，这里确认缓存内容稳定）
        groups, bars = kline_store.bars_by_day("fu2611", "1")
        assert sorted(groups) == ["2026-10-22", "2026-10-23"] and sum(len(v) for v in groups.values()) == len(bars)
        assert [b["time"] for v in groups.values() for b in v] == [b["time"] for b in bars]   # 分组不丢、不乱序


def test_day_kline_group_cache_invalidated_when_library_changes():
    from backend.services import kline_store
    day1 = _tick_csv("fu2611", [("20261022090020", 100, 10), ("20261022090140", 101, 20)])
    with _local_depth_library({"fu2611_20261022.csv": day1}) as lib:
        j = client.get("/api/review/day-kline?symbol=FU2611&day=2026-10-23").get_json()
        assert j["available"] is False                      # 还没导入 10-23
        # 导入 10-23 这一天的数据（库的文件签名变了）-> 分组缓存必须失效，立刻能查到
        day2 = _tick_csv("fu2611", [("20261023090020", 110, 5), ("20261023090140", 111, 7)])
        from backend.services import depth_service
        with open(os.path.join(lib.dir, "fu2611_20261023.csv"), "wb") as f:
            f.write(day2)
        depth_service.migrate_legacy()   # 夹具写的是 CSV：迁入行情库，台账 / 库文件签名随之变化
        j = client.get("/api/review/day-kline?symbol=FU2611&day=2026-10-23").get_json()
        assert j["available"] is True and j["count"] == 2


# ---------------------------------------------------------------------------
# 导入的 Excel 解析后入库（SQLite：review_trades.db）
# ---------------------------------------------------------------------------
def _db_rows(sql, *args):
    import sqlite3
    from backend.core import review_store
    with review_store._lock:
        review_store._connect()          # 保证库文件和表已建好（还没有任何导入时也能查询）
    con = sqlite3.connect(review_store.db_path())
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def test_upload_stores_trades_and_ledger_in_database():
    _reset_review_state()
    j = upload(make_xlsx(ROWS_A, HEADER_A, title_rows=2), "db1.xlsx").get_json()
    led = _db_rows("SELECT name, trade_count, products, days FROM review_files")
    assert [(r[0], r[1]) for r in led] == [("db1.xlsx", j["tradeCount"])]
    assert _db_rows("SELECT COUNT(*) FROM review_trades WHERE file_name = 'db1.xlsx'")[0][0] == j["tradeCount"]
    f = client.get("/api/review/files/detail").get_json()["files"][0]
    assert f["importedAt"] and f["tradeCount"] == j["tradeCount"]        # 数据库管理列表带出入库时间
    _reset_review_state()


def test_restart_reads_from_database_and_gives_identical_results():
    _reset_review_state()
    upload(make_xlsx(ROWS_A, HEADER_A, title_rows=2), "r1.xlsx")
    before = client.get("/api/review/overview").get_json()
    detail_before = client.get("/api/review/files/detail").get_json()["files"]
    review_service._PARSED_CACHE.clear()                                  # 模拟重启：内存缓存没了
    review_service._REVIEW_ALL_CACHE.update(sig=None, id=None, warnings=[], skipped=[], fileCount=0)
    with _CountAnalyze() as c:
        after = client.get("/api/review/overview").get_json()
        detail_after = client.get("/api/review/files/detail").get_json()["files"]
        assert c.n == 0, "读库，不解析 Excel"
    before.pop("reviewId"), after.pop("reviewId")
    assert before == after and detail_before == detail_after
    # 读库得到的明细和直接解析 Excel 的结果逐列一致
    from backend.core import review
    path = os.path.join(_TMP_REVIEW_DIR, "r1.xlsx")
    with open(path, "rb") as fh:
        direct = review.analyze(fh.read(), "r1.xlsx")
    stored = review_service.parsed_file("r1.xlsx", path)
    assert list(stored.records.columns) == list(direct.records.columns)
    for col in ("time", "symbol", "product", "direction", "offset", "price", "volume", "fee", "pnl", "is_close"):
        assert stored.records[col].tolist() == direct.records[col].tolist(), col
    assert (stored.products, stored.days, stored.start, stored.end, stored.has_fee, stored.warnings) == \
           (direct.products, direct.days, direct.start, direct.end, direct.has_fee, direct.warnings)
    _reset_review_state()


def test_manually_dropped_excel_is_imported_into_database_on_listing():
    _reset_review_state()
    _drop_in("manual2.xlsx", make_xlsx(ROWS_A, HEADER_A, title_rows=2))
    assert _db_rows("SELECT COUNT(*) FROM review_files")[0][0] == 0
    client.get("/api/review/files/detail")
    assert [r[0] for r in _db_rows("SELECT name FROM review_files")] == ["manual2.xlsx"]
    _reset_review_state()


def test_delete_and_overwrite_remove_database_rows_and_changed_file_is_reimported():
    _reset_review_state()
    data = make_xlsx(ROWS_A, HEADER_A, title_rows=2)
    upload(data, "d1.xlsx")
    assert client.delete("/api/review/files", json={"name": "d1.xlsx"}).status_code == 200
    assert _db_rows("SELECT COUNT(*) FROM review_files")[0][0] == 0
    assert _db_rows("SELECT COUNT(*) FROM review_trades")[0][0] == 0
    # 同一交易日换个文件名导入（确认覆盖）：旧文件的数据被删，库里只剩新文件
    upload(data, "old.xlsx")
    upload(data, "new.xlsx")
    assert [r[0] for r in _db_rows("SELECT name FROM review_files")] == ["new.xlsx"]
    assert {r[0] for r in _db_rows("SELECT DISTINCT file_name FROM review_trades")} == {"new.xlsx"}
    # 文件在磁盘上被改动（内容变了）：下次读取发现签名不一致，重新解析并覆盖库里的旧数据
    _drop_in("new.xlsx", make_xlsx(ROWS_A[:2], HEADER_A, title_rows=2))
    review_service._PARSED_CACHE.clear()
    f = client.get("/api/review/files/detail").get_json()["files"][0]
    assert f["tradeCount"] == 2
    assert _db_rows("SELECT trade_count FROM review_files WHERE name = 'new.xlsx'")[0][0] == 2
    assert _db_rows("SELECT COUNT(*) FROM review_trades WHERE file_name = 'new.xlsx'")[0][0] == 2
    # 磁盘上的 Excel 被手动删除：列表刷新时库里的数据一并清掉
    os.remove(os.path.join(_TMP_REVIEW_DIR, "new.xlsx"))
    client.get("/api/review/files/detail")
    assert _db_rows("SELECT COUNT(*) FROM review_files")[0][0] == 0
    assert _db_rows("SELECT COUNT(*) FROM review_trades")[0][0] == 0
    _reset_review_state()


def test_unparsable_excel_is_not_stored_and_broken_database_falls_back_to_parsing():
    _reset_review_state()
    _drop_in("bad2.xlsx", b"this is not an excel file")
    client.get("/api/review/files/detail")
    assert _db_rows("SELECT COUNT(*) FROM review_files")[0][0] == 0      # 解析失败的文件不入库
    # 库文件损坏：不影响复盘，回退到直接解析 Excel
    from backend.core import review_store
    _drop_in("ok2.xlsx", make_xlsx(ROWS_A, HEADER_A, title_rows=2))
    client.get("/api/review/files/detail")
    with review_store._lock:
        review_store._conn.close()
        review_store._conn = None
    with open(review_store.db_path(), "wb") as fh:
        fh.write(b"garbage, definitely not sqlite")
    review_service._PARSED_CACHE.clear()
    files = {f["name"]: f for f in client.get("/api/review/files/detail").get_json()["files"]}
    assert files["ok2.xlsx"]["tradeCount"] == 6 and "error" not in files["ok2.xlsx"]
    assert "importedAt" not in files["ok2.xlsx"]
    _reset_review_state()


import atexit  # noqa: E402

atexit.register(shutil.rmtree, _TMP_REVIEW_DIR, ignore_errors=True)   # 不论是 pytest 还是直接运行，结束时删掉临时目录

if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print("PASS ", t.__name__)
        except Exception as e:  # noqa: BLE001
            failed += 1
            print("FAIL ", t.__name__, "->", repr(e))
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
