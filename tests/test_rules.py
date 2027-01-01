"""Fair chance, value, stake; the same rules in the browser; the record of the picks."""
import csv
import json
import math
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from nbaedge import journal, market as mk, polymarket as pm

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 27, 20, 0, tzinfo=timezone.utc)
W = dict(game=0.35, total=0.35, props=0.45)


def m(kind="total", line=220.5, bid=0.45, ask=0.47, model=0.55, liquidity=5000, **k):
    x = dict(id=k.pop("id", "7"), kind=kind, stat=None, player=None, team=None, line=line, bid=bid, ask=ask, liquidity=liquidity, fee=0.05, tokens=["1", "2"], model=model)
    x = pm.judge(x | k)
    return x | dict(ref=k.get("ref", x["mid"]))                  # unless said otherwise the bookmaker says the same as Polymarket


def test_blend_lies_between_model_and_market():
    assert mk.blend(0.6, 0.5, 0.35) == pytest.approx(0.5354, abs=1e-3)
    assert mk.blend(0.7, 0.7, 0.4) == pytest.approx(0.7)
    assert mk.blend(0.7, None, 0.4) is None
    assert 0.5 < mk.blend(0.99, 0.5, 0.35) < 0.99


def test_value_of_both_sides_includes_the_fee():
    x = m()
    mk.value(x, 0.5)
    fair = mk.blend(0.55, 0.46, 0.5)
    assert x["fair"] == pytest.approx(fair, abs=1e-4)
    assert x["best"]["side"] == "yes" and x["best"]["cost"] == pytest.approx(0.47 + 0.05 * 0.47 * 0.53, abs=1e-4)
    assert x["best"]["edge"] == pytest.approx(fair - x["best"]["cost"], abs=2e-4)
    y = m(model=0.30)
    mk.value(y, 0.5)
    assert y["best"]["side"] == "no" and y["best"]["price"] == pytest.approx(0.55)


def test_no_value_without_a_trustworthy_price():
    for x in (m(bid=0.08, ask=0.93), m(liquidity=10), m(bid=None, ask=None), m(model=None), m(bid=0.5, ask=0.5), m(bid=0.05, ask=None), m(bid=None, ask=0.97)):
        mk.value(x, 0.5)
        assert x["fair"] is None and x["best"] is None and not mk.is_pick(x)


def test_only_the_side_on_offer_can_be_a_pick():
    """Player lines as they stood on 28 December 2026: "over" for sale, a placeholder of 1 cent on the other side."""
    x = m(kind="prop", stat="reb", pid=1, line=6.5, bid=0.01, ask=0.49, model=0.531, liquidity=865)
    mk.value(x, 0.45)
    assert x["book"] == "yes" and x["ok"] and 0.44 < x["mid"] < 0.46                 # read below the offer, not at 25 cents
    assert x["best"]["side"] == "yes" and not mk.is_pick(x, 0.97)
    cheap = m(kind="prop", stat="reb", pid=1, line=6.5, bid=None, ask=0.49, model=0.72, liquidity=865, ref=0.54)
    mk.value(cheap, 0.45)
    assert cheap["best"]["side"] == "yes" and mk.is_pick(cheap, 0.97)
    unlikely = m(kind="prop", stat="reb", pid=1, line=6.5, bid=0.01, ask=0.49, model=0.10, liquidity=865)
    mk.value(unlikely, 0.45)
    assert unlikely["best"]["side"] == "yes" and unlikely["best"]["edge"] < 0        # "under" would be right, but nobody sells it
    mirror = m(bid=0.51, ask=0.99, model=0.30)
    mk.value(mirror, 0.45)
    assert mirror["book"] == "no" and mirror["best"]["side"] == "no" and mirror["mid"] == pytest.approx(1 - pm.judge(dict(bid=None, ask=0.49, liquidity=500))["mid"], abs=1e-3)


def test_a_wide_book_asks_for_a_bigger_disagreement():
    tight, wide = m(bid=0.48, ask=0.50, model=0.66, ref=0.52), m(bid=0.40, ask=0.58, model=0.66, ref=0.61)
    for x in (tight, wide):
        mk.value(x, 0.45)
    assert tight["book"] == wide["book"] == "both" and mk.is_pick(tight) and not mk.is_pick(wide)

