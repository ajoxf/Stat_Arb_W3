"""The cointegration gate.

Over the last `coint_days` days of 15-minute closes, is the spread
(B - beta x A) still pulled back to its mean? An ADF test (constant, no
lags) gives t; the half-life is how long it takes to close half a gap.
PASS is t below `coint_adf` with a half-life of at most `coint_hl_max_h`
hours. Always measured and shown on the Coint chip; it holds back new
entries only with `coint_on` - and then, as every filter does, an
unmeasured reading blocks.
"""

import random

from okxtrader import algo, backtest
from okxtrader.algodesk import (COINT_BAR_MIN, coint_state, coint_test,
                                judge_filters)
from okxtrader.coordinator import Coordinator

STEP = COINT_BAR_MIN * 60.0
START = 1_000_000 * 3600.0


def bars(prices, start=START):
    """15-minute bars, oldest first, the forming one last."""
    return [{'time': start + i * STEP, 'close': p, 'spread': 0,
             'point': 0.01} for i, p in enumerate(prices)]


def legs(spread, a=100.0, beta=1.0):
    """Leg A flat, leg B = spread + beta x A, so B - beta x A = spread."""
    return bars([a] * len(spread)), bars([s + beta * a for s in spread])


def reverting(n=7 * 96 + 40, pull=0.15, seed=1):
    rnd, s, out = random.Random(seed), 0.0, []
    for _ in range(n):
        s += -pull * s + rnd.gauss(0, 1)
        out.append(50.0 + s)
    return out


def wandering(n=7 * 96 + 40, seed=1):
    rnd, s, out = random.Random(seed), 0.0, []
    for _ in range(n):
        s += 0.3 + rnd.gauss(0, 0.2)                 # a drift away
        out.append(50.0 + s)
    return out


# -- the measurement ------------------------------------------------------------


def test_a_spread_pulled_back_to_its_mean_passes():
    reading = coint_test(*legs(reverting()), 1.0, 7)
    assert reading['t'] < -2.86
    assert 0 < reading['half_life_h'] < 24
    assert reading['now_at'] - reading['then_at'] <= 7 * 86400
    assert coint_state(algo.clean_params({}), reading) == 'PASS'


def test_a_spread_drifting_away_fails():
    reading = coint_test(*legs(wandering()), 1.0, 7)
    assert coint_state(algo.clean_params({}), reading) == 'FAIL'


def test_the_half_life_follows_the_pull():
    """b = -0.15 a bar: -ln2 / ln(0.85) = 4.3 bars, about 1.07 h."""
    reading = coint_test(*legs(reverting(n=4000, seed=3)), 1.0, 30)
    assert abs(reading['half_life_h'] - 1.07) < 0.3


def test_beta_is_the_hedge_ratio_of_the_spread():
    a, b = legs(reverting(), beta=0.5)
    assert coint_test(a, b, 0.5, 7)['t'] < -2.86


def test_history_short_of_the_lookback_is_not_measured():
    assert coint_test(*legs(reverting(n=3 * 96)), 1.0, 7) is None
    assert coint_test([], [], 1.0, 7) is None
    assert coint_test(*legs(reverting()), 1.0, 7, None, 0.0) is None


def test_a_halt_in_the_half_life_is_not_a_number():
    params = algo.clean_params({})
    assert coint_state(params, {'t': -3.5, 'half_life_h': None}) == 'FAIL'
    assert coint_state(params, {'t': -3.5, 'half_life_h': 30}) == 'FAIL'
    assert coint_state(params, {'t': -2.5, 'half_life_h': 5}) == 'FAIL'
    assert coint_state(params, {'t': -3.5, 'half_life_h': 5}) == 'PASS'
    assert coint_state(params, None) is None
    assert coint_state(params, {'t': None, 'note': 'x'}) is None


# -- the filter -----------------------------------------------------------------


QUIET = {'trend_on': False, 'edge_on': False, 'regime_on': False,
         'calm_on': False}
WATCH = algo.clean_params(dict(QUIET))
BLOCK = algo.clean_params(dict(QUIET, coint_on=True))
STATS = {'ready': True, 'mean': None, 'sigma': 0.1}
FAILING = {'t': -1.2, 'half_life_h': 40.0, 'now_at': 1.0, 'note': None}
PASSING = {'t': -3.4, 'half_life_h': 6.0, 'now_at': 1.0, 'note': None}


def test_display_only_by_default_so_nothing_changes():
    assert algo.DEFAULT_PARAMS['coint_on'] is False
    assert algo.DEFAULT_PARAMS['coint_days'] == 7.0
    assert algo.DEFAULT_PARAMS['coint_adf'] == -2.86
    assert algo.DEFAULT_PARAMS['coint_hl_max_h'] == 24.0


def test_watching_it_is_shown_but_never_holds_back():
    for reading in (FAILING, None, {'t': None, 'note': 'x'}):
        filters, check = judge_filters(WATCH, None, STATS, [], {}, None,
                                       reading)
        assert filters['coint']['on'] is False
        assert check('SELL', 1.6) is None and check('BUY', -1.6) is None
    filters, _c = judge_filters(WATCH, None, STATS, [], {}, None, FAILING)
    assert filters['coint']['state'] == 'FAIL'
    assert filters['coint']['t'] == -1.2
    assert filters['coint']['limit_t'] == -2.86


