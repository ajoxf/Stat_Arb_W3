"""The Algo, LIVE: it trades its own trades, beside the trader's.

What these hold the engine to, each beside a CONTROL:

- LIVE enters with MARKET on both legs and exits by TICKET; DRY_RUN, on
  the same market, sends nothing;
- while LIVE, a manual trade can sit beside the Algo's: the click is
  taken, the Algo never exits or adds to it, and a manual opposite click
  never closes the Algo's trade - CLOSE ALL closes both;
- LIVE is allowed on a ladder holding a manual position or a working
  order, and does not adopt them;
- leaving LIVE with a position asks: close it, or hand it to manual;
- a restart comes back OFF, shows the Algo's position as unmanaged, and
  LIVE again adopts it;
- the day's limits stop entries and never exits; a refused entry is not
  re-sent every poll, and a failed exit is retried at a pace.
"""

import pytest

from okxtrader.commands import CommandRunner
from okxtrader.coordinator import Coordinator
from okxtrader.database import Store
from okxtrader.models import ALGO_SOURCE, MANUAL, OrderType, SpreadSide

from test_algo_desk import QUIET, Clock, give_history

#: The SELL stretch every test here uses: the future's bid lifted far
#: over the band (see test_algo_desk.give_history for the band).
STRETCH = (4352.00, 4352.10)
#: ...and back: the offer a short closes at, under what it was sold at.
BACK = (4350.80, 4350.90)


def engine(config, legs, store=None, clock=None):
    coordinator = Coordinator(config, legs, sleep=lambda s: None,
                              clock=clock or Clock(), store=store)
    coordinator.start()
    coordinator.poll_once()
    return coordinator


def live(coordinator, pair, **kw):
    answer = coordinator.set_algo(pair.key, 'ALGO', mode='LIVE',
                                  confirmed=True, **kw)
    assert answer['ok'], answer
    return answer


def sent(legs):
    return legs['acct_a'].broker.sent + legs['acct_b'].broker.sent


def quote_b(legs, bid_ask):
    legs['acct_b'].broker.quote('GC1226', *bid_ask)


@pytest.fixture
def ready(config, pair, legs):
    give_history(legs)
    pair.algo_params = dict(QUIET)
    pair.tp_target_pct_of_margin = 0.0          # TP = break-even here
    return config, pair, legs


def test_LIVE_enters_MARKET_on_both_legs_and_tags_it_ALGO(ready, tmp_path):
    config, pair, legs = ready
    store = Store(str(tmp_path / 'trader.db'))
    coordinator = engine(config, legs, store=store)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()

    [position] = coordinator.book.positions(pair.key)
    assert position.side is SpreadSide.SELL and position.source == ALGO_SOURCE
    assert legs['acct_a'].broker.open_positions()
    assert legs['acct_b'].broker.open_positions()
    [order] = store.events('algo_order')
    assert order['detail']['ok'] is True
    assert order['detail']['position_id'] == position.position_id
    # Remembered as the Algo's: a restart must know whose it is.
    [row] = store.open_positions()
    assert row['source'] == ALGO_SOURCE


def test_DRY_RUN_on_the_same_market_sends_nothing(ready):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    coordinator.set_algo(pair.key, 'ALGO', mode='DRY_RUN')
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    assert coordinator.snapshot()['pairs'][pair.key]['algo_block'][
        'signal'] == 'SELL'
    assert sent(legs) == [] and coordinator.book.positions(pair.key) == []


def test_LIVE_exits_by_TICKET_when_the_target_is_reached(ready):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    [position] = coordinator.book.positions(pair.key)
    held = {str(p['ticket']) for leg in ('acct_a', 'acct_b')
            for p in legs[leg].broker.open_positions()}

    quote_b(legs, BACK)
    coordinator.poll_once()

    assert not position.is_open
    assert 'Algo' in position.close_reason
    assert legs['acct_a'].broker.open_positions() == []
    assert legs['acct_b'].broker.open_positions() == []
    # Both legs closed BY TICKET — the tickets the entry opened — and
    # never by an opposite market order, which on these hedging
    # accounts would open a second position.
    closes = [e for e in sent(legs) if e.get('action') == 'close']
    assert {str(e['ticket']) for e in closes} == held