def test_pick_limits():
    good = m(model=0.75, ref=0.50)
    mk.value(good, 0.45)
    assert mk.is_pick(good)
    small = m(model=0.50)
    mk.value(small, 0.45)
    assert not mk.is_pick(small)                                   # edge under 2 points
    long = m(bid=0.10, ask=0.12, model=0.60, ref=0.14)
    mk.value(long, 0.45)
    assert long["best"]["edge"] > 0.03 and long["best"]["odds"] > 4 and not mk.is_pick(long)
    prop = m(kind="prop", model=0.75, stat="pts", pid=1, ref=0.50)
    mk.value(prop, 0.45)
    assert mk.is_pick(prop, 0.95) and not mk.is_pick(prop, 0.55)   # nothing on a player who may not play


def test_a_pick_needs_the_bookmaker():
    """Polymarket's player lines are often far off. Without a bookmaker's line, or when his chance does not pay for the price, no pick."""
    for ref, good in ((None, False), (0.47, False), (0.485, True), (0.60, True)):
        x = m(kind="prop", stat="pts", pid=1, model=0.75, ref=ref)                 # costs 0.482
        mk.value(x, 0.35)
        assert mk.is_pick(x, 0.97) is good, ref
    x = m(kind="prop", stat="pts", pid=1, bid=0.52, ask=0.54, model=0.30, ref=0.50)
    mk.value(x, 0.35)
    assert x["best"]["side"] == "no" and mk.is_pick(x, 0.97)                       # the other side: 0.50 against a cost of 0.49
    assert not mk.is_pick(x | dict(ref=0.52), 0.97)


def test_the_market_is_the_bookmaker():
    prop = m(kind="prop", stat="pts", pid=1, bid=None, ask=0.60, ref=0.45)
    assert mk.opinion(prop) == 0.45 and mk.opinion(prop | dict(ref=None)) == prop["mid"]
    game_ = m(bid=0.55, ask=0.57, ref=0.50)
    assert mk.opinion(game_) == pytest.approx(0.53, abs=2e-3)                      # a two-sided book of a game counts half


def test_stakes_are_small_until_100_picks_are_graded():
    assert mk.top_stake(0) == mk.top_stake(99) == 1.0 and mk.top_stake(100) == 3.0
    assert mk.stake(0.90, 0.50, mk.top_stake(18)) == 1.0 and mk.stake(0.505, 0.50, 1.0) == 0.5


def test_stake_is_a_quarter_of_kelly():
    p, c = 0.55, 0.50
    kelly = (p * 2 - 1) / 1
    assert mk.stake(p, c) == pytest.approx(round(0.25 * kelly / 0.01, 1))
    assert mk.stake(0.90, 0.50) == 3.0 and mk.stake(0.505, 0.50) == 0.5


def test_a_night_has_a_budget():
    picks = [dict(date="2026-12-27", units=3.0) for _ in range(16)] + [dict(date="2026-12-28", units=2.0)]
    mk.share_out(picks)
    assert sum(p["units"] for p in picks[:16]) == pytest.approx(mk.NIGHT, abs=1) and picks[-1]["units"] == 2.0 and picks[-1]["scale"] == 1


def test_a_pick_needs_five_percent():
    """A favourite may have 2 points of edge and still pay too little."""
    for ask, good in ((0.76, True), (0.78, False)):
        x = m(kind="prop", stat="pts", pid=1, bid=None, ask=ask, fee=0.0, model=0.81, ref=0.81)
        mk.value(x, 0.35)
        assert x["best"]["edge"] > mk.MIN_EDGE and mk.is_pick(x, 0.97) is good
    assert mk.limit_price(dict(fee=0.0, fair=0.84, ref=0.90)) == pytest.approx(0.80, abs=2e-3)


def test_limit_price_keeps_the_edge():
    x = m(model=0.75)
    mk.value(x, 0.45)
    limit = mk.limit_price(dict(fee=0.05, fair=x["best"]["fair"]))
    assert x["best"]["price"] < limit < x["best"]["fair"] - mk.MIN_EDGE
    assert x["best"]["fair"] - (limit + pm.fee(limit, 0.05)) >= mk.MIN_EDGE - 1e-9
    assert mk.limit_price(dict(fee=0.0, fair=0.60, ref=0.52)) == pytest.approx(0.52, abs=2e-3)       # not above what the bookmaker thinks


