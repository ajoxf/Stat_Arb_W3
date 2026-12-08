"""The algos, and the switch that says which one is running.

This system is a MANUAL ladder with an Algo beside it. The rule this
module is where it would be lost:

    Nothing places an order by itself — except a ladder's Algo in LIVE,
    which a person switched on and confirmed, today, and which then has
    that ladder to itself.

What follows DECIDES and says what it would do. **It does not place,
modify or cancel an order itself** — a test reads this file as code and
fails the build if it can reach a broker. What it decides leaves as an
INTENT — "enter, selling the spread", "exit position POS-12, profit
target" — handed to `algodesk`, which records it, and in LIVE hands it
to `algoexec`, the one module that sends.

One algo per ladder, and NONE by default:

**FAIR_SPREAD** — what the basis SHOULD be, on financing alone. It
first asks what kind of pair this is, because the answer changes the
arithmetic:

- *spot vs a future*: the future converges to the spot on ITS expiry,
  so the carry runs to that date;
- *future vs future* (a calendar): the near leg is the one that
  expires first and the spread is decided then, so the carry runs to
  the NEAR expiry;
- *two different instruments*: nothing forces them together and there
  is no fair value to quote. Saying so is the honest answer.

**ALGO** — Bollinger bands on the spread (`B - beta x A`, from the mid):

- *the band*: EMA(N) of the spread's candles, plus and minus
  `entry_z` x sigma (population, last N closes, the forming candle
  included). See `bands`.
- *entry*: SELL the spread when the z of the BID-side spread (what a
  sell receives) is at or above `+entry_z`; BUY when the z of the
  ASK-side spread (what a buy pays) is at or below `-entry_z`. It must
  hold for `confirm_ticks` fresh quotes in a row, and only on a ladder
  with no position open.
- *gates* hold an ENTRY back and say why: no price or a stale/jumping
  one, not enough candles, the cooldown after an exit, the last
  `cutoff_buffer_min` of the session, and a |z| already past
  `max_entry_z` (a blow-out, not a stretch). **A gate never holds back
  an exit.**
- *exit*, for each REAL position on the ladder, measured from its own
  fill: the closing side reaching break-even after every cost plus the
  take-profit (% of margin) — the same TP the Exit panel shows — or
  falling to the STOP LOSS, break-even minus `stop_loss_pct` of margin
  (on by default). Three more: a z-stop (off), a z mean reversion
  taken only in profit (ON by default) and a time stop in candles (off).

The switch is per ladder, held in memory, and OFF after every restart:
an algo nobody turned on today is an algo nobody is watching.
"""

import math

#: What can be selected, per ladder. Exactly one, and NONE is the
#: default — an algo nobody asked for is an algo nobody is watching.
NONE = 'NONE'
FAIR_SPREAD = 'FAIR_SPREAD'
ALGO = 'ALGO'
ALGOS = (NONE, FAIR_SPREAD, ALGO)

#: How the Algo's intents are handled. DRY_RUN records and shows them
#: and sends nothing. LIVE also sends them: MARKET both legs to enter,
#: closes by TICKET to exit. LIVE is confirmed every time it is switched
#: on. Manual trades may sit beside it; it manages only its own.
DRY_RUN = 'DRY_RUN'
LIVE = 'LIVE'
MODES = (DRY_RUN, LIVE)

#: What kind of pair this is, which decides the fair-value arithmetic.
SPOT_FUTURE = 'SPOT_FUTURE'
FUTURE_FUTURE = 'FUTURE_FUTURE'
RELATED = 'RELATED'


def pair_kind(pair, expiry_a=None, expiry_b=None):
    """Spot vs future, calendar, or two different instruments.

    The OPERATOR declares it. This used to be inferred — both legs
    carry an expiry, so call it a calendar — and that is wrong in the
    one case it matters: UKOILV6 against USOILV6 is two futures with
    two dates and NO carry between them, because Brent and WTI are
    different oil. A calendar is the same underlying in two months,
    and nothing in a symbol's expiry says whether two contracts share
    an underlying.

    So the declaration is authoritative and the dates never change it.
    A pair declared RELATED has no fair spread however many expiries
    its legs report.
    """
    said = (getattr(pair, 'pair_type', None) or SPOT_FUTURE).upper()
    return said if said in (SPOT_FUTURE, FUTURE_FUTURE, RELATED) else RELATED


def carry_nights(kind, days_a, days_b):
    """How many nights the carry runs for, and why.

    A spread is decided on the day the FIRST of its legs converges: for
    spot vs a future that is the future's own expiry; for a calendar it
    is the near leg's. Running a calendar's carry to the far expiry
    prices a trade that is already over.
    """
    if kind == RELATED:
        return None, 'two different instruments — no date decides this pair'
    if kind == FUTURE_FUTURE:
        if days_a is None or days_b is None:
            return None, 'a calendar spread needs BOTH legs’ expiries'
        near = min(days_a, days_b)
        return near, (f'calendar spread — {near:g} night(s) to the NEAR '
                      f'expiry, which is when it is decided')
    if days_b is None:
        return None, "set the future’s expiry to price its carry"
    return days_b, f'spot vs a future — {days_b:g} night(s) to expiry'


# -- ALGO: Bollinger bands on the spread ------------------------------------

#: The timeframes a candle can be, in minutes — the ones MT5 can backfill.
TIMEFRAMES = (1, 5, 15, 30, 60, 240)

