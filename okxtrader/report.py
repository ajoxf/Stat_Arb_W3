"""The printable trading report: the Analysis tab's record as one
document - the logo, the headline returns, the equity curve, the split
by ladder and by who traded, and every closed trade - laid out for A4
landscape and the browser's Print / Save as PDF.

Built from `analysis.report`, the same numbers the tab shows. It works
out nothing of its own beyond sums of those rows.

THE LOGO: a file named `report_logo.png` (or .svg, .jpg, .jpeg, .webp)
beside config.json, embedded in the page; without one, the Nexus mark.
"""

import base64
import calendar
import html
import os
import re
import time

LOGO_NAMES = ('report_logo.svg', 'report_logo.png', 'report_logo.jpg',
              'report_logo.jpeg', 'report_logo.webp')
LOGO_TYPES = {'.svg': 'image/svg+xml', '.png': 'image/png',
              '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
              '.webp': 'image/webp'}

NEXUS_MARK = (
    '<svg class="mark" viewBox="0 0 16 16" xmlns="http://www.w3.org/2000/svg">'
    '<rect x="4" y="7.2" width="8" height="1.6" fill="#1a1a1a"/>'
    '<circle cx="4.6" cy="8" r="2.6" fill="#2f6fb0"/>'
    '<circle cx="11.4" cy="8" r="2.6" fill="#c0342f"/></svg>')

DASH = '—'
MASK = '•••••'

#: How the money a trade made is shown: in full, masked (the column is
#: there, the dollars are dots) or hidden (the columns are left out).
#: The percentages - on margin, on capital, the win rate - stay either
#: way: a report can be shared without saying how much was traded.
PNL_MODES = ('show', 'mask', 'hide')


def logo_html(folder):
    """The trader's own logo, embedded, or the Nexus mark."""
    for name in LOGO_NAMES:
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            try:
                with open(path, 'rb') as f:
                    data = base64.b64encode(f.read()).decode('ascii')
            except OSError:
                continue
            kind = LOGO_TYPES[os.path.splitext(name)[1].lower()]
            return (f'<img class="logo" alt="logo" '
                    f'src="data:{kind};base64,{data}">')
    return NEXUS_MARK


def _e(text):
    return html.escape(str(text))


def money(x, sign=True):
    if x is None:
        return DASH
    x = round(x, 2) + 0.0
    s = f'${abs(x):,.2f}'
    if not sign:
        return s
    return ('+' if x > 0 else ('−' if x < 0 else '')) + s


def pct(x, places=2):
    if x is None:
        return DASH
    return ('+' if x > 0 else ('−' if x < 0 else '')) + \
        f'{abs(x):.{places}f}%'


def tone(x):
    return '' if not x else ('up' if x > 0 else 'down')


def spread(x):
    if x is None:
        return DASH
    text = f'{x:.4f}'.rstrip('0')
    whole, _, frac = text.partition('.')
    return whole + '.' + frac.ljust(2, '0')


def pace(x, places=2):
    """A projected return: as `pct`, but past ±10,000% it says so
    rather than print a number no one can read - a short period's pace
    compounded to a year can run to dozens of digits."""
    if x is not None and abs(x) >= 10000:
        return ('> +' if x > 0 else '< −') + '10,000%'
    return pct(x, places)


def held(seconds):
    if seconds is None:
        return DASH
    s = max(0, int(round(seconds)))
    h, m = s // 3600, (s % 3600) // 60
    return f'{h}h {m}m' if h else (f'{m}m {s % 60}s' if m else f'{s}s')


def clock(at, with_date=True):
    if not at:
        return DASH
    t = time.localtime(at)
    return time.strftime('%d %b %H:%M' if with_date else '%H:%M', t)


def size(value):
    if value is None:
        return DASH
    return f'{value:,.2f}'.rstrip('0').rstrip('.')


def window_text(window):
    """'20 Nov 2026 14:05 – 27 Nov 2026 19:10 UTC (7.2 days) · ' - the
    time frame a figure covers, or '' when it is not known."""
    if not window or window[0] is None or window[1] is None:
        return ''
    since, until = window
    stamp = '%d %b %Y %H:%M'
    days = max(0.0, (until - since) / 86400.0)
    return (f'<b>{time.strftime(stamp, time.gmtime(since))} – '
            f'{time.strftime(stamp, time.gmtime(until))} UTC</b> '
            f'({days:.1f} days) · ')


def volume_html(v, pnl='show'):
    """VOLUME TRADED over the period: every deal, the ones that opened a
    position and the ones that closed one, instrument by instrument -
    lots x contract size x price = notional. The money masked or left
    out as the report's P&L is; deals and lots always shown."""
    if not v or not v.get('fills'):
        return ''
    hide = pnl == 'hide'

    def cash(x):
        if hide:
            return ''
        return MASK if pnl != 'show' else money(x, sign=False)

    def row(name, end, x, size, bold=False):
        coins = (x['lots'] * size) if size else None
        price = x.get('price')
        tag = 'b' if bold else 'span'
        return (f'<tr><td class="l">{_e(name)}</td><td>{end}</td>'
                f'<td>{x.get("deals", x.get("fills"))}</td>'
                f'<td>{x["lots"]:,.2f}</td>'
                f'<td>{"" if size is None else f"{size:g}"}</td>'
                f'<td>{"" if coins is None else f"{coins:,.4f}"}</td>'
                f'<td>{"" if price is None or hide or pnl != "show" else f"{price:,.2f}"}</td>'
                + ('' if hide else f'<td><{tag}>{cash(x.get("notional"))}'
                                   f'</{tag}></td>') + '</tr>')
    rows = []
    for name in sorted(v.get('symbols') or {}):
        x = v['symbols'][name]
        if x.get('open'):
            rows.append(row(name, 'open', x['open'], x.get('size')))
            rows.append(row('', 'close', x['close'], x.get('size')))
        rows.append(row('' if x.get('open') else name,
                        'total' if x.get('open') else 'both', x,
                        x.get('size'), bold=True))
    if v.get('open'):
        rows.append(row('Opening deals', 'open', v['open'], None, True))
        rows.append(row('Closing deals', 'close', v['close'], None, True))
    rows.append(row('Total', 'both', v, None, True))
    return ('<section class="panel jr"><h2>Volume traded <small>'
            + window_text(v.get('window')) + 'every '
            'deal, opening and closing: 1 lot bought and sold to close is 2 '
            'lots · notional = lots × contract size × price</small></h2>'
            '<table class="journal volume"><thead><tr>'
            '<th class="l">Instrument</th><th>Open / close</th>'
            '<th>Deals</th><th>Lots</th><th>Contract size</th><th>Coins</th>'
            '<th>Average price</th>' + ('' if hide else '<th>Notional</th>')
            + '</tr></thead><tbody>' + ''.join(rows) + '</tbody></table>'
            '</section>')


def ratio_pair(a, b):
    def one(x):
        return DASH if x is None else f'{x:.2f}'
    return f'{one(a)} · {one(b)}'


def fills_text(t):
    """Maker or taker per leg, in -> out: `M/T → M/M`."""
    f = t.get('fills') or {}
    if not any(f.get(k) for k in ('entry_a', 'entry_b', 'exit_a',
                                  'exit_b')):
        return DASH
    return (f'{f.get("entry_a") or DASH}/{f.get("entry_b") or DASH} → '
            f'{f.get("exit_a") or DASH}/{f.get("exit_b") or DASH}')


def trade_ref(row):
    """A trade's reference: its number on the desk's whole record,
    `#12` - the same in every table, every period and every report."""
    number = row.get('trade_no')
    return f'#{number}' if number else DASH


def side(value):
    return {'BUY': 'Long', 'SELL': 'Short'}.get(value, value or DASH)


def period_text(days):
    return {0: 'Whole record', 1: 'Last day', 7: 'Last 7 days',
            30: 'Last 30 days'}.get(int(days) if days == int(days) else -1,
                                     f'Last {days:g} days')


