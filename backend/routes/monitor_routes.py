"""量化监控：登录被监控账号（只读会话）+ 跟单引擎。"""
import io
import time
from urllib.parse import quote

from flask import Blueprint, Response, jsonify, request
from openpyxl import Workbook
from openpyxl.styles import Font

from backend.core import app_log, copy_trading, credential_store, ctp_service, log_store, notifier, record_store

bp = Blueprint('monitor', __name__)

XLSX_MIMETYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
LOG_LEVEL_TEXT = {"info": "信息", "warn": "警告", "error": "错误"}

MONITOR_CRED_SLOT = "monitor"   # 被监控账号的凭据槽位（见 credential_store）


def _monitor_label(broker, username):
    """日志里显示监控账号：期货公司/账号（同名账号在不同期货公司下也能分清）。"""
    return f"{broker}/{username}" if broker else str(username)


@bp.route('/api/monitor/login', methods=['POST'])
def monitor_login():
    """登录被监控账号（只读，不会用它下单）：{broker, username, password}"""
    data = request.get_json(silent=True) or {}
    broker = str(data.get('broker', '')).strip()
    username = str(data.get('username', '')).strip()
    password = str(data.get('password', '')).strip()
    if not broker:
        return jsonify({"success": False, "message": "请选择期货公司"}), 400
    if not username or not password:
        return jsonify({"success": False, "message": "请输入被监控账号和密码"}), 400
    if copy_trading.engine.running:
        return jsonify({"success": False, "message": "跟单运行中，请先停止跟单再更换被监控账号"})
    result = ctp_service.monitor_login(broker, username, password,
                                       copy_trading.engine.on_source_trade)
    # 归属约定：监控账号的连接 / 断开日志属于「当前登录的交易账号」（engine.log 按交易账号入库），
    # 因为监控账号只是交易账号的跟单对象；文案里带上期货公司，同名账号才分得清
    label = _monitor_label(broker, username)
    if result.get("success"):
        copy_trading.engine.log(f"监控账号 {label} 已连接")
        # 「记住账号密码」：只在登录成功后才保存（避免存下输错的密码）。
        # 取消勾选只删除「这个期货公司下的这个账号」的记录，不影响其它已保存的账号（与登录页一致）。
        # 存在独立槽位，不影响登录页记住的交易账号
        password_saved = False
        if data.get('remember'):
            password_saved = credential_store.save(broker, username, password, slot=MONITOR_CRED_SLOT)
        else:
            credential_store.remove(broker, username, slot=MONITOR_CRED_SLOT)
        result = {**result, "password_saved": password_saved}
    else:
        copy_trading.engine.log(f"监控账号 {label} 连接失败：{result.get('message') or '未知原因'}", "warn")
    return jsonify(result)


@bp.route('/api/monitor/credentials', methods=['GET'])
def monitor_credentials():
    """读取量化监控「记住账号密码」保存的被监控账号，用于表单预填。

    与登录页的 /api/credentials 同构：saved / broker / username / password 是最近一次登录的账号，
    accounts 是全部已保存账号（最近登录的在前，含各自的期货公司和密码），页面据此按期货公司筛选。
    没有记录返回 saved=false。"""
    accounts = credential_store.load_all(slot=MONITOR_CRED_SLOT)
    if not accounts:
        return jsonify({"saved": False, "accounts": []})
    return jsonify({"saved": True, **accounts[0], "accounts": accounts})


@bp.route('/api/monitor/credentials', methods=['DELETE'])
def monitor_credentials_delete():
    """删除已保存的被监控账号。带 {broker, username} 只删这一个；不带则清除全部"""
    data = request.get_json(silent=True) or {}
    broker = str(data.get('broker', '')).strip()
    username = str(data.get('username', '')).strip()
    if broker and username:
        credential_store.remove(broker, username, slot=MONITOR_CRED_SLOT)
    else:
        credential_store.clear(slot=MONITOR_CRED_SLOT)
    return jsonify({"success": True})


@bp.route('/api/monitor/logout', methods=['POST'])
def monitor_logout():
    """断开被监控账号（同时停止跟单）"""
    user = ctp_service.monitor_user()
    copy_trading.engine.stop("断开被监控账号")
    ctp_service.monitor_logout()
    if user:
        copy_trading.engine.log(f"监控账号 {_monitor_label(*user)} 已断开")
    return jsonify({"success": True})