#: Every number the Algo reads, and what it is when nothing was typed.
#: Per ladder: a gold basis and an oil differential do not stretch the
#: same way. The take-profit is NOT here — it is the ladder's existing
#: `tp_target_pct_of_margin`, so the exit signal and the TP on the Exit
#: panel are one number, not two that can disagree.
DEFAULT_PARAMS = {
    'entry_z': 2.5,
    #: Which way the Algo may ENTER: BOTH, H_TO_L (sell the spread
    #: only) or L_TO_H (buy it only). Exits are never restricted — a
    #: position on either side always gets out.
    'direction': 'BOTH',
    'timeframe_min': 15,
    'length': 20,
    'confirm_ticks': 3,
    #: No entry signal past this |z|: that is a blow-out, not a stretch.
    #: 0 = no cap.
    'max_entry_z': 3.5,
    #: RE-ENTRY: do not sell the touch of the band — wait for the spread
    #: to come BACK inside it. A side is ARMED when its stretch reaches
    #: the entry z, and enters when it falls back by `reentry_back` (2.0
    #: armed, 1.5 enters). A trend rides the band and never comes back,
    #: so it gives no entry; a range does, a little later. Armed is lost
    #: if the spread reaches the mean first.
    'reentry_on': True,
    'reentry_back': 0.5,
    #: The re-entry WINDOW: how much of the way from the entry level back
    #: to the mean still counts as an entry, in %. 50: entry z 2.0 and
    #: back 0.5 enter between 1.50 and 0.75 - past 0.75 the side
    #: disarms. Without it every z from 1.50 down to 0 was an entry: a
    #: spread armed hours ago signalled at +0.05, with nothing left to
    #: revert. 100 is that old, open window.
    'reentry_window_pct': 50.0,
    #: TREND DIRECTION: when the band's middle (the EMA) has moved more
    #: than `trend_sigma` sigma over the last `trend_lookback_min`, no
    #: entry AGAINST it — no H to L while it rises, no L to H while it
    #: falls. The other side stays open.
    'trend_on': True,
    'trend_sigma': 1.0,
    'trend_lookback_min': 120,
    #: CALM MARKET: no new entry, on either side, while the two legs'
    #: price ratio has moved `calm_pct` % or more over the last
    #: `calm_days` days. A pair that has re-rated that far in a week is
    #: trending on news, and a band fitted to the last hours keeps
    #: fading it. Measured on 1-hour bars of both legs; a move that
    #: cannot be measured BLOCKS, as every filter does. Exits are never
    #: held back.
    'calm_on': False,
    'calm_pct': 2.0,
    'calm_days': 7.0,
    #: COINTEGRATION GATE: is the spread mean-reverting at all this week?
    #: Over the last `coint_days` days of 15-minute closes of the spread
    #: (leg B - beta x leg A), an ADF test - the change in the spread
    #: against its last level - and the half-life it implies. PASS when
    #: the test's t is below `coint_adf` (-2.86 is 95 % confidence) and
    #: the half-life is at most `coint_hl_max_h` hours. Always measured
    #: and shown on the Coint chip; it holds back new entries, on either
    #: side, only with `coint_on` - and then, as every filter does, an
    #: unmeasured gate BLOCKS. Exits are never held back.
    'coint_on': False,
    'coint_days': 7.0,
    'coint_adf': -2.86,
    'coint_hl_max_h': 24.0,
    #: No entry signal in the last this-many minutes before the session
    #: cutoff, or after it. 0 = off.
    'cutoff_buffer_min': 20,
    #: No entry signal for this long after an exit signal or a close.
    'cooldown_min': 5,
    #: WARM-UP: no entry until the Algo has watched this many minutes of
    #: LIVE prices since it was turned on. The band can be full at once
    #: from MT5's history, but history is not this session's tape: a
    #: feed that has not been watched has not been checked. Time with no
    #: price (a leg down, the market shut) does not count. 0 = off.
    'warmup_min': 90,
    #: The STOP LOSS, as a percentage of the margin one spread ties up —
    #: the mirror of the take-profit, measured from the same break-even.
    #: ON by default at the take-profit's own 2%: a signal that says
    #: where to get out in profit and never where to get out in a loss
    #: is half an exit.
    'stop_loss_on': True,
    'stop_loss_pct': 2.0,
    #: How the stop and the target are SIZED: MARGIN (a % of the margin
    #: the trade ties up - the stop above, the ladder's TP % for the
    #: target) or ATR (a multiple of the spread's average true range,
    #: close to close, on the Algo's own candles). ATR sizes itself to
    #: the market: wider when the spread is busy, tighter when quiet.
    #: Either way it is measured from break-even and frozen at entry.
    'stop_mode': 'MARGIN',
    'target_mode': 'MARGIN',
    'atr_period': 14,
    'atr_stop_mult': 2.0,
    'atr_target_mult': 1.5,
    #: Show the SL <- entry -> TP bar while a position is on.
    'progress_bar': True,
    #: What ONE Algo trade is, in spreads (one spread = the ladder's
    #: Leg A lots / Leg B lots). Its own number, so a trader changing the
    #: keypad cannot resize the Algo by accident.
    'algo_qty': 1.0,
    #: How ONE Algo trade is sized: QTY (the number above) or MARGIN -
    #: the TOTAL margin the trade may tie up at OKX, both legs together,
    #: split between the legs by beta. In MARGIN the desk works out the
    #: Qty from it on every poll (live prices and OKX's leverage), and
    #: everything that reads the Algo's Qty reads that one.
    'algo_size_by': 'QTY',
    'algo_margin': 0.0,
    # The day's limits. Any one of them stops ENTRIES for the rest of
    # the broker's day, and says which; exits always carry on. 0 = off.
    'max_trades_day': 10,
    #: In money, the session's Algo P&L — closed plus open — at or below
    #: minus this. Off until a desk sets its own number.
    'daily_loss_limit': 0.0,
    'max_losses_row': 3,
    # The entry FILTERS (see `algofilters`). Each must clear before an
    # entry, in dry run and LIVE alike; collecting candles always blocks.
    #: Edge: expected capture (capture_frac x |z| x sigma, in money) must
    #: be at least edge_multiple x the round-trip cost.
    'edge_on': True,
    'edge_multiple': 1.5,
    'edge_capture_frac': 0.5,
    #: Regime: no entry while the spread is TRENDING.
    'regime_on': True,
    'regime_er_max': 0.6,
    'regime_min_crossings': 4,
    #: Probability / EV — WITHDRAWN for now. It priced the chance of
    #: reaching the mean before the z-stop (4.0), not the Algo's real TP
    #: before its real SL, so it read ~99% on every entry and gated
    #: nothing. Forced off in `clean_params`; the arithmetic stays in
    #: `algofilters` for when it is rebuilt on the real exits.
    'prob_on': False,
    'min_win_prob': 0.60,
    'min_ev': 0.0,
    #: Half-life band in MINUTES: no entry when the spread reverts faster
    #: than the floor (noise) or slower than the ceiling. 0 = that end off.
    'half_life_min_min': 0.0,
    'half_life_max_min': 0.0,
    # The optional exits. BACK TO MEAN is ON: a mean that comes before
    # the TP is where the reversion this desk trades has finished, and a
    # spread that touched it and turned gave the profit back (ETH vs BTC,
    # 23 Nov). Taken only at or past break-even. The z-stop and the time
    # stop stay OFF until a ladder asks.
    'stop_z_on': False,
    'stop_z': 4.0,
    'reversion_on': True,
    'time_stop_on': False,
    'time_stop_candles': 20,
    # -- the ADD ------------------------------------------------------------
    #: One more trade on the SAME side while the first is still on: the
    #: spread ran on past the entry (ETH vs BTC, 23 Nov: short at -18.5,
    #: a news spike to +4, back to -12), armed again and came back
    #: inside the band. The add is taken on the normal re-entry signal -
    #: the reversion, never the breakout - with every entry filter, and
    #: only once the spread is `add_sigma` sigma beyond the trade it adds
    #: to. It is its own trade: its own break-even, TP, stop and mean
    #: exit, from its own fill. At most `max_adds` of them.
    'add_on': True,
    'add_sigma': 2.0,
    'max_adds': 1,
    #: The ADD's own size: SAME as the trade (whatever sizes it), a QTY
    #: of its own (`add_qty`), or a TOTAL MARGIN of its own
    #: (`add_margin`, both legs together - the desk works the Qty out
    #: from it on every poll, as it does for the trade, into `add_qty`).
    'add_size_by': 'SAME',
    'add_qty': 0.0,
    'add_margin': 0.0,
}

