"""The Analysis tab: what the closed trades say, in numbers.

Ported from arrow-statarb's Analysis page and fitted to this desk —
money in the account currency, positions by ticket, a spread of
`Leg B - beta x Leg A`. Seven readings:

- **Summary**: trades, closed, net P&L, win rate.
- **Drawdown**: the equity curve's worst fall, and each trade's MAE
  (worst point against it) and MFE (best point for it).
- **Take / hold calibration**: where trades PEAKED, so the take-profit
  is set from measured peaks rather than opinion.
- **What-if-held shadow**: after an exit that was not a clean target,
  the position is marked on its own entry for an hour more — did the
  spread come back to break-even, or to the target? Often it did, and
  the exit was premature; or it did not, and the exit was right.
- **Z-score excursions**: how often the spread touches +-2 and +-3
  sigma on the Algo's own band, and how often a 2-sigma stretch comes
  all the way back to the mean.
- **Trade journal**: every round trip, entry to exit.
- (The backtest is the Algo's own, run from here.)

NOTHING HERE CAN REACH AN ORDER. It takes numbers and returns numbers;
a test keeps its imports to the standard library.

Unmeasured is not zero: a trade whose P&L or peak was never measured is
left out of the figure it would distort, and an empty set reads as a
dash, never 0.
"""

import math

#: How long a shadow keeps marking a closed position.
SHADOW_WINDOW_SEC = 3600.0


# -- while a position is open: its best and worst point ----------------------

def observe_extremes(position, net_pnl, now):
    """Fold this poll's net P&L into the position's peak and trough.

    Returns True when either moved. Minutes are from the position's own
    open. A poll with no measurable P&L changes nothing.
    """
    if net_pnl is None:
        return False
    opened = getattr(position, 'opened_at', None)
    if opened is None:
        opened = now
    minutes = round(max(0.0, now - opened) / 60.0, 1)
    changed = False
    peak = getattr(position, 'peak_pnl', None)
    if peak is None or net_pnl > peak:
        position.peak_pnl = round(float(net_pnl), 2)
        position.peak_min = minutes
        changed = True
    trough = getattr(position, 'trough_pnl', None)
    if trough is None or net_pnl < trough:
        position.trough_pnl = round(float(net_pnl), 2)
        position.trough_min = minutes
        changed = True
    return changed


# -- after a position closes: the what-if-held shadow ------------------------

def is_clean_target(close_reason):
    """A take-profit that banked: nothing for a shadow to learn."""
    return 'profit target' in str(close_reason or '').lower()


def arm_shadow(position, fees, target_net, now, window_sec=SHADOW_WINDOW_SEC):
    """A watch on a just-closed position, or None when there is nothing
    to watch: a clean target, or a position that cannot be marked."""
    if is_clean_target(getattr(position, 'close_reason', None)):
        return None
    if position.entry_spread is None or not position.spread_units:
        return None
    return {
        'position_id': position.position_id,
        'pair_key': position.pair_key,
        'side': position.side.value,
        'entry_spread': float(position.entry_spread),
        # WHOLE-position k: dollars per 1.00 of spread for all of it.
        'units': float(position.spread_units),
        'fees': float(fees or 0.0),
        'target_net': (None if not target_net else float(target_net)),
        'exit_reason': position.close_reason,
        'exit_pnl': position.realized_pnl,
        'armed_at': float(now),
        'window_sec': float(window_sec),
        'peak_net': None, 'peak_min': None,
        'reverted_be': False, 'be_min': None,
        'reverted_target': False, 'target_min': None,
        'done': False,
    }


def shadow_net(watch, closing_spread):
    """What the closed position WOULD be making now, net of commission."""
    move = float(closing_spread) - watch['entry_spread']
    if watch['side'] == 'SELL':
        move = -move
    return move * watch['units'] - watch['fees']


def update_shadow(watch, closing_spread, now):
    """Mark one watch against the price it would close at. Returns True
    when it changed. Finished at the end of its window — downtime
    included, so a restart does not leave one lingering."""
    if watch.get('done'):
        return False
    changed = False
    minutes = round(max(0.0, now - watch['armed_at']) / 60.0, 1)
    if closing_spread is not None:
        net = shadow_net(watch, closing_spread)
        if watch['peak_net'] is None or net > watch['peak_net']:
            watch['peak_net'] = round(net, 2)
            watch['peak_min'] = minutes
            changed = True
        if net >= 0 and not watch['reverted_be']:
            watch['reverted_be'] = True
            watch['be_min'] = minutes
            changed = True
        if watch['target_net'] and net >= watch['target_net'] \
                and not watch['reverted_target']:
            watch['reverted_target'] = True
            watch['target_min'] = minutes
            changed = True
    if now - watch['armed_at'] >= watch['window_sec']:
        watch['done'] = True
        changed = True
    return changed


def shadow_summary(watches):
    watches = list(watches or ())
    active = [w for w in watches if not w.get('done')]
    done = [w for w in watches if w.get('done')]
    be = [w for w in done if w.get('reverted_be')]
    target = [w for w in done if w.get('reverted_target')]
    be_mins = [w['be_min'] for w in be if w.get('be_min') is not None]
    return {
        'active': len(active), 'completed': len(done),
        'reverted_be': len(be), 'reverted_target': len(target),
        'revert_be_rate': _rate(len(be), len(done)),
        'revert_target_rate': _rate(len(target), len(done)),
        'avg_revert_min': (round(sum(be_mins) / len(be_mins), 1)
                           if be_mins else None),
        'watches': sorted(watches, key=lambda w: -w.get('armed_at', 0))[:50],
    }


# -- the Algo's band: z-score excursions -------------------------------------

class ZExcursions:
    """Touches of +-2 and +-3 sigma, and returns to the mean.

    A touch is counted on the OUTWARD crossing of its band, then not
    again until z is back inside +-1 (so a spread sitting on the band
    is one touch, not a hundred). A reversion is a 2-sigma stretch
    that crosses back through 0.
    """

    MAX_EVENTS = 200

    def __init__(self, data=None, now=0.0):
        data = dict(data or {})
        self.counts = dict({'touch_2_up': 0, 'touch_2_down': 0,
                            'touch_3_up': 0, 'touch_3_down': 0,
                            'reversions': 0},
                           **(data.get('counts') or {}))
        self.max_z = data.get('max_z')
        self.min_z = data.get('min_z')
        self.since = data.get('since') or now
        self.events = list(data.get('events') or [])
        #: WHERE IT HAD GOT TO, restored - not reset.
        #:
        #: These four used to live only in memory. Every restart
        #: therefore re-armed all four bands, and a spread parked
        #: beyond +2 sigma logged a fresh touch on the first poll
        #: after it: six restarts, six touches, one stretch. The
        #: counts were saved and the reason they were safe to add to
        #: was not.
        self._prev = data.get('prev')
        self._arm = dict({'2u': True, '3u': True, '2d': True, '3d': True},
                         **(data.get('arm') or {}))
        self._open_up = bool(data.get('open_up'))
        self._open_down = bool(data.get('open_down'))

    def to_dict(self):
        return {'counts': dict(self.counts), 'max_z': self.max_z,
                'min_z': self.min_z, 'since': self.since,
                'events': self.events[-self.MAX_EVENTS:],
                'prev': self._prev, 'arm': dict(self._arm),
                'open_up': self._open_up, 'open_down': self._open_down}

    def _event(self, kind, z, at):
        self.counts[kind] += 1
        self.events.append({'at': at, 'type': kind, 'z': round(z, 2)})
        del self.events[:-self.MAX_EVENTS]

    def tally(self, z, at):
        """Fold one z in. Returns 'event' when a touch or reversion was
        counted, 'extreme' when only the max/min moved, else None."""
        if z is None or not math.isfinite(z):
            return None
        what = None
        if self.max_z is None or z > self.max_z:
            self.max_z = round(z, 3)
            what = 'extreme'
        if self.min_z is None or z < self.min_z:
            self.min_z = round(z, 3)
            what = 'extreme'
        if z >= 2.0 and self._arm['2u']:
            self._event('touch_2_up', z, at)
            self._arm['2u'] = False
            self._open_up = True
            what = 'event'
        if z >= 3.0 and self._arm['3u']:
            self._event('touch_3_up', z, at)
            self._arm['3u'] = False
            what = 'event'
        if z < 1.0:
            self._arm['2u'] = self._arm['3u'] = True
        if z <= -2.0 and self._arm['2d']:
            self._event('touch_2_down', z, at)
            self._arm['2d'] = False
            self._open_down = True
            what = 'event'
        if z <= -3.0 and self._arm['3d']:
            self._event('touch_3_down', z, at)
            self._arm['3d'] = False
            what = 'event'
        if z > -1.0:
            self._arm['2d'] = self._arm['3d'] = True
        if self._prev is not None:
            if self._open_up and self._prev > 0 >= z:
                self._event('reversions', z, at)
                self._open_up = False
                what = 'event'
            elif self._open_down and self._prev < 0 <= z:
                self._event('reversions', z, at)
                self._open_down = False
                what = 'event'
        self._prev = z
        return what


def excursions_view(data, now):
    data = dict(data or {})
    counts = dict(data.get('counts') or {})
    for name in ('touch_2_up', 'touch_2_down', 'touch_3_up', 'touch_3_down',
                 'reversions'):
        counts.setdefault(name, 0)
    since = data.get('since')
    return dict(counts,
                touch_2_total=counts['touch_2_up'] + counts['touch_2_down'],
                touch_3_total=counts['touch_3_up'] + counts['touch_3_down'],
                max_z=data.get('max_z'), min_z=data.get('min_z'),
                since=since,
                since_sec=(None if since is None else max(0.0, now - since)),
                events=list(reversed(data.get('events') or []))[:100])


# -- over closed trades ------------------------------------------------------

def _rate(part, whole):
    return round(100.0 * part / whole, 1) if whole else None


def _pnl(row):
    value = row.get('realized_pnl')
    return None if value is None else float(value)