def equity_svg(trips, width=1000, height=190, cash=None):
    """The running net P&L, trade by trade, oldest first."""
    cash = cash or money
    points = [t['cum_pnl'] for t in trips if t.get('cum_pnl') is not None]
    if len(points) < 1:
        return ''
    values = [0.0] + points
    lo, hi = min(values), max(values)
    if hi == lo:
        hi, lo = hi + 1, lo - 1
    pad = (hi - lo) * 0.1
    lo, hi = lo - pad, hi + pad
    left, right, top, bottom = 64, 12, 10, 24
    w, h = width - left - right, height - top - bottom

    def x(i):
        return left + w * i / max(1, len(values) - 1)

    def y(v):
        return top + h * (hi - v) / (hi - lo)

    line = ' '.join(f'{x(i):.1f},{y(v):.1f}' for i, v in enumerate(values))
    area = (f'{x(0):.1f},{y(0):.1f} ' + line +
            f' {x(len(values) - 1):.1f},{y(0):.1f}')
    ticks = []
    for k in range(5):
        v = lo + (hi - lo) * k / 4
        ticks.append(f'<line x1="{left}" x2="{width - right}" '
                     f'y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
                     f'<text x="{left - 6}" y="{y(v) + 3:.1f}" '
                     f'class="ax" text-anchor="end">'
                     f'{_e(cash(v))}</text>')
    labels = []
    step = max(1, len(points) // 12)
    for i in range(1, len(values)):
        if i % step == 0 or i == len(values) - 1:
            labels.append(f'<text x="{x(i):.1f}" y="{height - 6}" '
                          f'class="ax" text-anchor="middle">{i}</text>')
    dots = ''.join(
        f'<circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="2.2" class="dot"/>'
        for i, v in enumerate(values) if i)
    return (f'<svg class="equity" viewBox="0 0 {width} {height}" '
            f'preserveAspectRatio="none" xmlns="http://www.w3.org/2000/svg">'
            + ''.join(ticks) +
            f'<line x1="{left}" x2="{width - right}" y1="{y(0):.1f}" '
            f'y2="{y(0):.1f}" class="zero"/>'
            f'<polygon points="{area}" class="area"/>'
            f'<polyline points="{line}" class="line"/>' + dots +
            ''.join(labels) + '</svg>')


def _group(trips, key):
    out = {}
    for t in trips:
        if t.get('pnl') is None:
            continue
        row = out.setdefault(key(t), {'n': 0, 'wins': 0, 'net': 0.0,
                                      'fees': 0.0, 'held': 0.0, 'trips': []})
        row['trips'].append(t)
        row['n'] += 1
        row['wins'] += 1 if t['pnl'] > 0 else 0
        row['net'] += t['pnl']
        row['fees'] += t.get('fees') or 0.0
        row['held'] += t.get('held_sec') or 0.0
    return out


def split_table(title, groups, cash=None, hide=False, equity=None,
                period_start=None, now=None):
    """One Breakdown table. Each row on the same basis as the whole:
    its Sharpe from ITS daily P&L over the SAME days and the same
    equity, annualised; its return on margin WEIGHTED by the margin its
    trades used; the median trade beside the net."""
    if not groups:
        return ''
    cash = cash or money

    def figures(g):
        from . import analysis
        return analysis.group_stats(g['trips'], equity, period_start, now)

    def money_cells(g, f):
        if hide:
            return ''
        return (f'<td class="{tone(g["net"])}">{cash(g["net"])}</td>'
                f'<td class="{tone(f["median_trade"])}">'
                f'{cash(f["median_trade"])}</td>'
                f'<td>{cash(g["fees"], sign=False)}</td>')

    def risk_cells(f):
        weighted, sharpe = f['margin_weighted'], f['sharpe']
        return (f'<td class="{tone(weighted)}">{pct(weighted)}</td>'
                f'<td>{DASH if sharpe is None else f"{sharpe:.2f}"}</td>')
    rows = []
    for name, g in sorted(groups.items()):
        f = figures(g)
        rows.append(
            f'<tr><td class="l">{_e(name)}</td><td>{g["n"]}</td>'
            f'<td>{g["wins"]} / {g["n"] - g["wins"]}</td>'
            f'<td>{100.0 * g["wins"] / g["n"]:.1f}%</td>'
            + money_cells(g, f) + risk_cells(f) +
            f'<td>{held(g["held"] / g["n"])}</td></tr>')
    return (f'<table class="split"><thead><tr><th class="l">{_e(title)}</th>'
            '<th>Trades</th><th>Won / lost</th><th>Win rate</th>' +
            ('' if hide else '<th>Net P&amp;L</th><th>Median trade</th>'
                             '<th>Fees</th>') +
            '<th>On margin<br><small>weighted</small></th>'
            '<th>Sharpe<br><small>annualised</small></th>'
            '<th>Avg held</th></tr></thead><tbody>' + ''.join(rows) +
            '</tbody></table>')


def sharpe_words(perf):
    """Under the Sharpe: what it is measured on, how sure it is, and -
    with too few days to read much into it - that it is indicative."""
    days = perf.get('days') or 0
    se = perf.get('sharpe_se')
    if perf.get('sharpe') is None:
        return 'daily, annualised - too few days to measure'
    words = f'daily on equity, annualised · ±{se:.2f} · {days} days'
    return words + (' · indicative under 90 days' if days < 90 else '')


def testing_line(testing, cash):
    """The testing period, set aside: one line, never a statistic."""
    if not testing:
        return ''
    since = time.strftime('%d %b %Y', time.gmtime(testing['since']))
    return (f'<section class="testing"><b>Track record from {since}.</b> '
            f'Before it, {testing["trades"]} testing trade(s) '
            f'({testing["wins"]} won, net {cash(testing["net"])}) - '
            'not in any figure on this report.</section>')


def stats_panel(perf, d, gross, fees, hide, cash):
    """PERFORMANCE STATISTICS, the way an allocator reads a track
    record: returns, risk and trades side by side."""
    if not perf.get('trades'):
        return ''

    def row(label, value, cls=''):
        return (f'<tr><td class="l">{label}</td>'
                f'<td class="{cls}">{value}</td></tr>')

    def num(x, digits=2):
        return DASH if x is None else f'{x:.{digits}f}'
    returns = ''.join([
        row('Gross return, time-weighted, before fees',
            pct(perf.get('twr_gross'), 2) if perf.get('twr_gross')
            is not None else DASH if not perf.get('start_equity') else
            pct(gross / perf['start_equity'] * 100.0), tone(gross)),
        row('Return, time-weighted' + (f' ({perf["days"]} days)'
                                       if perf.get('days') else ''),
            pct(perf.get('twr'), 2), tone(perf.get('twr'))),
        row('Monthly, compounded', pace(perf.get('monthly'), 2),
            tone(perf.get('monthly'))),
        row('Annualised', (pct(perf['annualised'], 1)
                           if perf.get('annualised') is not None
                           else pace(perf.get('annual_pace'), 1)
                           + (f' <small>projected from {perf["days"]} '
                              'days</small>' if perf.get('days') else '')),
            tone(perf.get('annualised') if perf.get('annualised')
                 is not None else perf.get('annual_pace'))),
        row('Best day', pct(perf.get('best_day'), 2),
            tone(perf.get('best_day'))),
        row('Worst day', pct(perf.get('worst_day'), 2),
            tone(perf.get('worst_day'))),
        row('Days in profit', DASH if perf.get('positive_days') is None
            else f'{perf["positive_days"]:.0f}% of '
                 f'{perf.get("traded_days") or 0} trading days'),
        row('Days measured', str(perf.get('days') or 0))])
    risk = ''.join([
        row('Sharpe, annualised', num(perf.get('sharpe')) + (
            '' if perf.get('sharpe_se') is None
            else f' <small>±{perf["sharpe_se"]:.2f}</small>')),
        row('Sortino, annualised', num(perf.get('sortino'))),
        row('Volatility, annualised', pct(perf.get('volatility'), 1)),
        row('Max drawdown', pct(-(perf.get('max_dd_pct') or 0), 2),
            'down' if perf.get('max_dd_pct') else ''),
        row('Return ÷ max drawdown', num(perf.get('return_over_dd'))),
        row('Deepest point inside a trade', DASH if d.get(
            'open_max_pct_capital') is None
            else pct(-d['open_max_pct_capital'], 2), 'down')])
    trades = ''.join([
        row('Trades · win rate', f'{perf.get("trades")} · '
            + (DASH if perf.get('win_rate') is None
               else f'{perf["win_rate"]:.1f}%')),
        row('Profit factor · payoff', num(perf.get('profit_factor')) + ' · '
            + num(perf.get('payoff'))),
        row('On margin, weighted', pct(perf.get('margin_weighted'), 2),
            tone(perf.get('margin_weighted'))),
        row('Median trade on margin', pct(perf.get('median_on_margin'), 2),
            tone(perf.get('median_on_margin'))),
        '' if hide else row('Mean · median trade',
                            cash(perf.get('expectancy')) + ' · '
                            + cash(perf.get('median_trade'))),
        '' if hide else row('Gross P&amp;L · fees', cash(gross) + ' · '
                            + cash(fees, sign=False)),
        row('Fees, of gross', DASH if not gross or gross <= 0
            else f'{fees / gross * 100.0:.1f}%'),
        row('Median time held', held(perf.get('median_held')))])
    return ('<section class="panel stats"><h2>Performance statistics '
            '<small>daily returns on the account\u2019s equity, '
            'risk-free 0</small></h2><div class="cols">'
            f'<table><thead><tr><th class="l" colspan="2">Returns</th></tr>'
            f'</thead><tbody>{returns}</tbody></table>'
            f'<table><thead><tr><th class="l" colspan="2">Risk</th></tr>'
            f'</thead><tbody>{risk}</tbody></table>'
            f'<table><thead><tr><th class="l" colspan="2">Trades</th></tr>'
            f'</thead><tbody>{trades}</tbody></table></div></section>')


def analysis_risk(trips):
    from . import analysis
    return analysis.risk_ratios(trips)


def render(body, names=None, days=7.0, pair_key=None, now=None,
           logo='', desk_name='Nexus', pnl='show', link=None):
    """The whole report as one HTML page. `pnl`: one of PNL_MODES.
    `link(mode)`: this report's address in that mode, for the toolbar."""
    pnl = pnl if pnl in PNL_MODES else 'show'
    hide = pnl == 'hide'

    def cash(x, sign=True):
        return money(x, sign) if pnl == 'show' else MASK
    names = names or {}
    now = time.time() if now is None else now
    s = body.get('summary') or {}
    d = body.get('drawdown') or {}
    trips = list(reversed(body.get('journal') or []))      # oldest first
    priced = [t for t in trips if t.get('pnl') is not None]
    gross = sum(t['gross_pnl'] for t in priced
                if t.get('gross_pnl') is not None)
    fees = sum(t['fees'] for t in priced if t.get('fees') is not None)
    wins = [t['pnl'] for t in priced if t['pnl'] > 0]
    losses = [t['pnl'] for t in priced if t['pnl'] <= 0]
    avg_win = sum(wins) / len(wins) if wins else None
    avg_loss = sum(losses) / len(losses) if losses else None
    factor = (sum(wins) / -sum(losses)) if losses and sum(losses) < 0 \
        else None
    span = ''
    if trips:
        first = min(t['opened_at'] or t['closed_at'] for t in trips)
        span = (time.strftime('%d %b %Y', time.localtime(first)) + ' – ' +
                time.strftime('%d %b %Y',
                              time.localtime(trips[-1]['closed_at'])))

    def name(key):
        return names.get(key) or key or DASH

    def tile(label, value, cls='', note=''):
        # A long figure steps down a size rather than out of its tile.
        shown = len(re.sub(r'<[^>]+>', '', str(value)))
        if 'two-line' not in cls and shown > 13:
            cls += ' longer'
        elif 'two-line' not in cls and shown > 9:
            cls += ' long'
        return (f'<div class="tile"><div class="tl">{label}</div>'
                f'<div class="tv {cls}">{value}</div>'
                f'<div class="tn">{note}</div></div>')

    capital = s.get('capital')
    perf = body.get('performance') or {}
    base = perf.get('start_equity') or capital
    sharpe_note = sharpe_words(perf)
    tiles = ''.join([
        '' if hide else
        tile('Net P&amp;L', cash(s.get('net_pnl')), tone(s.get('net_pnl')),
             'after every fee'),
        '' if hide else
        tile('Gross P&amp;L', cash(gross), tone(gross),
             f'before fees · fees {cash(fees, sign=False)}' + (
                 f' ({fees / gross * 100.0:.0f}% of gross)'
                 if gross and gross > 0 else '')),
        tile('Gross return', pct(perf.get('twr_gross'), 2)
             if perf.get('twr_gross') is not None else
             DASH if not base else pct(gross / base * 100.0),
             tone(gross), 'time-weighted, before fees'
             if perf.get('twr_gross') is not None
             else 'on capital, before fees'),
        tile('Return' + (f' ({perf["days"]} days)' if perf.get('days')
                         else ''), pct(perf.get('twr'), 2),
             tone(perf.get('twr')),
             ('time-weighted · ' + (
                  f'{pct(perf["annualised"], 1)} a year'
                  if perf.get('annualised') is not None
                  else f'≈ {pace(perf.get("monthly"), 2)} a month at '
                       'this pace'))
             if base else 'capital not set'),
        tile('Sharpe · Sortino', ratio_pair(perf.get('sharpe'),
                                            perf.get('sortino')), '',
             sharpe_note),
        tile('Max drawdown', DASH if perf.get('max_dd_pct') is None
             else pct(-perf['max_dd_pct'], 2),
             'down' if perf.get('max_dd_pct') else '',
             'of the equity at its peak' + (
                 f' · {cash(-d["max"])}' if d.get('max') and not hide
                 and pnl == 'show' else '')),
        tile('Win rate', '' if perf.get('win_rate') is None
             else f'{perf["win_rate"]:.1f}%', '',
             f'{s.get("wins") or 0} won · {s.get("losses") or 0} lost'),
        tile('Profit factor', DASH if perf.get('profit_factor') is None
             else f'{perf["profit_factor"]:.2f}', '',
             'won ÷ lost · payoff ' + (DASH if perf.get('payoff') is None
                                       else f'{perf["payoff"]:.2f}')),
        tile('On margin', pct(perf.get('margin_weighted'), 2),
             tone(perf.get('margin_weighted')),
             'weighted by the margin each trade used · median trade '
             + pct(perf.get('median_on_margin'), 2)),
        '' if hide else
        tile('Median trade', cash(perf.get('median_trade')),
             tone(perf.get('median_trade')),
             'mean ' + cash(perf.get('expectancy')) + ' a trade'),
        tile('Trades closed', str(s.get('closed') or 0), '',
             f'{s.get("open") or 0} still open'),
    ])
    stats = stats_panel(perf, d, gross, fees, hide, cash)
    testing = testing_line(body.get('testing'), cash)

    def fee_cell(t):
        fee = t.get('fee', t.get('fees'))
        if fee is None:
            return DASH
        # ~ : the desk's estimate, where OKX's fills are not recorded.
        return ('' if str(t.get('fees_source', 'OKX')).startswith('OKX')
                or pnl != 'show' else '~') + cash(fee, sign=False)

    def jcash(x, sign=True):
        # In the journal, $100,000 and more without the cents: a column of
        # six-figure amounts is read to the dollar, and the cents pushed
        # the table past the page.
        if pnl != 'show' or x is None or abs(x) < 100000:
            return cash(x, sign)
        text = f'${abs(round(x)):,.0f}'
        return text if not sign else (
            ('+' if x > 0 else '−' if x < 0 else '') + text)

    def capital_used(t):
        # The margin both legs tied up at entry, as a share of the
        # capital: how much of the account the trade put to work.
        value = t.get('pct_capital_used')
        return DASH if value is None else f'{value:.1f}%'

    def fee_share(t):
        value = t.get('fees_pct_gross')
        return DASH if value is None else f'{value:.1f}%'

    rows = []
    columns = 14 if hide else 20
    # Money moved in or out of the account: NOT a trade, and kept out of
    # every return - but on the journal, where the Account column jumps.
    moves = sorted(body.get('transfers') or (), key=lambda x: x['at'])

    def transfer_row(x):
        amount = x.get('amount') or 0.0
        what = ('Transfer in' if amount > 0 else 'Transfer out')
        return (f'<tr class="xfer"><td class="no">⇄</td>'
                f'<td>{clock(x.get("at"))}</td>'
                f'<td class="l" colspan="{columns - 3}"><b>{what} '
                f'{"" if hide else cash(amount)}</b> · deposit or withdrawal'
                f' on OKX’s ledger, not a trade: the capital changed, and it'
                f' is kept out of every return</td>'
                f'<td class="acct">'
                f'{"" if hide else jcash(x.get("balance"), sign=False)}'
                '</td></tr>')
    # NEWEST FIRST: the latest trade at the top of the journal, each
    # transfer above the first trade that closed after it.
    for i, t in reversed(list(enumerate(trips, 1))):
        while moves and t.get('closed_at') is not None and \
                moves[-1]['at'] > t['closed_at']:
            rows.append(transfer_row(moves.pop()))
        rows.append(
            f'<tr><td class="no">{trade_ref(t)}</td>'
            f'<td>{clock(t.get("opened_at"))}<br>'
            f'<span class="closed">{clock(t.get("closed_at"))}</span></td>'
            f'<td class="l">{_e(name(t.get("pair_key")))}</td>'
            f'<td>{side(t.get("side"))}</td>'
            f'<td>{"Algo" if t.get("source") == "ALGO" else "Manual"}'
            f'{" (parked)" if t.get("parked") else ""}</td>'
            f'<td>{size(t.get("quantity"))}</td>'
            f'<td>{spread(t.get("entry_spread"))}<br>'
            f'<span class="closed">→ {spread(t.get("exit_spread"))}'
            '</span></td>'
            f'<td>{held(t.get("held_sec"))}</td>'
            f'<td class="l">{_e(t.get("exit_reason") or DASH)}'
            + (f'<div class="jnote">“{_e(t["note"])}”</div>'
               if t.get('note') else '') + '</td>'
            + f'<td>{fills_text(t)}</td>'
            + ('' if hide else
               f'<td>{jcash(t.get("gross_pnl"))}</td>'
               f'<td>{fee_cell(t)}</td>')
            + f'<td>{fee_share(t)}</td>'
            + ('' if hide else
               f'<td class="{tone(t.get("pnl"))}"><b>{jcash(t.get("pnl"))}</b>'
               '</td>') +
            f'<td class="{tone(t.get("pct_margin"))}">'
            f'{pct(t.get("pct_margin"))}</td>'
            f'<td class="{tone(t.get("pct_capital"))}">'
            f'{pct(t.get("pct_capital"), 3)}</td>'
            f'<td>{capital_used(t)}</td>'
            + ('' if hide else
               '<td>' + (DASH if t.get('notional') is None else
                         MASK if pnl != 'show' else
                         f'${t["notional"]:,.0f}') + '</td>')
            + ('' if hide else
               f'<td class="{tone(t.get("cum_pnl"))}">{jcash(t.get("cum_pnl"))}'
               '</td>'
               f'<td class="acct">{jcash(t.get("account_bal"), sign=False)}'
               '</td>') +
            '</tr>')
    while moves:
        rows.append(transfer_row(moves.pop()))
    journal = ('<table class="journal"><thead><tr><th>Trade<br>no</th>'
               '<th>Opened<br>closed</th>'
               '<th class="l">Ladder</th><th>Side</th>'
               '<th>Who</th><th>Size</th><th>Spread<br>in → out</th>'
               '<th>Held</th><th class="l">Exit</th><th>Fills A/B<br>'
               'in → out</th>' +
               ('' if hide else '<th>Gross</th><th>Fees</th>') +
               '<th class="nw">Fees %<br>of gross</th>' +
               ('' if hide else '<th>Net P&amp;L</th>') +
               '<th>On margin</th><th>On capital</th>'
               '<th class="nw">% of capital<br>used</th>' +
               ('' if hide else '<th>Notional value</th><th>Running</th>'
                                '<th>Account</th>') +
               '</tr></thead><tbody>' +
               (''.join(rows) or '<tr><td colspan="20">No closed trade in '
                                 'this period.</td></tr>') +
               '</tbody></table>')

    acct = body.get('account') or {}
    account_line = ''
    if acct.get('opening') is not None and not hide:
        moved = sum(float(x.get('amount') or 0.0)
                    for x in body.get('transfers') or ())
        made = sum(t['pnl'] for t in priced)
        other = (acct.get('latest') or 0.0) - acct['opening'] - made - moved
        account_line = (f' · OKX account: opening '
                        f'{cash(acct["opening"], sign=False)}'
                        f' + trades {cash(made)}'
                        + (f' + transfers {cash(moved)}' if moved else '')
                        + (f' + funding and other {cash(other)}'
                           if abs(other) >= 0.01 else '')
                        + f' = now {cash(acct.get("latest"), sign=False)} '
                        f'(OKX’s ledger)')
        rec = acct.get('reconcile') or {}
        if rec:
            account_line += (f' · balance check: OKX now '
                             f'{cash(rec.get("okx_balance"), sign=False)} '
                             + ('✓' if rec.get('ok') else
                                f'({cash(rec.get("gap"))} apart)'))
    tally = body.get('fee_tally') or {}
    fee_line = ''
    if tally.get('trades'):
        fills_n = (tally.get('maker_fills') or 0) + \
            (tally.get('taker_fills') or 0)
        parts = []
        if not hide:
            parts.append(f'<b>Gross</b> {cash(tally.get("gross"))}')
            parts.append(f'<b>Fees</b> {cash(tally.get("fees"), sign=False)}'
                         f' over {tally["trades"]} trade(s)' + (
                             f' = <b>{tally["fees_pct_gross"]:.1f}% of '
                             f'gross</b>' if tally.get('fees_pct_gross')
                             is not None else ''))
            if tally.get('fees_bp_notional') is not None:
                expected = tally.get('expected_bp') or {}
                parts.append(f'<b>{tally["fees_bp_notional"]:.1f} bp</b> of '
                             'notional' + (
                                 f' (all maker {expected["maker"]:.1f} bp, '
                                 f'all taker {expected["taker"]:.1f} bp)'
                                 if expected else ''))
            if tally.get('measured'):
                parts.append(
                    f'<b>maker</b> {cash(tally.get("maker_fees"), sign=False)}'
                    f' ({tally.get("maker_fills") or 0} fills)')
                parts.append(
                    f'<b>taker</b> {cash(tally.get("taker_fees"), sign=False)}'
                    f' ({tally.get("taker_fills") or 0} fills)')
        elif fills_n:
            parts.append(f'<b>Fills</b> {tally.get("maker_fills") or 0} maker'
                         f' · {tally.get("taker_fills") or 0} taker')
        if fills_n:
            parts.append(f'{100.0 * (tally.get("maker_fills") or 0) / fills_n:.0f}'
                         '% of fills maker')
        if tally.get('estimated') and not hide:
            parts.append(f'{tally["estimated"]} trade(s) estimated (~): '
                         'their OKX fills are not on record')
        fee_line = '<p class="tally">' + ' · '.join(parts) + '</p>'

    def share(value, base):
        if value is None or not base:
            return DASH
        return pct(value / base * 100.0)
    ex_rows = []
    for r in body.get('excursion') or []:                  # newest first
        mae = None if r.get('mae') is None else -r['mae']
        mfe = r.get('mfe')
        ex_rows.append(
            f'<tr><td class="no">{trade_ref(r)}</td>'
            f'<td>{clock(r.get("closed_at"))}</td>'
            f'<td class="l">{_e(name(r.get("pair_key")))}</td>'
            f'<td>{side(r.get("side"))}</td>'
            f'<td class="l">{_e(r.get("exit_reason") or DASH)}</td>'
            + ('' if hide else f'<td class="down">{cash(mae)}</td>') +
            f'<td class="{tone(mae)}">{share(mae, r.get("capital") or capital)}</td>'
            f'<td class="{tone(mae)}">{share(mae, r.get("margin"))}</td>'
            + ('' if hide else f'<td class="up">{cash(mfe)}</td>') +
            f'<td class="{tone(mfe)}">{share(mfe, r.get("capital") or capital)}</td>'
            f'<td class="{tone(mfe)}">{share(mfe, r.get("margin"))}</td>'
            + ('' if hide else
               f'<td class="{tone(r.get("pnl"))}">{cash(r.get("pnl"))}</td>')
            + '<td>' + (DASH if r.get('utilisation_pct') is None
                        else f'{r["utilisation_pct"]:.0f}%') + '</td></tr>')
    excursion = ''
    if ex_rows:
        excursion = (
            '<section class="panel jr"><h2>Worst and best points '
            '<small>MAE: the worst net P&amp;L while open · MFE: the best · '
            'each on the capital and on the margin the trade tied up'
            '</small></h2><table class="journal excursion"><thead><tr>'
            '<th>Trade<br>no</th>'
            '<th>Closed</th><th class="l">Ladder</th><th>Side</th>'
            '<th class="l">Exit</th>' +
            ('' if hide else '<th>MAE</th>') +
            '<th>MAE<br>% capital</th><th>MAE<br>% margin</th>' +
            ('' if hide else '<th>MFE</th>') +
            '<th>MFE<br>% capital</th><th>MFE<br>% margin</th>' +
            ('' if hide else '<th>Net P&amp;L</th>') +
            '<th>Kept</th></tr></thead><tbody>' + ''.join(ex_rows) +
            '</tbody></table></section>')

    volume = volume_html(body.get('volume'), pnl)

    if pnl == 'show':
        axis = money
    elif capital:
        def axis(v):
            return pct(v / capital * 100.0)
    else:
        def axis(v):
            return ''
    curve = equity_svg(trips, cash=axis)
    basis = dict(cash=cash, hide=hide, equity=base,
                 period_start=body.get('period_start'), now=now)
    by_pair = split_table('Ladder', _group(
        trips, lambda t: name(t.get('pair_key'))), **basis)
    by_who = split_table('Who traded', _group(
        trips, lambda t: 'Algo' if t.get('source') == 'ALGO' else 'Manual'),
        **basis)
    extremes = '' if hide else (
        f'<div><span>Best trade</span><b class="up">'
        f'{cash(d.get("best_trade"))}</b></div>'
        f'<div><span>Worst trade</span><b class="down">'
        f'{cash(d.get("worst_trade"))}</b></div>')
    modes = ''.join(
        f'<a class="{"on" if m == pnl else ""}" href="{_e(link(m))}">'
        f'{m.title()}</a>' for m in PNL_MODES) if link else ''

    def capital_text():
        # The desk's capital is the trading account's CASH on OKX's own
        # ledger. OKX's equity can be more: a position or an asset on the
        # account that is not one of the desk's trades - said beside it,
        # and in none of the returns.
        if pnl != 'show':
            return 'not shown' if capital else 'not set'
        ledger = body.get('ledger') or {}
        rec = (body.get('account') or {}).get('reconcile') or {}
        if ledger.get('latest') is not None:
            text = (money(ledger['latest'], sign=False)
                    + ' (OKX cash, its ledger)')
            equity = rec.get('okx_equity')
            if equity and abs(equity - ledger['latest']) >= 1.0:
                text += (f' · OKX equity {money(equity, sign=False)}, '
                         f'{money(equity - ledger["latest"], sign=False)} '
                         'not the desk’s')
            return text
        if not capital:
            return 'not set'
        return money(capital, sign=False) + (
            ' (account balance)' if s.get('capital_source') == 'balance'
            else '')

    meta = [('Period', period_text(days) + (f' · {span}' if span
                                            else '')),
            ('Ladders', name(pair_key) if pair_key else 'Every ladder'),
            ('Capital managed', capital_text()),
            ('Prepared', time.strftime('%d %b %Y, %H:%M',
                                       time.localtime(now)))]
    meta_html = ''.join(f'<div><span>{k}</span>{_e(v)}</div>'
                        for k, v in meta)

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(desk_name)} — Trading Report</title>
<style>{CSS}</style></head>
<body>
<div class="toolbar"><button onclick="window.print()">Print / Save as PDF</button>
{f'<span class="modes">Net P&amp;L: {modes}</span>' if modes else ''}
<span>A4 landscape. In the print dialog, turn on “Background graphics”
for the colours.</span></div>
<main>
<header class="head">
  <div class="brand">{logo}<div><div class="desk">{_e(desk_name)}</div>
  <h1>Trading Report</h1><div class="sub">ETH vs BTC spread desk · OKX</div></div></div>
  <div class="meta">{meta_html}</div>