def test_player_names():
    roster = {"nikolajokic": 1, "nikolajovic": 2, "jaimejaquez": 3, "alexsarr": 4, "lebronjames": 5}
    assert mk.find_player("Nikola Jokić", {}, roster) == 1
    assert mk.find_player("Jaime Jaquez Jr.", {}, roster) == 3
    assert mk.find_player("Alexandre Sarr", {}, roster) == 4
    assert mk.find_player("Somebody Else", {}, roster) is None


# ---------------------------------------------------------------- the browser judges like the server
@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_rules_js(tmp_path):
    rules = dict(min_edge=mk.MIN_EDGE, min_ev=mk.MIN_EV, max_odds=mk.MAX_ODDS, min_odds=mk.MIN_ODDS, kelly=mk.KELLY, stake=list(mk.STAKE), max_gap=pm.MAX_GAP, far=pm.FAR, margin=pm.MARGIN, min_liquidity=pm.MIN_LIQUIDITY, plays=mk.PLAYS_NEEDED)
    cases = [dict(kind=kind, bid=b, ask=round(b + s, 3), model=q, liquidity=liq, fee=f, w=w, plays=pl, ref=ref)
             for kind, w in (("ml", 0.35), ("prop", 0.45)) for b in (0.0, 0.01, 0.08, 0.22, 0.48, 0.81, 0.95) for s in (0.01, 0.05, 0.12, 0.3, 0.48, 0.9) for q in (0.04, 0.35, 0.62, 0.97)
             for liq in (50, 5000) for f in (0.0, 0.05) for pl in (0.5, 0.97) for ref in (None, 0.15, 0.55, 0.9) if b + s < 1]
    (tmp_path / "in.json").write_text(json.dumps(dict(rules=rules, cases=cases)))
    script = f"""const R=require({json.dumps(str(ROOT / 'web' / 'rules.js'))}),{{rules,cases}}=JSON.parse(require('fs').readFileSync({json.dumps(str(tmp_path / 'in.json'))}));
    console.log(JSON.stringify(cases.map(c=>{{const m=R.judge({{...c}},rules);return [m.ok,m.fair,m.best&&m.best.side,m.best&&m.best.cost,m.best&&m.best.edge,R.isValue(m,rules,c.plays),m.best?R.stake(m.best.fair,m.best.cost,rules):null,m.book]}})))"""
    got = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=60).stdout)
    picks = 0
    for c, (ok, fair, side, cost, edge, val, units, book) in zip(cases, got):
        x = pm.judge(dict(c))
        assert book == x["book"], c
        mk.value(x, c["w"])
        assert ok == x["ok"], c
        if not ok:
            assert fair is None and not val
            continue
        assert fair == pytest.approx(x["fair"], abs=4e-4)
        b = x["best"]
        assert (side is None) == (b is None)
        if b:
            assert side == b["side"] and cost == pytest.approx(b["cost"], abs=1e-4) and edge == pytest.approx(b["edge"], abs=5e-4)     # the server rounds to 4 places
            assert units == pytest.approx(mk.stake(b["fair"], b["cost"]), abs=0.12)
            if abs(b["edge"] - mk.MIN_EDGE) > 1e-3 and abs(b["ev"] - mk.MIN_EV) > 5e-3 and abs(b["odds"] - mk.MAX_ODDS) > 1e-2 and abs(b["odds"] - mk.MIN_ODDS) > 1e-2:
                if c["ref"] is not None and abs((c["ref"] if side == "yes" else 1 - c["ref"]) - cost) < 1e-3:
                    continue
                assert val == mk.is_pick(x, c["plays"]), (c, b)
                picks += val
    assert picks > 20


# ---------------------------------------------------------------- the record
class Forecast(SimpleNamespace):
    def home_wins(self):
        return self.p