#: How the add is sized.
ADD_SIZE_BY = ('SAME', 'QTY', 'MARGIN')


def add_quantity(params):
    """The Qty ONE add goes on at, or None when it is not set (a Qty or
    margin of its own that is 0, or a margin too small for the smallest
    size)."""
    if params.get('add_size_by', 'SAME') == 'SAME':
        return params['algo_qty']
    qty = params.get('add_qty') or 0.0
    return qty if qty > 0 else None

#: The exit settings a SIDE can have its own value of. Blank (None) is
#: the ladder's own value - which, for `tp_pct`, is the ladder's TP % of
#: margin. `stop_loss_on` stays one switch for both sides: a stop is a
#: protection, not a per-side preference.
SIDE_KEYS = ('stop_mode', 'target_mode', 'stop_loss_pct', 'atr_stop_mult',
             'atr_target_mult', 'tp_pct')
SIDES = {'SELL': 'sell', 'BUY': 'buy'}
for _key in SIDE_KEYS:
    for _suffix in SIDES.values():
        DEFAULT_PARAMS[f'{_key}_{_suffix}'] = None


def _side_base(key):
    """`stop_mode_sell` -> `stop_mode`; any other key -> None."""
    for suffix in SIDES.values():
        if key.endswith('_' + suffix) and key[:-len(suffix) - 1] in SIDE_KEYS:
            return key[:-len(suffix) - 1]
    return None


def for_side(params, side):
    """The settings ONE side trades on: the ladder's, with that side's
    own exit values laid over them where it has any. `tp_pct` is the
    side's TP % of margin, or None for the ladder's."""
    suffix = SIDES.get(getattr(side, 'value', side))
    out = dict(params)
    out['tp_pct'] = None
    if suffix is None:
        return out
    for key in SIDE_KEYS:
        value = params.get(f'{key}_{suffix}')
        if value is not None:
            out[key] = value
    return out


_BOOLS = ('stop_z_on', 'reversion_on', 'time_stop_on', 'stop_loss_on',
          'progress_bar', 'edge_on', 'regime_on', 'prob_on', 'reentry_on',
          'trend_on', 'calm_on', 'coint_on', 'add_on')
_INTS = ('timeframe_min', 'length', 'confirm_ticks', 'time_stop_candles',
         'max_trades_day', 'max_losses_row', 'regime_min_crossings',
         'atr_period', 'max_adds')

#: How a stop or a target is sized.
LEVEL_MODES = ('MARGIN', 'ATR')

#: The calm filter's longest look-back: 30 days of 1-hour bars is 720 of
#: each leg, a few pages of history.
CALM_DAYS_MAX = 30.0


#: The cointegration gate's longest look-back: 30 days of 15-minute bars
#: is 2,880 of each leg, about thirty pages of history.
COINT_DAYS_MAX = 30.0


#: How one Algo trade is sized.
SIZE_BY = ('QTY', 'MARGIN')


def qty_for_margin(total_margin, margin_per_qty, step=0.01):
    """The Qty whose margin, both legs together, is at most
    `total_margin`: rounded DOWN to `step`, so a trade never ties up more
    than it was given. None when either is unknown or the margin is too
    small for one step."""
    try:
        total, per = float(total_margin), float(margin_per_qty)
    except (TypeError, ValueError):
        return None
    if total <= 0 or per <= 0:
        return None
    steps = math.floor(total / per / step + 1e-9)
    return round(steps * step, 6) if steps >= 1 else None


#: The directions an entry may take, and the side each one is.
DIRECTIONS = {'BOTH': ('SELL', 'BUY'), 'H_TO_L': ('SELL',),
              'L_TO_H': ('BUY',)}