</header>
{testing}<section class="tiles">{tiles}</section>
{stats}
<section class="two">
  <div class="panel"><h2>Equity curve <small>running net {'' if pnl == 'show'
  else ('as a share of capital ' if capital else '')}after each closed
  trade</small></h2>{curve or '<p class="none">No closed trade yet.</p>'}</div>
  <div class="panel"><h2>Breakdown</h2>{by_pair}{by_who}
  <div class="kv">{extremes}
  <div><span>Capital used / trade</span><b>{'' if s.get('capital_used_avg') is None else f"{s['capital_used_avg']:.1f}% avg · {s.get('capital_used_max') or 0:.1f}% max"}</b></div></div></div>
</section>
<section class="panel jr"><h2>Trade journal <small>{len(trips)} closed
trade(s), newest first{account_line}</small></h2>{journal}{fee_line}</section>
{volume}
{excursion}
<footer class="notes"><b>Net P&amp;L</b> is after every fee. <b>Fills</b>:
how OKX filled leg A / leg B at the entry and the exit (M maker, T taker).
<b>Fees</b>: what OKX charged on the trade’s fills. <b>Account</b>: the
OKX account’s balance after the trade’s last fill, from OKX’s own ledger
(funding and transfers included). <b>Fees % of gross</b>:
the fees as a share of what the spread move made (a dash where the move
lost). <b>On margin</b>:
net ÷ the margin both legs tied up at entry. <b>On capital</b>: net ÷
the account’s cash when the trade opened (OKX’s ledger; the capital
managed where there is no ledger). <b>% of capital used</b>: the margin
both legs tied up at entry ÷ that same capital. <b>Capital managed</b>: the trading
account’s cash on OKX’s ledger; where OKX’s equity is more, the rest is a
position or an asset on the account that is not one of the desk’s trades,
and is in none of these figures. <b>Transfers</b>
(⇄): deposits and withdrawals - they change the capital, so they are kept
out of every return (time-weighted: a transfer during a day is in that
day's capital if it landed before the day's trades closed). <b>Return</b>: time-weighted - each
day's net ÷ the equity at the start of that day, chained; a period under
a year is never annualised. <b>Sharpe</b> and <b>Sortino</b>: the daily
returns' mean over their standard deviation (Sortino: over the losses'
deviation only), days with no trade counted, annualised by √365,
risk-free 0; ± is the Sharpe's standard error (Lo, 2002) - under 90 days
it is wide, and the figure indicative. <b>Max drawdown</b>: the deepest
fall of the equity from a peak, trade by trade, as a % of that peak.
<b>On margin, weighted</b>: every trade's net ÷ every trade's margin, so
each trade weighs what it risked; the <b>median</b> trade beside it is
the typical one, which one outlier cannot move. <b>Profit factor</b>:
won ÷ lost, in money; <b>payoff</b>: the average win ÷ the average loss.
In the Breakdown, each row's Sharpe is on the same days and equity as
the whole. Funding is not included. Built from
the desk’s own record of fills; past results do not promise future ones.
</footer>
</main></body></html>"""



#: Who a report is for. The TRADER's report is the desk's whole record;
#: the CLIENT's shows returns only - no ladder, instrument, side, size,
#: trade or count of trades, nothing that says what was traded or how
#: often.
AUDIENCES = ('trader', 'client')


def _periods(trips, days, now):
    """Closed P&L summed by day (a month or less) or by month, oldest
    first: [(label, pnl)]. Only the sums leave here - never a trade.
    Days are UTC days, as everywhere else on the desk."""
    monthly = days <= 0 or days > 31
    fmt, label = ('%Y-%m', '%b %Y') if monthly else ('%Y-%m-%d',
                                                     '%a %d %b %Y')
    out = {}
    for t in trips:
        if t.get('pnl') is None or t.get('closed_at') is None:
            continue
        at = time.gmtime(t['closed_at'])
        key = time.strftime(fmt, at)
        if key not in out:
            out[key] = [time.strftime(label, at), 0.0]
        out[key][1] += t['pnl']
    return monthly, [tuple(out[k]) for k in sorted(out)]


def _deployed(trips, monthly):
    """{period label: (margin, peak)} - the CAPITAL DEPLOYED in each
    period, as sums only:

    - `margin`: the margin of the trades that CLOSED in it, each counted
      once - what its result was earned on;
    - `peak`: the most margin tied up AT ONCE at any moment in it (a
      trade open across midnight counts in both days), so margin used
      twice in a row is not counted twice."""
    fmt, label = ('%Y-%m', '%b %Y') if monthly else ('%Y-%m-%d',
                                                     '%a %d %b %Y')
    closed = [t for t in trips if t.get('pnl') is not None
              and t.get('closed_at') is not None]
    out = {}
    for t in closed:
        at = time.gmtime(t['closed_at'])
        key = time.strftime(fmt, at)
        row = out.setdefault(key, [time.strftime(label, at), 0.0, 0.0])
        row[1] += float(t.get('margin') or 0.0)
    for key, row in out.items():
        if monthly:
            y, m = (int(x) for x in key.split('-'))
            start = calendar.timegm((y, m, 1, 0, 0, 0))
            end = calendar.timegm((y + (m == 12), m % 12 + 1, 1, 0, 0, 0))
        else:
            start = calendar.timegm(time.strptime(key, '%Y-%m-%d'))
            end = start + 86400
        moves = []
        for t in closed:
            opened = t.get('opened_at') or t['closed_at']
            margin = float(t.get('margin') or 0.0)
            if not margin or opened >= end or t['closed_at'] < start:
                continue
            moves.append((max(opened, start), 1, margin))
            moves.append((min(t['closed_at'], end), 0, -margin))
        # A close and an open at the same moment: the close first - the
        # margin is freed before it is used again.
        level = peak = 0.0
        for _at, _kind, change in sorted(moves):
            level += change
            peak = max(peak, level)
        row[2] = peak
    return {row[0]: (round(row[1], 2), round(row[2], 2))
            for row in out.values()}


def _gross_periods(trips, monthly):
    """{period label: gross P&L} - before fees, summed as the net is."""
    fmt, label = ('%Y-%m', '%b %Y') if monthly else ('%Y-%m-%d',
                                                     '%a %d %b %Y')
    out = {}
    for t in trips:
        if t.get('closed_at') is None or t.get('gross_pnl') is None:
            continue
        name = time.strftime(label, time.gmtime(t['closed_at']))
        out[name] = round(out.get(name, 0.0) + t['gross_pnl'], 2)
    return out


def render_client(body, days=7.0, now=None, logo='', desk_name='Nexus',
                  pnl='show', link=None):
    """The CLIENT's report: what the capital returned over the period,
    and how far it fell on the way. Nothing about what was traded, or
    how many times. `pnl` hides or masks the money as on the trader's
    report; the percentages stay."""
    pnl = pnl if pnl in PNL_MODES else 'show'
    hide = pnl == 'hide'

    def cash(x, sign=True):
        return money(x, sign) if pnl == 'show' else MASK
    now = time.time() if now is None else now
    s = body.get('summary') or {}
    d = body.get('drawdown') or {}
    trips = list(reversed(body.get('journal') or []))
    capital = s.get('capital') or 0.0

    def on_cap(x):
        return None if x is None or not capital else x / capital * 100.0
    monthly, periods = _periods(trips, days, now)
    # TIME-WEIGHTED, where the equity is known day by day (OKX's ledger):
    # each period's return is its days' returns chained, each day on the
    # equity it started with - so a deposit is never read as a gain, and
    # a trade on a small account is not shrunk by today's larger one.
    perf = body.get('performance') or {}
    by_period = {}
    pfmt = '%b %Y' if monthly else '%a %d %b %Y'
    for row in perf.get('daily') or ():
        day, _pnl, r, _gp, gr, equity = row
        label = time.strftime(pfmt, time.gmtime(day * 86400))
        cell = by_period.setdefault(label, [1.0, 1.0, equity])
        cell[0] *= 1.0 + r
        cell[1] *= 1.0 + gr
    period_ret = {k: (v[0] - 1.0) * 100.0 for k, v in by_period.items()}
    period_gross = {k: (v[1] - 1.0) * 100.0 for k, v in by_period.items()}
    period_equity = {k: v[2] for k, v in by_period.items()}
    # Only on the ledger's equity: without it the capital is one figure,
    # and the table stays on it.
    weighted = bool(by_period) and bool(body.get('ledger'))
    # ONE SOURCE for every total on the page: the periods' own sums, so
    # the Net P&L tile is the table's last cumulative figure to the cent.
    periods = [(label, round(value, 2)) for label, value in periods]
    net = round(sum(v for _l, v in periods), 2) if periods else None
    ret = None if net is None or not capital else net / capital * 100.0
    if weighted and perf.get('twr') is not None:
        ret = perf['twr']
    # DRAWDOWN ON THE TABLE'S OWN BASIS: the worst fall of the
    # cumulative result from a peak, period end to period end - a fall
    # the client can find in the table. The deeper fall within a period
    # (trade by trade, at each trade's worst point) is said beside it.
    peak = running = fall = 0.0
    for _label, value in periods:
        running += value
        peak = max(peak, running)
        fall = max(fall, peak - running)
    fall_pct = None
    if weighted:
        index = top = 1.0
        worst_fall = 0.0
        for label, _value in periods:
            index *= 1.0 + period_ret.get(label, 0.0) / 100.0
            top = max(top, index)
            worst_fall = max(worst_fall, (top - index) / top)
        fall_pct = worst_fall * 100.0
    inner = max(d.get('max') or 0.0, d.get('open_max') or 0.0)
    best = max(periods, key=lambda p: p[1]) if periods else None
    worst = min(periods, key=lambda p: p[1]) if periods else None
    if weighted and periods:
        best = max(periods, key=lambda p: period_ret.get(p[0], 0.0))
        worst = min(periods, key=lambda p: period_ret.get(p[0], 0.0))

    def period_pct(item):
        # A period's return: chained from its days where they are known.
        if item is None:
            return None
        if weighted:
            return period_ret.get(item[0])
        return on_cap(item[1])
    unit = 'month' if monthly else 'day'
    # The DAYS the return is over: the period's own, or - the whole
    # record - from the first trade's day to today.
    gross_total = (round(sum(v for v in _gross_periods(
        trips, monthly).values()), 2) if periods else None)
    span_days = ((body.get('performance') or {}).get('days')
                 or (int(round(days)) if days > 0 else None))
    from .analysis import scaled_returns
    monthly_ret, annual_ret = scaled_returns(ret, span_days)

    def tile(label, value, cls='', note=''):
        return (f'<div class="tile"><div class="tl">{label}</div>'
                f'<div class="tv {cls}">{value}</div>'
                f'<div class="tn">{note}</div></div>')
    tiles = ''.join([
        tile('Return on capital' + (f' ({span_days} days)' if span_days
                                    else ''), pct(ret), tone(ret),
             'after trading costs' if capital else 'capital not set'),
        tile('Gross return on capital',
             pct(perf['twr_gross']) if weighted
             and perf.get('twr_gross') is not None
             else pct(on_cap(gross_total)),
             tone(gross_total), 'before trading costs (fees)'
             if capital else 'capital not set'),
        tile('Monthly return', pace(monthly_ret), tone(monthly_ret),
             f'compounded from {span_days} days' if span_days else ''),
        tile('Annualised return', pace(annual_ret, 1), tone(annual_ret),
             (f'compounded from {span_days} days'
              + (' - a projection of the pace, not a forecast'
                 if span_days < 365 else '')) if span_days else ''),
        '' if hide else
        tile('Gross P&amp;L', cash(gross_total), tone(gross_total),
             'before trading costs · costs ' + cash(
                 None if gross_total is None or net is None
                 else gross_total - net, sign=False)),
        '' if hide else
        tile('Net P&amp;L', cash(net), tone(net), 'after trading costs'),
        tile('Sharpe ratio', DASH if (body.get('performance') or {}).get(
            'sharpe') is None else f"{body['performance']['sharpe']:.2f}",
             '', 'Sortino ' + (DASH if (body.get('performance') or {}).get(
                 'sortino') is None
                 else f"{body['performance']['sortino']:.2f}") + ' · '
             + sharpe_words(body.get('performance') or {})),
        tile('Max drawdown', DASH if not periods
             else pct(-fall_pct) if fall_pct is not None
             else pct(-on_cap(fall)) if capital else cash(-fall),
             'down' if fall else '',
             f'worst fall from a peak, {unit} end to {unit} end' + (
                 f', {cash(-fall)}' if capital and pnl == 'show' and fall
                 else '') + (
                 f'. Within a {unit}: {pct(-on_cap(inner))}'
                 if capital and inner > fall + 0.005 else '')),
        tile(f'Best {unit}', DASH if best is None else
             pct(period_pct(best)) if capital or weighted else cash(best[1]),
             tone(best and best[1]), _e(best[0]) if best else ''),
        tile(f'Worst {unit}', DASH if worst is None else
             pct(period_pct(worst)) if capital or weighted
             else cash(worst[1]),
             tone(worst and worst[1]), _e(worst[0]) if worst else ''),
    ])

    deployed = _deployed(trips, monthly)
    gross_by = _gross_periods(trips, monthly)

    def share(value, base):
        return None if not base else value / base * 100.0
    rows, running, chained = [], 0.0, 1.0
    for label, value in periods:
        running += value
        margin, peak = deployed.get(label, (0.0, 0.0))
        on_margin, on_used = share(value, margin), share(value, peak)
        gross_day = gross_by.get(label)
        if weighted:
            chained *= 1.0 + period_ret.get(label, 0.0) / 100.0
            base_then = period_equity.get(label) or capital
            ret_cell, gross_cell = (period_ret.get(label),
                                    period_gross.get(label))
            cum_cell = (chained - 1.0) * 100.0
            used_cell = (None if not peak or not base_then
                         else peak / base_then * 100.0)
        else:
            ret_cell, gross_cell = on_cap(value), on_cap(gross_day)
            cum_cell = on_cap(running)
            used_cell = (None if not peak or not capital
                         else peak / capital * 100.0)
        rows.append(
            f'<tr><td class="l">{_e(label)}</td>' +
            ('' if hide else
             f'<td class="{tone(gross_day)}">{cash(gross_day)}</td>'
             f'<td class="{tone(value)}">{cash(value)}</td>') +
            f'<td class="{tone(gross_day)}">{pct(gross_cell)}</td>'
            f'<td class="{tone(value)}">{pct(ret_cell)}</td>'
            + ('' if hide else
               f'<td>{cash(peak, sign=False) if peak else DASH}</td>') +
            f'<td>{DASH if used_cell is None else f"{used_cell:.1f}%"}</td>'
            f'<td class="{tone(on_used)}">{pct(on_used)}</td>'
            f'<td class="{tone(on_margin)}">{pct(on_margin)}</td>'
            f'<td class="{tone(running)}"><b>{pct(cum_cell)}</b></td>'
            + ('' if hide else
               f'<td class="{tone(running)}">{cash(running)}</td>') +
            '</tr>')
    # The latest period at the top; its cumulative figures were run in
    # time order above.
    rows.reverse()
    table = ('<table class="returns"><thead><tr>'
             f'<th class="l">{"Month" if monthly else "Day"}</th>' +
             ('' if hide else '<th>Gross P&amp;L<br><small>before fees'
                              '</small></th><th>Net P&amp;L<br><small>after '
                              'fees</small></th>') +
             '<th>Gross return<br><small>before fees</small></th>'
             '<th>Return<br><small>on capital</small></th>' +
             ('' if hide else '<th>Capital<br><small>deployed</small></th>') +
             '<th>Capital<br><small>utilised</small></th>' +
             '<th>Return on capital<br><small>deployed</small></th>'
             '<th>Return<br><small>on margin</small></th>'
             '<th>Cumulative return</th>' +
             ('' if hide else '<th>Cumulative P&amp;L</th>') +
             '</tr></thead><tbody>' +
             (''.join(rows) or '<tr><td colspan="11">No result in this '
                               'period.</td></tr>') + '</tbody></table>')
    modes = ''.join(
        f'<a class="{"on" if m == pnl else ""}" href="{_e(link(m))}">'
        f'{m.title()}</a>' for m in PNL_MODES) if link else ''
    start = None if days <= 0 else now - days * 86400.0
    span = '' if start is None else (
        time.strftime('%d %b %Y', time.localtime(start)) + ' – ' +
        time.strftime('%d %b %Y', time.localtime(now)))
    meta = [('Period', period_text(days) + (f' · {span}' if span else '')),
            ('Capital managed', ((money(capital, sign=False) + (
                ' (balance at the period start)' if
                s.get('capital_source') == 'balance at the start' else
                ' (OKX ledger at the period start)' if
                s.get('capital_source') == 'OKX ledger at the period start'
                else '') + (
                f' · transfers in the period {money(perf.get("flows"))}'
                if perf.get('flows') else ''))
                if pnl == 'show' else 'not shown')
             if capital else 'not set'),
            ('Prepared', time.strftime('%d %b %Y, %H:%M',
                                       time.localtime(now)))]
    meta_html = ''.join(f'<div><span>{k}</span>{_e(v)}</div>'
                        for k, v in meta)
    css = CSS.replace('Trading Report', 'Performance Report')
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(desk_name)} — Performance Report</title>
<style>{css}</style></head>
<body>
<div class="toolbar"><button onclick="window.print()">Print / Save as PDF</button>
{f'<span class="modes">Net P&amp;L: {modes}</span>' if modes else ''}
<span>Client report: returns only, no trade details. A4 landscape.</span></div>
<main>
<header class="head">
  <div class="brand">{logo}<div><div class="desk">{_e(desk_name)}</div>
  <h1>Performance Report</h1><div class="sub">Returns on the capital
  managed</div></div></div>
  <div class="meta">{meta_html}</div>
</header>
<section class="tiles client">{tiles}</section>
<section class="panel"><h2>Returns by {unit}</h2>{table}</section>
<footer class="notes"><b>Return</b> is the net result after trading
costs, time-weighted: each day's result over the account's equity at the
start of that day, chained, so deposits and withdrawals change the
capital but are never counted as a return (a transfer during a day is in
that day's capital if it landed before the day's trades closed).
<b>Gross P&amp;L</b> is what the trades made before trading costs (fees);
<b>Net P&amp;L</b> after them. <b>Cumulative return</b> chains each
{unit}'s return. <b>Capital
deployed</b>: the most margin tied up at any one moment in the {unit}; <b>capital utilised</b> is
that as a % of the capital managed;
<b>return on capital deployed</b> is the net over it. <b>Return on
margin</b>: the net over the margin of every trade closed in the {unit},
each counted once. <b>Sharpe</b> is the
average daily return on the account's equity over its standard deviation,
<b>Sortino</b> over its downside deviation only - days with no trade
included, annualised by √365, risk-free 0; ± is its standard error, wide
under 90 days, when the figure is indicative. A result belongs to
the {unit} (UTC) its trade closed in. <b>Max drawdown</b>: the worst
fall of the cumulative result from a peak, {unit} end to {unit} end.
Funding is not included. Past results do not promise future ones.</footer>
</main></body></html>"""