def game(gid=1, tip="2026-12-28T00:00:00Z", p=0.62):
    return Forecast(game=dict(gid=gid, tip=tip, date_et="2026-12-27", home="ORL", away="MIL"), margin=4.2, total=221.0, p=p, players={7: SimpleNamespace(plays=0.97), 8: SimpleNamespace(plays=0.96)})


def pick(gid=1, market="7", kind="total", side="yes", price=0.47, pid=None, stat=None, line=220.5, **k):
    c = price + 0.05 * price * (1 - price)
    return dict(gid=gid, market=market, kind=kind, stat=stat, pid=pid, player=None, team=None, line=line, side=side, price=price, cost=c, odds=1 / c, fair=0.55, model=0.6, edge=0.55 - c, ev=0.55 / c - 1,
                mid=price - 0.01, units=1.5, url="https://polymarket.com/event/x") | k


def test_record_keeps_the_first_price_and_the_last_forecast():
    j = dict(version=1, games={}, picks=[])
    journal.record(j, game(p=0.60), [m()], [pick()], NOW, 0.35)
    journal.record(j, game(p=0.64), [m(bid=0.52, ask=0.54)], [], NOW + timedelta(hours=1), 0.35)
    assert len(j["picks"]) == 1
    x = j["picks"][0]
    assert x["price"] == 0.47 and x["close"] == pytest.approx(0.54) and x["live"] is False and x["url"].startswith("https://polymarket.com/")
    assert j["games"]["1"]["p"] == 0.64
    journal.record(j, game(p=0.10), [m()], [pick(market="9")], NOW + timedelta(hours=5), 0.35)       # the game has started: frozen
    assert j["games"]["1"]["p"] == 0.64 and len(j["picks"]) == 1


def test_closing_price_is_taken_until_the_ball_goes_up():
    """Scheduled at 0:00, the game starts about 0:10: the price of 0:07 is the closing one, but nothing new is picked."""
    j = dict(version=1, games={}, picks=[])
    journal.record(j, game(), [m()], [pick()], NOW, 0.35)
    tip = NOW + timedelta(hours=4)
    journal.record(j, game(p=0.66), [m(bid=0.56, ask=0.58)], [pick(market="11", kind="prop", pid=7, stat="pts")], tip + timedelta(minutes=7), 0.35)
    assert j["picks"][0]["close"] == pytest.approx(0.58) and j["games"]["1"]["p"] == 0.66 and len(j["picks"]) == 1
    journal.record(j, game(p=0.10), [m(bid=0.90, ask=0.92)], [], tip + timedelta(minutes=25), 0.35)
    assert j["picks"][0]["close"] == pytest.approx(0.58) and j["games"]["1"]["p"] == 0.66


def test_always_on_the_favourite_of_the_model():
    j = dict(version=1, games={}, picks=[])
    journal.record(j, game(), [m(kind="ml", line=None)], [], NOW, 0.35)
    e = j["games"]["1"]
    assert e["cost_home"] > e["mid"] and e["cost_home"] + e["cost_away"] > 1                      # both sides cost more than the middle
    f = journal.favourite(dict(p=0.7447, mid=0.655, correct=False))                              # recorded before costs were kept
    assert f["about"] and f["cost"] == pytest.approx(0.6712, abs=1e-3) and (f["flat"], f["stake"], f["kelly"]) == (-1.0, 3.0, -3.0)
    f = journal.favourite(dict(p=0.30, mid=0.4, cost_home=0.42, cost_away=0.64, correct=True))      # the away team is the favourite
    assert not f["about"] and f["cost"] == 0.64 and f["flat"] == pytest.approx(0.5625, abs=1e-3) and f["stake"] == 3.0
    f = journal.favourite(dict(p=0.60, mid=0.7, cost_home=0.72, cost_away=0.31, correct=True))
    assert f["stake"] == 0 and f["kelly"] == 0 and f["flat"] > 0                                 # too dear: Kelly stays out, the flat bet does not
    assert journal.favourite(dict(p=0.6, mid=None, correct=True)) == {} == journal.favourite(dict(p=0.6, mid=0.6, cost_home=None, cost_away=0.4, correct=True))