def _gross(row):
    """Closed: (exit - entry) x k, signed for the side. None if any part
    of it was not measured."""
    try:
        entry = float(row['entry_spread'])
        exit_ = float(row['exit_spread'])
        units = float(row['spread_units'])
    except (KeyError, TypeError, ValueError):
        return None
    sign = 1.0 if row.get('side') == 'BUY' else -1.0
    return (exit_ - entry) * sign * units


def returns(row, pnl):
    """Net P&L as a share of the margin BOTH legs tied up at entry -
    the base the TP % and SL % are set on - and of the notional (both
    legs' face value). Each None when its base was not measured."""
    margin = row.get('entry_margin')
    quantity = row.get('quantity')
    margin = (float(margin) * float(quantity or 1.0)) if margin else None
    notional = 0.0
    for leg in ('a', 'b'):
        fill = row.get('leg_' + leg) or {}
        try:
            notional += (float(fill['volume']) * float(fill['contract_size'])
                         * float(fill['price']))
        except (KeyError, TypeError, ValueError):
            notional = None
            break
    return {'margin': None if margin is None else round(margin, 2),
            'margin_estimated': row.get('entry_margin_source') == 'leverage',
            'pct_margin': (None if pnl is None or not margin
                           else round(pnl / margin * 100.0, 4)),
            'notional': None if not notional else round(notional, 2),
            'pct_notional': (None if pnl is None or not notional
                             else round(pnl / notional * 100.0, 6))}


def _capital_then(capital_fn, at, capital):
    """The capital at `at` from the ledger, or the one figure without
    it."""
    if capital_fn is not None and at is not None:
        then = capital_fn(at)
        if then:
            return float(then)
    return float(capital or 0.0)


def on_capital(pnl, margin, notional, capital):
    """One trade against the CAPITAL the trader manages: its net as a
    share of it (return on capital), the margin it tied up as a share of
    it (capital used), and its two legs' face value over it (exposure,
    x). Each None while the capital is not set or its base was not
    measured."""
    capital = float(capital or 0.0)
    if capital <= 0:
        return {'pct_capital': None, 'pct_capital_used': None,
                'exposure': None}
    return {'pct_capital': (None if pnl is None
                            else round(pnl / capital * 100.0, 4)),
            'pct_capital_used': (None if not margin
                                 else round(margin / capital * 100.0, 2)),
            'exposure': (None if not notional
                         else round(notional / capital, 3))}


def summary(positions, capital=0.0, capital_fn=None):
    """Trades opened in the window, the closed ones' net and win rate."""
    rows = list(positions or ())
    closed = [r for r in rows if r.get('closed_at') is not None
              and _pnl(r) is not None]
    wins = [r for r in closed if _pnl(r) > 0]
    # RETURN ON MARGIN over the trades whose margin WAS measured: their
    # net over the margin they used. A trade with no margin is left out
    # of both sides, never counted as using none.
    based = [(r, returns(r, _pnl(r))['margin']) for r in closed]
    based = [(r, m) for r, m in based if m]
    used = sum(m for _r, m in based)
    # ON CAPITAL: the window's net over the capital managed, and how
    # much of it the trades tied up - on average and at most, each trade
    # by its own margin.
    capital = float(capital or 0.0)
    shares = []
    for r, m in based:
        cap = _capital_then(capital_fn, r.get('opened_at'), capital)
        if cap > 0:
            shares.append(m / cap * 100.0)
    net = sum(_pnl(r) for r in closed) if closed else None
    return {'capital': capital or None,
            'return_on_capital': (round(net / capital * 100.0, 4)
                                  if capital > 0 and net is not None
                                  else None),
            'capital_used_avg': (round(sum(shares) / len(shares), 2)
                                 if shares else None),
            'capital_used_max': round(max(shares), 2) if shares else None,
            'count': len(rows), 'closed': len(closed),
            'open': sum(1 for r in rows if r.get('closed_at') is None),
            'net_pnl': (round(sum(_pnl(r) for r in closed), 2)
                        if closed else None),
            'wins': len(wins), 'losses': len(closed) - len(wins),
            'win_rate': _rate(len(wins), len(closed)),
            'return_on_margin': (round(sum(_pnl(r) for r, _m in based)
                                       / used * 100.0, 4) if used else None),
            'margin_trades': len(based)}


def drawdown(positions, capital=0.0, capital_fn=None):
    """The equity curve over closed trades, oldest first: its peak, its
    worst fall from a peak, and how far below the peak it is now.

    And the DEEPEST OPEN DRAWDOWN: the same curve, but each trade taken
    at its worst point while it was still open (its MAE, `trough_pnl`)
    rather than where it closed - the low the account actually went
    through. A trade that dipped to -$233 and closed at -$91 was a $233
    fall, not a $91 one. Each trade is counted from the closed P&L
    before it; trades open at the same time are counted one at a time,
    so it is the deepest any ONE trade took the account. Against
    `capital` (the capital managed) as a %, where it is set."""
    closed = sorted((r for r in positions or ()
                     if r.get('closed_at') is not None
                     and _pnl(r) is not None),
                    key=lambda r: r['closed_at'])
    if not closed:
        return {'trades': 0, 'max': None, 'max_pct': None, 'current': None,
                'peak_equity': None, 'worst_trade': None, 'best_trade': None,
                'max_pct_capital': None, 'open_max': None,
                'open_max_pct_capital': None, 'open_max_trade': None}
    peak = running = worst = 0.0
    deepest, deepest_row, worst_row = None, None, None
    for row in closed:
        trough = row.get('trough_pnl')
        if trough is not None and float(trough) < 0:
            fall = peak - (running + float(trough))
            if deepest is None or fall > deepest:
                deepest, deepest_row = fall, row
        running += _pnl(row)
        peak = max(peak, running)
        if peak - running > worst:
            worst, worst_row = peak - running, row
    current = max(0.0, peak - running)

    def on_capital(money, row=None):
        # Against the capital AS IT STOOD at that point, where the ledger
        # says; the one figure otherwise.
        cap = _capital_then(capital_fn, (row or {}).get('opened_at'),
                            capital)
        return (round(100.0 * money / cap, 2)
                if cap > 0 and money is not None else None)
    deepest = None if deepest is None else round(max(deepest, worst), 2)
    return {'trades': len(closed), 'max': round(worst, 2),
            'max_pct_capital': on_capital(worst, worst_row),
            'open_max': deepest,
            'open_max_pct_capital': on_capital(deepest, deepest_row),
            'open_max_trade': None if deepest_row is None else {
                'position_id': deepest_row.get('position_id'),
                'pair_key': deepest_row.get('pair_key'),
                'side': deepest_row.get('side'),
                'closed_at': deepest_row.get('closed_at'),
                'trough_pnl': round(float(deepest_row['trough_pnl']), 2),
                'pnl': round(_pnl(deepest_row), 2)},
            'max_pct': (round(100.0 * worst / peak, 1) if peak else None),
            'current': round(current, 2), 'peak_equity': round(peak, 2),
            'equity': round(running, 2),
            'worst_trade': round(min(_pnl(r) for r in closed), 2),
            'best_trade': round(max(_pnl(r) for r in closed), 2)}


def _num(value, places=4):
    """A spread price as the screen prints it, or None.

    Trailing zeros are trimmed back to two decimals: an oil spread is
    quoted in cents and `71.4000` reads as four digits of precision
    this system does not have, while an FX spread genuinely needs them.
    """
    if value is None:
        return None
    try:
        text = f'{float(value):,.{places}f}'
    except (TypeError, ValueError):
        return None
    if '.' not in text:
        return text
    whole, _, decimals = text.partition('.')
    decimals = decimals.rstrip('0')
    while len(decimals) < 2:
        decimals += '0'
    return f'{whole}.{decimals}'


def _lots(leg):
    """One leg's volume, or None. `leg` is the stored JSON dict."""
    if not isinstance(leg, dict):
        return None
    volume = leg.get('volume')
    return None if volume is None else float(volume)


#: The exit reasons the Algo itself signals, and which level each one
#: was measured against. Anything else - a cutoff, a kill, a close by
#: hand, a force-clear - is not a level being touched and is left in
#: its own words.
_LEVEL_OF_EXIT = (('stop loss', 'sl'), ('profit target', 'tp'))


def exit_columns(row):
    """WHY this trade ended, as COLUMNS rather than a sentence.

    'Algo: stop loss' on its own does not say what the stop was, how it
    was arrived at, or how far past it the close went - which is the
    difference between a stop that was hit and a stop that was set in
    the wrong place. These were written as one prose line under each
    row first; a journal is a table, and numbers that matter belong in
    columns where they line up down the page and can be compared at a
    glance.

    The levels are the ones the position was last judged against. A
    trade closed before they were kept has none and says so, rather
    than guessing a level from today's settings.
    """
    levels = row.get('exit_levels') or {}
    reason = (row.get('close_reason') or '').lower()
    side = row.get('side')
    sign = 1.0 if side == 'BUY' else -1.0
    which = None
    for words, name in _LEVEL_OF_EXIT:
        if words in reason:
            which = name
    out = {'break_even': levels.get('break_even'),
           'tp': levels.get('tp'), 'sl': levels.get('sl'),
           # Which level this exit was measured against, so the screen
           # can mark that one cell rather than all three.
           'on_level': which,
           'sized_by': _how_the_level_was_set(which, levels)
           if which else None,
           'level_money': (levels.get('sl_money') if which == 'sl' else
                           levels.get('tp_money') if which == 'tp' else None),
           'gap': None, 'gap_word': None, 'note': None}
    level = levels.get(which) if which else None
    exit_spread = row.get('exit_spread')
    if which and level is None:
        out['note'] = ('the level it was measured against was not '
                       'recorded \u2014 kept from this version on')
    elif which and exit_spread is not None:
        past = sign * (float(exit_spread) - float(level))
        past = past if which == 'tp' else -past
        out['gap'] = round(abs(past), 6)
        out['gap_word'] = 'past' if past >= 0 else 'short of'
    return out