def clean_params(raw):
    """The Algo's settings, every one present and of the right type.

    Blank means the default, never zero: a blank entry z read as 0
    would signal on every tick. A value that will not read is the
    default too — and the save that sent it is told by `check_params`,
    which the settings path calls first.
    """
    out = dict(DEFAULT_PARAMS)
    for key, value in (raw or {}).items():
        if key not in DEFAULT_PARAMS or value in (None, ''):
            continue
        try:
            if key == 'direction':
                chosen = str(value).strip().upper()
                if chosen in DIRECTIONS:
                    out[key] = chosen
                continue
            if key == 'algo_size_by':
                chosen = str(value).strip().upper()
                if chosen in SIZE_BY:
                    out[key] = chosen
                continue
            if key == 'add_size_by':
                chosen = str(value).strip().upper()
                if chosen in ADD_SIZE_BY:
                    out[key] = chosen
                continue
            if key in ('stop_mode', 'target_mode') or \
                    _side_base(key) in ('stop_mode', 'target_mode'):
                chosen = str(value).strip().upper()
                if chosen in LEVEL_MODES:
                    out[key] = chosen
                continue
            if key in _BOOLS:
                out[key] = (value if isinstance(value, bool) else
                            str(value).strip().lower()
                            in ('1', 'true', 'yes', 'on'))
            elif key in _INTS:
                out[key] = int(float(value))
            else:
                out[key] = float(value)
        except (TypeError, ValueError):
            continue
    if out['timeframe_min'] not in TIMEFRAMES:
        out['timeframe_min'] = DEFAULT_PARAMS['timeframe_min']
    out['length'] = max(2, out['length'])
    out['confirm_ticks'] = max(1, out['confirm_ticks'])
    out['time_stop_candles'] = max(1, out['time_stop_candles'])
    # Withdrawn: a config saved while it was offered must not keep it
    # filtering trades from behind a screen that no longer shows it.
    out['prob_on'] = False
    if out['entry_z'] <= 0:
        out['entry_z'] = DEFAULT_PARAMS['entry_z']
    # Re-entry happens INSIDE the band and above the mean: never at or
    # past the mean, where there is nothing left to revert.
    out['reentry_back'] = min(max(out['reentry_back'], 0.05),
                              out['entry_z'] * 0.9)
    out['reentry_window_pct'] = min(max(out['reentry_window_pct'], 5.0),
                                    100.0)
    if out['trend_lookback_min'] <= 0:
        out['trend_lookback_min'] = DEFAULT_PARAMS['trend_lookback_min']
    if out['calm_pct'] <= 0:
        out['calm_pct'] = DEFAULT_PARAMS['calm_pct']
    if out['calm_days'] <= 0:
        out['calm_days'] = DEFAULT_PARAMS['calm_days']
    out['calm_days'] = min(out['calm_days'], CALM_DAYS_MAX)
    if out['coint_days'] <= 0:
        out['coint_days'] = DEFAULT_PARAMS['coint_days']
    out['coint_days'] = min(out['coint_days'], COINT_DAYS_MAX)
    if out['coint_adf'] >= 0:
        out['coint_adf'] = DEFAULT_PARAMS['coint_adf']
    if out['coint_hl_max_h'] <= 0:
        out['coint_hl_max_h'] = DEFAULT_PARAMS['coint_hl_max_h']
    if out['algo_qty'] <= 0:
        out['algo_qty'] = DEFAULT_PARAMS['algo_qty']
    out['atr_period'] = max(2, out['atr_period'])
    out['max_adds'] = max(0, out['max_adds'])
    if out['add_sigma'] <= 0:
        out['add_sigma'] = DEFAULT_PARAMS['add_sigma']
    for key in ('atr_stop_mult', 'atr_target_mult'):
        if out[key] <= 0:
            out[key] = DEFAULT_PARAMS[key]
    # A side's own number that is not above 0 is no override at all -
    # never a stop or target of zero.
    for key in list(out):
        if _side_base(key) not in (None, 'stop_mode', 'target_mode') and \
                out[key] is not None and out[key] <= 0:
            out[key] = None
    return out


def check_params(raw):
    """What is WRONG with typed Algo settings, in words, or []."""
    problems = []
    for key, value in (raw or {}).items():
        if key not in DEFAULT_PARAMS:
            problems.append(f'{key} is not an Algo setting')
            continue
        if value in (None, '') or key in _BOOLS:
            continue
        if key == 'direction':
            if str(value).strip().upper() not in DIRECTIONS:
                problems.append(f'direction {value!r} — choose BOTH, '
                                f'H_TO_L or L_TO_H')
            continue
        if key == 'algo_size_by':
            if str(value).strip().upper() not in SIZE_BY:
                problems.append(f'size by {value!r} — choose QTY or MARGIN')
            continue
        if key == 'add_size_by':
            if str(value).strip().upper() not in ADD_SIZE_BY:
                problems.append(f'add size by {value!r} — choose SAME, QTY '
                                f'or MARGIN')
            continue
        if key in ('stop_mode', 'target_mode') or \
                _side_base(key) in ('stop_mode', 'target_mode'):
            if str(value).strip().upper() not in LEVEL_MODES:
                problems.append(f'{key} {value!r} — choose MARGIN or ATR')
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            problems.append(f'{key}: {value!r} is not a number')
            continue
        if key == 'timeframe_min' and int(number) not in TIMEFRAMES:
            problems.append(f'timeframe {value} min — choose one of '
                            + ', '.join(str(t) for t in TIMEFRAMES))
        elif key == 'entry_z' and number <= 0:
            problems.append('entry z must be above 0')
        elif key == 'algo_qty' and number <= 0:
            problems.append('Algo qty must be above 0')
        elif key == 'reentry_back' and number <= 0:
            problems.append('re-entry must be above 0 — how far back '
                            'inside the band, in z')
        elif key == 'reentry_window_pct' and not 0 < number <= 100:
            problems.append('re-entry window must be above 0 and at most '
                            '100 % of the way back to the mean')
        elif key == 'trend_sigma' and number <= 0:
            problems.append('trend filter sigma must be above 0')
        elif key == 'calm_pct' and number <= 0:
            problems.append('calm filter % must be above 0')
        elif key == 'calm_days' and not 0 < number <= CALM_DAYS_MAX:
            problems.append(f'calm filter days must be above 0 and at '
                            f'most {CALM_DAYS_MAX:g}')
        elif key == 'coint_days' and not 0 < number <= COINT_DAYS_MAX:
            problems.append(f'cointegration gate days must be above 0 and '
                            f'at most {COINT_DAYS_MAX:g}')
        elif key == 'coint_adf':
            if number >= 0:
                problems.append('cointegration gate t must be below 0 - '
                                '-2.86 is 95 % confidence')
        elif key == 'coint_hl_max_h' and number <= 0:
            problems.append('cointegration gate half-life must be above 0 '
                            'hours')
        elif key == 'add_sigma' and number <= 0:
            problems.append('add distance must be above 0 sigma')
        elif key == 'atr_period' and number < 2:
            problems.append('ATR period must be 2 candles or more')
        elif _side_base(key) is not None and number <= 0:
            problems.append(f'{key.replace("_", " ")} must be above 0 - '
                            f'leave it blank for the ladder\'s own')
        elif key in ('atr_stop_mult', 'atr_target_mult') and number <= 0:
            problems.append(f'{key.replace("_", " ")} must be above 0')
        elif number < 0:
            problems.append(f'{key} cannot be negative')
    return problems


