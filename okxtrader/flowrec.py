"""THE MARKET RECORDER - order flow, positioning and volatility, saved
every few minutes so the warning signs before a shock can be tested.

On 3 December 2026 BTC fell 13% in nine hours while ETH fell 5%, and the
ETH vs BTC spread ran from -18 to +117. Before it, the candles were
quiet. The one sign of a setup was CROWDING: about three accounts long
for every one short, rising while the price drifted down. Whether that
(or open interest, funding, liquidations, a thinning book or option
volatility) warns ahead of time cannot be tested: OKX keeps two days of
these at five minutes and three months of funding. So the desk keeps its
own record from here on.

Every `every_sec` seconds (5 minutes), for BTC and ETH, from OKX's PUBLIC
market data (no key, the same for a demo or a live account):

  mark          the mark price
  oi_usd        open interest, $ (and oi_ccy in coin)
  funding       the funding rate now, the premium, and when it is paid
  ls_accounts   long/short ACCOUNT ratio, all accounts, last 5 minutes
  ls_top        the same for the top traders
  taker         taker BUY and SELL volume, $, the last closed 5 minutes
  liq           liquidations since the last read: longs and shorts, $
  book          the mid, the spread (bp) and the $ resting within 0.1%,
                0.5% and 1% of the mid on each side
  iv            option implied volatility (OKX's mark vol) at the money
                for the nearest expiry a day or more away, and the 25-delta
                skew (put vol minus call vol)

One JSON line per read goes to `flow_YYYY-MM.jsonl` in the `flow` folder
next to the desk's status file. Each part is read on its own: one that
fails is left out and its reason kept in `errors`; a read where every
part failed writes nothing.

A RECORD ONLY: nothing is traded, filtered, sized or sent from it. It
reads on a thread of its own and a slow answer never holds up a poll.
"""

import calendar
import json
import logging
import os
import threading
import time

BASE = 'https://www.okx.com'
COINS = ('BTC', 'ETH')
#: Bands of the book counted, as fractions of the mid.
BOOK_BANDS = (0.001, 0.005, 0.01)


def _http_get(url, timeout=10.0):
    import requests
    response = requests.get(url, timeout=timeout,
                            headers={'Accept': 'application/json'})
    response.raise_for_status()
    body = response.json()
    if str(body.get('code', '0')) != '0':
        raise ValueError(f"OKX: {body.get('msg') or body.get('code')}")
    return body.get('data')


def _swap(coin):
    return f'{coin}-USDT-SWAP'


# ---------------------------------------------------------------- parsers

def parse_oi(data):
    row = (data or [{}])[0]
    return {'oi_usd': float(row['oiUsd']), 'oi_ccy': float(row['oiCcy'])}


