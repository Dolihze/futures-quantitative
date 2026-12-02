"""各品种交易时段：深度行情 / 策略回测 / 交易复盘的 K 线按它渲染（日盘 / 夜盘、夜盘收盘时间各品种不同）。"""
from flask import Blueprint, jsonify, request

from backend.core import trading_sessions as ts
from backend.errors import bad_request

bp = Blueprint('sessions', __name__)


@bp.route('/api/sessions')
def sessions_of_symbol():
    """某个合约 / 品种的交易时段。参数：symbol（fu2611 / SHFE.fu2611 / au / ag2612.SHFE 均可）。

    品种没有收录时返回默认模板且 known=false，前端据此提示「按默认时段显示」。
    """
    symbol = (request.args.get('symbol') or '').strip()
    if not symbol or not ts.product_code(symbol):
        raise bad_request('缺少合约或品种代码')
    return jsonify({'success': True, **ts.describe(symbol)})


@bp.route('/api/sessions/all')
def sessions_all():
    """全部品种的交易时段摘要（含数据来源 / 核对日期）。"""
    return jsonify({'success': True, **ts.all_products()})