def _how_the_level_was_set(which, levels):
    """The SETTING behind a stop or a target, in its own numbers."""
    mode = levels.get('stop_mode' if which == 'sl' else 'target_mode')
    if mode == 'ATR':
        mult = levels.get('atr_stop_mult' if which == 'sl'
                          else 'atr_target_mult')
        atr = levels.get('entry_atr')
        if mult is not None and atr is not None:
            return f'{mult:g} \u00d7 ATR {_num(atr)}'
        return 'ATR at entry, not measured'
    pct = levels.get('stop_loss_pct' if which == 'sl' else 'tp_pct')
    margin = levels.get('entry_margin')
    if pct is None:
        return None
    said = f'{float(pct):g}% of margin'
    if margin is not None:
        said += f' ({margin:,.2f}/spread)'
    return said


def excursion_row(row):
    """One closed trade: how bad it got, how good it got, and how much
    of its best it kept (utilisation)."""
    pnl = _pnl(row)
    peak = row.get('peak_pnl')
    trough = row.get('trough_pnl')
    mfe = None if peak is None else max(float(peak), 0.0)
    mae = None if trough is None else abs(min(float(trough), 0.0))
    return {'position_id': row.get('position_id'),
            'pair_key': row.get('pair_key'), 'side': row.get('side'),
            'source': row.get('source') or 'MANUAL',
            'closed_at': row.get('closed_at'),
            'exit_reason': row.get('close_reason'),
            # Entry, exit and the size are NOT repeated here: the
            # trade journal below carries them for the same trades, and
            # one page saying the same thing twice is one page nobody
            # reads twice. This table is about the EXTREMES.
            'entry_spread': row.get('entry_spread'),
            'exit_spread': row.get('exit_spread'),
            'lots_a': _lots(row.get('leg_a')),
            'lots_b': _lots(row.get('leg_b')),
            'mae': None if mae is None else round(mae, 2),
            'mfe': None if mfe is None else round(mfe, 2),
            'pnl': None if pnl is None else round(pnl, 2),
            # Only for a winner: "kept -266% of its best" says nothing.
            'utilisation_pct': (round(100.0 * pnl / mfe, 0)
                                if mfe and pnl is not None and pnl > 0
                                else None),
            'peak_min': row.get('peak_min'),
            'trough_min': row.get('trough_min'),
            # The margin BOTH legs tied up at entry: the worst and best
            # points read on it, as the TP % and SL % are set on it.
            'margin': returns(row, pnl)['margin']}


def excursion_rows(positions, capital_fn=None):
    """Closed trades that carry their extremes, newest first. Trades
    from before the extremes were tracked have none, and are left out
    rather than shown as 0. Each carries the capital it was taken on
    (`capital_fn`, the ledger) where that is known."""
    rows = []
    for r in positions or ():
        if r.get('closed_at') is None or (r.get('peak_pnl') is None
                                          and r.get('trough_pnl') is None):
            continue
        row = excursion_row(r)
        if capital_fn is not None:
            then = _capital_then(capital_fn, r.get('opened_at'), 0.0)
            row['capital'] = round(then, 2) if then else None
        rows.append(row)
    return sorted(rows, key=lambda r: -(r['closed_at'] or 0))


#: The stops the winners' worst points are tried against, in % of the
#: margin both legs tied up (the base the desk's SL % is set on).
STOP_STUDY_PCTS = (0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 7.5, 10.0)


def stop_study(positions, capital=0.0, levels=STOP_STUDY_PCTS):
    """WHERE A STOP WOULD HAVE COST LEAST, from the trades themselves.

    Every closed trade with its worst point (MAE) and its margin: how far
    it went against, as a % of its margin and in spread points. Then,
    for each stop level, what it would have done to THESE trades: a
    trade that went that far against would have been stopped there -
    net -(level x its margin) - instead of closing where it did. That
    cuts the winners that dipped that far and caps the losers.

    The stop is assumed filled AT its level and nothing after it is
    changed: a real stop in a spike fills worse, so the savings are a
    best case and the cost of cutting winners is exact.
    """
    capital = float(capital or 0.0)
    trades = []
    for row in positions or ():
        pnl = _pnl(row)
        trough = row.get('trough_pnl')
        margin = returns(row, pnl)['margin'] if pnl is not None else None
        if row.get('closed_at') is None or pnl is None or trough is None \
                or not margin:
            continue
        mae = max(0.0, -float(trough))
        units = row.get('spread_units')
        trades.append({'pnl': pnl, 'margin': float(margin), 'mae': mae,
                       'mae_pct': 100.0 * mae / float(margin),
                       'mae_points': (mae / float(units) if units else None)})
    winners = [t for t in trades if t['pnl'] > 0]
    losers = [t for t in trades if t['pnl'] <= 0]

    def spread_of(values):
        values = sorted(values)
        if not values:
            return None
        return {'median': round(percentile(values, 50), 2),
                'p75': round(percentile(values, 75), 2),
                'p90': round(percentile(values, 90), 2),
                'max': round(values[-1], 2)}
    rows = []
    for level in levels:
        hit = [t for t in trades if t['mae_pct'] >= level]
        change = sum(-level / 100.0 * t['margin'] - t['pnl'] for t in hit)
        rows.append({
            'pct_margin': level,
            'winners_cut': sum(1 for t in hit if t['pnl'] > 0),
            'losers_stopped': sum(1 for t in hit if t['pnl'] <= 0),
            'net_change': round(change, 2),
            'net_change_pct_capital': (round(100.0 * change / capital, 2)
                                       if capital > 0 else None)})
    return {'trades': len(trades), 'winners': len(winners),
            'losers': len(losers),
            'winners_mae_pct': spread_of([t['mae_pct'] for t in winners]),
            'winners_mae_points': spread_of(
                [t['mae_points'] for t in winners
                 if t['mae_points'] is not None]),
            'losers_mae_pct': spread_of([t['mae_pct'] for t in losers]),
            'levels': rows}


def percentile(values, pct):
    """Linear-interpolated percentile of a sorted list, or None."""
    if not values:
        return None
    if len(values) == 1:
        return float(values[0])
    rank = (len(values) - 1) * pct / 100.0
    low = int(math.floor(rank))
    high = min(low + 1, len(values) - 1)
    return float(values[low] + (values[high] - values[low]) * (rank - low))


def calibration(positions):
    """Where closed trades peaked: the distribution of their best net
    P&L, a take-profit near its 65th percentile ("about two in three
    trades got at least this far"), and a max-hold at the median minute
    the WINNERS peaked."""
    closed = [r for r in positions or () if r.get('closed_at') is not None
              and r.get('peak_pnl') is not None]
    peaks = sorted(float(r['peak_pnl']) for r in closed)
    winners = [r for r in closed if (_pnl(r) or 0) > 0]
    win_minutes = sorted(float(r['peak_min']) for r in winners
                         if r.get('peak_min') is not None)

    def at(pct):
        value = percentile(peaks, pct)
        return None if value is None else round(value, 2)
    hold = percentile(win_minutes, 50)
    return {'n': len(closed), 'winners': len(winners),
            'peak_pctile': {str(p): at(p) for p in (50, 70, 90)},
            'suggested_take': at(65),
            'suggested_max_hold_min': (None if hold is None
                                       else round(hold, 1))}


def journal(positions, entry_z=None, exit_z=None, capital=0.0,
            capital_fn=None):
    """Every closed round trip, newest first, with a running total in
    the order they closed. `entry_z` / `exit_z` map position id to the
    Algo's z at that end (manual trades have none). `capital_fn(at)`: the
    account's capital when a trade opened (OKX's ledger) - each trade's
    'on capital' figures are on THAT, not on today's balance."""
    entry_z = entry_z or {}
    exit_z = exit_z or {}
    closed = sorted((r for r in positions or ()
                     if r.get('closed_at') is not None),
                    key=lambda r: r['closed_at'])
    # None, not 0.0, until something has actually been priced - the
    # same rule the rest of this file follows. A first trade whose P&L
    # could not be read used to print a running total of $0.00, which
    # reads as 'it broke even' rather than as 'nobody measured it'.
    running = None
    out = []
    for row in closed:
        pnl = _pnl(row)
        if pnl is not None:
            running = pnl + (running or 0.0)
        legs = {}
        for leg in ('a', 'b'):
            fill = row.get('leg_' + leg) or {}
            legs[leg] = {'side': fill.get('side'),
                         'volume': fill.get('volume'),
                         'entry': fill.get('price'),
                         'exit': fill.get('exit_price'),
                         'symbol': fill.get('symbol')}
        opened = row.get('opened_at')
        gross = _gross(row)
        based = returns(row, pnl)
        cap = _capital_then(capital_fn, opened, capital)
        out.append({
            'position_id': row.get('position_id'),
            'pair_key': row.get('pair_key'), 'side': row.get('side'),
            'quantity': row.get('quantity'),
            'source': row.get('source') or 'MANUAL',
            # A position that was PARKED (left open out of the Algo's way)
            # says so in the journal too.
            'parked': bool(row.get('parked')),
            'opened_at': opened, 'closed_at': row.get('closed_at'),
            'held_sec': (None if opened is None
                         else row['closed_at'] - opened),
            'entry_spread': row.get('entry_spread'),
            'exit_spread': row.get('exit_spread'),
            'entry_z': entry_z.get(row.get('position_id')),
            'exit_z': exit_z.get(row.get('position_id')),
            'leg_a': legs['a'], 'leg_b': legs['b'],
            'exit_reason': row.get('close_reason'),
            # ...and the NUMBERS behind that reason, as their own
            # columns: the three levels, which one it came off on, the
            # setting that put it there, and how far past it the close
            # went. 'Algo: stop loss' alone cannot tell a stop that was
            # hit from a stop that was in the wrong place.
            'exit': exit_columns(row),
            'pnl': None if pnl is None else round(pnl, 2),
            **based,
            **on_capital(pnl, based['margin'], based['notional'], cap),
            'capital_at_entry': round(cap, 2) if cap else None,
            # The spread's move times k, before commission; the fees
            # are what lies between that and the net. Either is None
            # when a side of it was not measured.
            'gross_pnl': None if gross is None else round(gross, 2),
            'fees': (None if gross is None or pnl is None
                     else round(gross - pnl, 2)),
            'cum_pnl': None if running is None else round(running, 2)})
    out.reverse()
    return out