@bp.route('/api/monitor/account')
def monitor_account():
    """被监控账号的权益与持仓"""
    snap = ctp_service.monitor_snapshot()
    if snap is None:
        return jsonify({"success": False, "message": "被监控账号未连接"})
    return jsonify({"success": True, "data": snap})


@bp.route('/api/monitor/status')
def monitor_status():
    """跟单引擎状态（含配置、连接状态、权益）"""
    return jsonify({"success": True, "data": copy_trading.engine.status()})


@bp.route('/api/monitor/records')
def monitor_records():
    """跟单记录与运行日志"""
    return jsonify({"success": True, "data": {
        "records": copy_trading.engine.get_records(),
        "logs": copy_trading.engine.get_logs(),
    }})


@bp.route('/api/monitor/records/history')
def monitor_records_history():
    """历史跟单记录（来自数据库，永久保留），分页 + 筛选：
    page / pageSize（默认 1 / 20，最大 500）、start / end（YYYY-MM-DD，含两端）、status、keyword（合约 / 说明）。"""
    def to_int(name, default):
        try:
            return int(request.args.get(name, default))
        except (TypeError, ValueError):
            return default

    # 只查当前交易账号的记录；没登录交易账号时什么都不返回（与页面上的跟单记录口径一致）
    acc = copy_trading.engine._account()
    if not copy_trading.engine._logged_in(acc):
        return jsonify({"success": True, "data": {"total": 0, "records": []}})
    data = record_store.query(
        page=to_int('page', 1), page_size=to_int('pageSize', 20),
        start=request.args.get('start') or None, end=request.args.get('end') or None,
        status=request.args.get('status') or None, keyword=(request.args.get('keyword') or '').strip() or None,
        broker=acc[0], username=acc[1])
    return jsonify({"success": True, "data": data})


@bp.route('/api/monitor/records/purge', methods=['POST'])
def monitor_records_purge():
    """手动清理历史跟单记录：{before: 'YYYY-MM-DD'} 删除该日期之前（不含当天）的全部记录。
    同时同步内存里展示的记录，避免界面上还显示着已经删掉的。"""
    data = request.get_json(silent=True) or {}
    before = str(data.get('before', '')).strip()
    try:
        time.strptime(before, "%Y-%m-%d")
    except ValueError:
        return jsonify({"success": False, "message": "请提供有效的日期（YYYY-MM-DD）"}), 400
    acc = copy_trading.engine._account()
    if not copy_trading.engine._logged_in(acc):
        return jsonify({"success": True, "data": {"deleted": 0}})
    deleted = record_store.purge_before(before, acc[0], acc[1])    # 只清当前账号的，不动别的账号
    copy_trading.engine.drop_records_before(before)
    return jsonify({"success": True, "data": {"deleted": deleted}})


