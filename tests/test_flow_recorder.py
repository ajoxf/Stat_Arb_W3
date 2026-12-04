"""The market recorder: BTC and ETH open interest, funding, long/short
ratios, taker flow, liquidations, book depth and option vol, saved every
few minutes from OKX's public data. A record only - a failed read never
stops a poll, and nothing is decided from it."""

import calendar
import json
import os
import time

import pytest

from okxtrader import flowrec
from okxtrader.coordinator import Coordinator

NOW = calendar.timegm((2026, 12, 4, 9, 0, 0))
EXP_1D = '261205'           # 5 Dec 08:00: 23 h away - too near
EXP_2D = '261206'           # 6 Dec 08:00: the one used


def option(coin, exp, strike, kind, vol, delta, fwd):
    return {'instId': f'{coin}-USD-{exp}-{strike}-{kind}', 'markVol': str(vol),
            'deltaBS': str(delta), 'fwdPx': str(fwd)}


def okx(coin):
    px = 52500.0 if coin == 'BTC' else 1590.0
    step = 500 if coin == 'BTC' else 20
    k = round(px / step) * step
    return {
        'instruments': [{'ctVal': '0.01' if coin == 'BTC' else '0.1'}],
        'mark-price': [{'markPx': str(px)}],
        'open-interest': [{'oiUsd': '1900000000', 'oiCcy': '36000'}],
        'funding-rate': [{'fundingRate': '0.0001', 'premium': '-0.0004',
                          'fundingTime': str((NOW + 3600) * 1000)}],
        'contract-top-trader': [[str(NOW * 1000), '2.3'],
                                [str((NOW - 300) * 1000), '2.2']],
        'ratio-contract': [[str(NOW * 1000), '3.4'],
                           [str((NOW - 300) * 1000), '3.3']],
        'taker-volume-contract': [[str(NOW * 1000), '1', '1'],
                                  [str((NOW - 300) * 1000), '400', '600']],
        'books-full': [{'bids': [[str(px - 1), '100', '0', '1'],
                                 [str(px * 0.996), '200', '0', '1'],
                                 [str(px * 0.98), '50', '0', '1']],
                        'asks': [[str(px + 1), '100', '0', '1'],
                                 [str(px * 1.008), '300', '0', '1'],
                                 [str(px * 1.02), '50', '0', '1']]}],
        'liquidation-orders': [{'details': [
            {'ts': str((NOW - 30) * 1000), 'sz': '10', 'bkPx': str(px),
             'posSide': 'long'},
            {'ts': str((NOW - 20) * 1000), 'sz': '4', 'bkPx': str(px),
             'posSide': 'short'},
            {'ts': str((NOW - 9999) * 1000), 'sz': '99', 'bkPx': str(px),
             'posSide': 'long'}]}],
        'opt-summary': [
            option(coin, EXP_1D, k, 'C', 0.50, 0.5, px),
            option(coin, EXP_2D, k, 'C', 0.80, 0.52, px),
            option(coin, EXP_2D, k, 'P', 0.82, -0.48, px),
            option(coin, EXP_2D, k + 4 * step, 'C', 0.78, 0.24, px),
            option(coin, EXP_2D, k - 4 * step, 'P', 0.95, -0.26, px)],
    }


def answers(url, timeout=10.0):
    coin = 'ETH' if 'ETH' in url else 'BTC'
    data = okx(coin)
    for key in ('contract-top-trader', 'ratio-contract'):   # most specific first
        if key in url:
            return data[key]
    for key, value in data.items():
        if '/' + key in url:
            return value
    raise AssertionError(url)


def recorder(tmp_path, fetch=answers, **kw):
    return flowrec.FlowRecorder(str(tmp_path / 'flow'), every_sec=300,
                                fetch=fetch, clock=lambda: NOW,
                                background=False, **kw)


def test_one_read_saves_every_part_for_both_coins(tmp_path):
    r = recorder(tmp_path)
    assert r.refresh_if_due() is True
    path = tmp_path / 'flow' / 'flow_2026-12.jsonl'
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 1 and rows[0]['t'] == NOW and rows[0]['errors'] == {}
    btc = rows[0]['coins']['BTC']
    assert btc['mark'] == 52500.0
    assert btc['oi'] == {'oi_usd': 1.9e9, 'oi_ccy': 36000.0}
    assert btc['funding']['rate'] == pytest.approx(1e-4)
    assert btc['ls_accounts']['ratio'] == pytest.approx(3.4)
    assert btc['ls_top']['ratio'] == pytest.approx(2.3)
    # The CLOSED five minutes, not the one still forming.
    assert btc['taker']['buy_usd'] == 600 and btc['taker']['sell_usd'] == 400
    assert btc['taker']['imbalance'] == pytest.approx(0.2)
    snap = r.snapshot()
    assert snap['rows'] == 1 and snap['error'] is None and snap['age_sec'] == 0


