"""各品种交易时段：配置完整性 / 品种代码解析 / K 线归属 / 用户覆盖 / 接口。"""
import json
import os

import pytest

from backend.app import app
from backend.core import trading_sessions as ts
from backend.core import db

client = app.test_client()


@pytest.fixture(autouse=True)
def _fresh_cache():
    ts.reset_cache()
    yield
    ts.reset_cache()


def _bar(t):
    return {'time': t, 'open': 1, 'high': 1, 'low': 1, 'close': 1, 'volume': 1}


# ---------------- 配置 ----------------
def test_bundled_config_is_valid_and_covers_known_products():
    data = ts.all_products()
    codes = {p['product'] for p in data['products']}
    # 前端品种选择器 / 回测目录里的主要品种都必须有时段，否则会静默落到默认模板
    for c in ('rb', 'cu', 'au', 'ag', 'sc', 'm', 'sr', 'ta', 'jd', 'lh', 'si', 'lc', 'if', 'ic', 't', 'tl', 'ur', 'ec', 'bc'):
        assert c in codes, c
    assert data['source'] == 'bundled'


@pytest.mark.parametrize('symbol,night_end', [
    ('rb2601', '23:00'), ('SHFE.fu2611', '23:00'), ('m2605', '23:00'), ('SR601', '23:00'),
    ('cu2601', '01:00'), ('al2601', '01:00'), ('bc2601', '01:00'), ('ss2601', '01:00'),
    ('au2612', '02:30'), ('ag2612.SHFE', '02:30'), ('sc2601', '02:30'),
])
def test_night_session_end_per_product(symbol, night_end):
    night = ts.describe(symbol)['sessions'][0]
    assert night['key'] == 'night' and night['start'] == '21:00' and night['end'] == night_end


@pytest.mark.parametrize('symbol', ['jd2601', 'lh2609', 'si2601', 'lc2601', 'ps2601', 'ur2601', 'ap2601',
                                    'ec2602', 'wr2601', 'if2601', 'ts2603', 'tl2603'])
def test_no_night_products(symbol):
    d = ts.describe(symbol)
    assert d['hasNight'] is False and all(s['key'] != 'night' for s in d['sessions'])


def test_cffex_hours_differ_from_commodity():
    assert [(s['start'], s['end']) for s in ts.describe('IF2601')['sessions']] == [('09:30', '11:30'), ('13:00', '15:00')]
    assert ts.describe('T2603')['sessions'][-1]['end'] == '15:15'
    assert [(s['start'], s['end']) for s in ts.describe('lc2601')['sessions']] == \
        [('09:00', '10:15'), ('10:30', '11:30'), ('13:30', '15:00')]


def test_product_code_parsing():
    assert ts.product_code('SHFE.fu2611') == 'fu'
    assert ts.product_code('FU2611') == 'fu'
    assert ts.product_code('ag2612.SHFE') == 'ag'
    assert ts.product_code('au') == 'au'
    assert ts.product_code('') == ''


def test_unknown_product_falls_back_to_default():
    d = ts.describe('zz2601')
    assert d['known'] is False and d['template'] == 'night_2300'


# ---------------- K 线归属 ----------------
def test_bar_start_time_belongs_to_session():
    tpl = ts.get_template('rb2601')
    f = lambda t: ts.session_index(tpl, t, bar_end=False)
    assert f('2026-12-01 20:59') == 0          # 集合竞价撮合 tick 归夜盘
    assert f('2026-12-01 21:00') == 0
    assert f('2026-12-01 22:59') == 0
    assert f('2026-12-01 23:00') == -1         # 夜盘 23:00 收盘，之后是时段外
    assert f('2026-12-02 01:30') == -1         # rb 夜盘不过零点
    assert f('2026-12-02 08:59') == 1          # 日盘集合竞价撮合归早盘一
    assert f('2026-12-02 09:00') == 1
    assert f('2026-12-02 10:15') == -1         # 小节休息
    assert f('2026-12-02 10:30') == 2
    assert f('2026-12-02 11:30') == -1
    assert f('2026-12-02 13:29') == -1
    assert f('2026-12-02 13:30') == 3
    assert f('2026-12-02 14:59') == 3
    assert f('2026-12-02 15:00') == -1