def trade_numbers(positions):
    """TRADE NO: every closed trade on the desk's record, numbered in the
    order it closed - #1 the first ever. Taken over the WHOLE record, so a
    trade keeps its number whatever window or ladder the tab is showing.
    {position id: number}."""
    closed = sorted((r for r in positions or ()
                     if r.get('closed_at') is not None),
                    key=lambda r: (r['closed_at'], str(r.get('position_id'))))
    return {r.get('position_id'): i for i, r in enumerate(closed, 1)}


def _liquidity(kinds):
    """'M' all maker, 'T' all taker, 'M+T' both, None unseen."""
    kinds = set(kinds)
    if not kinds:
        return None
    if kinds == {'maker'}:
        return 'M'
    if kinds == {'taker'}:
        return 'T'
    return 'M+T'


def trade_fees(positions, fills):
    """THE FEES OKX ACTUALLY CHARGED, per trade: {position id: {'fills'
    (maker / taker per leg and end), 'maker', 'taker' (their cost, a
    rebate negative), 'n_maker', 'n_taker', 'priced', 'complete' (fills
    seen at both ends of both legs)}}.

    Each fill names the position ticket it opened or closed; each leg of
    a position lists its tickets. A fill counts once, and only while its
    trade was alive."""
    by_ticket = {}
    for f in fills or ():
        ticket = f.get('position_ticket')
        if ticket not in (None, ''):
            by_ticket.setdefault(str(ticket), []).append(f)

    def in_life(f, position):
        # A quarter of an hour either side, for the broker's clock and a
        # close that settles late. Tickets are the broker ledger's own
        # numbers: a reset ledger starts them again, and an old fill
        # with the same number must not be charged to a new trade.
        at = f.get('broker_time_ms')
        opened = position.get('opened_at')
        if at is None or opened is None:
            return True
        at = at / 1000.0 - float(f.get('server_offset_s') or 0.0)
        closed = position.get('closed_at') or opened
        return opened - 900 <= at <= closed + 900
    seen = set()
    out = {}
    for position in sorted(positions or (), key=lambda p: (
            p.get('closed_at') or float('inf'), str(p.get('position_id')))):
        fills_of = {}
        found = []
        for leg in ('a', 'b'):
            tickets = ((position.get('leg_' + leg) or {})
                       .get('position_tickets') or ())
            mine = [f for t in tickets for f in by_ticket.get(str(t), ())
                    if in_life(f, position)]
            for end, label in (('open', 'entry'), ('close', 'exit')):
                fills_of[f'{label}_{leg}'] = _liquidity(
                    (f.get('order_type') or '').lower() for f in mine
                    if f.get('entry') == end
                    and (f.get('order_type') or '').lower()
                    in ('maker', 'taker'))
            for f in mine:
                if (f.get('account'), f.get('deal_id')) in seen:
                    continue
                f = dict(f, _leg=leg)
                found.append(f)
            seen.update((f.get('account'), f.get('deal_id')) for f in mine)
        # THE BREAKDOWN: each leg and end, maker and taker apart - and
        # every fill, worked through.
        parts = {}
        detail = []
        maker = taker = 0.0
        n_maker = n_taker = 0
        priced = False
        for f in found:
            fee = f.get('fee') if f.get('fee') is not None \
                else f.get('commission')
            kind = (f.get('order_type') or '').lower()
            if kind == 'maker':
                n_maker += 1
            elif kind == 'taker':
                n_taker += 1
            if fee is None:
                continue
            priced = True
            cost = -float(fee)
            if kind == 'maker':
                maker += cost
            else:
                taker += cost
            label = ('entry' if f.get('entry') == 'open' else 'exit') + \
                '_' + f['_leg']
            part = parts.setdefault(label, {'maker': 0.0, 'taker': 0.0})
            part['maker' if kind == 'maker' else 'taker'] += cost
            leg_row = position.get('leg_' + f['_leg']) or {}
            try:
                size = float(leg_row.get('contract_size') or 0.0)
                notional = float(f.get('volume') or 0.0) * size * \
                    float(f.get('price') or 0.0)
            except (TypeError, ValueError):
                size, notional = 0.0, 0.0
            detail.append({
                'leg': f['_leg'].upper(), 'end': 'in' if label.startswith(
                    'entry') else 'out', 'kind': kind or '?',
                'symbol': f.get('symbol'), 'deal_id': f.get('deal_id'),
                'order_id': f.get('order_id'),
                'account': f.get('account'),
                'at_ms': f.get('broker_time_ms'),
                'contracts': f.get('volume'), 'contract_size': size or None,
                'price': f.get('price'),
                'notional': round(notional, 2) if notional else None,
                'fee': round(cost, 6),
                'bp': (round(cost / notional * 1e4, 3) if notional
                       else None)})
        detail.sort(key=lambda d: (d['at_ms'] or 0, d['leg']))
        out[position.get('position_id')] = {
            'detail': detail,
            'parts': {k: {m: round(v, 4) for m, v in p.items()}
                      for k, p in parts.items()},
            'fills': fills_of, 'maker': maker, 'taker': taker,
            'n_maker': n_maker, 'n_taker': n_taker, 'priced': priced,
            'complete': priced and all(fills_of.values())}
    return out


def _bills_by_order(bills):
    out = {}
    for b in bills or ():
        if b.get('ord_id'):
            out.setdefault((b.get('account'), b.get('inst_id'),
                            str(b.get('ord_id'))), []).append(b)
    return out


def ledger_cost(detail, by_order):
    """A trade's fees as OKX's LEDGER charged them: every bill of every
    order its fills came from. (cost, bills, complete, short) -
    COMPLETE only when, order by order, the ledger accounts for the
    fees the fills of that order carry (within 5 cents or 5 %: OKX's
    own rounding moves cents, a ledger read with holes in it moves
    dollars and is never taken over the fills). `short`: the orders it falls short on, with both figures."""
    by_fill_order = {}
    for f in detail or ():
        if f.get('order_id'):
            key = (f.get('account'), f.get('symbol'), str(f.get('order_id')))
            by_fill_order[key] = by_fill_order.get(key, 0.0) + \
                float(f.get('fee') or 0.0)
    if not by_fill_order:
        return None, [], False, []
    found, short = {}, []
    for key, fills_fee in by_fill_order.items():
        bills = by_order.get(key) or []
        for b in bills:
            found[b.get('bill_id')] = b
        ledger_fee = sum(-float(b.get('fee') or 0.0) for b in bills)
        if abs(ledger_fee - fills_fee) > max(0.05, 0.05 * abs(fills_fee)):
            short.append({'order_id': key[2], 'symbol': key[1],
                          'ledger': round(ledger_fee, 4),
                          'fills': round(fills_fee, 4),
                          'bills': len(bills)})
    cost = sum(-float(b.get('fee') or 0.0) for b in found.values())
    return round(cost, 6), list(found.values()), not short, short


def with_okx_fees(positions, fills, bills=None):
    """The positions with each closed trade's NET P&L worked out from the
    fees OKX ACTUALLY CHARGED - the gross move, from the fill prices,
    less those fees - wherever its fills are on record at both ends of
    both legs. Otherwise the desk's own (the fee estimated at the
    account's rates) stands. Copies; the record is not touched.

    Every figure built after this - the journal, the summary, the
    drawdown, both reports - is then on OKX's fees."""
    fees = trade_fees(positions, fills)
    by_order = _bills_by_order(bills)
    out = []
    for position in positions or ():
        row = dict(position)
        got = fees.get(row.get('position_id')) or {}
        gross = _gross(row)
        if row.get('closed_at') is None or gross is None:
            out.append(row)
            continue
        # OKX's LEDGER first - the record the account's balance is built
        # from - then OKX's fills; else the desk's estimate stands.
        cost, _bills, complete, _short = ledger_cost(got.get('detail'),
                                                     by_order)
        if got.get('complete') and complete:
            row['desk_pnl'] = row.get('realized_pnl')
            row['realized_pnl'] = gross - cost
            row['fees_from'] = 'OKX ledger'
        elif got.get('complete'):
            row['desk_pnl'] = row.get('realized_pnl')
            row['realized_pnl'] = gross - (got['maker'] + got['taker'])
            row['fees_from'] = 'OKX'
        out.append(row)
    return out