def test_one_pick_per_game_and_per_player():
    j = dict(version=1, games={}, picks=[])
    journal.record(j, game(), [], [pick(), pick(market="11", kind="prop", pid=7, stat="pts", line=20.5), pick(market="12", kind="prop", pid=8, stat="ast", line=5.5)], NOW, 0.35)
    journal.record(j, game(), [], [pick(market="99", line=221.5), pick(market="13", kind="prop", pid=7, stat="reb", line=4.5)], NOW + timedelta(minutes=30), 0.35)
    assert [x["market"] for x in j["picks"]] == ["7", "11", "12"]


def test_grading(tmp_path):
    j = dict(version=1, games={}, picks=[])
    prop = m(kind="prop", id="11", stat="pts", pid=7, line=20.5, model=0.6, bid=0.5, ask=0.52)
    journal.record(j, game(), [m(), prop], [pick(), pick(market="11", kind="prop", pid=7, stat="pts", line=20.5, side="no", price=0.5), pick(market="12", kind="prop", pid=8, stat="ast", line=5.5, price=0.4)], NOW, 0.35)
    later = NOW + timedelta(hours=9)
    assert journal.grade(j, {}, {}, later, tmp_path) == 0                                            # no result yet
    assert journal.grade(j, {1: dict(hs=118, as_=106)}, {1: {7: dict(pts=25.0)}}, later, tmp_path) == 1
    total, points, assists = j["picks"]
    assert total["status"] == "won" and total["profit"] == pytest.approx(1 / total["cost"] - 1, abs=1e-3) and total["profit_units"] == pytest.approx(1.5 * total["profit"], abs=2e-3)
    assert points["status"] == "lost" and points["actual"] == 25 and points["profit"] == -1
    assert assists["status"] == "void" and assists["profit"] == 0 == assists["profit_units"]         # he did not play: given back
    assert assists["dnp"] is True
    e = j["games"]["1"]
    assert e["correct"] and e["hs"] == 118 and "lines" not in e
    rows = list(csv.DictReader((tmp_path / "2026-12.csv").open()))
    assert len(rows) == 1 and rows[0]["hit"] == "1" and rows[0]["actual"] == "25"
    assert journal.grade(j, {1: dict(hs=118, as_=106)}, {1: {7: dict(pts=25.0)}}, later, tmp_path) == 0      # graded once
    s = journal.summary(j, tmp_path)
    assert s["games"] == 1 and s["picks"]["all"]["bets"] == 2 and s["picks"]["all"]["won"] == 1 and s["lines"]["lines"] == 1
    json.dumps(j, allow_nan=False)


def test_newer_copy_of_the_record_wins(tmp_path):
    data, kept = tmp_path / "data", tmp_path / "kept"
    assert journal.take_newer(kept, data, NOW)                                        # nothing yet: commit after the first refresh
    j = dict(version=1, games={}, picks=[])
    journal.record(j, game(), [m()], [pick()], NOW, 0.35)
    journal.save(j, data / "journal.json", NOW)
    journal.copy(data, kept)
    j["picks"][0]["units"] = 2.5
    (kept / "lines").mkdir()
    (kept / "lines" / "2026-12.csv").write_text("x")
    journal.save(j, kept / "journal.json", NOW + timedelta(hours=2))                  # a refresh that was not committed
    assert not journal.take_newer(kept, data, NOW + timedelta(hours=3))
    assert journal.load(data / "journal.json")["picks"][0]["units"] == 2.5 and (data / "lines" / "2026-12.csv").exists()
    old = tmp_path / "old"
    journal.copy(data, old)
    j["picks"][0]["units"] = 0.5
    journal.save(j, data / "journal.json", NOW + timedelta(hours=8))
    assert journal.take_newer(old, data, NOW + timedelta(hours=20))                   # the committed one is newer and old enough to commit again
    assert journal.load(data / "journal.json")["picks"][0]["units"] == 0.5


def test_no_side_wins_when_the_player_sits():
    x = dict(kind="prop", line=5.5)
    assert journal.yes_won(x, "ORL", 100, 90, None) is False