CSS = """
@page { size: A4 landscape; margin: 9mm 9mm 11mm;
  @bottom-left { content: "Nexus \\2014  Trading Report"; font: 8px Segoe UI, Arial, sans-serif; color: #6b7280; }
  @bottom-right { content: "Page " counter(page) " of " counter(pages); font: 8px Segoe UI, Arial, sans-serif; color: #6b7280; } }
:root { --ink:#1f2933; --mute:#6b7280; --line:#d5dae1; --band:#f3f5f8;
  --navy:#16324f; --up:#127a3a; --down:#b42318; }
* { box-sizing: border-box; }
body { margin: 0; background: #e9ecf0; color: var(--ink);
  font: 12px/1.35 "Segoe UI", Arial, sans-serif;
  -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.toolbar { position: sticky; top: 0; z-index: 2; display: flex; gap: 12px;
  align-items: center; padding: 8px 16px; background: var(--navy); color: #dbe4ee; }
.toolbar .modes a { color: #dbe4ee; margin: 0 2px; padding: 3px 9px;
  border: 1px solid #5b7590; border-radius: 3px; text-decoration: none; }
.toolbar .modes a.on { background: #fff; color: var(--navy); border-color: #fff; }
.toolbar button { font: 600 12px inherit; padding: 6px 14px; border: 0;
  border-radius: 4px; background: #fff; color: var(--navy); cursor: pointer; }
main { max-width: 1120px; margin: 16px auto; background: #fff; padding: 22px 26px;
  box-shadow: 0 1px 4px rgba(0,0,0,.12); }
.head { display: flex; justify-content: space-between; align-items: flex-end;
  border-bottom: 3px solid var(--navy); padding-bottom: 10px; gap: 20px; }
.brand { display: flex; align-items: center; gap: 14px; }
.mark, .logo { width: 56px; height: 56px; object-fit: contain; }
.logo { width: auto; max-width: 180px; }
.desk { font-weight: 700; letter-spacing: .18em; text-transform: uppercase;
  font-size: 11px; color: var(--mute); }
h1 { margin: 0; font-size: 24px; color: var(--navy); letter-spacing: -.01em; }
.sub { color: var(--mute); font-size: 11px; }
.meta { display: grid; grid-template-columns: auto auto; gap: 2px 18px;
  font-size: 11px; text-align: right; }
.meta span { color: var(--mute); margin-right: 6px; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(100px, 1fr)); gap: 8px; margin: 14px 0; }
.tile { border: 1px solid var(--line); border-top: 3px solid var(--navy);
  border-radius: 3px; padding: 7px 8px; background: var(--band); }
.tl { font-size: 9.5px; text-transform: uppercase; letter-spacing: .06em; color: var(--mute); }
.tv { font-size: 15px; font-weight: 700; margin: 2px 0; white-space: nowrap; }
/* A value of two figures breaks between them rather than out of the tile. */
.tv .pair { display: inline-block; }
.tv.two-line { white-space: normal; line-height: 1.15; }
.tv.long { font-size: 12.5px; } .tv.longer { font-size: 11px; }
.tn { font-size: 9.5px; color: var(--mute); }
.two { display: grid; grid-template-columns: 1.35fr 1fr; gap: 12px; }
.panel { border: 1px solid var(--line); border-radius: 3px; padding: 8px 10px; }
h2 { margin: 0 0 6px; font-size: 12.5px; color: var(--navy); text-transform: uppercase;
  letter-spacing: .05em; }
h2 small { text-transform: none; letter-spacing: 0; color: var(--mute); font-weight: 400; }
.equity { width: 100%; height: 190px; display: block; }
.equity .grid { stroke: #e6e9ee; } .equity .zero { stroke: #8a94a3; stroke-dasharray: 3 3; }
.equity .area { fill: rgba(22,50,79,.08); }
.equity .line { fill: none; stroke: var(--navy); stroke-width: 2; vector-effect: non-scaling-stroke; }
.equity .dot { fill: var(--navy); } .equity .ax { font-size: 10px; fill: var(--mute); }
table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
th, td { border: 1px solid var(--line); padding: 3px 5px; text-align: center; white-space: nowrap; }
th { background: var(--navy); color: #fff; font-weight: 600; font-size: 10.5px; }
td.l, th.l { text-align: left; }
.split { margin-bottom: 8px; font-size: 11px; }
.journal { font-size: 9px; table-layout: auto; }
.journal th, .journal td { padding: 2px 3px; }
/* Free text wraps inside its column rather than pushing out of it. */
.journal td.l { white-space: normal; overflow-wrap: anywhere;
  max-width: 140px; }
.journal th { white-space: normal; }
.tally { margin: 6px 0 0; font-size: 10.5px; }
.jnote { margin-top: 2px; font-style: italic; color: #5b4a12; }
td.no { font-weight: 700; color: var(--navy); }
.journal .closed { color: var(--mute); }
.journal td.acct { font-weight: 600; color: var(--navy); }
.journal tr.xfer td { background: #fff8e6; color: #5b4a12; }
.journal th.nw { white-space: nowrap; }
.excursion { margin-top: 2px; }
.returns { font-size: 12px; }
.returns th small { font-weight: 400; opacity: .85; }
.stats { margin: 0 0 12px; break-inside: avoid; }
.stats .cols { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
.stats table { font-size: 11px; }
.stats td.l { color: #33404f; }
.stats td small { color: var(--mute); }
.testing { margin: 10px 0 0; padding: 6px 10px; font-size: 11px; background: #fff7e0;
  border: 1px solid #f0d48a; border-radius: 3px; }
.returns td, .returns th { padding: 5px 10px; }
.tiles.client { grid-template-columns: repeat(4, 1fr); }
.tiles.client .tv { font-size: 22px; }
.journal tbody tr:nth-child(even) td { background: var(--band); }
.journal thead { display: table-header-group; }
.journal tr { break-inside: avoid; }
.jr { margin-top: 12px; }
.kv { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; font-size: 11px; }
.kv span { display: block; color: var(--mute); font-size: 9.5px; text-transform: uppercase; }
.up { color: var(--up); } .down { color: var(--down); }
.none { color: var(--mute); }
.notes { margin-top: 10px; font-size: 9.5px; color: var(--mute); border-top: 1px solid var(--line);
  padding-top: 6px; }
@media print {
  body { background: #fff; } .toolbar { display: none; }
  main { margin: 0; padding: 0; box-shadow: none; max-width: none; }
  .two { break-inside: avoid; }
}
"""
