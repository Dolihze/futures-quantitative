"""龙虎榜（席位持仓排名）：导入历史 CSV、按品种查看台账、删除。数据存在 lhb_seat.db（见 core/lhb_seat_store.py）。"""
from flask import Blueprint, jsonify, request

from backend.core import lhb_seat_store as store
from backend.errors import ApiError, bad_request, not_found
from backend.services import lhb_seat_service as svc

bp = Blueprint('lhb_seat', __name__)


@bp.route('/api/lhb-seat/upload', methods=['POST'])
def lhb_seat_upload():
    """上传龙虎榜 CSV：整份校验通过才入库。

    同名文件已导入过、或这份文件里的「品种 x 合约 x 交易日」库里已有数据时，未带 overwrite=1 返回 409 + exists:true，
    由前端确认后带 overwrite=1 重传（覆盖：只替换这份文件里出现的合约 x 交易日的旧数据，同一天其它合约的数据不动）。
    """
    f = request.files.get('file')
    if f is None or not f.filename:
        raise bad_request("请选择要上传的文件")
    if not f.filename.lower().endswith(svc.CSV_EXTS):
        raise bad_request("仅支持 .csv 文件")
    name = svc.clean_name(f.filename)
    try:
        rows = svc.parse(f.read())
    except svc.SeatParseError as e:
        raise bad_request(str(e))
    info = svc.peek(rows)

    overwrite = request.form.get('overwrite') == '1'
    if not overwrite:
        prev = store.file_imported(name)
        hit = svc.overlap(rows)
        if prev or hit:
            if prev:
                why = f"「{name}」已导入过（{prev['rows']:,} 行，{prev['start']} ~ {prev['end']}）"
            else:
                n = sum(hit.values())
                why = (f"库里已有这份文件里 {n} 组「合约 x 交易日」的数据（{'、'.join(sorted(hit))}），"
                       f"覆盖会替换这些数据（同一天其它合约的数据不受影响）")
            raise ApiError(f"{why}，是否覆盖？", 409, exists=True, name=name)

    try:
        result = store.import_rows(name, rows, replace=overwrite)
    except store.SeatStoreError as e:
        raise bad_request(str(e))
    return jsonify({"success": True, "name": name, "overwritten": overwrite, **result})


@bp.route('/api/lhb-seat/summary')
def lhb_seat_summary():
    """台账：按品种汇总 + 导入过的文件 + 总行数 / 占用空间。"""
    products = store.summary()
    return jsonify({
        "success": True,
        "products": products,
        "files": store.files(),
        "totalRows": sum(p["rows"] for p in products),
        "size": store.db_size(),
    })


@bp.route('/api/lhb-seat/contracts')
def lhb_seat_contracts():
    """某品种名下的合约明细（展开品种行时调用）。参数：product（必填）、exchange（可选）。"""
    product = (request.args.get('product') or '').strip().upper()
    if not product:
        raise bad_request("缺少 product 参数")
    contracts = store.contracts_of(product, (request.args.get('exchange') or '').strip().upper() or None)
    return jsonify({"success": True, "product": product, "contracts": contracts})


@bp.route('/api/lhb-seat/ranking')
def lhb_seat_ranking():
    """深度行情「龙虎榜」：某个交易日的席位持仓排名。参数：date（YYYY-MM-DD，缺省 = 最新交易日）、product（可选，缺省 = 全部品种）。

    返回 dates（有数据的全部交易日，新到旧，供日期选择器禁用无数据日期）、products（有数据的品种）、
    date（实际查询的日期）、rows（该日明细）。选了品种但缺省日期时，取该品种最新有数据的交易日。"""
    date = (request.args.get('date') or '').strip()
    product = (request.args.get('product') or '').strip().upper()
    opts = store.ranking_options()
    if not date:
        if product:
            date = max((p["end"] for p in opts["products"] if p["product"] == product), default="")
        else:
            date = opts["dates"][0] if opts["dates"] else ""
    rows = store.ranking(date, product or None) if date else []
    return jsonify({"success": True, "date": date, "product": product, "rows": rows,
                    "dates": opts["dates"], "products": opts["products"]})


@bp.route('/api/lhb-seat/products', methods=['DELETE'])
def lhb_seat_product_delete():
    """删除一个品种的全部龙虎榜数据。"""
    body = request.get_json(silent=True) or {}
    product = str(body.get('product') or '').strip().upper()
    if not product:
        raise bad_request("缺少 product 参数")
    exchange = str(body.get('exchange') or '').strip().upper() or None
    try:
        n = store.remove_product(product, exchange)
    except store.SeatStoreError as e:
        raise bad_request(str(e))
    if n == 0:
        raise not_found(f"品种「{product}」没有龙虎榜数据，可能已被删除", fileMissing=True)
    return jsonify({"success": True, "product": product, "deleted": n})


@bp.route('/api/lhb-seat/files', methods=['DELETE'])
def lhb_seat_file_delete():
    """删除一条导入记录（只删登记，不删数据）：之后同名文件可再次导入而不被提示已导入过。"""
    name = svc.clean_name((request.get_json(silent=True) or {}).get('name', ''))
    if not name:
        raise bad_request("名称不合法")
    try:
        ok = store.remove_file(name)
    except store.SeatStoreError as e:
        raise bad_request(str(e))
    if not ok:
        raise not_found(f"导入记录「{name}」不存在，可能已被删除", fileMissing=True)
    return jsonify({"success": True, "name": name})
