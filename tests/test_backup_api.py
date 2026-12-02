"""整体导出 / 导入接口：python -m pytest tests/test_backup_api.py -q

走完整的 HTTP 流程：导出任务 -> 轮询 -> 下载 -> 预检上传 -> 确认导入 -> 轮询。全部在 tmp_path 里，不碰真实数据。
"""
import io
import os
import sys
import time
import zipfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from backend.app import app  # noqa: E402
from backend.core import copy_trading, record_store, settings_store  # noqa: E402
from backend.routes import backup_routes  # noqa: E402
from backend.services import backup_service as bs  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPTH_FILES_DIR", str(tmp_path / "depth_files"))
    monkeypatch.setenv("REVIEW_FILES_DIR", str(tmp_path / "review_files"))
    (tmp_path / "depth_files" / "store").mkdir(parents=True)
    (tmp_path / "review_files").mkdir()
    monkeypatch.setattr(bs.tempfile, "gettempdir", lambda: str(tmp_path / "sys_tmp"))
    bs._TASKS.clear()
    backup_routes._UPLOADS.clear()
    copy_trading.engine.running = False
    copy_trading.engine.records.clear()
    app.config["TESTING"] = True
    yield app.test_client()
    bs._TASKS.clear()
    backup_routes._UPLOADS.clear()
    copy_trading.engine.running = False
    copy_trading.engine.records.clear()