def test_while_LIVE_a_manual_trade_goes_on_beside_the_Algos(ready, tmp_path):
    config, pair, legs = ready
    pair.order_type = OrderType.MARKET
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    [algo_trade] = coordinator.book.positions(pair.key)
    assert algo_trade.source == ALGO_SOURCE

    # A manual SELL beside it: taken, its own position, the trader's.
    md = coordinator.market[pair.key]
    answer = coordinator.click(pair.key, SpreadSide.SELL, md['short_spread'])
    assert answer.get('ok'), answer
    [manual] = [p for p in coordinator.book.positions(pair.key)
                if p is not algo_trade]
    assert manual.source == MANUAL and manual.side is SpreadSide.SELL
    assert coordinator.algos.owned(pair.key) == {algo_trade.position_id}

    # The Algo's target is reached: it closes ITS trade, not the manual.
    quote_b(legs, BACK)
    coordinator.poll_once()
    assert not algo_trade.is_open
    assert manual.is_open
    assert coordinator.book.positions(pair.key) == [manual]
    coordinator.poll_once()
    assert manual.is_open                       # still not the Algo's


def test_a_manual_opposite_click_never_closes_the_Algos_trade(ready):
    config, pair, legs = ready
    pair.order_type = OrderType.MARKET
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    [algo_trade] = coordinator.book.positions(pair.key)
    quantity = algo_trade.quantity

    md = coordinator.market[pair.key]
    answer = coordinator.click(pair.key, SpreadSide.BUY, md['long_spread'])
    assert answer.get('ok') and not answer.get('closed'), answer
    assert algo_trade.is_open and algo_trade.quantity == quantity
    [manual] = [p for p in coordinator.book.positions(pair.key)
                if p is not algo_trade]
    assert manual.side is SpreadSide.BUY and manual.source == MANUAL

    # The control: a second opposite click covers the MANUAL one.
    md = coordinator.market[pair.key]
    answer = coordinator.click(pair.key, SpreadSide.SELL, md['short_spread'])
    assert answer.get('ok') and answer.get('closed') == [manual.position_id]
    assert not manual.is_open and algo_trade.is_open


def test_CLOSE_ALL_closes_the_Algos_trade_and_the_manual_one(ready,
                                                             tmp_path):
    config, pair, legs = ready
    pair.order_type = OrderType.MARKET
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    md = coordinator.market[pair.key]
    assert coordinator.click(pair.key, SpreadSide.SELL,
                             md['short_spread']).get('ok')
    assert len(coordinator.book.positions(pair.key)) == 2
    runner = CommandRunner(coordinator, str(tmp_path / 'c.jsonl'),
                           str(tmp_path / 'r.json'))
    result = runner._do_flatten_pair({'pair': pair.key})
    assert result['closed'] == 2 and result['failed'] == []
    assert coordinator.book.positions(pair.key) == []


def test_LIVE_goes_on_beside_a_manual_position_and_leaves_it_alone(ready):
    config, pair, legs = ready
    pair.order_type = OrderType.MARKET
    coordinator = engine(config, legs)
    md = coordinator.market[pair.key]
    assert coordinator.click(pair.key, SpreadSide.BUY,
                             md['long_spread']).get('ok')
    [manual] = coordinator.book.positions(pair.key)
    live(coordinator, pair)
    assert coordinator.algos.owned(pair.key) == set()      # not adopted
    coordinator.poll_once()
    assert manual.is_open and manual.source == MANUAL