def attach_fills(journal, positions, fills, bills=None):
    """MAKER OR TAKER, and THE FEES, per trade - from OKX's own fills
    (`trade_fees`): per leg and end, whether OKX filled it as maker
    ('M'), taker ('T') or both ('M+T'), and the fees it charged, split
    maker / taker. A trade whose fills are not in the journal keeps the
    desk's own estimate (`fees`), said as one (`fees_source`). Then the
    running tally of fees, in close order, and the totals. Returns the
    tally."""
    fees = trade_fees(positions, fills)
    by_order = _bills_by_order(bills)
    ledger_used = set()
    tally = {'fees': 0.0, 'maker_fees': 0.0, 'taker_fees': 0.0,
             'maker_fills': 0, 'taker_fills': 0, 'measured': 0,
             'estimated': 0, 'trades': 0}
    for row in journal or ():
        got = fees.get(row.get('position_id')) or {
            'fills': {}, 'maker': 0.0, 'taker': 0.0, 'n_maker': 0,
            'n_taker': 0, 'priced': False}
        fills_of = got['fills']
        maker, taker = got['maker'], got['taker']
        n_maker, n_taker = got['n_maker'], got['n_taker']
        priced = got['priced']
        row['fee_parts'] = got.get('parts') or {}
        row['fee_fills'] = got.get('detail') or []
        row['fills'] = fills_of
        notional = row.get('notional')
        row['maker_fills'], row['taker_fills'] = n_maker, n_taker
        if priced:
            row['okx_fees'] = round(maker + taker, 4)
            row['maker_fees'] = round(maker, 4)
            row['taker_fees'] = round(taker, 4)
            row['fee'] = row['okx_fees']
            row['fees_source'] = 'OKX'
        else:
            row['okx_fees'] = row['maker_fees'] = row['taker_fees'] = None
            row['fee'] = row.get('fees')
            row['fees_source'] = None if row['fee'] is None else 'estimate'
        # THE CHECK: fees in basis points of both legs' notional. Both
        # ends at maker on each leg is 2 x the maker rate; at taker,
        # 2 x the taker rate (4 and 10 bp at OKX's 2 / 5 bp).
        # OKX'S LEDGER, where it has every order of the trade: ITS fee is
        # the trade's fee - what the account was actually charged.
        if bills is not None and got.get('complete'):
            cost, matched, complete, short = ledger_cost(got.get('detail'),
                                                         by_order)
            row['ledger_short'] = short
            if complete:
                row['fills_fees'] = row['fee']
                row['fee'] = round(cost, 4)
                row['fees_source'] = 'OKX ledger'
                ledger_used.update(b.get('bill_id') for b in matched)
        row['fees_bp_notional'] = (round(row['fee'] / notional * 1e4, 2)
                                   if row.get('fee') is not None and notional
                                   else None)
    # The running tally, in the order the trades closed (the journal is
    # newest first).
    running = 0.0
    gross_total = fees_on_gross = 0.0
    notional_total = fees_on_notional = 0.0
    for row in reversed(journal or ()):
        gross = row.get('gross_pnl')
        # FEES AS A SHARE OF THE GROSS: what the costs took out of what
        # the spread move made. Only for a move that made money - a share
        # of a loss says nothing.
        row['fees_pct_gross'] = (
            round(100.0 * row['fee'] / gross, 2)
            if row.get('fee') is not None and gross and gross > 0 else None)
        if row.get('fee') is not None and gross is not None:
            gross_total += gross
            fees_on_gross += row['fee']
        if row.get('fee') is not None and row.get('notional'):
            notional_total += row['notional']
            fees_on_notional += row['fee']
        if row.get('fee') is not None:
            running += row['fee']
            tally['trades'] += 1
            if row['fees_source'] in ('OKX', 'OKX ledger'):
                tally['measured'] += 1
                tally['ledger'] = tally.get('ledger', 0) + (
                    row['fees_source'] == 'OKX ledger')
                tally['maker_fees'] += row['maker_fees']
                tally['taker_fees'] += row['taker_fees']
            else:
                tally['estimated'] += 1
        tally['maker_fills'] += row.get('maker_fills') or 0
        tally['taker_fills'] += row.get('taker_fills') or 0
        row['cum_fees'] = round(running, 2) if tally['trades'] else None
    tally['fees'] = round(running, 2)
    tally['gross'] = round(gross_total, 2)
    tally['fees_bp_notional'] = (round(fees_on_notional / notional_total
                                       * 1e4, 2) if notional_total else None)
    tally['fees_pct_gross'] = (round(100.0 * fees_on_gross / gross_total, 2)
                               if gross_total > 0 else None)
    tally['maker_fees'] = round(tally['maker_fees'], 2)
    tally['taker_fees'] = round(tally['taker_fees'], 2)
    if bills is not None:
        # THE PERIOD AGAINST THE LEDGER: every trading fee OKX charged
        # the account over the period, and how much of it the journal's
        # trades account for. The rest is orders that belong to no desk
        # trade - a click in the OKX app, a trade still open.
        trade_bills = [b for b in bills if str(b.get('type')) == '2'
                       and b.get('fee') is not None]
        period = sum(-float(b['fee']) for b in trade_bills)
        used = sum(-float(b['fee']) for b in trade_bills
                   if b.get('bill_id') in ledger_used)
        tally['ledger_period'] = round(period, 2)
        tally['ledger_matched'] = round(used, 2)
        tally['ledger_other'] = round(period - used, 2)
    return tally


def attach_bills(journal, bills):
    """OKX'S OWN LEDGER beside each trade: the fees its bills charged
    (the check on the fills' figure) and the ACCOUNT BALANCE after its
    last fill - OKX's own `bal`, so the last one is what the account
    shows.

    Matched by ORDER: OKX writes a bill per order fill-event, and one
    bill can carry several fills of the same order (a taker sweeping
    many makers, a resting order filled in pieces). So a trade's bills
    are every bill of every order its fills came from - matching fill by
    fill found only some of them. A fill's own bill, where OKX wrote one
    for it alone, is shown beside it. Returns {'opening', 'latest',
    'latest_at', 'bills'}."""
    by_trade, by_order = {}, {}
    for b in bills or ():
        if b.get('trade_id'):
            by_trade[(b.get('account'), b.get('inst_id'),
                      str(b.get('trade_id')))] = b
        if b.get('ord_id'):
            by_order.setdefault((b.get('account'), b.get('inst_id'),
                                 str(b.get('ord_id'))), []).append(b)
    for row in journal or ():
        orders = set()
        own = {}
        for f in row.get('fee_fills') or ():
            b = by_trade.get((f.get('account'), f.get('symbol'),
                              str(f.get('deal_id'))))
            f['bill_fee'] = None if b is None or b.get('fee') is None \
                else round(-float(b['fee']), 6)
            if b is not None:
                own[b.get('bill_id')] = b
            if f.get('order_id'):
                orders.add((f.get('account'), f.get('symbol'),
                            str(f.get('order_id'))))
        matched = dict(own)
        for key in orders:
            for b in by_order.get(key, ()):
                matched[b.get('bill_id')] = b
        matched = list(matched.values())
        row['bill_fees'] = (round(sum(-float(b.get('fee') or 0.0)
                                      for b in matched), 4)
                            if matched else None)
        row['bills_matched'] = len(matched)
        row['bill_orders'] = len(orders)
        last = max(matched, key=lambda b: (b.get('ts_ms') or 0,
                                           str(b.get('bill_id'))),
                   default=None)
        row['account_bal'] = None if last is None else last.get('bal')
        row['_bills'] = matched
    # The journal's last fill in the ledger - taken (and the working
    # list dropped) before anything else returns.
    last_trade = max(((b.get('ts_ms') or 0, str(b.get('bill_id')))
                      for row in journal or ()
                      for b in row.pop('_bills', ())), default=None)
    # The USDT ledger only: a bill in another currency carries ITS
    # balance, not the account's dollars.
    ordered = sorted((b for b in bills or () if b.get('bal') is not None
                      and str(b.get('ccy') or 'USDT').upper() == 'USDT'),
                     key=lambda b: (b.get('ts_ms') or 0, str(b.get('bill_id'))))
    if not ordered:
        return {'opening': None, 'latest': None, 'latest_at': None,
                'bills': 0, 'accounts': {}}
    # WHAT MOVED THE BALANCE AFTER THE JOURNAL'S LAST TRADE: the bills
    # past its last fill, by kind - why the account now is not that
    # trade's balance.
    kinds = {'1': 'transfers in / out', '2': 'trades not in this journal',
             '8': 'funding', '6': 'margin transfers', '13': 'interest'}
    after = {}
    if last_trade is not None:
        for b in ordered:
            if (b.get('ts_ms') or 0, str(b.get('bill_id'))) <= last_trade:
                continue
            kind = kinds.get(str(b.get('type')), 'other')
            after[kind] = round(after.get(kind, 0.0) +
                                float(b.get('bal_chg') or 0.0), 2)
    # Account by account, then added up: each account's ledger runs its
    # own balance.
    accounts = {}
    for b in ordered:
        row = accounts.setdefault(b.get('account'), {
            'opening': round(float(b['bal']) -
                             float(b.get('bal_chg') or 0.0), 2),
            'opening_at': b.get('ts_ms')})
        row['latest'] = round(float(b['bal']), 2)
        row['latest_at'] = b.get('ts_ms')
    return {'opening': round(sum(a['opening'] for a in accounts.values()),
                             2),
            'opening_at': ordered[0].get('ts_ms'),
            'latest': round(sum(a['latest'] for a in accounts.values()), 2),
            'latest_at': ordered[-1].get('ts_ms'), 'bills': len(ordered),
            'accounts': accounts, 'after_last_trade': after}


# -- THE CAPITAL AS IT STOOD: OKX's own ledger ----------------------------------

#: OKX bill types that move money INTO or OUT OF the trading account from
#: outside it: transfers (1) - a deposit or a withdrawal reaches the trading
#: account as a transfer from or to the funding account.
TRANSFER_TYPES = ('1',)


def ledger_capital(bills):
    """The trading account's USDT cash over time, from OKX's ledger:
    {'opening', 'latest', 'points': [(t, balance)], 'transfers': [...]},
    the accounts added up after every bill, oldest first; or None when
    there is no ledger. A transfer is {'at', 'amount', 'account',
    'balance'}: + in, - out."""
    ordered = sorted((b for b in bills or () if b.get('bal') is not None
                      and str(b.get('ccy') or 'USDT').upper() == 'USDT'),
                     key=lambda b: (b.get('ts_ms') or 0, str(b.get('bill_id'))))
    if not ordered:
        return None
    current = {}
    for b in ordered:                 # each account's balance BEFORE its first bill
        current.setdefault(b.get('account'), float(b['bal']) -
                           float(b.get('bal_chg') or 0.0))
    opening = round(sum(current.values()), 2)
    points, transfers = [], []
    for b in ordered:
        current[b.get('account')] = float(b['bal'])
        at = (b.get('ts_ms') or 0) / 1000.0
        total = round(sum(current.values()), 2)
        points.append((at, total))
        if str(b.get('type')) in TRANSFER_TYPES:
            transfers.append({'at': at, 'account': b.get('account'),
                              'amount': round(float(b.get('bal_chg') or 0.0), 2),
                              'balance': total})
    return {'opening': opening, 'latest': points[-1][1], 'points': points,
            'transfers': transfers}


