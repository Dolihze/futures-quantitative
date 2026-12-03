"""东方财富期货龙虎榜：取指定合约的各会员净持仓及净持仓变化。

数据源：东方财富数据中心 RPT_FUTU_DAILYPOSITION（即 data.eastmoney.com/futures/dl 的数据）。

用法：
    python scripts/em_lhb_net_position.py                       # 默认 FU2701，最新交易日
    python scripts/em_lhb_net_position.py FU2701 2026-12-02     # 指定合约和日期
    python scripts/em_lhb_net_position.py FU2701 --days 5       # 最近 5 个交易日的合计净持仓变化

口径说明：
- 东财每个会员一行（TYPE=0），自带 多单/空单持仓及增减；另有净多头(NET_LONG_*)、净空头(NET_SHORT_*)
  两个榜单字段，只有该会员落在对应榜单里才有值，不能直接当"净持仓"。
- 所以这里自己算：净持仓 = 多单持仓 - 空单持仓；净持仓变化 = 多单增减 - 空单增减。
  缺失(会员不在多头/空头前 20 名)按 0 处理，因此是"前 20 名内可见部分"的净持仓，不是全市场。
- 合约代码大小写：上期所/大商所/中金所用大写(FU2701)，上期能源/广期所用小写，郑商所用 4 位年月。
"""
import argparse
import sys

import pandas as pd
import requests

URL = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
HEADERS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://data.eastmoney.com/'}
REPORT = 'RPT_FUTU_DAILYPOSITION'
TYPE_MEMBER = '0'        # 会员明细行；其余 TYPE 是 本日合计/上日合计/总量增减 等汇总行


def _query(flt, sort='TRADE_DATE', page_size=500, max_pages=20):
    rows, page = [], 1
    while page <= max_pages:
        params = {
            'reportName': REPORT, 'columns': 'ALL', 'filter': flt,
            'pageNumber': page, 'pageSize': page_size,
            'sortColumns': sort, 'sortTypes': -1, 'source': 'WEB', 'client': 'WEB',
        }
        r = requests.get(URL, params=params, headers=HEADERS, timeout=30)
        r.raise_for_status()
        j = r.json()
        res = j.get('result') or {}
        rows += res.get('data') or []
        if page >= (res.get('pages') or 0):
            break
        page += 1
    return rows


def latest_dates(contract, n=1):
    """最近 n 个有数据的交易日（降序）。只取第一页，按日期倒序，足够覆盖近期。"""
    rows = _query('(SECURITY_CODE="%s")' % contract, max_pages=1)
    dates = sorted({str(x['TRADE_DATE'])[:10] for x in rows}, reverse=True)
    return dates[:n]


def fetch_day(contract, date):
    """某合约某日全部会员行，返回 DataFrame；无数据返回空表。"""
    rows = _query('(SECURITY_CODE="%s")(TRADE_DATE=\'%s\')' % (contract, date))
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = df[df['TYPE'] == TYPE_MEMBER].copy()
    for c in ('LONG_POSITION', 'LP_CHANGE', 'SHORT_POSITION', 'SP_CHANGE'):
        df[c] = pd.to_numeric(df[c], errors='coerce')
    return df


def net_position(df):
    """会员净持仓表：net=多-空，net_chg=多增减-空增减，按净持仓变化降序。"""
    if df.empty:
        return pd.DataFrame()
    out = pd.DataFrame({
        '会员': df['MEMBER_NAME_ABBR'],
        '多单': df['LONG_POSITION'], '多单增减': df['LP_CHANGE'],
        '空单': df['SHORT_POSITION'], '空单增减': df['SP_CHANGE'],
    })
    out['净持仓'] = out['多单'].fillna(0) - out['空单'].fillna(0)
    out['净持仓变化'] = out['多单增减'].fillna(0) - out['空单增减'].fillna(0)
    return out.sort_values('净持仓变化', ascending=False).reset_index(drop=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('contract', nargs='?', default='FU2701')
    ap.add_argument('date', nargs='?', default=None, help='YYYY-MM-DD，缺省取最新交易日')
    ap.add_argument('--days', type=int, default=1, help='最近 N 个交易日，输出合计净持仓变化走势')
    a = ap.parse_args()

    contract = a.contract
    dates = [a.date] if a.date else latest_dates(contract, a.days)
    if not dates:
        print('没有查到数据：检查合约代码大小写（上期所用大写，如 FU2701）', file=sys.stderr)
        return 1

    pd.set_option('display.width', 200)
    if a.days > 1 and not a.date:
        print('%s 最近 %d 个交易日（前20名可见会员合计）' % (contract, len(dates)))
        for d in dates:
            t = net_position(fetch_day(contract, d))
            if t.empty:
                print(d, '无数据')
                continue
            print(d, '净持仓合计 %+d  净持仓变化合计 %+d' % (t['净持仓'].sum(), t['净持仓变化'].sum()))
        return 0

    d = dates[0]
    t = net_position(fetch_day(contract, d))
    if t.empty:
        print('%s %s 无数据（非交易日 / 合约不活跃 / 当日未发布）' % (contract, d), file=sys.stderr)
        return 1
    print('%s  %s  会员净持仓变化（按变化降序）' % (contract, d))
    print(t.to_string(index=False))
    print('合计：净持仓 %+d，净持仓变化 %+d' % (t['净持仓'].sum(), t['净持仓变化'].sum()))
    return 0


if __name__ == '__main__':
    sys.exit(main())