def test_LIVE_goes_on_while_a_working_order_rests(ready):
    config, pair, legs = ready
    pair.order_type = OrderType.LIMIT
    coordinator = engine(config, legs)
    md = coordinator.market[pair.key]
    coordinator.click(pair.key, SpreadSide.BUY, md['short_spread'] - 1.0)
    assert coordinator.book.orders(pair.key)
    live(coordinator, pair)
    assert coordinator.book.orders(pair.key)               # left resting


def test_leaving_LIVE_with_a_position_asks_what_to_do_with_it(ready):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    [position] = coordinator.book.positions(pair.key)

    answer = coordinator.set_algo(pair.key, 'NONE')
    assert answer['ok'] is False and answer['choose'] == ['close', 'manual']
    assert coordinator.algos.mode(pair.key) == 'LIVE'      # nothing changed

    # Hand it to manual: still open, the trader's now, the Algo off.
    answer = coordinator.set_algo(pair.key, 'NONE', off_action='manual')
    assert answer['ok'] and position.is_open and position.source == MANUAL
    assert coordinator.algos.is_on(pair.key) is False


def test_leaving_LIVE_can_close_the_position_instead(ready):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    [position] = coordinator.book.positions(pair.key)
    answer = coordinator.set_algo(pair.key, 'ALGO', mode='DRY_RUN',
                                  off_action='close')
    assert answer['ok'] and not position.is_open
    assert coordinator.algos.mode(pair.key) == 'DRY_RUN'


def test_a_restart_shows_the_Algos_position_unmanaged_until_LIVE_again(
        ready, tmp_path):
    config, pair, legs = ready
    path = str(tmp_path / 'trader.db')
    first = engine(config, legs, store=Store(path))
    live(first, pair)
    quote_b(legs, STRETCH)
    first.poll_once()
    [held] = first.book.positions(pair.key)

    second = engine(config, legs, store=Store(path))
    second.recover()
    row = second.snapshot()['pairs'][pair.key]
    assert row['algo_on'] is False
    assert row['algo_unmanaged'] == [held.position_id]
    # Nothing manages it: the target is reached and nothing is sent.
    before = len(sent(legs))
    quote_b(legs, BACK)
    second.poll_once()
    assert len(sent(legs)) == before

    # LIVE again adopts it — and manages it on the next pass.
    live(second, pair)
    assert second.snapshot()['pairs'][pair.key]['algo_unmanaged'] == []
    second.poll_once()
    assert second.book.positions(pair.key) == []


def test_Algo_qty_is_the_Algos_own_size(ready):
    config, pair, legs = ready
    pair.algo_params = dict(QUIET, algo_qty=2)
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    [position] = coordinator.book.positions(pair.key)
    assert position.quantity == 2
    assert {round(e['volume'], 6) for e in sent(legs)} == {0.2}


# -- the day's limits, and the pacing of failures ----------------------------


class FakeLive:
    """A live sink that records what it was asked and answers as told."""

    def __init__(self, enter_ok=True, leave_ok=True):
        self.entered, self.left = [], []
        self.enter_ok, self.leave_ok = enter_ok, leave_ok

    def enter(self, pair, side, quantity):
        self.entered.append((side, quantity))
        return ({'ok': True, 'position_id': f'P{len(self.entered)}'}
                if self.enter_ok else {'ok': False, 'reason': '10027 nope'})

    def leave(self, pair, position_id, reason):
        self.left.append((position_id, reason))
        return {'ok': self.leave_ok, 'reason': None if self.leave_ok
                else '10018 market closed'}


def test_a_refused_entry_is_not_resent_every_poll(ready):
    config, pair, legs = ready
    pair.algo_params = dict(QUIET, cooldown_min=5)
    clock = Clock()
    coordinator = engine(config, legs, clock=clock)
    live(coordinator, pair)
    fake = coordinator.algos.live = FakeLive(enter_ok=False)
    quote_b(legs, STRETCH)
    for _ in range(5):
        coordinator.poll_once()
    assert len(fake.entered) == 1
    body = coordinator.snapshot()['pairs'][pair.key]['algo_block']
    assert 'cooldown' in (body['blocked'] or '')
    # The control: after the cooldown it tries again.
    clock.now += 301
    coordinator.poll_once()
    assert len(fake.entered) == 2