def test_bar_end_time_belongs_to_session():
    """回测 / 复盘的 K 线 time 是结束时间：区间 (start, end]。"""
    tpl = ts.get_template('rb2601')
    f = lambda t: ts.session_index(tpl, t, bar_end=True)
    assert f('2026-12-01 21:00') == 0          # 21:00 的 K 线 = 20:59 集合竞价那根
    assert f('2026-12-01 21:01') == 0
    assert f('2026-12-01 23:00') == 0          # 最后一根：22:59~23:00
    assert f('2026-12-01 23:01') == -1
    assert f('2026-12-02 09:01') == 1
    assert f('2026-12-02 10:15') == 1
    assert f('2026-12-02 10:16') == -1
    assert f('2026-12-02 10:31') == 2
    assert f('2026-12-02 11:30') == 2
    assert f('2026-12-02 13:31') == 3
    assert f('2026-12-02 15:00') == 3
    assert f('2026-12-02 15:01') == -1         # 收盘集合竞价尾笔


def test_overnight_tail_for_gold_and_copper():
    au, cu, rb = ts.get_template('au2612'), ts.get_template('cu2601'), ts.get_template('rb2601')
    # 开始时间口径
    assert ts.session_index(au, '2026-12-02 02:29', bar_end=False) == 0
    assert ts.session_index(au, '2026-12-02 02:30', bar_end=False) == -1
    assert ts.session_index(cu, '2026-12-02 00:59', bar_end=False) == 0
    assert ts.session_index(cu, '2026-12-02 01:00', bar_end=False) == -1
    assert ts.session_index(rb, '2026-12-02 00:30', bar_end=False) == -1
    # 结束时间口径：02:30 / 01:00 是最后一根
    assert ts.session_index(au, '2026-12-02 02:30', bar_end=True) == 0
    assert ts.session_index(au, '2026-12-02 02:31', bar_end=True) == -1
    assert ts.session_index(cu, '2026-12-02 01:00', bar_end=True) == 0
    assert ts.session_index(cu, '2026-12-02 01:01', bar_end=True) == -1
    assert ts.session_index(cu, '2026-12-02 00:00', bar_end=True) == 0     # 跨零点


def test_day_only_product_drops_night_bars():
    bars = [_bar('2026-12-01 21:01:00'), _bar('2026-12-02 09:01:00'), _bar('2026-12-02 13:31:00')]
    kept, dropped, desc = ts.filter_and_mark('lh2609', bars, bar_end=True)
    assert dropped == 1 and [b['time'][11:16] for b in kept] == ['09:01', '13:31']
    assert [b['session'] for b in kept] == [0, 2]
    assert desc['hasNight'] is False
    assert 'session' not in bars[0]            # 不修改入参


def test_cffex_bars():
    bars = [_bar('2026-12-02 09:30:00'), _bar('2026-12-02 09:31:00'), _bar('2026-12-02 12:00:00'),
            _bar('2026-12-02 13:01:00'), _bar('2026-12-02 15:00:00'), _bar('2026-12-02 15:01:00')]
    kept, dropped, _ = ts.filter_and_mark('IF2601', bars, bar_end=True)
    assert [b['time'][11:16] for b in kept] == ['09:30', '09:31', '13:01', '15:00']
    assert dropped == 2
    kept, _, _ = ts.filter_and_mark('T2603', [_bar('2026-12-02 15:15:00'), _bar('2026-12-02 15:16:00')], bar_end=True)
    assert len(kept) == 1