def zscore(value, mean, sigma):
    """(value - mean) / sigma, or None when any of them is unmeasured."""
    if value is None or mean is None or not sigma:
        return None
    return (float(value) - float(mean)) / float(sigma)


_POSITION_DISPLAY = ('quantity', 'opened_at', 'age_sec', 'source',
                     'entry_atr', 'stop_mode', 'target_mode',
                     'tp_money', 'sl_money', 'atr_stop_mult',
                     'atr_target_mult',
                     'leg_a_side', 'leg_a_entry', 'leg_a_now',
                     'leg_b_side', 'leg_b_entry', 'leg_b_now',
                     # Fills read as one position (`combined.py`): the
                     # panel lists them and the lots behind each leg.
                     'leg_a_volume', 'leg_b_volume', 'combined',
                     'position_ids', 'fills', 'close_covered',
                     # What the net P&L is a percent OF: both legs'
                     # notional and the margin the position ties up.
                     'notional', 'margin', 'pnl_pct_notional',
                     'pnl_pct_margin',
                     # The margin both legs tied up at entry, and where
                     # that figure came from: the P&L's share of it.
                     'entry_margin', 'entry_margin_source')


def reentry_window(p):
    """(enters at, window ends at), as |z|, for re-entry: 2.0 armed,
    back 0.5, window 50 % -> (1.50, 0.75)."""
    back_at = p['entry_z'] - p['reentry_back']
    return back_at, back_at * (1.0 - p['reentry_window_pct'] / 100.0)