def wait_task(client, task_id, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        t = client.get(f"/api/backup/task?id={task_id}").get_json()["task"]
        if t["status"] != "running":
            return t
        time.sleep(0.05)
    raise AssertionError("task did not finish")


def seed(tmp_path):
    settings_store.set("depth.watchlist", ["rb2610"])
    record_store.add(1.0, "2026-12-01", "b", "u", {"symbol": "rb2610", "status": "已成交", "message": "R1"})
    (tmp_path / "review_files" / "a.xlsx").write_bytes(b"EXCEL")
    (tmp_path / "depth_files" / "store" / "rb2610_20261001.npz").write_bytes(b"NPZ" * 10)


def export_and_download(client, include_depth=True):
    r = client.post("/api/backup/export", json={"includeDepth": include_depth}).get_json()
    assert r["success"] and r["taskId"]
    t = wait_task(client, r["taskId"])
    assert t["status"] == "done", t
    dl = client.get(f"/api/backup/download?id={r['taskId']}")
    assert dl.status_code == 200 and dl.mimetype == "application/zip"
    return dl.data, r


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------
def test_estimate_lists_data_and_exclusions(client, tmp_path):
    seed(tmp_path)
    r = client.get("/api/backup/estimate").get_json()
    assert r["success"] and r["reviewFiles"]["count"] == 1 and r["depthFiles"]["count"] == 1
    assert {x["name"] for x in r["excluded"]} == {"credentials.db", "copy_rounds.db"}


def test_export_task_produces_a_downloadable_valid_zip(client, tmp_path):
    seed(tmp_path)
    data, r = export_and_download(client)
    assert r["fileName"].startswith("futures-quantitative-backup_") and r["fileName"].endswith(".zip")
    z = zipfile.ZipFile(io.BytesIO(data))
    assert "manifest.json" in z.namelist() and "depth_files/store/rb2610_20261001.npz" in z.namelist()


def test_export_without_depth_omits_market_data(client, tmp_path):
    seed(tmp_path)
    data, _ = export_and_download(client, include_depth=False)
    assert not [n for n in zipfile.ZipFile(io.BytesIO(data)).namelist() if n.startswith("depth_files/")]


def test_export_progress_is_reported(client, tmp_path):
    seed(tmp_path)
    r = client.post("/api/backup/export", json={}).get_json()
    t = wait_task(client, r["taskId"])
    assert t["done"] == t["total"] > 0 and "path" not in t                    # 不暴露服务器临时文件路径


def test_export_rejects_non_boolean_flag(client):
    assert client.post("/api/backup/export", json={"includeDepth": "yes"}).status_code == 400
    assert client.post("/api/backup/export", json={"includeDepth": 1}).status_code == 400


def test_only_one_task_at_a_time(client, tmp_path):
    bs._new_task("export", fileName="x.zip", path=str(tmp_path / "x.zip"))     # 一个「运行中」的任务
    r = client.post("/api/backup/export", json={})
    assert r.status_code == 409 and r.get_json()["busy"] is True
    r = client.post("/api/backup/import", json={"uploadId": "a" * 32, "mode": "merge"})
    assert r.status_code == 409


def test_download_unknown_or_unfinished_task(client, tmp_path):
    assert client.get("/api/backup/download?id=nope").status_code == 404
    assert client.get("/api/backup/download").status_code == 404
    t = bs._new_task("export", fileName="x.zip", path=str(tmp_path / "x.zip"))
    assert client.get(f"/api/backup/download?id={t['id']}").status_code == 400  # 还在跑


def test_download_fails_cleanly_if_the_file_was_cleaned_up(client, tmp_path):
    seed(tmp_path)
    r = client.post("/api/backup/export", json={}).get_json()
    wait_task(client, r["taskId"])
    os.remove(bs.get_task(r["taskId"])["path"])
    assert client.get(f"/api/backup/download?id={r['taskId']}").status_code == 404


def test_import_task_cannot_be_downloaded(client, tmp_path):
    t = bs._new_task("import", mode="merge", originalName="x.zip")
    t["status"] = "done"
    assert client.get(f"/api/backup/download?id={t['id']}").status_code == 404


def test_task_endpoint_without_id_returns_latest_or_404(client):
    r = client.get("/api/backup/task")
    assert r.status_code == 404 and r.get_json()["noTask"] is True
    t = bs._new_task("export", fileName="x.zip", path="p")
    assert client.get("/api/backup/task").get_json()["task"]["id"] == t["id"]
    assert client.get("/api/backup/task?id=missing").status_code == 404


def test_old_finished_tasks_are_pruned_and_their_zip_deleted(client, tmp_path):
    first = None
    for i in range(bs._TASKS_KEEP + 3):
        p = tmp_path / f"t{i}.zip"
        p.write_bytes(b"x")
        t = bs._new_task("export", fileName="x.zip", path=str(p))
        t["status"] = "done"
        first = first or (t, p)
    bs._new_task("export", fileName="x.zip", path="last")                       # 触发清理
    assert bs.get_task(first[0]["id"]) is None and not first[1].exists()


# ---------------------------------------------------------------------------
# 导入：预检 -> 确认
# ---------------------------------------------------------------------------
def upload(client, data, name="b.zip"):
    return client.post("/api/backup/inspect", data={"file": (io.BytesIO(data), name)}, content_type="multipart/form-data")


def test_full_roundtrip_over_http(client, tmp_path):
    seed(tmp_path)
    data, _ = export_and_download(client)
    settings_store.set("depth.watchlist", ["CHANGED"])
    record_store.add(2.0, "2026-12-02", "b", "u", {"symbol": "x", "status": "ok", "message": "R2"})

    ins = upload(client, data).get_json()
    assert ins["success"] and len(ins["uploadId"]) == 32
    assert ins["reviewFiles"] == {"count": 1, "overlap": 1} and ins["depthFiles"]["count"] == 1
    assert ins["manifest"]["excluded"]["credentials.db"] and ins["running"] is False

    imp = client.post("/api/backup/import", json={"uploadId": ins["uploadId"], "mode": "merge"}).get_json()
    t = wait_task(client, imp["taskId"])
    assert t["status"] == "done", t
    assert t["result"]["credentialsNotice"] and os.path.isfile(t["result"]["backupPath"])
    assert settings_store.get("depth.watchlist") == ["rb2610"]                  # 冲突以导出包为准
    assert sorted(r["message"] for r in record_store.recent(10)) == ["R1", "R2"]  # 合并：两边都在


def test_import_replace_mode_over_http(client, tmp_path):
    seed(tmp_path)
    data, _ = export_and_download(client)
    record_store.add(2.0, "2026-12-02", "b", "u", {"symbol": "x", "status": "ok", "message": "R2"})
    ins = upload(client, data).get_json()
    imp = client.post("/api/backup/import", json={"uploadId": ins["uploadId"], "mode": "replace"}).get_json()
    assert wait_task(client, imp["taskId"])["status"] == "done"
    assert [r["message"] for r in record_store.recent(10)] == ["R1"]


def test_upload_is_consumed_by_one_import(client, tmp_path):
    seed(tmp_path)
    data, _ = export_and_download(client)
    ins = upload(client, data).get_json()
    first = client.post("/api/backup/import", json={"uploadId": ins["uploadId"], "mode": "merge"})
    wait_task(client, first.get_json()["taskId"])
    second = client.post("/api/backup/import", json={"uploadId": ins["uploadId"], "mode": "merge"})
    assert second.status_code == 404 and second.get_json()["expired"] is True


def test_staged_upload_file_is_deleted_after_import(client, tmp_path):
    seed(tmp_path)
    data, _ = export_and_download(client)
    ins = upload(client, data).get_json()
    staged = backup_routes._UPLOADS[ins["uploadId"]]["path"]
    assert os.path.isfile(staged)
    imp = client.post("/api/backup/import", json={"uploadId": ins["uploadId"], "mode": "merge"}).get_json()
    wait_task(client, imp["taskId"])
    assert not os.path.exists(staged)


def test_cancel_removes_staged_file(client, tmp_path):
    seed(tmp_path)
    data, _ = export_and_download(client)
    ins = upload(client, data).get_json()
    staged = backup_routes._UPLOADS[ins["uploadId"]]["path"]
    assert client.delete(f"/api/backup/upload?id={ins['uploadId']}").get_json()["success"]
    assert not os.path.exists(staged) and ins["uploadId"] not in backup_routes._UPLOADS
    assert client.delete("/api/backup/upload?id=garbage").get_json()["success"]   # 乱填也安全


def test_stale_staged_uploads_are_purged_on_next_inspect(client, tmp_path):
    seed(tmp_path)
    data, _ = export_and_download(client)
    ins = upload(client, data).get_json()
    staged = backup_routes._UPLOADS[ins["uploadId"]]["path"]
    backup_routes._UPLOADS[ins["uploadId"]]["at"] -= backup_routes.UPLOAD_KEEP_SECONDS + 1
    upload(client, data)
    assert ins["uploadId"] not in backup_routes._UPLOADS and not os.path.exists(staged)


@pytest.mark.parametrize("data,name,msg", [
    (b"not a zip", "x.zip", "不是有效的导出包"),
    (b"anything", "x.txt", "仅支持 .zip"),
])
def test_inspect_rejects_bad_files_and_leaves_no_temp_file(client, tmp_path, data, name, msg):
    r = upload(client, data, name)
    assert r.status_code == 400 and msg in r.get_json()["message"]
    assert not backup_routes._UPLOADS
    folder = bs._task_dir()
    assert not os.path.isdir(folder) or not [f for f in os.listdir(folder) if f.startswith("upload_")]


def test_inspect_requires_a_file(client):
    assert client.post("/api/backup/inspect", data={}, content_type="multipart/form-data").status_code == 400


def test_inspect_rejects_malicious_package(client, tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../evil.txt", "x")
        z.writestr("manifest.json", "{}")
    r = upload(client, buf.getvalue())
    assert r.status_code == 400 and "不认识的内容" in r.get_json()["message"]


@pytest.mark.parametrize("body", [None, {}, {"uploadId": "x", "mode": "merge"}, {"uploadId": "a" * 32},
                                  {"uploadId": "a" * 32, "mode": "wipe"}, {"uploadId": 5, "mode": "merge"},
                                  {"uploadId": "../../etc", "mode": "merge"}])
def test_import_rejects_bad_parameters(client, body):
    assert client.post("/api/backup/import", json=body).status_code == 400


def test_import_with_unknown_upload_id_is_404(client):
    r = client.post("/api/backup/import", json={"uploadId": "a" * 32, "mode": "merge"})
    assert r.status_code == 404 and r.get_json()["expired"] is True


def test_import_refused_while_copy_trading_runs_reports_error_in_task(client, tmp_path):
    seed(tmp_path)
    data, _ = export_and_download(client)
    ins = upload(client, data).get_json()
    assert ins["running"] is False
    copy_trading.engine.running = True
    imp = client.post("/api/backup/import", json={"uploadId": ins["uploadId"], "mode": "merge"}).get_json()
    t = wait_task(client, imp["taskId"])
    assert t["status"] == "error" and "跟单正在运行" in t["message"]


def test_inspect_reports_running_state(client, tmp_path):
    seed(tmp_path)
    data, _ = export_and_download(client)
    copy_trading.engine.running = True
    assert upload(client, data).get_json()["running"] is True


def test_stale_temp_cleanup_removes_only_old_files(tmp_path, monkeypatch):
    monkeypatch.setattr(bs.tempfile, "gettempdir", lambda: str(tmp_path / "sys_tmp"))
    folder = bs._task_dir()
    os.makedirs(folder)
    old, fresh = os.path.join(folder, "old.zip"), os.path.join(folder, "fresh.zip")
    for p in (old, fresh):
        open(p, "wb").write(b"x")
    past = time.time() - 48 * 3600
    os.utime(old, (past, past))
    bs.cleanup_stale_temp()
    assert not os.path.exists(old) and os.path.exists(fresh)