# ---------------- 用户覆盖 ----------------
def test_user_file_overrides_bundled(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    folder = os.path.join(db.data_dir())
    os.makedirs(folder, exist_ok=True)
    raw = {
        'defaultTemplate': 't',
        'templates': {'t': {'name': 'T', 'sessions': [{'key': 'am', 'name': '上午', 'start': '09:00', 'end': '10:00'}]}},
        'products': {'rb': {'name': '螺纹钢', 'exchange': 'SHFE', 'template': 't'}},
    }
    with open(os.path.join(folder, ts.FILE_NAME), 'w', encoding='utf-8') as f:
        json.dump(raw, f)
    ts.reset_cache()
    d = ts.describe('rb2601')
    assert d['hasNight'] is False and len(d['sessions']) == 1
    assert ts.all_products()['source'] == 'user'


def test_broken_user_file_falls_back(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    folder = db.data_dir()
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, ts.FILE_NAME), 'w', encoding='utf-8') as f:
        f.write('{ not json')
    ts.reset_cache()
    assert ts.describe('au2612')['sessions'][0]['end'] == '02:30'
    assert ts.all_products()['source'] == 'bundled'


# ---------------- 接口 ----------------
def test_api_sessions():
    r = client.get('/api/sessions', query_string={'symbol': 'au2612'})
    j = r.get_json()
    assert r.status_code == 200 and j['success'] and j['productName'] == '黄金'
    assert j['sessions'][0]['end'] == '02:30' and j['sessions'][0]['nightTail'] is True
    assert client.get('/api/sessions').status_code == 400


def test_api_sessions_all():
    j = client.get('/api/sessions/all').get_json()
    assert j['success'] and len(j['products']) >= 80 and j['meta']['sources']


# ---------------- 回测成交重映射 ----------------
def test_remap_trades_after_filter():
    # 夜盘 23:00 后的两根（时段外）被剔除；成交落在被剔除的 K 线上时贴到其后第一根保留的 K 线
    old = [_bar('2026-12-01 22:59:00'), _bar('2026-12-01 23:00:00'), _bar('2026-12-01 23:01:00'),
           _bar('2026-12-02 09:01:00'), _bar('2026-12-02 09:02:00')]
    kept, dropped, _ = ts.filter_and_mark('rb2601', old, bar_end=True)
    assert dropped == 1 and [b['time'][11:16] for b in kept] == ['22:59', '23:00', '09:01', '09:02']
    trades = [{'entryIndex': 1, 'exitIndex': 3}, {'entryIndex': 2, 'exitIndex': 4}, {'entryIndex': 0, 'exitIndex': 2}]
    out, hidden = ts.remap_trades(trades, old, kept)
    assert hidden == 0
    assert [(t['entryIndex'], t['exitIndex']) for t in out] == [(1, 2), (2, 3), (0, 2)]
    # 在最后一根被剔除时，其后没有保留的 K 线 -> 丢弃
    old2 = [_bar('2026-12-01 22:59:00'), _bar('2026-12-01 23:01:00')]
    kept2, _, _ = ts.filter_and_mark('rb2601', old2, bar_end=True)
    out2, hidden2 = ts.remap_trades([{'entryIndex': 0, 'exitIndex': 1}], old2, kept2)
    assert out2 == [] and hidden2 == 1


# ---------------- 此刻所在连续时段的收盘时刻（实盘跟单收盘撤单用）----------------
from datetime import datetime  # noqa: E402


def _close(symbol, text):
    r = ts.session_close_at(symbol, datetime.strptime(text, '%Y-%m-%d %H:%M:%S'))
    return r.strftime('%m-%d %H:%M') if r else None


def test_close_at_day_session_skips_the_short_break():
    # 早盘一 09:00-10:15 与早盘二 10:30-11:30 之间的小节休息不算收盘：整段撤于 11:30
    assert _close('rb2610', '2026-12-07 09:00:00') == '12-07 11:30'
    assert _close('rb2610', '2026-12-07 10:00:00') == '12-07 11:30'
    assert _close('rb2610', '2026-12-07 10:30:00') == '12-07 11:30'
    # 下午 13:30-15:00
    assert _close('rb2610', '2026-12-07 13:30:00') == '12-07 15:00'
    assert _close('rb2610', '2026-12-07 14:59:59') == '12-07 15:00'


