"""龙虎榜（席位持仓排名）CSV 导入：解析 + 校验 + 入库。

CSV 列（表头必须齐全，列顺序不限，UTF-8 / GBK 都行）：
    交易日期      20200318 或 2020-03-18
    交易所        CZCE
    品种代码      MA.CZCE        （「品种.交易所」，取点号前的部分并大写 -> MA）
    合约代码      MA004.CZCE     （同上 -> MA004；品种级汇总行可为空）
                  郑商所的 3 位年月会按交易日期补成 4 位：MA004（2020-03-18）-> MA2004，MA707（2026-11-04）-> MA2707；
                  「是否汇总=1」行的占位代码 MA000（品种合计）存为空合约，界面显示为「品种级汇总」
    席位          东方汇金期货
    是否汇总      0 / 1
    数据粒度      合约级 / 品种级 ...（原样保存）
    多头持仓、多头变动、空头持仓、空头变动、净持仓    数字，可为空（空 = 未披露，存 NULL，和 0 区分开）

校验原则：整份文件要么全部入库，要么一行都不入（有任何一行不合法就整体拒绝并说明第几行什么问题），
避免「导了一半」的数据让用户误以为导完整了。
"""
import io
import math
import os
import re

import pandas as pd

from backend.core import lhb_seat_store

CSV_EXTS = (".csv",)
MAX_UPLOAD = 200 * 1024 * 1024      # 单个 CSV 上限：全市场多年的龙虎榜也远小于此

# 规范列名 -> 表头里允许的写法（规范化：去空白、小写）
REQUIRED = {
    "trade_date": ("交易日期", "交易日", "日期", "tradedate", "date"),
    "exchange": ("交易所", "exchange"),
    "product": ("品种代码", "品种", "product"),
    "contract": ("合约代码", "合约", "contract", "symbol"),
    "seat": ("席位", "会员", "席位名称", "seat", "member"),
    "is_total": ("是否汇总", "汇总", "istotal"),
    "granularity": ("数据粒度", "粒度", "granularity"),
    "long_position": ("多头持仓", "多头持仓量", "longposition"),
    "long_change": ("多头变动", "多头增减", "longchange"),
    "short_position": ("空头持仓", "空头持仓量", "shortposition"),
    "short_change": ("空头变动", "空头增减", "shortchange"),
    "net_position": ("净持仓", "netposition"),
}
LABELS = {
    "trade_date": "交易日期", "exchange": "交易所", "product": "品种代码", "contract": "合约代码", "seat": "席位",
    "is_total": "是否汇总", "granularity": "数据粒度", "long_position": "多头持仓", "long_change": "多头变动",
    "short_position": "空头持仓", "short_change": "空头变动", "net_position": "净持仓",
}
NUMERIC = ("long_position", "long_change", "short_position", "short_change", "net_position")
MAX_ERRORS_SHOWN = 5


class SeatParseError(Exception):
    """CSV 内容不合法，message 可直接给用户看。"""


def _norm(s):
    return re.sub(r"\s+", "", str(s)).lower()


def _read_csv(content):
    last = None
    for enc in ("utf-8-sig", "gbk"):
        try:
            return pd.read_csv(io.BytesIO(content), dtype=object, encoding=enc, keep_default_na=False)
        except UnicodeDecodeError as e:
            last = e
        except pd.errors.EmptyDataError:
            raise SeatParseError("文件是空的")
        except Exception as e:  # noqa: BLE001
            raise SeatParseError(f"无法读取 CSV：{e}")
    raise SeatParseError(f"无法识别文件编码（需要 UTF-8 或 GBK）：{last}")


def _map_columns(df):
    by_norm = {_norm(c): c for c in df.columns}
    mapping, missing = {}, []
    for key, aliases in REQUIRED.items():
        col = next((by_norm[_norm(a)] for a in aliases if _norm(a) in by_norm), None)
        if col is None:
            missing.append(LABELS[key])
        else:
            mapping[key] = col
    if missing:
        raise SeatParseError(f"缺少必需的列：{'、'.join(missing)}。请检查表头是否和模板一致")
    return mapping


def _code(v):
    """'MA004.CZCE' -> 'MA004'；'MA.CZCE' -> 'MA'；空 -> ''。"""
    return str(v).strip().split(".")[0].strip().upper()


def _full_contract(contract, exchange, day):
    """郑商所 3 位年月合约补成 4 位：MA707 + 2026-11-04 -> MA2707。其它交易所、已是 4 位、品种级空合约原样返回。

    郑商所合约代码是「年份个位 + 月份」，个位年份每十年循环一次，必须结合交易日期才能还原：
    取「交割月不早于交易日所在月」的最近一个十年（合约到期后不会再有龙虎榜数据）。例：
        MA004 @ 2020-03-18 -> MA2004        MA707 @ 2026-11-04 -> MA2707
        MA611 @ 2026-06-01 -> MA2611        MA001 @ 2020-12-31 -> MA3001（2020-01 已到期，只能是下一个十年）
    合约只挂牌约一年多，所以同一个 3 位代码在交易日期附近只会对应唯一的年份。
    月份不在 1~12（脏数据）时原样返回，不猜。
    """
    m = re.fullmatch(r"([A-Z]+)(\d)(\d{2})", contract)
    if exchange != "CZCE" or not m:
        return contract
    product, digit, month = m.group(1), int(m.group(2)), int(m.group(3))
    if not 1 <= month <= 12:
        return contract
    year, cur_month = int(day[:4]), int(day[5:7])
    full_year = year - year % 10 + digit
    if (full_year, month) < (year, cur_month):
        full_year += 10
    return f"{product}{full_year % 100:02d}{month:02d}"


