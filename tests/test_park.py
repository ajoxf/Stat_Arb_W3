"""PARK: a position left open, out of the way of the Algo's signals.

What these hold the engine to, each beside a CONTROL:

- the Algo (Signals or LIVE) does not count a parked position: it
  signals - and LIVE enters - a fresh trade beside it;
- a manual opposite click never closes a parked position;
- the desk closes a parked position at its own take-profit, and at
  nothing short of it;
- the trader closes it whenever they like: its Flatten, CLOSE ALL;
- unparked, it is what it was - an Algo trade goes back to a LIVE Algo;
- parked survives a restart.
"""

import pytest

from okxtrader.commands import CommandRunner
from okxtrader.database import Store
from okxtrader.models import ALGO_SOURCE, MANUAL, OrderType, SpreadSide

from test_algo_desk import QUIET, give_history
from test_algo_live import BACK, STRETCH, engine, live, quote_b


@pytest.fixture
def ready(config, pair, legs):
    give_history(legs)
    pair.algo_params = dict(QUIET)
    pair.tp_target_pct_of_margin = 0.0          # TP = break-even here
    pair.order_type = OrderType.MARKET
    return config, pair, legs


def runner(coordinator, tmp_path):
    return CommandRunner(coordinator, str(tmp_path / 'c.jsonl'),
                         str(tmp_path / 'r.json'))


def manual_sell(coordinator, pair):
    md = coordinator.market[pair.key]
    answer = coordinator.click(pair.key, SpreadSide.SELL, md['short_spread'])
    assert answer.get('ok'), answer
    return [p for p in coordinator.book.positions(pair.key)
            if p.source == MANUAL][-1]


def signal(coordinator, pair):
    return coordinator.snapshot()['pairs'][pair.key]['algo_block']['signal']


def test_signals_ignore_a_parked_position_and_offer_a_fresh_entry(
        ready, tmp_path):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    held = manual_sell(coordinator, pair)
    coordinator.set_algo(pair.key, 'ALGO', mode='DRY_RUN')
    coordinator.poll_once()
    # The control: held, it is the trade the Algo is in - no entry.
    assert signal(coordinator, pair) != 'SELL'

    answer = runner(coordinator, tmp_path)._do_park_position(
        {'position_id': held.position_id})
    assert answer['ok'] and held.parked
    coordinator.poll_once()
    assert signal(coordinator, pair) == 'SELL'
    assert held.is_open


def test_LIVE_enters_a_fresh_trade_beside_its_parked_one(ready, tmp_path):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    [first] = coordinator.book.positions(pair.key)
    coordinator.poll_once()
    assert coordinator.book.positions(pair.key) == [first]   # control

    assert coordinator.park_position(first.position_id)['ok']
    # Still the Algo's: the Mirror keeps following it.
    assert first.source == ALGO_SOURCE
    coordinator.poll_once()
    [fresh] = [p for p in coordinator.book.positions(pair.key)
               if p is not first]
    assert fresh.source == ALGO_SOURCE and fresh.side is SpreadSide.SELL
    assert coordinator.algos.owned(pair.key) == {fresh.position_id}
    assert first.is_open and first.parked


def test_a_manual_opposite_click_never_closes_a_parked_position(ready):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    held = manual_sell(coordinator, pair)
    coordinator.park_position(held.position_id)
    quantity = held.quantity

    md = coordinator.market[pair.key]
    answer = coordinator.click(pair.key, SpreadSide.BUY, md['long_spread'])
    assert answer.get('ok') and not answer.get('closed'), answer
    assert held.is_open and held.quantity == quantity
    [bought] = [p for p in coordinator.book.positions(pair.key)
                if p is not held]
    assert bought.side is SpreadSide.BUY

    # The control: a manual SELL now covers the manual BUY, not the park.
    md = coordinator.market[pair.key]
    answer = coordinator.click(pair.key, SpreadSide.SELL, md['short_spread'])
    assert answer.get('closed') == [bought.position_id]
    assert held.is_open