def parse_funding(data):
    row = (data or [{}])[0]
    return {'rate': float(row['fundingRate']),
            'premium': (None if row.get('premium') in (None, '')
                        else float(row['premium'])),
            'paid_at': int(row['fundingTime']) // 1000}


def parse_ratio(data):
    """The newest row of a rubik ratio: [ts, ratio]."""
    row = (data or [[None, None]])[0]
    return {'at': int(row[0]) // 1000, 'ratio': float(row[1])}


def parse_taker(data):
    """The newest CLOSED 5 minutes of taker volume in $: rows are
    [ts, sell, buy], newest first, and the first one is still forming."""
    rows = data or []
    row = rows[1] if len(rows) > 1 else rows[0]
    sell, buy = float(row[1]), float(row[2])
    return {'at': int(row[0]) // 1000, 'buy_usd': buy, 'sell_usd': sell,
            'imbalance': (buy - sell) / (buy + sell) if buy + sell else None}


def parse_book(data, contract_size):
    """Mid, spread and $ resting within each band of the mid, each side.
    Book sizes are in contracts; OKX's full book, 5,000 levels a side,
    reaches well past 1% for BTC and ETH."""
    book = (data or [{}])[0]
    bids = [(float(r[0]), float(r[1])) for r in book.get('bids') or []]
    asks = [(float(r[0]), float(r[1])) for r in book.get('asks') or []]
    if not bids or not asks:
        raise ValueError('an empty book')
    mid = (bids[0][0] + asks[0][0]) / 2.0
    out = {'mid': mid,
           'spread_bp': round((asks[0][0] - bids[0][0]) / mid * 1e4, 3),
           # How far the book that came back reaches, % of the mid (the
           # nearer side): a band beyond it is counted only that far.
           'reach_pct': round(min(mid - bids[-1][0], asks[-1][0] - mid)
                              / mid * 100, 3)}
    for band in BOOK_BANDS:
        key = f'{band * 100:g}pct'
        out[f'bid_usd_{key}'] = round(sum(
            p * q * contract_size for p, q in bids if p >= mid * (1 - band)))
        out[f'ask_usd_{key}'] = round(sum(
            p * q * contract_size for p, q in asks if p <= mid * (1 + band)))
    return out


def parse_liquidations(data, contract_size, since_ms):
    """Liquidations after `since_ms`: $ of longs and of shorts forced out,
    their count, and the newest time seen (the next read's start)."""
    longs = shorts = 0.0
    count, newest = 0, since_ms
    for group in data or []:
        for d in group.get('details') or []:
            ts = int(d.get('ts') or d.get('time') or 0)
            if ts <= since_ms:
                continue
            usd = float(d['sz']) * contract_size * float(d['bkPx'])
            if d.get('posSide') == 'long':
                longs += usd
            else:
                shorts += usd
            count += 1
            newest = max(newest, ts)
    return {'long_usd': round(longs), 'short_usd': round(shorts),
            'count': count}, newest


def _expiry(inst_id):
    """ETH-USD-261206-1400-P -> its expiry, 08:00 UTC that day."""
    day = inst_id.split('-')[2]
    return calendar.timegm(time.strptime('20' + day + ' 08', '%Y%m%d %H'))


def parse_iv(data, now, min_life_sec=86400):
    """At-the-money vol and the 25-delta skew for the nearest expiry at
    least `min_life_sec` away. Vols as fractions (0.65 = 65%)."""
    by_exp = {}
    for row in data or []:
        try:
            exp = _expiry(row['instId'])
        except (KeyError, IndexError, ValueError):
            continue
        if exp - now >= min_life_sec:
            by_exp.setdefault(exp, []).append(row)
    if not by_exp:
        raise ValueError('no option expiry a day or more away')
    exp = min(by_exp)
    rows = by_exp[exp]
    fwd = float(rows[0]['fwdPx'])
    strike = min({float(r['instId'].split('-')[3]) for r in rows},
                 key=lambda k: abs(k - fwd))
    atm = [float(r['markVol']) for r in rows
           if float(r['instId'].split('-')[3]) == strike]
    calls = [r for r in rows if r['instId'].endswith('-C')]
    puts = [r for r in rows if r['instId'].endswith('-P')]
    skew = None
    if calls and puts:
        c25 = min(calls, key=lambda r: abs(float(r['deltaBS']) - 0.25))
        p25 = min(puts, key=lambda r: abs(float(r['deltaBS']) + 0.25))
        skew = round(float(p25['markVol']) - float(c25['markVol']), 4)
    return {'expiry': exp, 'fwd': fwd, 'atm': round(sum(atm) / len(atm), 4),
            'skew_25d': skew}


# ---------------------------------------------------------------- reader

class FlowRecorder:
    """Reads the market every `every_sec` seconds on its own thread and
    appends one line a read to the month's file in `folder`."""

    #: Contract sizes of the USDT swaps, used until OKX's own are read.
    CONTRACT = {'BTC': 0.01, 'ETH': 0.1}

    def __init__(self, folder, every_sec=300.0, fetch=None, clock=time.time,
                 background=True, coins=COINS):
        self.folder = folder
        self.every_sec = float(every_sec or 0.0)
        #: None: this module's `_http_get`, looked up at each read.
        self.fetch = fetch
        self.clock = clock
        self.background = background
        self.coins = tuple(coins)
        self._lock = threading.Lock()
        self._busy = False
        self._last_try = None
        self._last_written = None
        self._rows = 0
        self._error = None
        self._liq_since = {}
        self._sizes_read = False

    def due(self, now=None):
        if self.every_sec <= 0 or self._busy:
            return False
        now = self.clock() if now is None else now
        return self._last_try is None or now - self._last_try >= self.every_sec

    def refresh_if_due(self):
        """Start a read when one is due. Never waits for it."""
        if not self.due():
            return False
        with self._lock:
            if self._busy:
                return False
            self._busy = True
            self._last_try = self.clock()
        if self.background:
            threading.Thread(target=self._read, daemon=True,
                             name='flow-recorder').start()
        else:
            self._read()
        return True

    def _get(self, path):
        return (self.fetch or _http_get)(BASE + path)

    def _contract_sizes(self):
        if self._sizes_read:
            return
        self._sizes_read = True
        for coin in self.coins:
            try:
                row = self._get('/api/v5/public/instruments?instType=SWAP'
                                f'&instId={_swap(coin)}')[0]
                self.CONTRACT = dict(self.CONTRACT, **{coin: float(row['ctVal'])})
            except Exception:                 # the defaults stand
                pass

    def read_once(self):
        """One record: every part that answered, and why the others did
        not."""
        now = self.clock()
        self._contract_sizes()
        record = {'t': int(now), 'coins': {}, 'errors': {}}
        for coin in self.coins:
            inst = _swap(coin)
            size = self.CONTRACT.get(coin, 1.0)
            out = {}
            parts = {
                'mark': lambda: float(self._get(
                    f'/api/v5/public/mark-price?instType=SWAP&instId={inst}'
                )[0]['markPx']),
                'oi': lambda: parse_oi(self._get(
                    f'/api/v5/public/open-interest?instType=SWAP&instId={inst}')),
                'funding': lambda: parse_funding(self._get(
                    f'/api/v5/public/funding-rate?instId={inst}')),
                'ls_accounts': lambda: parse_ratio(self._get(
                    '/api/v5/rubik/stat/contracts/long-short-account-ratio-'
                    f'contract?instId={inst}&period=5m&limit=2')),
                'ls_top': lambda: parse_ratio(self._get(
                    '/api/v5/rubik/stat/contracts/long-short-account-ratio-'
                    f'contract-top-trader?instId={inst}&period=5m&limit=2')),
                'taker': lambda: parse_taker(self._get(
                    '/api/v5/rubik/stat/taker-volume-contract'
                    f'?instId={inst}&period=5m&limit=2&unit=2')),
                'book': lambda: parse_book(self._get(
                    f'/api/v5/market/books-full?instId={inst}&sz=5000'), size),
                'iv': lambda: parse_iv(self._get(
                    f'/api/v5/public/opt-summary?uly={coin}-USD'), now),
            }
            for name, read in parts.items():
                try:
                    out[name] = read()
                except Exception as e:
                    record['errors'][f'{coin}.{name}'] = str(e)[:160]
            try:
                since = self._liq_since.get(coin, int(now * 1000) - int(
                    max(self.every_sec, 60.0) * 1000))
                liq, newest = parse_liquidations(self._get(
                    '/api/v5/public/liquidation-orders?instType=SWAP'
                    f'&uly={coin}-USDT&state=filled&limit=100'), size, since)
                self._liq_since[coin] = newest
                out['liq'] = liq
            except Exception as e:
                record['errors'][f'{coin}.liq'] = str(e)[:160]
            if out:
                record['coins'][coin] = out
        return record

    def path_for(self, t):
        return os.path.join(self.folder, time.strftime(
            'flow_%Y-%m.jsonl', time.gmtime(t)))

    def _read(self):
        try:
            record = self.read_once()
            if not record['coins']:
                raise ConnectionError('; '.join(
                    sorted(set(record['errors'].values())))[:200]
                    or 'nothing answered')
            os.makedirs(self.folder, exist_ok=True)
            with open(self.path_for(record['t']), 'a', encoding='utf-8') as f:
                f.write(json.dumps(record, separators=(',', ':')) + '\n')
            with self._lock:
                self._last_written = record['t']
                self._rows += 1
                self._error = (
                    (f"{len(record['errors'])} part(s) missing: "
                     + ', '.join(sorted(record['errors'])))[:200]
                    if record['errors'] else None)
        except Exception as e:                # a record, never a fault
            with self._lock:
                self._error = f'OKX did not answer: {e}'[:200]
            logging.info('market recorder: %s', self._error)
        finally:
            with self._lock:
                self._busy = False

    def snapshot(self):
        """For the status file: where it writes, the last line's time and
        age, lines written since the desk started, and the last error."""
        if self.every_sec <= 0:
            return None
        with self._lock:
            last, rows, error = self._last_written, self._rows, self._error
        return {'folder': self.folder, 'every_sec': self.every_sec,
                'last_at': last,
                'age_sec': None if last is None else round(self.clock() - last),
                'rows': rows, 'error': error}
