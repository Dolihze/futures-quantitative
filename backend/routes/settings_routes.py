"""用户设置：自选合约、交易确认 / 止损保护设置（存数据库，见 core/settings_store.py）。

GET  /api/settings/<key>   -> {success, exists, value}；从未保存过 exists=false、value=null，
                              前端据此决定要不要把旧版 localStorage 里的值迁移上来（迁移只做一次）。
PUT  /api/settings/<key>   -> body {value}；写入前校验形状，不合法返回 400，不落库。

只开放 settings_store.API_KEYS 里登记的键：这个接口不是任意写入口。
"""
from flask import Blueprint, jsonify, request

from backend.core import settings_store
from backend.errors import ApiError, bad_request, not_found

bp = Blueprint('settings', __name__)

MAX_WATCHLIST = 2000          # 自选合约上限（远大于实际使用量，只防异常数据）
MAX_SYMBOL_LEN = 64
MAX_BACKTEST_FAVORITES = 10   # 策略回测最多收藏（置顶）的策略数；前端同值，改这里要同步改 Backtest/index.vue
GUARD_MAX_TICKS = 100000      # 与前端 Trading 页的上限一致
CONFIRM_KEYS = ('order', 'cancel', 'reverse')


def _clean_watchlist(value):
    if not isinstance(value, list):
        raise bad_request('参数错误：自选合约必须是列表')
    out, seen = [], set()
    for s in value:
        if not isinstance(s, str):
            raise bad_request('参数错误：自选合约里只能是合约代码字符串')
        s = s.strip().upper()              # 行情库里合约代码统一全大写（见 depth_market.normalize_symbol）
        if not s or len(s) > MAX_SYMBOL_LEN:
            raise bad_request('参数错误：合约代码为空或过长')
        if s not in seen:                  # 去重（含仅大小写不同的），保留先后顺序（界面按加入先后展示）
            seen.add(s)
            out.append(s)
    if len(out) > MAX_WATCHLIST:
        raise bad_request(f'参数错误：自选合约不能超过 {MAX_WATCHLIST} 个')
    return out


def _ticks(v, name):
    # bool 是 int 的子类：True 不能当 1 跳
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= GUARD_MAX_TICKS:
        raise bad_request(f'参数错误：{name} 必须是 0 ~ {GUARD_MAX_TICKS} 的整数')
    return v


def _clean_trading_settings(value):
    """交易设置：{confirm: {order, cancel, reverse: bool}, guard: {enabled: bool, stopLossTicks, takeProfitTicks}, version}。
    这是风控相关设置（下单确认开关、自动止损止盈），所以严格校验类型，不接受缺项 / 错类型。"""
    if not isinstance(value, dict):
        raise bad_request('参数错误：交易设置必须是对象')
    confirm, guard = value.get('confirm'), value.get('guard')
    if not isinstance(confirm, dict) or not isinstance(guard, dict):
        raise bad_request('参数错误：交易设置缺少 confirm / guard')
    out_confirm = {}
    for k in CONFIRM_KEYS:
        if not isinstance(confirm.get(k), bool):
            raise bad_request(f'参数错误：confirm.{k} 必须是布尔值')
        out_confirm[k] = confirm[k]
    if not isinstance(guard.get('enabled'), bool):
        raise bad_request('参数错误：guard.enabled 必须是布尔值')
    version = value.get('version', 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise bad_request('参数错误：version 必须是正整数')
    return {
        'confirm': out_confirm,
        'guard': {'enabled': guard['enabled'],
                  'stopLossTicks': _ticks(guard.get('stopLossTicks'), 'guard.stopLossTicks'),
                  'takeProfitTicks': _ticks(guard.get('takeProfitTicks'), 'guard.takeProfitTicks')},
        'version': version,
    }


def _clean_backtest_favorites(value):
    """策略回测收藏：策略 id 字符串列表，去重并保留先后顺序，最多 MAX_BACKTEST_FAVORITES 个。
    不校验策略是否仍存在：策略被下线后留在列表里无害（前端只展示存在的），重新上线后收藏自动恢复。"""
    if not isinstance(value, list):
        raise bad_request('参数错误：收藏的策略必须是列表')
    out, seen = [], set()
    for s in value:
        if not isinstance(s, str):
            raise bad_request('参数错误：收藏的策略里只能是策略 id 字符串')
        s = s.strip()
        if not s or len(s) > MAX_SYMBOL_LEN:
            raise bad_request('参数错误：策略 id 为空或过长')
        if s not in seen:
            seen.add(s)
            out.append(s)
    if len(out) > MAX_BACKTEST_FAVORITES:
        raise bad_request(f'参数错误：最多收藏 {MAX_BACKTEST_FAVORITES} 个策略')
    return out


CLEANERS = {
    settings_store.KEY_DEPTH_WATCHLIST: _clean_watchlist,
    settings_store.KEY_TRADING_SETTINGS: _clean_trading_settings,
    settings_store.KEY_BACKTEST_FAVORITES: _clean_backtest_favorites,
}


def _check_key(key):
    if key not in settings_store.API_KEYS:
        raise not_found(f'不支持的设置项：{key}')


@bp.route('/api/settings/<key>', methods=['GET'])
def get_setting(key):
    _check_key(key)
    if not settings_store.has(key):
        return jsonify({"success": True, "exists": False, "value": None})
    return jsonify({"success": True, "exists": True, "value": settings_store.get(key)})


@bp.route('/api/settings/<key>', methods=['PUT'])
def put_setting(key):
    _check_key(key)
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or 'value' not in body:
        raise bad_request('参数错误：缺少 value')
    value = CLEANERS[key](body['value'])
    if not settings_store.set(key, value):
        raise ApiError('保存设置失败，请检查数据目录的磁盘空间和权限', 500)
    return jsonify({"success": True, "exists": True, "value": value})