def _normalize_contract(contract, product, exchange, is_total, day):
    """入库用的合约代码：品种级汇总行的占位代码归一为空串；郑商所 3 位年月补成 4 位。

    交易所数据里「是否汇总=1」的行，合约代码是「品种+000」（如 MA000），代表整个品种的合计，不是真合约；
    不归一的话它会在合约列表里冒充一个叫 MA000 的合约，并被多算进合约数。
    只在「是否汇总=1」且代码恰好是「品种+000」时才归一，真合约行（汇总=0）一律不动。"""
    if is_total == 1 and contract == f"{product}000":
        return ""
    return _full_contract(contract, exchange, day)


def _date(v):
    """20200318 / 2020-03-18 / 2020/3/18 / 20200318.0 -> '2020-03-18'；不合法返回 None。"""
    s = str(v).strip()
    if re.fullmatch(r"\d{8}(\.0+)?", s):
        s = s[:8]
        y, m, d = s[:4], s[4:6], s[6:8]
    else:
        parts = re.split(r"[-/.]", s.split(" ")[0])
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            return None
        y, m, d = parts[0], parts[1].zfill(2), parts[2].zfill(2)
    if len(y) != 4:
        return None
    try:
        pd.Timestamp(f"{y}-{m}-{d}")
    except ValueError:
        return None
    return f"{y}-{m}-{d}"


def _num(v):
    """数字或空：空串 -> (True, None)；合法数字 -> (True, float)；其它 -> (False, None)。"""
    s = str(v).strip().replace(",", "")
    if s == "" or s.lower() in ("nan", "none", "null", "-", "--"):
        return True, None
    try:
        v = float(s)
    except ValueError:
        return False, None
    if not math.isfinite(v):      # inf / -inf / 1e999 能被 float() 解析，但不是合法的持仓数字
        return False, None
    return True, v


def parse(content):
    """解析并校验整份 CSV，返回行 dict 列表（键同 lhb_seat_store.COLUMNS）。不合法抛 SeatParseError。"""
    df = _read_csv(content)
    cols = _map_columns(df)       # 先查表头：只有表头缺列时，提示缺哪些列比「没有数据」更有用
    if df.empty:
        raise SeatParseError("文件里没有数据行")
    rows, errors = [], []
    seen = {}
    for i, rec in enumerate(df[list(cols.values())].itertuples(index=False, name=None), start=2):   # 第 1 行是表头
        raw = dict(zip(cols.keys(), rec))
        problems = []
        day = _date(raw["trade_date"])
        if day is None:
            problems.append(f"交易日期「{raw['trade_date']}」无法识别")
        exchange = str(raw["exchange"]).strip().upper()
        product = _code(raw["product"])
        contract = _code(raw["contract"])
        seat = str(raw["seat"]).strip()
        gran = str(raw["granularity"]).strip()
        if not exchange:
            problems.append("交易所为空")
        if not product:
            problems.append("品种代码为空")
        if not seat:
            problems.append("席位为空")
        if not gran:
            problems.append("数据粒度为空")
        total_s = str(raw["is_total"]).strip().lower()
        if total_s in ("1", "1.0", "是", "true", "y", "yes"):
            is_total = 1
        elif total_s in ("0", "0.0", "否", "false", "n", "no", ""):
            is_total = 0
        else:
            is_total = None
            problems.append(f"是否汇总「{raw['is_total']}」只能是 0 或 1")
        nums = {}
        for k in NUMERIC:
            ok, val = _num(raw[k])
            if not ok:
                problems.append(f"{LABELS[k]}「{raw[k]}」不是数字")
            nums[k] = val
        if problems:
            errors.append(f"第 {i} 行：{'；'.join(problems)}")
            continue
        contract = _normalize_contract(contract, product, exchange, is_total, day)   # day 此时一定合法
        key = (day, exchange, contract, seat, is_total, gran, product)
        if key in seen:     # 同一主键出现两次：以后出现的为准，但在文件内重复通常是数据问题，记下来一并提示
            errors.append(f"第 {i} 行：与第 {seen[key]} 行重复（{day} {contract or product} {seat}，"
                          f"汇总={is_total}，粒度={gran}）")
            continue
        seen[key] = i
        rows.append({"trade_date": day, "exchange": exchange, "product": product, "contract": contract,
                     "seat": seat, "is_total": is_total, "granularity": gran, **nums})
    if errors:
        more = len(errors) - MAX_ERRORS_SHOWN
        shown = "\n".join(errors[:MAX_ERRORS_SHOWN])
        raise SeatParseError(f"文件有 {len(errors)} 处问题，未导入任何数据：\n{shown}" + (f"\n……另有 {more} 处" if more > 0 else ""))
    return rows


def peek(rows):
    """导入前给界面看的概况：品种 / 日期范围 / 行数。"""
    days = sorted({r["trade_date"] for r in rows})
    return {"rows": len(rows), "days": len(days), "start": days[0], "end": days[-1],
            "products": sorted({r["product"] for r in rows})}


def overlap(rows):
    """这份文件里「品种 x 合约 x 日期」库里已经有数据的部分：{品种: 重叠的合约x日期个数}，没有重叠返回 {}。

    和覆盖导入的删除范围一致：覆盖只会替换这些已有的合约 x 日期，不会动同一天其它合约的数据。"""
    wanted = {}
    for r in rows:
        wanted.setdefault(r["product"], set()).add((r["contract"], r["trade_date"]))
    out = {}
    for product, scopes in wanted.items():
        have = lhb_seat_store.existing_scopes(product, {d for _c, d in scopes})
        n = len(scopes & have)
        if n:
            out[product] = n
    return out


def clean_name(filename):
    return os.path.basename(str(filename or "").replace("\\", "/"))