def test_the_days_trade_limit_stops_entries_not_exits(ready):
    config, pair, legs = ready
    pair.algo_params = dict(QUIET, max_trades_day=1, cooldown_min=0)
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()                          # trade 1 on
    quote_b(legs, BACK)
    coordinator.poll_once()                          # ...and off: an exit
    assert coordinator.book.positions(pair.key) == []
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    body = coordinator.snapshot()['pairs'][pair.key]['algo_block']
    assert coordinator.book.positions(pair.key) == []
    assert "day's limit" in body['blocked']

    # The control: no limit, and the same stretch trades.
    pair.algo_params = dict(QUIET, max_trades_day=0, cooldown_min=0)
    coordinator.poll_once()
    assert len(coordinator.book.positions(pair.key)) == 1


def test_a_losing_run_and_the_daily_loss_stop_entries(ready):
    config, pair, legs = ready
    pair.algo_params = dict(QUIET, max_losses_row=2, daily_loss_limit=0)
    coordinator = engine(config, legs)
    live(coordinator, pair)
    coordinator.poll_once()                  # the Algo has seen its day
    run = coordinator.algos._runs[pair.key]
    run.day.update(losses_row=2)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    assert coordinator.book.positions(pair.key) == []
    assert 'in a row' in coordinator.snapshot()['pairs'][pair.key][
        'algo_block']['blocked']

    pair.algo_params = dict(QUIET, max_losses_row=0, daily_loss_limit=50)
    run.day.update(losses_row=0, pnl=-60.0)
    coordinator.poll_once()
    assert coordinator.book.positions(pair.key) == []
    assert 'limit' in coordinator.snapshot()['pairs'][pair.key][
        'algo_block']['blocked']

    # The control: both limits off, and it trades.
    pair.algo_params = dict(QUIET, max_losses_row=0, daily_loss_limit=0)
    coordinator.poll_once()
    assert len(coordinator.book.positions(pair.key)) == 1


def test_a_loss_is_counted_when_the_Algos_position_closes(ready):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    [position] = coordinator.book.positions(pair.key)
    # Closed by hand at a loss: it still counts against the Algo's day.
    quote_b(legs, (4352.40, 4352.50))
    coordinator.executor.close_position(pair, position,
                                        coordinator.market[pair.key])
    coordinator.poll_once()
    day = coordinator.algos._runs[pair.key].day
    assert day['losses_row'] == 1 and day['pnl'] < 0


def test_a_failed_exit_is_retried_at_a_pace(ready):
    config, pair, legs = ready
    clock = Clock()
    coordinator = engine(config, legs, clock=clock)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    fake = coordinator.algos.live = FakeLive(leave_ok=False)
    quote_b(legs, BACK)
    for _ in range(5):
        coordinator.poll_once()
    assert len(fake.left) == 1
    clock.now += 5
    coordinator.poll_once()
    assert len(fake.left) == 2


def test_an_add_goes_on_at_its_own_size(ready):
    """The ADD has a size of its own where the trader gives it one; the
    trade keeps the Algo's. An add whose own size is not set does not go
    on - and says why."""
    config, pair, legs = ready
    pair.algo_params = dict(QUIET, algo_qty=2.0, add_size_by='QTY',
                            add_qty=0.5)
    coordinator = engine(config, legs)
    live(coordinator, pair)
    coordinator.poll_once()
    fake = coordinator.algos.live = FakeLive()
    run = coordinator.algos._runs[pair.key]
    desk = coordinator.algos
    desk._send(pair, run, {'action': 'ENTER', 'side': 'SELL', 'z': 2.6,
                           'add': True}, 0.0)
    desk._send(pair, run, {'action': 'ENTER', 'side': 'SELL', 'z': 2.6},
               0.0)
    assert [q for _side, q in fake.entered] == [0.5, 2.0]
    # Same as the trade: the Algo's own Qty.
    run.params = dict(run.params, add_size_by='SAME')
    desk._send(pair, run, {'action': 'ENTER', 'side': 'SELL', 'z': 2.6,
                           'add': True}, 0.0)
    assert fake.entered[-1][1] == 2.0
    # A size of its own, not set: nothing is sent.
    run.params = dict(run.params, add_size_by='QTY', add_qty=0.0)
    answer = desk._send(pair, run, {'action': 'ENTER', 'side': 'SELL',
                                    'z': 2.6, 'add': True}, 0.0)
    assert not answer['ok'] and 'add size' in answer['reason']
    assert len(fake.entered) == 3