class AlgoSignal:
    """One ladder's Algo: it watches, decides, and says so.

    `evaluate` is called on every poll with what the coordinator already
    has — the market, the band, the ladder's open positions and the
    gates — and returns what the Algo says NOW, plus the INTENTS that
    became true on this call. An intent is reported once, on the edge
    where it becomes true, so the record is one line per signal and not
    one per poll.
    """

    def __init__(self, params=None):
        self.params = clean_params(params)
        self._streak = {'BUY': 0, 'SELL': 0}
        self._last_quote = None
        self._entry_live = None          # the side whose signal is showing
        self._exits_live = {}            # position id -> reason showing
        self._known = set()              # position ids seen last call
        self._cooldown_until = None
        #: Re-entry: which sides have stretched to the entry z and are
        #: waiting for the spread to come back inside.
        self._armed = {'BUY': False, 'SELL': False}
        #: The ADD's yardstick: how far the spread has gone past the
        #: entry while a side is held - the LOWEST offer while long, the
        #: HIGHEST bid while short (the price an add would trade at).
        #: None while that side is flat.
        self._extreme = {'BUY': None, 'SELL': None}

    def evaluate(self, now, md, stats, positions=(), gates=None):
        """What the Algo says, and what it decided on this call.

        - `now`: seconds, on the clock the cooldown and the time stop
          are measured on.
        - `md`: the pair's market — `short_spread` (what a sell
          receives), `long_spread` (what a buy pays), `mid_spread`,
          `quote_id`. None when a leg has no price.
        - `stats`: `bands.SpreadCandles.stats()`.
        - `positions`: this ladder's OPEN positions, each {position_id,
          side, entry_spread, opened_at, break_even, tp, sl, net_pnl}.
          `tp` or `sl` None means that level is not priced (or the stop
          is off), and no exit is signalled on a number that does not
          exist.
        - `gates`: {'health': why the price cannot be trusted, or None;
          'warmup': {sec, need_sec, done} — live time watched since the
          Algo was turned on; no entry until it is done;
          'cutoff_min': minutes to the session cutoff, negative past
          it, None unmeasured; 'session': why this ladder's own hours
          hold an entry (closed, or its daily break), or None; 'halt': a day's limit that has been hit,
          in words, or None; 'entry_check': f(side, z) -> why a
          stretch that HAS confirmed may still not be entered (the
          filters), or None}.
        """
        p = self.params
        gates = gates or {}
        stats = stats or {}
        positions = list(positions or ())
        ready = bool(stats.get('ready'))
        mean = stats.get('mean') if ready else None
        sigma = stats.get('sigma') if ready else None
        band = None if not ready else p['entry_z'] * sigma
        body = {
            'algo': ALGO, 'params': dict(p),
            'ready': ready, 'count': stats.get('count'),
            'needed': stats.get('needed'), 'note': stats.get('note'),
            'mean': mean, 'sigma': sigma,
            'upper': None if band is None else mean + band,
            'lower': None if band is None else mean - band,
            'z_buy': None, 'z_sell': None, 'z_mid': None,
            'state': 'WATCHING', 'signal': None, 'blocked': None,
            'health': gates.get('health'),
            'cooldown_sec': None, 'positions': [], 'intents': [],
            'warmup': gates.get('warmup')}
        short = (md or {}).get('short_spread')
        long_ = (md or {}).get('long_spread')
        if md and ready:
            body['z_sell'] = zscore(short, mean, sigma)
            body['z_buy'] = zscore(long_, mean, sigma)
            body['z_mid'] = zscore(md.get('mid_spread'), mean, sigma)

        # A position that has gone since the last call starts the
        # cooldown: whatever closed it, the next entry waits.
        current = {pos['position_id'] for pos in positions}
        if self._known - current:
            self._start_cooldown(now)
        self._known = current
        for gone in set(self._exits_live) - current:
            del self._exits_live[gone]

        fresh = self._fresh_quote(md)
        # A price the feed guards hold back - a stale leg, a spread that
        # jumped - is not one the Algo may ARM on either. Arming is half
        # the entry: a glitch that put one leg's old price against the
        # other's new one read as a 7-sigma stretch, armed re-entry, and
        # the first real price back inside the window would have been
        # taken as the stretch coming back. It only ever withheld the
        # ENTRY, so the arming survived the glitch.
        trusted = bool(md) and not gates.get('health') and \
            not md.get('jump_reason')
        self._count(body, fresh, trusted)
        self._track_extreme(md, positions, trusted)

        for pos in positions:
            body['positions'].append(self._judge_exit(now, md, pos, body))

        if self._cooldown_until is not None and now < self._cooldown_until:
            body['cooldown_sec'] = self._cooldown_until - now

        if positions:
            if any(row['exit'] for row in body['positions']):
                body['state'] = 'EXIT'
                self._entry_live = None
                return body
            add = self._add_room(positions, body)
            body['add'] = add
            if add.get('side') is None:
                body['state'] = 'IN_POSITION'
                self._entry_live = None
                return body
            # THE ADD: the normal entry, on this side only, held back
            # until the spread is far enough past the trade it adds to.
            self._judge_entry(body, md, gates, only=add['side'],
                              beyond=add)
            if body['state'] != 'SIGNAL':
                # Still a ladder IN a position: what the add waits on is
                # said beside it, not instead of it.
                add['waiting'] = body.pop('blocked', None) or (
                    'confirming' if body['state'] == 'CONFIRMING'
                    else None)
                body.pop('blocked_side', None)
                body.pop('blocked_z', None)
                body['state'] = 'IN_POSITION'
            else:
                body['intents'][-1]['add'] = True
            return body

        self._judge_entry(body, md, gates)
        return body

    def _track_extreme(self, md, positions, trusted):
        """The furthest the spread has gone past the entry on each held
        side, on trusted prices only (a glitch is not a move)."""
        held = {pos.get('side') for pos in positions}
        for side, key, further in (('BUY', 'long_spread', min),
                                   ('SELL', 'short_spread', max)):
            if side not in held:
                self._extreme[side] = None
                continue
            price = (md or {}).get(key)
            if price is None or not trusted:
                continue
            seen = self._extreme[side]
            self._extreme[side] = (float(price) if seen is None
                                   else further(seen, float(price)))

    def _add_room(self, positions, body):
        """May the Algo ADD to what it holds, and where - {'side', 'beyond'
        (the spread an add must reach), 'count'} - or {'why': ...}.

        Only on the side every open position is on; only while fewer
        than 1 + `max_adds` are open; and only `add_sigma` sigma past the
        furthest entry (above it for a short, below it for a long)."""
        p = self.params
        if not p['add_on'] or p['max_adds'] < 1:
            return {'why': 'adding is off'}
        sides = {pos.get('side') for pos in positions}
        if len(sides) != 1:
            return {'why': 'positions on both sides'}
        side = sides.pop()
        if side not in DIRECTIONS.get(p['direction'], DIRECTIONS['BOTH']):
            return {'why': 'this side does not enter here'}
        adds = len(positions) - 1
        if adds >= p['max_adds']:
            return {'why': f'{adds} add(s) on - the most', 'count': adds}
        entries = [float(pos['entry_spread']) for pos in positions
                   if pos.get('entry_spread') is not None]
        sigma = body.get('sigma')
        if not entries or not sigma:
            return {'why': 'no entry or sigma to measure from'}
        sign = 1.0 if side == 'SELL' else -1.0
        furthest = max(entries) if side == 'SELL' else min(entries)
        line = furthest + sign * p['add_sigma'] * float(sigma)
        # HOW FAR IT WENT, not where it is now: the add follows a spread
        # that ran add_sigma past the entry and is coming back - and the
        # come-back is near the entry band by its nature, so judging the
        # re-entry price itself against the line meant it never added.
        extreme = self._extreme.get(side)
        reached = extreme is not None and (extreme >= line if side == 'SELL'
                                           else extreme <= line)
        return {'side': side, 'count': adds, 'beyond': line,
                'extreme': extreme, 'reached': reached,
                'entry': furthest}

    # -- entry ------------------------------------------------------------

    def _fresh_quote(self, md):
        """Is this a NEW price, or the same one polled again?

        "Three ticks in a row" means three prices. A poll that finds the
        same quote is not a second confirmation of it.
        """
        if not md:
            self._last_quote = None
            return False
        quote = md.get('quote_id')
        if quote is None:
            return True
        if quote == self._last_quote:
            return False
        self._last_quote = quote
        return True

    def _count(self, body, fresh, trusted=True):
        p = self.params
        entry = p['entry_z']
        z_sell, z_buy = body['z_sell'], body['z_buy']
        if p['reentry_on']:
            back_at, floor = reentry_window(p)
            # Armed by the stretch; disarmed once the spread is through
            # the window's far edge - it came back too far, too fast, to
            # leave anything worth trading (at 100 % that edge is the
            # mean, as it always was).
            # Only on a price the desk would trade on: a guarded one
            # neither arms nor disarms. It can still confirm an arming
            # it did not make, and the entry it confirms is then held
            # back by the same guard, in its words.
            if z_sell is not None and trusted:
                if z_sell >= entry:
                    self._armed['SELL'] = True
                elif z_sell <= floor:
                    self._armed['SELL'] = False
            if z_buy is not None and trusted:
                if z_buy <= -entry:
                    self._armed['BUY'] = True
                elif z_buy >= -floor:
                    self._armed['BUY'] = False
            # The entry is the way back IN: inside the band, inside the
            # window - never near the mean.
            hits = {'SELL': (self._armed['SELL'] and z_sell is not None
                             and floor < z_sell <= back_at),
                    'BUY': (self._armed['BUY'] and z_buy is not None
                            and -back_at <= z_buy < -floor)}
        else:
            self._armed = {'BUY': False, 'SELL': False}
            hits = {'SELL': z_sell is not None and z_sell >= entry,
                    'BUY': z_buy is not None and z_buy <= -entry}
        body['armed'] = dict(self._armed)
        for side, hit in hits.items():
            if not hit:
                self._streak[side] = 0
            elif fresh:
                self._streak[side] += 1
        body['streak'] = dict(self._streak)

    def _judge_entry(self, body, md, gates, only=None, beyond=None):
        """`only`: the one side that may enter (an ADD); `beyond`: the
        add's {'beyond': spread} it must be past."""
        p = self.params
        side = None
        allowed = DIRECTIONS.get(p['direction'], DIRECTIONS['BOTH'])
        for candidate in ('SELL', 'BUY'):
            if only is not None and candidate != only:
                continue
            if candidate not in allowed:
                # This ladder only enters the other way. The stretch is
                # still shown; it is just not an entry here.
                continue
            if self._streak[candidate] >= p['confirm_ticks']:
                side = candidate
        blocked = self._entry_gate(body, md, gates, side)
        if not blocked and side is not None and beyond is not None:
            price = md.get('short_spread' if side == 'SELL'
                           else 'long_spread')
            line, entry = beyond['beyond'], beyond['entry']
            if not beyond.get('reached'):
                past = '\u2265' if side == 'SELL' else '\u2264'
                went = beyond.get('extreme')
                blocked = (f'add: the spread has not gone '
                           f'{p["add_sigma"]:g} sigma past the entry yet '
                           f'(needs {past} {line:.4f}'
                           + (f', furthest {went:.4f}' if went is not None
                              else '') + ')')
            elif price is None or (price < entry if side == 'SELL'
                                   else price > entry):
                # An add only ever IMPROVES the average: never a worse
                # price than the trade it adds to.
                blocked = (f'add: {price:.4f} is a worse price than the '
                           f'entry {entry:.4f}' if price is not None
                           else 'add: no price to add at')
        if side is None:
            self._entry_live = None
            if blocked:
                body['state'] = 'BLOCKED'
                body['blocked'] = blocked
            elif any(self._streak.values()):
                body['state'] = 'CONFIRMING'
            return
        if blocked:
            body['state'] = 'BLOCKED'
            body['blocked'] = blocked
            # A signal that WOULD have entered: the side and z it was
            # held back at, for "Last signal blocked".
            body['blocked_side'] = side
            body['blocked_z'] = (body['z_sell'] if side == 'SELL'
                                 else body['z_buy'])
            self._entry_live = None
            return
        body['state'] = 'SIGNAL'
        body['signal'] = side
        if self._entry_live != side:
            self._entry_live = side
            # An arming is spent by the entry it gave.
            self._armed[side] = False
            body['armed'] = dict(self._armed)
            z = body['z_sell'] if side == 'SELL' else body['z_buy']
            body['intents'].append({
                'action': 'ENTER', 'side': side, 'z': z,
                'spread': md.get('short_spread' if side == 'SELL'
                                 else 'long_spread'),
                'mid_spread': md.get('mid_spread'),
                'mean': body['mean'], 'sigma': body['sigma'],
                'upper': body['upper'], 'lower': body['lower'],
                'entry_z': p['entry_z']})

    def _entry_gate(self, body, md, gates, side):
        """Why an entry is held back now, in words, or None."""
        p = self.params
        if not md:
            return 'no price on one leg'
        if gates.get('health'):
            return gates['health']
        if gates.get('size'):
            # The Algo qty cannot be traded at all: say so all the time,
            # not only at the moment an order would have been refused.
            return 'Algo qty: ' + gates['size']
        if gates.get('halt'):
            # A day's limit: the trades, the loss, the losing run.
            return gates['halt']
        if not body['ready']:
            return (body.get('note') or
                    f"collecting candles {body.get('count') or 0}"
                    f"/{body.get('needed')}")
        warmup = gates.get('warmup')
        if warmup and not warmup.get('done'):
            # Whole minutes DONE, as the panel's bar counts them: a
            # half-minute is not "1 of 90" here and "0/90" beside it.
            return (f"warming up: {int(warmup['sec'] // 60)} of "
                    f"{round(warmup['need_sec'] / 60.0)} min of live "
                    f"prices watched")
        if body.get('cooldown_sec'):
            return f"cooldown {_mmss(body['cooldown_sec'])}"
        if gates.get('session'):
            return gates['session']
        levels = gates.get('levels')
        if isinstance(levels, dict):
            # Each side has its own exits, so its own answer. With no
            # signal yet, only a block on BOTH sides holds the ladder.
            levels = (levels.get(side) if side is not None else
                      (levels.get('SELL') if levels.get('SELL') and
                       levels.get('BUY') else None))
        if levels:
            return levels
        buffer_min = p['cutoff_buffer_min']
        cutoff = gates.get('cutoff_min')
        if buffer_min and cutoff is not None and cutoff <= buffer_min:
            return ('past the session cutoff' if cutoff <= 0 else
                    f'{cutoff:.0f} min to the session cutoff')
        if side is not None and p['max_entry_z']:
            z = body['z_sell'] if side == 'SELL' else body['z_buy']
            if z is not None and abs(z) > p['max_entry_z']:
                return (f'z {z:+.2f} is past the {p["max_entry_z"]:g} cap — '
                        f'a blow-out, not a stretch')
        check = gates.get('entry_check')
        if side is not None and check is not None:
            # The filters — edge, regime, probability, half-life — judged
            # at the z this entry would actually be taken at.
            z = body['z_sell'] if side == 'SELL' else body['z_buy']
            return check(side, z)
        return None

    def entry_failed(self, now):
        """An entry that was SENT and did not go on. The cooldown starts,
        and the signal may fire again after it — not on the next poll,
        which would send the same refused order three times a second."""
        self._entry_live = None
        self._start_cooldown(now)

    def entry_unfilled(self, side, now, pause_sec):
        """An entry that was ACCEPTED and then went on as nothing - its
        maker legs were not filled in time. The signal was not spent: the
        side is armed again, and may enter again after `pause_sec`
        (shorter than the cooldown, which is for a trade that happened).
        Whether it still should is judged afresh: if the spread has come
        back past the window, the next quote disarms it as usual."""
        self._entry_live = None
        if side in self._armed:
            self._armed[side] = True
            self._streak[side] = 0
        if pause_sec:
            self._cooldown_until = now + float(pause_sec)

    def forget(self, position_id):
        """A position taken out of this Algo's sight without closing
        (PARKED): it is no longer one it knows, so its going is not an
        exit and starts no cooldown. An averaged row it was part of is
        forgotten too - what is left of it is simply seen afresh."""
        wanted = str(position_id)

        def part_of(known):
            text = str(known)
            if text == wanted:
                return True
            return text.startswith('AVG:') and \
                wanted in text[len('AVG:'):].split('+')
        self._known = {k for k in self._known if not part_of(k)}
        for known in [k for k in self._exits_live if part_of(k)]:
            del self._exits_live[known]

    def exit_failed(self, position_id):
        """An exit that was sent and did not close: report it again, so
        it is retried. The desk paces the retries."""
        self._exits_live.pop(position_id, None)

    def _start_cooldown(self, now):
        minutes = self.params['cooldown_min']
        if minutes:
            self._cooldown_until = now + 60.0 * minutes

    # -- exit -------------------------------------------------------------

    def _judge_exit(self, now, md, pos, body):
        """Should THIS position come off, and why. Never gated."""
        p = self.params
        side = pos.get('side')
        closing = (md or {}).get('short_spread' if side == 'BUY'
                                 else 'long_spread')
        z_close = zscore(closing, body['mean'], body['sigma'])
        tp = pos.get('tp')
        sl = pos.get('sl')
        be = pos.get('break_even')
        entry = pos.get('entry_spread')
        row = {'position_id': pos['position_id'], 'side': side,
               'entry_spread': entry, 'closing_spread': closing,
               'z_close': z_close, 'tp': tp, 'sl': sl, 'break_even': be,
               'net_pnl': pos.get('net_pnl'), 'exit': None,
               'progress': progress(side, entry, closing, tp, sl)}
        # What the panel shows about the position itself — its size, its
        # age and each leg's fill — passes through untouched. Dropping it
        # made the panel fall back to "1.00 spread(s)" for a 0.5 position.
        for name in _POSITION_DISPLAY:
            if name in pos:
                row[name] = pos[name]
        reason = None
        if closing is not None and sl is not None and (
                closing <= sl if side == 'BUY' else closing >= sl):
            reason = 'STOP_LOSS'
        elif closing is not None and tp is not None and (
                closing >= tp if side == 'BUY' else closing <= tp):
            reason = 'PROFIT_TARGET'
        elif p['stop_z_on'] and z_close is not None and (
                z_close <= -p['stop_z'] if side == 'BUY'
                else z_close >= p['stop_z']):
            reason = 'Z_STOP'
        elif p['reversion_on'] and z_close is not None and be is not None \
                and closing is not None and (
                    (z_close >= 0 and closing >= be) if side == 'BUY'
                    else (z_close <= 0 and closing <= be)):
            reason = 'MEAN_REVERSION'
        elif p['time_stop_on'] and pos.get('opened_at') is not None and (
                now - float(pos['opened_at'])
                >= p['time_stop_candles'] * p['timeframe_min'] * 60.0):
            reason = 'TIME_STOP'
        row['exit'] = reason
        if reason is None:
            self._exits_live.pop(pos['position_id'], None)
            return row
        if self._exits_live.get(pos['position_id']) != reason:
            self._exits_live[pos['position_id']] = reason
            self._start_cooldown(now)
            body['intents'].append({
                'action': 'EXIT', 'position_id': pos['position_id'],
                'side': side, 'reason': reason, 'spread': closing,
                'z': z_close, 'entry_spread': entry,
                'break_even': be, 'tp': tp, 'sl': sl,
                'net_pnl': pos.get('net_pnl')})
        return row