def test_close_at_outside_sessions_is_none():
    for t in ('2026-12-07 08:00:00',
              '2026-12-07 12:00:00',                          # 午休：下一段是 13:30，不属于任何连续时段
              '2026-12-07 15:00:00', '2026-12-07 16:30:00',   # 收盘本身已不在时段内
              '2026-12-07 20:00:00'):
        assert _close('rb2610', t) is None, t


def test_close_at_short_break_belongs_to_the_surrounding_session():
    # 10:15-10:30 的小节休息：挂着的单不该在休息开始时撤，要撑到这一整段的收盘 11:30
    # （休息期间交易所不撮合但委托有效；这里按「连续时段」的口径返回 11:30，而不是 None）
    assert _close('rb2610', '2026-12-07 10:15:00') == '12-07 11:30'
    assert _close('rb2610', '2026-12-07 10:20:00') == '12-07 11:30'


def test_close_at_night_session_differs_by_product():
    # 同一刻 22:00：螺纹 23:00 收；铜 次日 01:00 收；黄金 / 白银 次日 02:30 收
    assert _close('rb2610', '2026-12-07 22:00:00') == '12-07 23:00'
    assert _close('cu2701', '2026-12-07 22:00:00') == '12-08 01:00'
    assert _close('au2612', '2026-12-07 22:00:00') == '12-08 02:30'
    assert _close('ag2702', '2026-12-07 22:00:00') == '12-08 02:30'
    assert _close('sc2701', '2026-12-07 22:00:00') == '12-08 02:30'
    # 夜盘开盘：20:59 的集合竞价撮合归入夜盘
    assert _close('rb2610', '2026-12-07 20:59:30') == '12-07 23:00'
    assert _close('rb2610', '2026-12-07 21:00:00') == '12-07 23:00'


def test_close_at_night_tail_after_midnight_closes_same_calendar_day():
    # 凌晨 00:30 属于【前一天】开的夜盘，收盘在当天凌晨
    assert _close('cu2701', '2026-12-08 00:30:00') == '12-08 01:00'
    assert _close('au2612', '2026-12-08 00:30:00') == '12-08 02:30'
    assert _close('au2612', '2026-12-08 02:29:59') == '12-08 02:30'
    assert _close('au2612', '2026-12-08 02:30:00') is None        # 收盘时刻本身已不在时段内
    assert _close('cu2701', '2026-12-08 01:00:00') is None
    assert _close('rb2610', '2026-12-08 00:30:00') is None        # 螺纹夜盘 23:00 就收了，凌晨没有交易


def test_close_at_products_without_night_session():
    assert _close('lh2609', '2026-12-07 22:00:00') is None
    assert _close('lh2609', '2026-12-07 10:00:00') == '12-07 11:30'
    assert _close('jd2701', '2026-12-07 21:30:00') is None


def test_close_at_cffex_index_and_bond_differ():
    assert _close('IF2612', '2026-12-07 09:30:00') == '12-07 11:30'
    assert _close('IF2612', '2026-12-07 13:00:00') == '12-07 15:00'
    assert _close('IF2612', '2026-12-07 15:10:00') is None
    assert _close('T2703', '2026-12-07 15:10:00') == '12-07 15:15'     # 国债收盘 15:15
    assert _close('T2703', '2026-12-07 15:15:00') is None


def test_close_at_accepts_vt_symbol_and_tz_aware_now():
    from datetime import timedelta, timezone
    cn = timezone(timedelta(hours=8))
    r = ts.session_close_at('ag2702.SHFE', datetime(2026, 12, 7, 22, 0, tzinfo=cn))
    assert r == datetime(2026, 12, 8, 2, 30, tzinfo=cn)               # 结果保留 now 的时区信息
