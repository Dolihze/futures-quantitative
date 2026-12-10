"""账号：期货公司列表、登录 / 退出、记住账号凭据、资金快照。"""
import json
import time
from urllib.parse import quote

from flask import Blueprint, Response, jsonify, request, session

from backend import config
from backend.core import app_log, copy_trading, credential_store, ctp_service

bp = Blueprint('account', __name__)

# 期货公司列表。由 init() 在应用创建时加载，导入本模块本身没有副作用。
_broker_groups = {}


def load_broker_groups():
    path = config.find_data_file('data', 'brokers.json')
    print(f"[Backend] 数据文件路径: {path}")
    try:
        with open(path, 'r', encoding='utf-8') as f:
            groups = json.load(f)
        print(f"[Backend] 成功加载 {len(groups)} 个期货公司组")
        return groups
    except FileNotFoundError:
        print(f"[Backend] 警告：数据文件未找到: {path}")
    except Exception as e:
        print(f"[Backend] 警告：加载数据文件失败: {e}")
    return {}


def init():
    """加载期货公司列表和 CTP 接入参数。由 create_app() 调用。"""
    global _broker_groups
    _broker_groups = load_broker_groups()
    # CTP 接入参数：data/ctp_brokers.json（入库，仅含公开的 SimNow）
    # + data/ctp_brokers.local.json（不入库，放真实期货公司参数，同名覆盖）
    ctp_service.load_configs([
        config.find_data_file('data', 'ctp_brokers.json'),
        config.find_data_file('data', 'ctp_brokers.local.json'),
    ])


@bp.route('/api/brokers')
def get_brokers():
    """提供期货公司列表数据"""
    return jsonify(_broker_groups)


@bp.route('/api/login', methods=['POST'])
def login():
    """期货账号登录：通过 CTP 完成终端认证 + 登录，成功后保存会话"""
    data = request.get_json(silent=True) or {}
    username = str(data.get('username', '')).strip()
    password = str(data.get('password', '')).strip()
    broker = str(data.get('broker', '')).strip()

    if not broker:
        return jsonify({"success": False, "message": "请选择期货公司"}), 400
    if not username or not password:
        return jsonify({"success": False, "message": "请输入账号和密码"}), 400

    # 密码只传给 CTP 接口，不写入 session / 日志
    result = ctp_service.login(broker, username, password)
    if not result.get("success"):
        session.clear()
        print(f"[Account] 登录失败 broker={broker} user={username}: {result.get('message', '登录失败')}")
        return jsonify({"success": False, "message": result.get("message", "登录失败")})

    print(f"[Account] 登录成功 broker={broker} user={username}")
    warning = result.get("warning", "")
    if warning:
        print(f"[Account] 登录成功但终端信息采集不完整 broker={broker} user={username}")
    session['logged_in'] = True
    session['username'] = username
    session['broker'] = broker

    # 「记住账号」：只在登录成功后才保存（避免存下输错的密码）。
    # 取消勾选只删除「这个期货公司下的这个账号」的记录，不影响其它已保存的账号
    password_saved = False
    if data.get('remember'):
        password_saved = credential_store.save(broker, username, password)
    else:
        credential_store.remove(broker, username)

    resp = {"success": True, "message": result.get("message", "登录成功"), "data": result.get("data"),
            "password_saved": password_saved}
    if warning:
        resp["warning"] = warning
    return jsonify(resp)


@bp.route('/api/credentials', methods=['GET'])
def get_credentials():
    """读取「记住账号」保存的凭据，用于登录页预填。

    saved / broker / username / password：最近一次登录的账号（兼容旧字段）；
    accounts：全部已保存账号（最近登录的在前，含各自的期货公司和密码），登录页据此按期货公司筛选。
    没有记录返回 saved=false。"""
    accounts = credential_store.load_all()
    if not accounts:
        return jsonify({"saved": False, "accounts": []})
    return jsonify({"saved": True, **accounts[0], "accounts": accounts})


@bp.route('/api/credentials', methods=['DELETE'])
def delete_credentials():
    """删除已保存的账号。带 {broker, username} 只删这一个；不带则清除全部"""
    data = request.get_json(silent=True) or {}
    broker = str(data.get('broker', '')).strip()
    username = str(data.get('username', '')).strip()
    if broker and username:
        credential_store.remove(broker, username)
    else:
        credential_store.clear()
    return jsonify({"success": True})


@bp.route('/api/account')
def get_account():
    """当前登录账号的资金、持仓快照（来自 CTP 会话）"""
    snap = ctp_service.snapshot()
    if snap is None:
        return jsonify({"success": False, "connected": False, "message": "未连接期货账户或连接已断开"})
    return jsonify({"success": True, "connected": True, "data": snap})


@bp.route('/api/logout', methods=['POST'])
def logout():
    """退出登录：先停止跟单，再关闭 CTP 会话（含被监控账号）"""
    print(f"[Account] 退出登录 user={session.get('username', '')}")
    copy_trading.engine.stop("退出登录")
    ctp_service.monitor_logout()
    ctp_service.logout()
    session.clear()
    return jsonify({"success": True})


@bp.route('/api/logs/dates')
def logs_dates():
    """应用日志有哪些日期可导出（最新在前），供「导出日志」弹框选择。不要求已登录（登录页也能导出）。

    data.dates: [{date: 'YYYY-MM-DD', size: 字节数}]；data.crash: 是否有原生崩溃日志（导出时始终附带）。"""
    return jsonify({"success": True, "data": {"dates": app_log.list_dates(), "crash": app_log.has_crash_log()}})


@bp.route('/api/logs/export')
def logs_export():
    """导出应用日志（后端日志 + 原生崩溃日志）为 zip。

    ?start=YYYY-MM-DD&end=YYYY-MM-DD 导出日期范围（含两端，可只传一端）；
    ?dates=YYYY-MM-DD,YYYY-MM-DD 导出离散的几天（日期很多时用 start / end，避免地址过长）；
    都不传导出保留期内的全部日期。
    登录页也要能导出（登录失败时最需要日志），所以不要求已登录。日志里不含密码（见 app_log）。"""
    dates = app_log.parse_dates(request.args.get('dates'))
    date_range = app_log.parse_range(request.args.get('start'), request.args.get('end'))
    data = app_log.export_zip(dates, date_range)
    if data is None:
        return jsonify({"success": False, "message": "暂无日志文件"}), 404
    filename = f"应用日志_{time.strftime('%Y%m%d_%H%M%S')}.zip"
    # filename* 用 RFC 5987 编码，中文文件名在各浏览器 / WebView 里都不会乱码
    return Response(data, mimetype='application/zip', headers={
        "Content-Disposition": f"attachment; filename=app_logs.zip; filename*=UTF-8''{quote(filename)}",
    })


@bp.route('/api/quant-login', methods=['POST'])
def quant_login():
    """交易页「连接量化账号」：复用登录页建立的 CTP 会话，返回真实资金、持仓。

    不再使用写死的账号；没有真实会话（例如用调试模式进入）时返回失败。
    """
    snap = ctp_service.snapshot()
    if snap is None:
        return jsonify({
            "success": False,
            "message": "未登录期货账户或连接已断开，请退出后用期货账号重新登录（调试模式无真实账户）"
        })
    return jsonify({"success": True, "message": "连接成功", "data": snap})