def test_the_trade_and_its_add_share_one_averaged_set_of_levels(ready):
    """Short at one price, an add further out: both fills are judged
    against ONE break-even and target - the weighted average - so they
    come off together, each by its own ticket."""
    config, pair, legs = ready
    pair.algo_params = dict(QUIET, cooldown_min=0)
    pair.tp_target_pct_of_margin = 2.0
    coordinator = engine(config, legs)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()                          # the trade
    [first] = coordinator.book.positions(pair.key)
    side = first.side
    md = coordinator.market.get(pair.key)
    alone = {r['position_id']: r
             for r in coordinator._algo_positions(pair, md)}
    assert 'averaged' not in alone[first.position_id]
    # The add, further out.
    quote_b(legs, (4353.00, 4353.10))
    coordinator.poll_once()
    answer = coordinator.algo_enter(pair, side, first.quantity)
    assert answer['ok'], answer
    md = coordinator.market.get(pair.key)
    rows = coordinator._algo_positions(pair, md)
    assert len(rows) == 2
    a, b = rows
    assert a['break_even'] == b['break_even'] and a['tp'] == b['tp']
    assert a['entry_spread'] != b['entry_spread']    # each keeps its fill
    assert a['averaged']['fills'] == 2
    assert a['averaged']['quantity'] == pytest.approx(2 * first.quantity)
    lo, hi = sorted([a['entry_spread'], b['entry_spread']])
    assert lo < a['averaged']['entry'] < hi
    # One target worth the sum of what each fill makes there.
    assert a['averaged']['tp_money'] == pytest.approx(
        a['tp_money'] + b['tp_money'], abs=0.02)


class FakeFollowerBroker:
    """A follower account that records what it is sent."""

    def __init__(self):
        self.sent, self.closed, self.next = [], [], 100

    def symbol_info(self, symbol):
        import types
        return types.SimpleNamespace(volume_step=0.01, volume_min=0.01)

    def send_market_order(self, symbol, side, volume, **kw):
        from okxtrader.okx_broker import OrderResult
        self.next += 1
        self.sent.append((symbol, side.value, volume))
        return OrderResult(True, executed_price=1.0, ticket=self.next,
                           volume=volume)

    def close_position_ticket(self, symbol, ticket, volume, side, **kw):
        from okxtrader.okx_broker import OrderResult
        self.closed.append((symbol, ticket, volume))
        return OrderResult(True, ticket=ticket, volume=volume)


