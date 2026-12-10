"""数据整体导出 / 导入（逻辑见 services/backup_service.py）。

导出：
  GET  /api/backup/estimate                       各类数据的数量和大小（导出前给界面展示，决定要不要带行情）
  POST /api/backup/export          {includeDepth, includeLhb, includeReview}  启动后台导出，返回 taskId（includeLhb / includeReview 默认 true）
  GET  /api/backup/task?id=                        任务进度（导出 / 导入共用）；不带 id 返回最近的任务
  GET  /api/backup/download?id=                    下载已完成的导出任务生成的 zip

导入（两步，第一步不改任何数据）：
  POST /api/backup/inspect         file            上传并预检：校验导出包，返回包里的内容和与本机的重叠情况；
                                                   包暂存在服务器临时目录，返回 uploadId
  POST /api/backup/import          {uploadId, mode} 用预检过的包正式导入（merge 合并 / replace 覆盖），后台执行，返回 taskId
  DELETE /api/backup/upload?id=                    用户在预检后取消：删掉暂存的包

导入记录（每次导入成功 / 失败都会记一条，持久化在本机，重启不丢）：
  GET    /api/backup/import-records                最近的导入记录，最新在前
  DELETE /api/backup/import-records  {ids} | {all: true}   删除指定记录 / 清空
"""
import os
import re
import threading
import time
from urllib.parse import quote

from flask import Blueprint, Response, jsonify, request

from backend.core import backup_record_store
from backend.errors import ApiError, bad_request, not_found
from backend.services import backup_service as bs

bp = Blueprint('backup', __name__)

MAX_BACKUP_UPLOAD = 70 * 1024 * 1024 * 1024        # 与 backup_service.MAX_TOTAL_BYTES 同量级：行情可能很大
UPLOAD_KEEP_SECONDS = 2 * 3600                       # 预检后暂存的包最多保留这么久，没人确认就清掉
_UPLOADS = {}                                        # uploadId -> {"path", "name", "at"}
_UPLOADS_LOCK = threading.Lock()
_ID_RE = re.compile(r'^[0-9a-f]{32}$')


def _forget_upload(upload_id):
    with _UPLOADS_LOCK:
        item = _UPLOADS.pop(upload_id, None)
    if item:
        try:
            os.remove(item["path"])
        except OSError:
            pass
    return item


def _purge_old_uploads():
    now = time.time()
    with _UPLOADS_LOCK:
        stale = [k for k, v in _UPLOADS.items() if now - v["at"] > UPLOAD_KEEP_SECONDS]
    for k in stale:
        _forget_upload(k)


@bp.route('/api/backup/estimate')
def backup_estimate():
    return jsonify({"success": True, **bs.estimate_export()})


@bp.route('/api/backup/export', methods=['POST'])
def backup_export():
    data = request.get_json(silent=True) or {}
    include_depth = data.get('includeDepth')
    if include_depth is not None and not isinstance(include_depth, bool):
        raise bad_request('参数错误：includeDepth 必须是布尔值')
    include_lhb = data.get('includeLhb')
    if include_lhb is not None and not isinstance(include_lhb, bool):
        raise bad_request('参数错误：includeLhb 必须是布尔值')
    include_review = data.get('includeReview')
    if include_review is not None and not isinstance(include_review, bool):
        raise bad_request('参数错误：includeReview 必须是布尔值')
    if bs.has_running_task():
        raise ApiError("已有一个导出 / 导入任务正在进行，请等它完成", 409, busy=True)
    # includeLhb / includeReview 不传时默认带上（兼容旧调用）
    task = bs.start_export_task(bool(include_depth),
                                True if include_lhb is None else include_lhb,
                                True if include_review is None else include_review)
    return jsonify({"success": True, "taskId": task["id"], "fileName": task["fileName"]})