def test_old_picks_on_absent_players_are_given_back(tmp_path):
    """Embiid and LeBron on 29 December 2026: graded as lost before the rule changed."""
    old = pick(kind="prop", pid=7, stat="pts") | dict(at="2026-12-29T16:00:00Z", status="lost", actual=None, profit=-1.0, profit_units=-3.0, clv=0.02)
    under = pick(gid=2, kind="prop", pid=8, stat="ast", side="no") | dict(at="2026-12-29T16:00:00Z", status="won", actual=None, profit=1.0, profit_units=1.5, clv=None)
    played = pick(gid=3, kind="prop", pid=9, stat="reb") | dict(at="2026-12-29T16:00:00Z", status="lost", actual=0, profit=-1.0, profit_units=-1.0, clv=None)
    j = dict(version=1, games={}, picks=[old, under, played])
    journal.grade(j, {}, {}, NOW, tmp_path)
    journal.grade(j, {}, {}, NOW, tmp_path)
    assert [x["status"] for x in j["picks"]] == ["void", "void", "lost"]
    assert old["dnp"] and under["dnp"] and under["profit"] == old["profit_units"] == 0 and "dnp" not in played


def test_lines_written_before_a_column_was_added(tmp_path):
    path = tmp_path / "2026-12.csv"
    path.write_text("date,gid,pid,stat,line,model,mid,bid,ask,plays,actual,hit\n2026-12-28,1,7,pts,20.5,0.6,0.5,,0.52,0.97,25,1\n")
    j = dict(version=1, games={}, picks=[])
    journal.record(j, game(), [m(kind="prop", id="11", stat="pts", pid=7, line=20.5, model=0.6, bid=0.5, ask=0.52, ref=0.55)], [], NOW, 0.35)
    journal.grade(j, {1: dict(hs=118, as_=106)}, {1: {7: dict(pts=25.0)}}, NOW + timedelta(hours=9), tmp_path)
    rows = list(csv.DictReader(path.open()))
    assert [r["ref"] for r in rows] == ["", "0.55"] and rows[0]["hit"] == "1" and all(None not in r for r in rows)
    assert journal.summary(j, tmp_path)["lines"]["lines"] == 2


def test_an_absent_player_counts_for_nothing(tmp_path):
    """Polymarket: "If ... does not take the court ... this market will resolve to the last fair market price." So the chance is about a game he plays."""
    g = SimpleNamespace(players={7: SimpleNamespace(plays=0.85, at_least=lambda stat, k: 0.6)})
    assert mk.chance(dict(kind="prop", pid=7, stat="pts", line=20.5), g) == 0.6
    j = dict(version=1, games={}, picks=[])
    journal.record(j, game(), [m(kind="prop", id=str(pid), stat="pts", pid=pid, line=20.5, model=0.6, bid=0.5, ask=0.52, ref=0.55) for pid in (7, 8)], [], NOW, 0.35)
    journal.grade(j, {1: dict(hs=118, as_=106)}, {1: {7: dict(pts=25.0)}}, NOW + timedelta(hours=9), tmp_path)
    rows = list(csv.DictReader(next(tmp_path.glob("*.csv")).open()))
    assert [(r["actual"], r["hit"]) for r in rows] == [("25", "1"), ("", "")] and journal.summary(j, tmp_path)["lines"]["lines"] == 1


def test_postponed_game_is_void(tmp_path):
    j = dict(version=1, games={}, picks=[])
    journal.record(j, game(), [m()], [pick()], NOW, 0.35)
    journal.grade(j, {}, {}, NOW + timedelta(days=4), tmp_path)
    assert j["games"]["1"]["status"] == "void" and j["picks"][0]["status"] == "void" and j["picks"][0]["profit"] == 0


def test_spread_line_is_the_home_margin_to_beat():
    x = dict(kind="spread", line=-4.5)
    assert journal.yes_won(x, "ORL", 100, 104, None) and not journal.yes_won(x, "ORL", 100, 105, None)
    t = dict(kind="team_total", team="MIL", line=105.5)
    assert journal.yes_won(t, "ORL", 100, 106, None) and not journal.yes_won(t, "ORL", 120, 105, None)


def test_summary_of_an_empty_record(tmp_path):
    assert journal.summary(dict(games={}, picks=[]), tmp_path) == dict(pending=0, games=0)
    assert math.isfinite(journal._loss(0.0, 1))