def test_the_book_in_dollars_within_each_band(tmp_path):
    out = flowrec.parse_book(okx('BTC')['books-full'], 0.01)
    px = 52500.0
    assert out['mid'] == pytest.approx(px)
    # Within 0.1%: only the touch. Within 0.5%: the bid 0.4% down too;
    # the ask 0.8% up only counts from 1%.
    assert out['bid_usd_0.1pct'] == round((px - 1) * 100 * 0.01)
    assert out['bid_usd_0.5pct'] == round((px - 1) * 1.0 + px * 0.996 * 2.0)
    assert out['ask_usd_0.5pct'] == round((px + 1) * 1.0)
    assert out['ask_usd_1pct'] == round((px + 1) * 1.0 + px * 1.008 * 3.0)
    assert out['reach_pct'] == pytest.approx(2.0, abs=0.01)


def test_liquidations_are_counted_once(tmp_path):
    r = recorder(tmp_path)
    first = r.read_once()['coins']['BTC']['liq']
    # The one 9,999 s old is before this read's window.
    assert first['count'] == 2
    assert first['long_usd'] == round(10 * 0.01 * 52500)
    assert first['short_usd'] == round(4 * 0.01 * 52500)
    again = r.read_once()['coins']['BTC']['liq']      # the same answer
    assert again == {'long_usd': 0, 'short_usd': 0, 'count': 0}


def test_option_vol_at_the_money_a_day_or_more_out():
    out = flowrec.parse_iv(okx('BTC')['opt-summary'], NOW)
    assert out['expiry'] == calendar.timegm((2026, 12, 6, 8, 0, 0))
    assert out['atm'] == pytest.approx(0.81)            # (0.80 + 0.82) / 2
    assert out['skew_25d'] == pytest.approx(0.95 - 0.78)


def test_a_part_that_fails_is_left_out_and_named(tmp_path):
    def fetch(url, timeout=10.0):
        if 'books-full' in url:
            raise ConnectionError('timed out')
        return answers(url)
    r = recorder(tmp_path, fetch=fetch)
    r.refresh_if_due()
    row = json.loads((tmp_path / 'flow' / 'flow_2026-12.jsonl').read_text())
    assert 'book' not in row['coins']['BTC'] and 'oi' in row['coins']['BTC']
    assert set(row['errors']) == {'BTC.book', 'ETH.book'}
    assert 'BTC.book' in r.snapshot()['error']


def test_nothing_answering_writes_nothing_and_says_why(tmp_path):
    def fetch(url, timeout=10.0):
        raise ConnectionError('no route')
    r = recorder(tmp_path, fetch=fetch)
    r.refresh_if_due()
    assert not os.path.exists(tmp_path / 'flow')
    snap = r.snapshot()
    assert snap['rows'] == 0 and 'no route' in snap['error']


def test_read_when_due_and_not_before(tmp_path):
    now = [float(NOW)]
    r = flowrec.FlowRecorder(str(tmp_path), every_sec=300, fetch=answers,
                             clock=lambda: now[0], background=False)
    assert r.refresh_if_due() is True
    now[0] += 299
    assert r.refresh_if_due() is False
    now[0] += 2
    assert r.refresh_if_due() is True
    assert r.snapshot()['rows'] == 2


def test_off_is_nothing_at_all(tmp_path):
    r = flowrec.FlowRecorder(str(tmp_path), every_sec=0, fetch=answers,
                             background=False)
    assert r.refresh_if_due() is False and r.snapshot() is None


def test_a_month_a_file():
    r = flowrec.FlowRecorder('/x', every_sec=300)
    assert r.path_for(calendar.timegm((2027, 1, 1, 0, 0, 1))).endswith(
        'flow_2027-01.jsonl')


def test_the_desk_publishes_it_and_a_dead_source_never_stops_a_poll(
        config, legs, tmp_path):
    coordinator = Coordinator(config, legs, sleep=lambda s: None,
                              status_path=str(tmp_path / 'status.json'))
    assert coordinator.flow_recorder.folder == str(tmp_path / 'flow')
    coordinator.flow_recorder = recorder(tmp_path)
    coordinator.start()
    coordinator.poll_once()
    snap = coordinator.snapshot()['flow_recorder']
    assert snap['rows'] == 1 and snap['error'] is None
    # The real reader, with no network (as in every test).
    coordinator.flow_recorder = flowrec.FlowRecorder(
        str(tmp_path / 'flow2'), every_sec=300, clock=coordinator.clock,
        background=False)
    coordinator.poll_once()
    snap = coordinator.snapshot()['flow_recorder']
    assert snap['rows'] == 0 and 'no network' in snap['error']