def progress(side, entry, closing, tp, sl):
    """Where the closing price sits between the stop and the target.

    +1.0 is AT the take-profit, -1.0 is AT the stop loss, 0 is the
    entry; past either end it is clamped there. The two halves are
    scaled separately, because the stop and the target are rarely the
    same distance from the entry. None when the closing price or the
    entry is unknown — and a missing stop or target leaves only its own
    half unmeasured.
    """
    if closing is None or entry is None:
        return None
    sign = 1.0 if side == 'BUY' else -1.0
    gained = sign * (float(closing) - float(entry))
    if gained >= 0:
        if tp is None:
            return None
        room = sign * (float(tp) - float(entry))
        return 1.0 if room <= 0 else min(1.0, gained / room)
    if sl is None:
        return None
    room = sign * (float(entry) - float(sl))
    return -1.0 if room <= 0 else max(-1.0, gained / room)


#: The reasons an exit is signalled, in the trader's words.
EXIT_WORDS = {
    'STOP_LOSS': 'stop loss',
    'PROFIT_TARGET': 'profit target (after costs)',
    'Z_STOP': 'z-stop',
    'MEAN_REVERSION': 'back to the mean, in profit',
    'TIME_STOP': 'time stop',
}


def _mmss(seconds):
    seconds = max(0, int(math.ceil(seconds)))
    return f'{seconds // 60}:{seconds % 60:02d}'