def test_blocking_a_failing_spread_holds_back_both_sides():
    filters, check = judge_filters(BLOCK, None, STATS, [], {}, None,
                                   FAILING)
    assert filters['coint']['state'] == 'FAIL'
    for side, z in (('SELL', 1.6), ('BUY', -1.6)):
        reason = check(side, z)
        assert 'cointegration gate' in reason and 't -1.20' in reason


def test_blocking_a_passing_spread_lets_it_through():
    filters, check = judge_filters(BLOCK, None, STATS, [], {}, None,
                                   PASSING)
    assert filters['coint']['state'] == 'PASS'
    assert check('SELL', 1.6) is None and check('BUY', -1.6) is None


def test_blocking_unmeasured_holds_back_with_its_reason():
    filters, check = judge_filters(BLOCK, None, STATS, [], {}, None,
                                   {'t': None, 'note': 'no leg'})
    assert filters['coint']['state'] is None
    assert filters['coint']['note'] == 'no leg'
    assert 'not measured' in check('SELL', 1.6)
    _f, check = judge_filters(BLOCK, None, STATS, [], {})
    assert 'not measured' in check('BUY', -1.6)


def test_the_settings_are_checked_and_kept_in_range():
    assert algo.check_params({'coint_adf': 0})
    assert algo.check_params({'coint_adf': 1.5})
    assert algo.check_params({'coint_days': 0})
    assert algo.check_params({'coint_days': 45})
    assert algo.check_params({'coint_hl_max_h': 0})
    assert algo.check_params({'coint_on': True, 'coint_adf': -3.4,
                              'coint_days': 14, 'coint_hl_max_h': 12}) == []
    assert algo.clean_params({'coint_days': 90})['coint_days'] == \
        algo.COINT_DAYS_MAX
    assert algo.clean_params({'coint_adf': 2})['coint_adf'] == -2.86
    assert algo.clean_params({'coint_hl_max_h': -1})['coint_hl_max_h'] == 24


def test_the_spread_replay_says_it_did_not_replay_the_gate():
    rows = [(i * 900.0, 10.0 + 0.01 * ((i % 7) - 3)) for i in range(200)]
    on = backtest.run(rows, {'coint_on': True}, 0.02, {}, {})
    off = backtest.run(rows, {'coint_on': False}, 0.02, {}, {})
    assert backtest.COINT_CAVEAT in on['caveats']
    assert backtest.COINT_CAVEAT not in off['caveats']
    assert len(on['trades']) == len(off['trades'])


# -- the desk reads the legs, off the loop and not on every poll ------------------


class _Leg:
    def __init__(self, series):
        self.series = series
        self.calls = []

    def rates(self, symbol, timeframe_min, count):
        self.calls.append((symbol, timeframe_min, count))
        return self.series


class _Pair:
    key = 'P'
    account_a, account_b = 'A', 'B'
    symbol_a, symbol_b = 'BTC-USDT-SWAP', 'ETH-USDT-SWAP'

    def __init__(self, params, beta=1.0):
        self.algo_params = params
        self.hedge_ratio = beta


def _desk(a, b, now):
    desk = Coordinator.__new__(Coordinator)
    desk.COINT_READS = True
    desk.config = {'COINT_SYNC': True}
    desk.legs = {'A': _Leg(a), 'B': _Leg(b)}
    desk._coint, desk._coint_busy = {}, set()
    desk.clock = lambda: now[0]
    desk._offset_of = lambda account: 0.0
    return desk


def test_the_desk_reads_a_week_of_15_minute_bars_and_keeps_it_a_while():
    now = [1000.0]
    desk = _desk(*legs(reverting()), now)
    pair = _Pair({})                                 # display-only
    first = desk._coint_gate(pair)
    assert first['t'] < -2.86 and first['note'] is None
    leg = desk.legs['A']
    assert leg.calls == [('BTC-USDT-SWAP', COINT_BAR_MIN, 7 * 96 + 32)]
    now[0] += 60
    assert desk._coint_gate(pair) is first           # cached
    assert len(leg.calls) == 1
    now[0] += Coordinator.COINT_REFRESH_SEC
    desk._coint_gate(pair)
    assert len(leg.calls) == 2                       # read again


def test_a_new_hedge_ratio_is_tested_at_once():
    now = [0.0]
    desk = _desk(*legs(reverting()), now)
    pair = _Pair({})
    desk._coint_gate(pair)
    pair.hedge_ratio = 0.9
    desk._coint_gate(pair)
    assert len(desk.legs['A'].calls) == 2


def test_a_short_history_is_retried_sooner_and_explained():
    now = [0.0]
    desk = _desk(*legs(reverting(n=96)), now)
    pair = _Pair({'coint_on': True})
    reading = desk._coint_gate(pair)
    assert reading['t'] is None and '7 days' in reading['note']
    now[0] += Coordinator.COINT_RETRY_SEC
    desk._coint_gate(pair)
    assert len(desk.legs['A'].calls) == 2


def test_a_missing_leg_is_said():
    desk = _desk([], [], [0.0])
    del desk.legs['B']
    assert 'not connected' in desk._coint_gate(_Pair({}))['note']


def test_while_the_first_read_runs_it_says_so():
    desk = _desk(*legs(reverting()), [0.0])
    desk.config = {}
    desk._coint_busy.add('P')                        # a read in flight
    reading = desk._coint_gate(_Pair({}))
    assert reading['t'] is None and 'reading' in reading['note']


def test_the_test_suite_reads_nothing():
    desk = _desk([], [], [0.0])
    del desk.COINT_READS                             # the class default
    assert desk._coint_gate(_Pair({})) is None
    assert desk.legs['A'].calls == []