def build_logs_xlsx(logs):
    """把运行日志写成 Excel 字节流。引擎里的日志是「最新在前」，导出按时间正序（旧 -> 新），方便从头往下读。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "运行日志"
    ws.append(["时间", "级别", "内容"])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for entry in reversed(logs):
        level = str(entry.get("level", ""))
        # 数据库里的日志带时间戳：导出完整「年-月-日 时:分:秒」，历史日志才分得清是哪天的
        ts = entry.get("ts")
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else str(entry.get("time", ""))
        ws.append([when, LOG_LEVEL_TEXT.get(level, level), str(entry.get("msg", ""))])
    ws.column_dimensions["A"].width = 20
    ws.column_dimensions["B"].width = 8
    ws.column_dimensions["C"].width = 100
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@bp.route('/api/monitor/logs/dates')
def monitor_logs_dates():
    """当前交易账号的运行日志有哪些日期可导出（最新在前），供「导出」弹框选择。
    data.dates: [{date: 'YYYY-MM-DD', count: 条数}]；没登录交易账号时为空。"""
    acc = copy_trading.engine._account()
    dates = log_store.dates_with_logs(acc[0], acc[1]) if copy_trading.engine._logged_in(acc) else []
    return jsonify({"success": True, "data": {"dates": dates}})


@bp.route('/api/monitor/logs/export')
def monitor_logs_export():
    """导出运行日志为 Excel（.xlsx），时间正序。

    ?start=YYYY-MM-DD&end=YYYY-MM-DD 导出日期范围（含两端，可只传一端）；
    ?dates=YYYY-MM-DD,YYYY-MM-DD 导出离散的几天；都不传导出保留期内的全部日期。"""
    dates = app_log.parse_dates(request.args.get('dates'))
    date_range = app_log.parse_range(request.args.get('start'), request.args.get('end'))
    # 导出数据库里保留期内的历史日志（不只是界面显示的最近 300 条）
    acc = copy_trading.engine._account()
    history = (log_store.all_logs(acc[0], acc[1], dates, date_range)
               if copy_trading.engine._logged_in(acc) else [])
    if dates is not None or date_range is not None:
        # 选了日期就严格按所选导出，不退回内存日志（否则会混进没选的日期）
        logs = list(reversed(history))
    else:
        # build_logs_xlsx 接收「最新在前」的列表；数据库读不出来（异常 / 空）时退回内存里的日志
        logs = list(reversed(history)) if history else copy_trading.engine.get_logs()
    data = build_logs_xlsx(logs)
    filename = f"运行日志_{time.strftime('%Y%m%d_%H%M%S')}.xlsx"
    # filename* 用 RFC 5987 编码，中文文件名在各浏览器 / WebView 里都不会乱码
    return Response(data, mimetype=XLSX_MIMETYPE, headers={
        "Content-Disposition": f"attachment; filename=monitor_logs.xlsx; filename*=UTF-8''{quote(filename)}",
    })


@bp.route('/api/monitor/start', methods=['POST'])
def monitor_start():
    """启动跟单：{config: {...}}。必须由前端二次确认后调用"""
    data = request.get_json(silent=True) or {}
    return jsonify(copy_trading.engine.start(data.get('config')))


@bp.route('/api/monitor/stop', methods=['POST'])
def monitor_stop():
    """停止跟单：不再处理新的对方成交。"""
    return jsonify(copy_trading.engine.stop())


@bp.route('/api/monitor/config', methods=['POST'])
def monitor_config():
    """运行中更新跟单配置（仅对之后的信号生效）"""
    data = request.get_json(silent=True) or {}
    return jsonify(copy_trading.engine.update_config(data.get('config')))


@bp.route('/api/monitor/config/save', methods=['POST'])
def monitor_config_save():
    """只保存跟单配置到本地（不启动跟单），下次打开软件时恢复"""
    data = request.get_json(silent=True) or {}
    return jsonify(copy_trading.engine.save_draft_config(data.get('config')))


@bp.route('/api/monitor/resume', methods=['POST'])
def monitor_resume():
    """人工解除断连造成的自动暂停"""
    return jsonify(copy_trading.engine.resume())


@bp.route('/api/monitor/shutdown-notice', methods=['POST'])
def monitor_shutdown_notice():
    """桌面壳即将关闭后端前调用：跟单运行中就同步发一条「已退出」短信，发完才返回。

    Tauri 退出时是强杀后端进程（Windows 上 Python 捕获不到），所以由壳在杀进程前显式通知一次。
    只允许本机回环地址调用，避免被网页脚本随意触发。"""
    if request.remote_addr not in ('127.0.0.1', '::1'):
        return jsonify({"success": False, "message": "forbidden"}), 403
    notifier.notify_exit("桌面程序被关闭", copy_trading.engine.running)
    return jsonify({"success": True})


@bp.route('/api/monitor/notify', methods=['GET'])
def monitor_notify_get():
    """异常提醒（短信 + 外部心跳）配置。AccessKey Secret 不回传，只返回 secret_set 表示是否已设置。"""
    return jsonify({"success": True, "data": notifier.public_config()})


@bp.route('/api/monitor/notify', methods=['POST'])
def monitor_notify_save():
    """保存提醒配置：{config: {...}, secret?: str}。secret 不传 = 不改；传空串 = 清除。
    跟单运行中也可以改（只影响之后的提醒）；心跳相关改动在下次启动跟单时生效。"""
    data = request.get_json(silent=True) or {}
    secret = data.get('secret')
    if secret is not None and not isinstance(secret, str):
        return jsonify({"success": False, "message": "密钥格式不正确"}), 400
    ok, err = notifier.save_config(data.get('config'), None if secret is None else secret.strip())
    if not ok:
        return jsonify({"success": False, "message": err}), 400
    return jsonify({"success": True, "data": notifier.public_config()})


@bp.route('/api/monitor/notify/test', methods=['POST'])
def monitor_notify_test():
    """发一条测试短信（同步，把云厂商返回的真实失败原因带回界面），并测一次心跳地址。"""
    ok, msg = notifier.send_test()
    cfg = notifier.load_config()
    hb = None
    if cfg["heartbeat_url"]:
        hb = notifier.heartbeat_ping(force=True)
    return jsonify({"success": ok, "message": msg, "heartbeat": hb})