def test_the_mirror_follows_a_LIVE_trade_in_and_out(ready, tmp_path):
    """The Algo opens a trade: each follower gets the same spread at its
    multiple. The trade closes: so does the copy. The desk's own book is
    the desk's alone."""
    from okxtrader import mirror as m
    config, pair, legs = ready
    clock = Clock()
    coordinator = engine(config, legs, clock=clock)
    follower = FakeFollowerBroker()
    coordinator.mirror = m.Mirror(
        [m.Follower('c1', 0.5, broker=follower)],
        str(tmp_path / 'mirror_state.json'), clock=clock,
        background=False)
    live(coordinator, pair)
    quote_b(legs, STRETCH)
    coordinator.poll_once()
    [position] = coordinator.book.positions(pair.key)
    assert len(follower.sent) == 2
    symbols = {s for s, _side, _v in follower.sent}
    assert symbols == {position.leg_a.symbol, position.leg_b.symbol}
    for symbol, side, volume in follower.sent:
        fill = (position.leg_a if symbol == position.leg_a.symbol
                else position.leg_b)
        assert side == fill.side.value
        assert volume == pytest.approx(
            m.round_down(fill.volume * 0.5, 0.01, 0.01))
    snap = coordinator.snapshot()['mirror']
    assert snap['trades'][0]['followers']['c1']['status'] == m.OPEN
    # The Algo exits: the copy closes.
    quote_b(legs, BACK)
    coordinator.poll_once()
    coordinator.poll_once()
    assert coordinator.book.positions(pair.key) == []
    assert len(follower.closed) == 2
    record = coordinator.mirror.records[position.position_id]
    assert record['followers']['c1']['status'] == m.CLOSED
    # The Algo came off at its PROFIT TARGET - a maker exit - and the
    # mirror was told so. (This fake account cannot rest an order, so the
    # copy crossed: a maker exit that cannot be worked always gets out.)
    assert record['close_style'] == 'MAKER'
    assert record['followers']['c1']['pnl'] is not None
    # The Halt button, through the desk.
    assert coordinator.mirror_control('c1', 'HALT')['ok']
    assert coordinator.snapshot()['mirror']['followers'][0]['halted']
    assert coordinator.mirror_control('nobody', 'HALT')['ok'] is False


def test_without_a_mirror_section_the_desk_is_as_it_was(ready):
    config, pair, legs = ready
    coordinator = engine(config, legs)
    assert getattr(coordinator, 'mirror', None) is None
    assert coordinator.snapshot()['mirror'] is None


def test_the_mirror_starts_from_config_json_and_connects_only_when_needed(
        ready, tmp_path):
    import json as json_module
    config, pair, legs = ready
    path = tmp_path / 'config.json'
    path.write_text(json_module.dumps({'accounts': {}, 'pairs': {},
        'mirror': {'enabled': True, 'open_window_sec': 30, 'followers': [
            {'name': 'client one', 'multiple': 0.25, 'demo': True}]}}))
    config.path = str(path)
    coordinator = engine(config, legs)
    follower = coordinator.mirror.followers['client one']
    assert follower.multiple == 0.25 and coordinator.mirror.open_window_sec \
        == 30
    # No order yet, so no connection was made.
    assert follower._broker is None
    assert coordinator.snapshot()['mirror']['followers'][0]['name'] == \
        'client one'


def test_the_engine_takes_managed_accounts_from_the_screen_without_a_restart(
        ready, tmp_path):
    """Saved on the Managed Accounts screen: the engine starts (or changes)
    the mirror within seconds - no restart, which would switch the Algo
    off."""
    import json as json_module
    config, pair, legs = ready
    path = tmp_path / 'config.json'
    path.write_text(json_module.dumps({'accounts': {}, 'pairs': {}}))
    config.path = str(path)
    coordinator = engine(config, legs)
    assert coordinator.mirror is None
    coordinator.poll_once()                       # the watcher's first look
    path.write_text(json_module.dumps({'accounts': {}, 'pairs': {},
        'mirror': {'enabled': True, 'followers': [
            {'name': 'c1', 'multiple': 0.5}]}}))
    coordinator._mirror_watch_at = 0.0
    coordinator.poll_once()
    assert coordinator.mirror is not None
    assert coordinator.mirror.followers['c1'].multiple == 0.5
    # Changed again: in place.
    follower = coordinator.mirror.followers['c1']
    path.write_text(json_module.dumps({'accounts': {}, 'pairs': {},
        'mirror': {'enabled': False, 'followers': [
            {'name': 'c1', 'multiple': 2}]}}) + ' ')
    coordinator._mirror_watch_at = 0.0
    coordinator.poll_once()
    assert coordinator.mirror.followers['c1'] is follower
    assert follower.multiple == 2 and coordinator.mirror.paused