def capital_at(ledger, at):
    """The account's cash JUST BEFORE `at` - what a trade opened then had
    behind it. The opening balance before the ledger's first entry; None
    without a ledger or a time."""
    if not ledger or at is None:
        return None
    points = ledger['points']
    lo, hi = 0, len(points)            # the first entry at or after `at`
    while lo < hi:
        mid = (lo + hi) // 2
        if points[mid][0] < float(at):
            lo = mid + 1
        else:
            hi = mid
    return ledger['opening'] if lo == 0 else points[lo - 1][1]


def transfers_between(ledger, start=None, end=None):
    """The transfers in [start, end), oldest first."""
    return [x for x in (ledger or {}).get('transfers') or ()
            if (start is None or x['at'] >= start)
            and (end is None or x['at'] < end)]


def reconcile_balance(account, live, ledger=None):
    """THE CHECK: the journal's last account balance - OKX's own ledger
    - against the balance OKX reports for the account NOW. `live`:
    {account: {'balance' (cash), 'equity', 'profit' (open P&L)}}.
    The two are the same cash figure; a gap is a bill not yet read (the
    ledger is read once a minute) or money that moved outside the
    ledger's window."""
    if not account or account.get('latest') is None:
        return None
    names = list((account.get('accounts') or {}).keys()) or list(live)
    rows = [live.get(n) or {} for n in names]
    if not any(r.get('balance') is not None for r in rows):
        return None
    cash = round(sum(float(r.get('balance') or 0.0) for r in rows), 2)
    equity = round(sum(float(r.get('equity') or 0.0) for r in rows), 2)
    open_pnl = round(sum(float(r.get('profit') or 0.0) for r in rows), 2)
    gap = round(cash - account['latest'], 2)
    # EQUITY is the whole account in USD - every currency held, and the
    # open P&L - so it is not the USDT cash: the rest is said.
    return {'ledger': account['latest'], 'okx_balance': cash,
            'okx_equity': equity, 'okx_open_pnl': open_pnl,
            'other_assets': round(equity - cash - open_pnl, 2),
            'after_last_trade': account.get('after_last_trade') or {},
            # When OKX's last entry was, and how the desk's last read of
            # the ledger went: a stale entry or a refusal is the gap.
            'last_entry_at': account.get('latest_at'),
            'read_at': (ledger or {}).get('read_at'),
            'read_errors': (ledger or {}).get('errors') or {},
            'backfilled': (ledger or {}).get('backfilled'),
            'gap': gap, 'ok': abs(gap) < 0.01}


def number_trades(body, numbers):
    """The same Trade no on every table of trades in a report: the
    journal and the worst / best points."""
    for key in ('journal', 'excursion'):
        number_journal(body.get(key), numbers)
    return body


def number_journal(journal, numbers):
    """Each journal row's Trade no, from `trade_numbers`."""
    for row in journal or ():
        row['trade_no'] = numbers.get(row.get('position_id'))
    return journal


def algo_z(events):
    """(entry_z, exit_z) by position id, from the Algo's own audit trail.

    An EXIT signal names its position. An ENTER signal does not — the
    position has no id until it fills — so its z is matched to the
    position the next `algo_order` ENTER for the same ladder names,
    within a minute.
    """
    entry, exit_ = {}, {}
    ordered = sorted(events or (), key=lambda e: e.get('at') or 0)
    pending = {}
    for event in ordered:
        detail = event.get('detail') or {}
        pair = event.get('pair_key')
        if event.get('kind') == 'algo_signal':
            if detail.get('action') == 'ENTER':
                pending[pair] = (event.get('at') or 0, detail.get('z'))
            elif detail.get('action') == 'EXIT' and detail.get('position_id'):
                exit_.setdefault(detail['position_id'], detail.get('z'))
        elif event.get('kind') == 'algo_order' and \
                detail.get('action') == 'ENTER' and detail.get('ok') and \
                detail.get('position_id') and pair in pending:
            at, z = pending.pop(pair)
            if (event.get('at') or 0) - at <= 60.0:
                entry[detail['position_id']] = z
    return entry, exit_


def _ratios(returns, scale=1.0):
    """(Sharpe, Sortino) of a list of returns: the mean over the
    standard deviation, and over the DOWNSIDE deviation (the losses
    only, against zero), times `scale`. None where there are too few or
    no spread."""
    n = len(returns)
    if n < 2:
        return None, None
    mean = sum(returns) / n
    var = sum((r - mean) ** 2 for r in returns) / (n - 1)
    down = (sum(min(r, 0.0) ** 2 for r in returns) / n) ** 0.5
    sharpe = mean / var ** 0.5 * scale if var > 0 else None
    sortino = mean / down * scale if down > 0 else None
    return (None if sharpe is None else round(sharpe, 2),
            None if sortino is None else round(sortino, 2))