def test_the_desk_closes_a_parked_position_at_its_take_profit(ready):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    parked = manual_sell(coordinator, pair)
    plain = manual_sell(coordinator, pair)
    coordinator.park_position(parked.position_id)
    coordinator.poll_once()
    assert parked.is_open                      # not there yet

    quote_b(legs, BACK)
    coordinator.poll_once()
    assert not parked.is_open
    assert 'Parked' in parked.close_reason
    # The control: an ordinary manual position is the trader's to close.
    assert plain.is_open


def test_the_trader_closes_a_parked_position_with_its_flatten(ready,
                                                              tmp_path):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    held = manual_sell(coordinator, pair)
    coordinator.park_position(held.position_id)
    runner(coordinator, tmp_path)._do_close_position(
        {'position_id': held.position_id, 'now': True})
    assert not held.is_open


def test_CLOSE_ALL_closes_the_parked_position_too(ready, tmp_path):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    held = manual_sell(coordinator, pair)
    manual_sell(coordinator, pair)
    coordinator.park_position(held.position_id)
    result = runner(coordinator, tmp_path)._do_flatten_pair(
        {'pair': pair.key})
    assert result['closed'] == 2 and result['failed'] == []
    assert coordinator.book.positions(pair.key) == []


def test_unparked_an_Algo_trade_goes_back_to_the_LIVE_Algo(ready, tmp_path):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    [first] = coordinator.book.positions(pair.key)
    coordinator.park_position(first.position_id)
    coordinator.poll_once()
    assert first.position_id not in coordinator.algos.owned(pair.key)

    answer = runner(coordinator, tmp_path)._do_park_position(
        {'position_id': first.position_id, 'parked': False})
    assert answer['ok'] and answer['parked'] is False
    assert first.position_id in coordinator.algos.owned(pair.key)


def test_parked_survives_a_restart(ready, tmp_path):
    config, pair, legs = ready
    path = str(tmp_path / 'trader.db')
    first = engine(config, legs, store=Store(path))
    quote_b(legs, STRETCH)
    first.poll_once()
    held = manual_sell(first, pair)
    first.park_position(held.position_id)
    [row] = Store(path).open_positions()
    assert row['parked'] is True
    [event] = Store(path).events('park')
    assert event['detail']['position_id'] == held.position_id

    second = engine(config, legs, store=Store(path))
    [back] = second.book.positions(pair.key)
    assert back.position_id == held.position_id and back.parked


def test_parking_a_closed_or_unknown_position_is_refused(ready):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    answer = coordinator.park_position('nope')
    assert answer['ok'] is False


def test_a_parked_Algo_trade_is_never_averaged_with_the_Algos_new_one(
        ready):
    """The Algo averages its trade and its add into one set of levels.
    A parked Algo trade on the same side is NOT part of it: averaged in,
    the new trade took the parked one's far-away take-profit, and the
    parked one would have closed at the average instead of its own."""
    config, pair, legs = ready
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    [first] = coordinator.book.positions(pair.key)
    coordinator.poll_once()
    md = coordinator.market[pair.key]

    def levels():
        return {r['position_id']: r
                for r in coordinator._algo_positions(pair, md)}
    own = levels()[first.position_id]['tp']

    coordinator.park_position(first.position_id)
    coordinator.poll_once()
    [fresh] = [p for p in coordinator.book.positions(pair.key)
               if p is not first]
    assert fresh.side is first.side and fresh.source == ALGO_SOURCE
    rows = levels()
    assert rows[first.position_id]['tp'] == own
    assert 'averaged' not in rows[first.position_id]
    assert 'averaged' not in rows[fresh.position_id]

    # The CONTROL: unparked, the two are the Algo's trade and its add,
    # judged together against one averaged set of levels.
    coordinator.park_position(first.position_id, parked=False)
    rows = levels()
    assert rows[first.position_id]['averaged']['fills'] == 2
    assert rows[first.position_id]['tp'] == rows[fresh.position_id]['tp']