@bp.route('/api/backup/task')
def backup_task():
    task_id = request.args.get('id')
    if task_id:
        task = bs.get_task(task_id)
        if task is None:
            raise not_found("任务不存在（后端可能已重启）", expired=True)
    else:
        with bs._TASKS_LOCK:
            tasks = list(bs._TASKS.values())
        running = [t for t in tasks if t["status"] == "running"]
        task = running[-1] if running else (tasks[-1] if tasks else None)
        if task is None:
            raise not_found("没有导出 / 导入任务", noTask=True)
    return jsonify({"success": True, "task": bs.public_task(task)})


@bp.route('/api/backup/download')
def backup_download():
    task = bs.get_task(request.args.get('id'))
    if task is None or task["kind"] != "export":
        raise not_found("导出任务不存在（后端可能已重启），请重新导出", expired=True)
    if task["status"] != "done":
        raise bad_request("导出还没有完成")
    path = task["path"]
    if not os.path.isfile(path):
        raise not_found("导出文件已被清理，请重新导出", expired=True)

    def stream():
        with open(path, 'rb') as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                yield chunk

    name = task["fileName"]
    return Response(stream(), mimetype='application/zip', headers={
        "Content-Disposition": f"attachment; filename=backup.zip; filename*=UTF-8''{quote(name)}",
        "Content-Length": str(os.path.getsize(path)),
    })


@bp.route('/api/backup/inspect', methods=['POST'])
def backup_inspect():
    f = request.files.get('file')
    if f is None or not f.filename:
        raise bad_request("请选择要导入的导出包")
    if not f.filename.lower().endswith('.zip'):
        raise bad_request("仅支持 .zip 导出包")
    _purge_old_uploads()
    path = bs.save_upload_to_temp(f)
    try:
        info = bs.describe_package(path)
    except bs.BackupError as e:
        try:
            os.remove(path)
        except OSError:
            pass
        raise bad_request(str(e))
    except BaseException:
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    upload_id = os.urandom(16).hex()
    with _UPLOADS_LOCK:
        _UPLOADS[upload_id] = {"path": path, "name": os.path.basename(f.filename.replace('\\', '/')), "at": time.time()}
    return jsonify({"success": True, "uploadId": upload_id, "fileName": _UPLOADS[upload_id]["name"], **info})


@bp.route('/api/backup/import', methods=['POST'])
def backup_import():
    data = request.get_json(silent=True) or {}
    upload_id = data.get('uploadId')
    mode = data.get('mode')
    if not isinstance(upload_id, str) or not _ID_RE.match(upload_id):
        raise bad_request('参数错误：缺少有效的 uploadId，请重新选择导出包')
    if mode not in bs.MODES:
        raise bad_request('参数错误：mode 必须是 merge（合并）或 replace（覆盖）')
    if bs.has_running_task():
        raise ApiError("已有一个导出 / 导入任务正在进行，请等它完成", 409, busy=True)
    with _UPLOADS_LOCK:
        item = _UPLOADS.pop(upload_id, None)       # 取走：一个预检只能导入一次，临时文件由任务线程负责删除
    if item is None or not os.path.isfile(item["path"]):
        raise not_found("导出包已过期，请重新选择", expired=True)
    task = bs.start_import_task(item["path"], mode, item["name"])
    return jsonify({"success": True, "taskId": task["id"]})


@bp.route('/api/backup/import-records')
def backup_import_records():
    return jsonify({"success": True, "records": backup_record_store.recent()})


@bp.route('/api/backup/import-records', methods=['DELETE'])
def backup_delete_import_records():
    data = request.get_json(silent=True) or {}
    if data.get('all') is True:
        return jsonify({"success": True, "deleted": backup_record_store.clear()})
    ids = data.get('ids')
    if not isinstance(ids, list) or not ids or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise bad_request('参数错误：ids 必须是记录 id 组成的非空数组（或传 all: true 清空）')
    return jsonify({"success": True, "deleted": backup_record_store.delete(ids)})


@bp.route('/api/backup/upload', methods=['DELETE'])
def backup_cancel_upload():
    upload_id = request.args.get('id', '')
    if _ID_RE.match(upload_id):
        _forget_upload(upload_id)
    return jsonify({"success": True})