def risk_ratios(trips, capital=0.0, now=None, capital_fn=None):
    """SHARPE AND SORTINO, two ways - return per unit of risk, so a
    big trade and a small one are read on one scale:

    - ON CAPITAL, by day: each UTC day's net P&L over the capital, from
      the first trade's day to today (a day with no trade is a return of
      0 - it is still a day the capital was there), annualised by
      sqrt(365): crypto trades every day.
    - PER TRADE, on margin: each trade's net over the margin it tied up,
      not annualised - the like-for-like reading across ladders and
      sizes.

    Risk-free rate 0. None where there is too little to measure."""
    import math
    closed = [t for t in trips or () if t.get('pnl') is not None
              and t.get('closed_at') is not None]
    out = {'days': 0, 'sharpe': None, 'sortino': None,
           'trades': 0, 'trade_sharpe': None, 'trade_sortino': None,
           'avg_on_margin': None}
    if closed and capital and capital > 0:
        by_day = {}
        for t in closed:
            day = int(t['closed_at'] // 86400)
            by_day[day] = by_day.get(day, 0.0) + t['pnl']
        last = int((now or max(t['closed_at'] for t in closed)) // 86400)
        days = range(min(by_day), max(last, max(by_day)) + 1)
        daily = [by_day.get(d, 0.0) / (_capital_then(
            capital_fn, d * 86400.0, capital) or capital) for d in days]
        out['days'] = len(daily)
        out['sharpe'], out['sortino'] = _ratios(daily, math.sqrt(365.0))
    on_margin = [t['pct_margin'] / 100.0 for t in closed
                 if t.get('pct_margin') is not None]
    if on_margin:
        out['trades'] = len(on_margin)
        out['avg_on_margin'] = round(100.0 * sum(on_margin) /
                                     len(on_margin), 3)
        out['trade_sharpe'], out['trade_sortino'] = _ratios(on_margin)
    return out


def report(positions, events=(), shadows=(), excursions=None, now=0.0,
           capital=0.0, start_equity=None, period_start=None, ledger=None):
    """Everything the tab shows, from what is recorded. `capital`: what
    the trader manages (CAPITAL_MANAGED), 0 when not set. `start_equity`:
    the account's equity when the period began, which the time-weighted
    return is chained from (the capital when not given); `period_start`:
    when the period began, so its quiet first days count as days.

    `ledger` (`ledger_capital`, OKX's own record of the account's cash):
    when given, every figure on capital is on the capital AS IT STOOD -
    each trade on the balance when it opened, each day on the balance at
    its start - and deposits and withdrawals in the period are taken out
    of the returns rather than read as gains or losses."""
    positions = list(positions or ())
    entry_z, exit_z = algo_z(events)
    capital_fn = None
    flows = None
    base = start_equity if start_equity else capital
    start = period_start
    if start is None and positions:
        start = min((p.get('opened_at') or now for p in positions),
                    default=None)
    if ledger:
        def capital_fn(at):
            return capital_at(ledger, at)
        then = capital_at(ledger, start)
        if then and then > 0:
            base = then
        flows = transfers_between(ledger, start, None)
    trips = journal(positions, entry_z, exit_z, capital, capital_fn)
    return {'summary': summary(positions, capital, capital_fn),
            'risk': risk_ratios(trips, capital, now, capital_fn),
            'performance': performance(trips, base, now, period_start,
                                       flows),
            'period_start': period_start, 'start_equity': base,
            'transfers': flows or [],
            'ledger': None if not ledger else {
                'start': capital_at(ledger, start),
                'latest': ledger.get('latest')},
            'drawdown': drawdown(positions, capital, capital_fn),
            'stop_study': stop_study(positions, capital),
            'excursion': excursion_rows(positions, capital_fn),
            'calibration': calibration(positions),
            'shadow': shadow_summary(shadows),
            'z_excursions': {key: excursions_view(data, now)
                             for key, data in (excursions or {}).items()},
            'journal': trips}


#: The windows the volume is counted over: the broker's own TODAY, and
#: the last 7 and 30 days rolling.
NOTIONAL_PERIODS = (('today', 'Today'), ('7d', 'Last 7 days'),
                    ('30d', 'Last 30 days'))


def contract_sizes(pairs=None, positions=()):
    """{(account, symbol): contract size} - what one LOT is, per leg.

    The ladders' own sizes first (MT5's, or the trader's override, as
    the engine publishes them); then the size frozen on each recorded
    position's legs, so a ladder deleted since still prices its fills.
    """
    sizes = {}
    for row in positions or ():
        for leg in (row.get('leg_a'), row.get('leg_b')):
            leg = leg or {}
            size = leg.get('contract_size')
            if size and leg.get('account') and leg.get('symbol'):
                sizes[(leg['account'], leg['symbol'])] = float(size)
    for pair in (pairs or {}).values():
        for side in ('a', 'b'):
            size = pair.get(f'contract_size_{side}')
            account, symbol = pair.get(f'account_{side}'), \
                pair.get(f'symbol_{side}')
            if size and account and symbol:
                sizes[(account, symbol)] = float(size)
    return sizes


def notional_traded(fills, sizes, now, date=None, date_ms=None):
    """Notional volume traded - lots x contract size x price, per deal -
    today, over the last 7 days and over the last 30, and over a picked
    range of the broker's days (`date` its label): per ladder, per
    account, and in all, from the BROKER's own deals.

    Each deal is placed in time on the broker's stamp less that
    broker's offset from UTC; "today" and a picked date are the broker's
    own days, as its terminal shows them. A deal whose contract size is
    not known is COUNTED, not priced: unmeasured is not zero, and the
    screen says how many there were rather than leaving them out of a
    total.

    `date_ms` is the picked range, (start, end) with the end exclusive,
    on the broker's clock as its stamps are written (the caller reads it
    off the two picked days).
    """
    offset = None
    for fill in fills:
        if fill.get('server_offset_s') is not None:
            offset = float(fill['server_offset_s'])
            break
    offset = offset or 0.0
    broker_now = now + offset
    day_start = broker_now - broker_now % 86400.0 - offset
    since = {'today': day_start, '7d': now - 7 * 86400.0,
             '30d': now - 30 * 86400.0}
    periods = list(NOTIONAL_PERIODS)
    if date:
        periods.append(('date', date))

    def in_period(period, at, stamp):
        if period == 'date':
            return date_ms is not None and \
                date_ms[0] <= stamp < date_ms[1]
        return at >= since[period]

    def cell():
        # `symbols`: the working, instrument by instrument - deals, lots
        # (contracts), the contract size and the notional - so a total
        # can be checked line by line.
        # `open` / `close`: the same, the deals that opened a position
        # apart from those that closed one.
        return {'notional': 0.0, 'lots': 0.0, 'fills': 0, 'unpriced': 0,
                'a': 0.0, 'b': 0.0, 'symbols': {},
                'open': {'notional': 0.0, 'lots': 0.0, 'fills': 0},
                'close': {'notional': 0.0, 'lots': 0.0, 'fills': 0}}

    def cells():
        return {k: cell() for k, _ in periods}

    by_pair, by_account, total = {}, {}, cells()
    for fill in fills:
        stamp = fill.get('broker_time_ms')
        if stamp is None:
            continue
        at = stamp / 1000.0 - float(fill.get('server_offset_s') or 0)
        volume = abs(float(fill.get('volume') or 0.0))
        price = fill.get('price')
        size = sizes.get((fill.get('account'), fill.get('symbol')))
        notional = (volume * size * abs(float(price))
                    if size and price is not None else None)
        pair = by_pair.setdefault(fill.get('pair_key') or '(no ladder)',
                                  cells())
        account = by_account.setdefault(fill.get('account') or '?', cells())
        leg = (fill.get('leg') or '').lower()
        end = 'close' if str(fill.get('entry') or '').lower() in (
            'close', 'out') else 'open'
        for period, _label in periods:
            if not in_period(period, at, stamp):
                continue
            for target in (pair[period], account[period], total[period]):
                target['fills'] += 1
                target['lots'] += volume
                side = target[end]
                side['fills'] += 1
                side['lots'] += volume
                one = target['symbols'].setdefault(
                    fill.get('symbol') or '?',
                    {'deals': 0, 'lots': 0.0, 'size': size,
                     'notional': 0.0, 'unpriced': 0,
                     'open': {'deals': 0, 'lots': 0.0, 'notional': 0.0},
                     'close': {'deals': 0, 'lots': 0.0, 'notional': 0.0}})
                one['deals'] += 1
                one['lots'] += volume
                one[end]['deals'] += 1
                one[end]['lots'] += volume
                if notional is None:
                    one['unpriced'] += 1
                else:
                    one['notional'] += notional
                    one[end]['notional'] += notional
                    side['notional'] += notional
                if notional is None:
                    target['unpriced'] += 1
                    continue
                target['notional'] += notional
                if leg in ('a', 'b'):
                    target[leg] += notional
    groups = list(by_pair.values()) + list(by_account.values()) + [total]
    for group in groups:
        for c in group.values():
            for name in ('notional', 'lots', 'a', 'b'):
                c[name] = round(c[name], 2)
            for side in (c['open'], c['close']):
                side['notional'] = round(side['notional'], 2)
                side['lots'] = round(side['lots'], 4)
            for one in c['symbols'].values():
                for side in (one['open'], one['close']):
                    side['notional'] = round(side['notional'], 2)
                    side['lots'] = round(side['lots'], 4)
                    side['price'] = (round(side['notional'] / (
                        side['lots'] * one['size']), 4)
                        if side['lots'] and one['size'] and
                        not one['unpriced'] else None)
                # The average price the notional implies: notional over
                # lots x contract size - the line reads as a product.
                priced = one['lots'] if not one['unpriced'] else None
                one['price'] = (round(one['notional'] / (priced *
                                                         one['size']), 4)
                                if priced and one['size'] else None)
                one['lots'] = round(one['lots'], 4)
                one['notional'] = round(one['notional'], 2)

    def listed(rows, key):
        return [dict(c, **{key: name}) for name, c in sorted(rows.items())
                if any(c[p]['fills'] for p, _ in periods)]

    return {'periods': [{'key': k, 'label': label} for k, label in periods],
            'date': date,
            'rows': listed(by_pair, 'pair_key'),
            'accounts': listed(by_account, 'account'),
            'total': total}


def okx_exit(position, fills_by_leg):
    """A CLOSED position as OKX filled it, leg by leg, from its own fills:
    the average open and close price, THIS trade's P&L on them (before
    fees; `okx_booked` is OKX's own figure, against its average entry
    when more than one trade is on), the fees OKX charged (open and close, maker and
    taker), and whether every contract opened has been closed on record
    - `complete`. `fills_by_leg`: {'leg_a': [fill rows], 'leg_b': ...}."""
    legs, complete = {}, True
    for leg in ('leg_a', 'leg_b'):
        rows = fills_by_leg.get(leg) or []
        out = {}
        for end in ('open', 'close'):
            mine = [r for r in rows if r.get('entry') == end]
            vol = sum(float(r.get('volume') or 0) for r in mine)
            out[end + '_volume'] = round(vol, 8)
            out[end + '_price'] = (sum(float(r.get('volume') or 0) *
                                       float(r.get('price') or 0)
                                       for r in mine) / vol) if vol else None
        # THIS TRADE'S OWN P&L: its own closing fills against its own
        # opening fills. Not OKX's fillPnl - OKX holds one position per
        # instrument and side, so with two trades on it books a close
        # against the AVERAGE entry of both: a take-profit on the second
        # trade reads there as a loss when the first entered worse.
        leg_info = (position or {}).get(leg) or {}
        size = float(leg_info.get('contract_size') or 0) or None
        opens = [r for r in rows if r.get('entry') == 'open']
        sign = -1.0 if str((opens[0] if opens else {}).get('side') or
                           leg_info.get('side') or '').lower() == 'sell' \
            else 1.0
        if size and out['open_price'] and out['close_price']:
            out['gross'] = round((out['close_price'] - out['open_price']) *
                                 out['close_volume'] * size * sign, 6)
        else:
            out['gross'] = None
        # What OKX booked on the closing fills (against its average).
        out['okx_booked'] = round(sum(float(r.get('profit') or 0)
                                      for r in rows
                                      if r.get('entry') == 'close'), 6)
        out['fees'] = round(-sum(float(r.get('fee') or 0) for r in rows), 6)
        out['maker'] = sum(1 for r in rows if r.get('order_type') == 'maker')
        out['taker'] = sum(1 for r in rows if r.get('order_type') == 'taker')
        expected = float(((position or {}).get(leg) or {}).get('volume')
                         or 0)
        need = out['open_volume'] or expected
        if not need or out['close_volume'] + 1e-9 < need:
            complete = False
        legs[leg] = out
    if any(l['gross'] is None for l in legs.values()):
        complete = False
    gross = round(sum(l['gross'] or 0.0 for l in legs.values()), 6)
    fees = round(sum(l['fees'] for l in legs.values()), 6)
    return {'legs': legs, 'gross': gross, 'fees': fees,
            'net': round(gross - fees, 6), 'complete': complete,
            'okx_booked': round(sum(l['okx_booked'] for l in legs.values()),
                                6),
            'maker': sum(l['maker'] for l in legs.values()),
            'taker': sum(l['taker'] for l in legs.values())}


def _median(values):
    values = sorted(v for v in values if v is not None)
    n = len(values)
    if not n:
        return None
    mid = n // 2
    return values[mid] if n % 2 else (values[mid - 1] + values[mid]) / 2.0


def daily_returns(trips, start_equity, first_day=None, last_day=None,
                  flows=None, gross=False, with_equity=False):
    """[(UTC day, P&L, return)] from the first day to the last, each
    day's closed net over the EQUITY at the start of that day (the
    starting equity, everything closed before it, and the money moved in
    or out before it) - the returns a time-weighted return is chained
    from. A day with no trade is a return of 0: the capital was still
    there.

    `flows`: deposits and withdrawals ({'at', 'amount'}), which change the
    capital but are not a return. One that lands DURING a day counts in
    that day's capital if it landed before the day's last trade closed
    (the trades had it behind them), and from the next day if after.
    `gross`: the day's result before fees, on the same equity (which
    still moves by the net)."""
    closed = [t for t in trips or () if t.get('pnl') is not None
              and t.get('closed_at') is not None]
    if not closed or not start_equity or start_equity <= 0:
        return []
    by_day, made, last_close = {}, {}, {}
    for t in closed:
        day = int(t['closed_at'] // 86400)
        made[day] = made.get(day, 0.0) + t['pnl']
        last_close[day] = max(last_close.get(day, 0.0), t['closed_at'])
        value = (t.get('gross_pnl') if gross else t['pnl'])
        by_day[day] = by_day.get(day, 0.0) + float(value or 0.0)
    first = min(made) if first_day is None else min(first_day, min(made))
    last = max(made) if last_day is None else max(last_day, max(made))
    moved, before = {}, {}
    for f in flows or ():
        day = int(f['at'] // 86400)
        if first <= day <= last:
            moved[day] = moved.get(day, 0.0) + float(f['amount'])
            if f['at'] < last_close.get(day, 0.0):
                before[day] = before.get(day, 0.0) + float(f['amount'])
    equity, out = float(start_equity), []
    for day in range(first, last + 1):
        pnl = by_day.get(day, 0.0)
        base = equity + before.get(day, 0.0)
        ret = pnl / base if base > 0 else 0.0
        out.append((day, pnl, ret, round(base, 2)) if with_equity
                   else (day, pnl, ret))
        equity += made.get(day, 0.0) + moved.get(day, 0.0)
    return out


def sharpe_annual(returns, per_year=365.0):
    """(Sharpe, Sortino, standard error of the Sharpe), annualised from
    daily returns, risk-free 0. The standard error is Lo's (2002):
    sqrt((1 + SR^2 / 2) / n) per day, annualised - with a few weeks of
    days it is as large as the Sharpe itself, and the reader is told."""
    import math
    n = len(returns)
    sharpe, sortino = _ratios(returns, math.sqrt(per_year))
    if sharpe is None:
        return None, sortino, None
    daily = sharpe / math.sqrt(per_year)
    se = math.sqrt((1.0 + daily * daily / 2.0) / n) * math.sqrt(per_year)
    return sharpe, sortino, round(se, 2)


def performance(trips, start_equity, now=None, period_start=None,
                flows=None):
    """THE STATISTICS AN ALLOCATOR READS, on the trades given:

    - RETURNS on the account, TIME-WEIGHTED: each day's net over the
      equity at the start of that day, chained. Not annualised under a
      year (GIPS: a part-year return is never annualised).
    - RISK: volatility and Sharpe / Sortino from those daily returns,
      annualised by sqrt(365) (crypto trades every day), risk-free 0,
      with the Sharpe's standard error; the deepest fall of the equity
      from a peak, trade by trade, as a % of that peak; best and worst
      day; the share of trading days that made money.
    - TRADES: win rate, profit factor, expectancy (mean net a trade) and
      the MEDIAN trade beside it - one outlier cannot carry a median -
      the payoff ratio, and the return on margin WEIGHTED by the margin
      each trade used (sum of net / sum of margin) with the median trade
      on margin: a small test trade weighs what it risked.
    """
    import math
    closed = sorted((t for t in trips or () if t.get('pnl') is not None
                     and t.get('closed_at') is not None),
                    key=lambda t: t['closed_at'])
    out = {'trades': len(closed), 'start_equity': start_equity}
    if not closed:
        return out
    first_day = int(period_start // 86400) if period_start else None
    last_day = int(now // 86400) if now else None
    days = daily_returns(closed, start_equity, first_day, last_day, flows)
    rets = [r for _d, _p, r in days]
    if rets:
        growth = 1.0
        for r in rets:
            growth *= 1.0 + r
        out['days'] = len(rets)
        out['twr'] = round((growth - 1.0) * 100.0, 3)
        # BEFORE FEES, on the same days and the same equity.
        gross_growth = 1.0
        gross_days = daily_returns(closed, start_equity, first_day,
                                   last_day, flows, gross=True,
                                   with_equity=True)
        for _d, _p, r, _e in gross_days:
            gross_growth *= 1.0 + r
        # Only where every trade's gross was measured: a missing one would
        # be read as a gross of 0.
        out['twr_gross'] = (round((gross_growth - 1.0) * 100.0, 3)
                            if all(t.get('gross_pnl') is not None
                                   for t in closed) else None)
        # Day by day, for the client's table: the net and its return, the
        # gross and its return, and the equity the day was measured on.
        out['daily'] = [(d, round(p, 2), r, round(gp, 2), gr, eq)
                        for (d, p, r), (_d, gp, gr, eq)
                        in zip(days, gross_days)]
        out['flows'] = round(sum(float(f['amount']) for f in flows or ()), 2)
        out['annualised'] = (round((growth ** (365.0 / len(rets)) - 1.0)
                                   * 100.0, 2) if len(rets) >= 365
                             else None)
        # The pace, compounded to a month and a year - a projection of
        # the period, said as one where it is under a year.
        out['monthly'], out['annual_pace'] = scaled_returns(
            (growth - 1.0) * 100.0, len(rets))
        if len(rets) >= 2:
            mean = sum(rets) / len(rets)
            var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
            out['volatility'] = round(math.sqrt(var) * math.sqrt(365.0)
                                      * 100.0, 2)
        out['sharpe'], out['sortino'], out['sharpe_se'] = \
            sharpe_annual(rets)
        traded = [(p, r) for _d, p, r in days if p]
        out['traded_days'] = len(traded)
        out['positive_days'] = (round(100.0 * sum(1 for p, _r in traded
                                                  if p > 0) / len(traded), 1)
                                if traded else None)
        out['best_day'] = round(max(rets) * 100.0, 3)
        out['worst_day'] = round(min(rets) * 100.0, 3)
        out['end_equity'] = round(start_equity + sum(
            t['pnl'] for t in closed) + out['flows'], 2)
    # Max drawdown, trade by trade, on the TIME-WEIGHTED index: each
    # trade's net over the equity it was taken on (deposits and
    # withdrawals before it included), so money moved in or out is never
    # read as a gain or a fall.
    if start_equity and start_equity > 0:
        moves = sorted(flows or (), key=lambda f: f['at'])
        equity, j = float(start_equity), 0
        index = peak = 1.0
        worst = 0.0
        for t in closed:
            while j < len(moves) and moves[j]['at'] < t['closed_at']:
                equity += float(moves[j]['amount'])
                j += 1
            index *= 1.0 + (t['pnl'] / equity if equity > 0 else 0.0)
            equity += t['pnl']
            peak = max(peak, index)
            worst = max(worst, (peak - index) / peak if peak > 0 else 0.0)
        out['max_dd_pct'] = round(worst * 100.0, 3)
        if worst > 0 and out.get('twr') is not None:
            out['return_over_dd'] = round(out['twr'] / (worst * 100.0), 2)
    pnls = [t['pnl'] for t in closed]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    out['win_rate'] = round(100.0 * len(wins) / len(pnls), 1)
    out['profit_factor'] = (round(sum(wins) / -sum(losses), 2)
                            if losses and sum(losses) < 0 else None)
    out['expectancy'] = round(sum(pnls) / len(pnls), 2)
    out['median_trade'] = round(_median(pnls), 2)
    out['payoff'] = (round((sum(wins) / len(wins)) /
                           -(sum(losses) / len(losses)), 2)
                     if wins and losses and sum(losses) < 0 else None)
    based = [t for t in closed if t.get('margin')]
    used = sum(float(t['margin']) for t in based)
    out['margin_weighted'] = (round(sum(t['pnl'] for t in based) / used
                                    * 100.0, 3) if used else None)
    out['median_on_margin'] = (None if not based else round(_median(
        [t.get('pct_margin') for t in based]), 3))
    held = [t.get('held_sec') for t in closed if t.get('held_sec')]
    out['median_held'] = _median(held)
    return out


def group_stats(trips, start_equity, period_start=None, now=None):
    """One Breakdown row's risk-adjusted figures, on the SAME days and
    the same equity as the whole: the margin-weighted return, the median
    trade on margin, and the annualised Sharpe of its daily P&L."""
    closed = [t for t in trips or () if t.get('pnl') is not None
              and t.get('closed_at') is not None]
    based = [t for t in closed if t.get('margin')]
    used = sum(float(t['margin']) for t in based)
    first_day = int(period_start // 86400) if period_start else None
    last_day = int(now // 86400) if now else None
    days = daily_returns(closed, start_equity, first_day, last_day)
    sharpe, _sortino, se = sharpe_annual([r for _d, _p, r in days]) \
        if len(days) >= 2 else (None, None, None)
    return {'margin_weighted': (round(sum(t['pnl'] for t in based) / used
                                      * 100.0, 3) if used else None),
            'median_on_margin': (None if not based else round(_median(
                [t.get('pct_margin') for t in based]), 3)),
            'median_trade': (None if not closed else
                             round(_median([t['pnl'] for t in closed]), 2)),
            'sharpe': sharpe, 'sharpe_se': se}


def split_track_record(positions, since):
    """(live, testing): the trades opened on or after the track record's
    start, and those before it - the testing period, which no statistic
    of the track record includes. `since` None: all of it is live."""
    rows = list(positions or ())
    if not since:
        return rows, []
    live = [p for p in rows if (p.get('opened_at') or 0) >= since]
    test = [p for p in rows if (p.get('opened_at') or 0) < since]
    return live, test


def testing_summary(positions, since):
    """What the testing period was, in one line's figures."""
    closed = [p for p in positions or () if p.get('closed_at') is not None
              and _pnl(p) is not None]
    if not closed:
        return None
    return {'since': since, 'trades': len(closed),
            'wins': sum(1 for p in closed if _pnl(p) > 0),
            'net': round(sum(_pnl(p) for p in closed), 2),
            'first': min(p.get('opened_at') or p['closed_at']
                         for p in closed),
            'last': max(p['closed_at'] for p in closed)}


#: Days in an average month (365.25 / 12).
MONTH_DAYS = 30.4375


def scaled_returns(return_pct, days):
    """(monthly %, annualised %) from a return over `days`, compounded:
    (1 + r) ** (30.44 / days) - 1 and (1 + r) ** (365 / days) - 1. A
    PROJECTION of the period's pace, not a forecast; None under a day."""
    if return_pct is None or not days or days < 1:
        return None, None
    growth = 1.0 + return_pct / 100.0
    if growth <= 0:
        return -100.0, -100.0
    return (round((growth ** (MONTH_DAYS / days) - 1.0) * 100.0, 2),
            round((growth ** (365.0 / days) - 1.0) * 100.0, 2))
