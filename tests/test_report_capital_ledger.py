"""Returns on the capital AS IT STOOD, from OKX's own ledger.

The report of 3 Dec 2026: every trade's "on capital" and "% of capital
used" was on today's $9,946 - for trades taken when the account held
$2,700-3,800 - the "gross return on capital" was the gross over that one
figure, and four deposits and withdrawals (+$7,074, +$1,055, -$1,000,
-$1,975) moved the Account column with no word about them. Here: a $3,000
account makes +$30, $7,000 is deposited, it makes +$100 on $10,030, and
$2,000 is withdrawn.
"""

import re

import pytest

from okxtrader import analysis, report

H = 3600
D0 = 1_795_000_000 - 1_795_000_000 % 86400           # 00:00 UTC


def _bill(at, bal, chg, kind, n):
    return {'ts_ms': int(at * 1000), 'bill_id': str(n), 'account': 'okx',
            'ccy': 'USDT', 'bal': bal, 'bal_chg': chg, 'type': kind}


BILLS = [
    _bill(D0 + 10 * H, 3030.0, 30.0, '2', 1),            # trade 1 closes
    _bill(D0 + 86400 + 8 * H, 10030.0, 7000.0, '1', 2),  # deposit
    _bill(D0 + 86400 + 10 * H, 10130.0, 100.0, '2', 3),  # trade 2 closes
    _bill(D0 + 2 * 86400 + 8 * H, 8130.0, -2000.0, '1', 4),  # withdrawal
]


def _trade(n, opened, closed, pnl, margin):
    return {'position_id': f'p{n}', 'pair_key': 'ethbtc', 'side': 'BUY',
            'quantity': 1.0, 'opened_at': opened, 'closed_at': closed,
            'realized_pnl': pnl, 'entry_spread': 0.0,
            'exit_spread': pnl + 2.0, 'spread_units': 1.0,
            'entry_margin': margin}


TRADES = [_trade(1, D0 + 9 * H, D0 + 10 * H, 30.0, 1500.0),
          _trade(2, D0 + 86400 + 9 * H, D0 + 86400 + 10 * H, 100.0, 1500.0)]
NOW = D0 + 3 * 86400


def _body(capital=9146.0):
    ledger = analysis.ledger_capital(BILLS)
    return analysis.report(TRADES, now=NOW, capital=capital,
                           period_start=D0, ledger=ledger)


def test_the_ledger_gives_the_cash_as_it_stood_and_the_transfers():
    ledger = analysis.ledger_capital(BILLS)
    assert ledger['opening'] == 3000.0 and ledger['latest'] == 8130.0
    assert [x['amount'] for x in ledger['transfers']] == [7000.0, -2000.0]
    assert analysis.capital_at(ledger, D0 + 9 * H) == 3000.0
    assert analysis.capital_at(ledger, D0 + 86400 + 9 * H) == 10030.0
    assert analysis.capital_at(ledger, NOW) == 8130.0


def test_each_trade_is_on_the_capital_it_was_taken_on():
    body = _body()
    first, second = sorted(body['journal'], key=lambda t: t['opened_at'])
    assert first['pct_capital'] == pytest.approx(1.0)            # 30 / 3,000
    assert first['pct_capital_used'] == pytest.approx(50.0)      # 1,500 / 3,000
    assert second['pct_capital'] == pytest.approx(100 / 10030 * 100, abs=1e-3)
    assert second['pct_capital_used'] == pytest.approx(1500 / 10030 * 100,
                                                       abs=0.01)
    assert body['summary']['capital_used_max'] == pytest.approx(50.0)


def test_the_return_is_time_weighted_and_a_deposit_is_not_a_gain():
    perf = _body()['performance']
    # 30 on 3,000; then 100 on the 10,030 the trade had behind it.
    want = ((1 + 30 / 3000) * (1 + 100 / 10030) - 1) * 100
    assert perf['start_equity'] == 3000.0
    assert perf['twr'] == pytest.approx(want, abs=0.01)
    assert perf['twr'] < 2.1                 # never 130 / 3,000, nor the deposit
    assert perf['twr_gross'] > perf['twr']
    assert perf['flows'] == 5000.0
    assert perf['end_equity'] == 8130.0
    assert perf['max_dd_pct'] == 0.0         # the withdrawal is not a fall


def test_the_journal_shows_each_transfer_and_ties_the_balance():
    page = report.render(_body(), {}, 30, None, NOW)
    text = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', page))
    assert 'Transfer in +$7,000.00' in text
    assert 'Transfer out −$2,000.00' in text
    assert page.count('class="xfer"') == 2
    # Newest first: the withdrawal above the second trade, the deposit
    # between the two.
    assert page.index('Transfer out') < page.index('Transfer in')
    assert 'time-weighted, before fees' in text


def test_the_capital_is_okx_cash_and_any_gap_to_its_equity_is_said():
    body = _body()
    body['account'] = {'opening': 3000.0, 'latest': 8130.0,
                       'reconcile': {'okx_equity': 9146.66, 'ok': True,
                                     'okx_balance': 8130.0}}
    page = report.render(body, {}, 30, None, NOW)
    text = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', page))
    assert '$8,130.00 (OKX cash, its ledger)' in text
    assert 'OKX equity $9,146.66, $1,016.66 not the desk’s' in text
    assert ('opening $3,000.00 + trades +$130.00 + transfers +$5,000.00 = now '
            '$8,130.00') in text


def test_the_client_return_is_the_same_time_weighted_one():
    body = _body(capital=3000.0)
    page = report.render_client(body, 30, NOW)
    tile = re.sub(r'<[^>]+>', ' ', page[page.index('Return on capital'):][:300])
    assert f"{body['performance']['twr']:+.2f}%".replace('-', '−') in tile


def test_CONTROL_without_a_ledger_it_is_the_one_capital_as_before():
    body = analysis.report(TRADES, now=NOW, capital=9146.0, period_start=D0)
    first = sorted(body['journal'], key=lambda t: t['opened_at'])[0]
    assert first['pct_capital'] == pytest.approx(30 / 9146 * 100, abs=1e-3)
    assert body['transfers'] == [] and body['ledger'] is None
