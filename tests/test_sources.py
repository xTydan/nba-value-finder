"""Parsers of ESPN, the league's injury report and Polymarket, on answers shaped like the real ones."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from nbaedge import availability as av, bookmaker as bk, espn, polymarket as pm
from nbaedge.common import name_key, team_code

NOW = datetime(2026, 12, 27, 20, 0, tzinfo=timezone.utc)


def event(state="pre", home="WSH", away="POR", **extra):
    kind = dict(pre=("STATUS_SCHEDULED", False), post=("STATUS_FINAL", True))
    kind["in"] = ("STATUS_IN_PROGRESS", False)
    name, done = kind[state]
    return {"id": "401910187", "date": "2026-12-26T18:00Z", "season": {"year": 2027, "type": 2}, "competitions": [{
        "date": "2026-12-26T18:00Z", "neutralSite": False, "timeValid": True, "status": {"period": 4, "type": {"name": name, "state": state, "completed": done, "shortDetail": "Final"}},
        "competitors": [{"homeAway": "home", "score": "123", "team": {"abbreviation": home}}, {"homeAway": "away", "score": "113", "team": {"abbreviation": away}}]}], **extra}


@pytest.mark.parametrize("text, code", [("GS", "GSW"), ("Utah Jazz", "UTA"), ("Trail Blazers", "POR"), ("LA Clippers", "LAC"), ("Los Angeles Lakers", "LAL"), ("76ers", "PHI"), ("Team LeBron", None), ("", None), (None, None)])
def test_team_code(text, code):
    assert team_code(text) == code


def test_name_key_ignores_accents_suffixes_and_marks():
    assert name_key("Nikola Jokić") == name_key("Nikola Jokic")
    assert name_key("Derrick Jones Jr.") == "derrickjones"
    assert name_key("Shai Gilgeous-Alexander") == "shaigilgeousalexander"


def test_schedule_event():
    g = espn.parse_event(event("post"))
    assert (g["home"], g["away"], g["hs"], g["as_"], g["final"]) == ("WAS", "POR", 123, 113, True)
    assert g["date_et"] == "2026-12-26" and g["season"] == 2027
    before = espn.parse_event(event())
    assert before["state"] == "pre" and before["hs"] is None and not before["final"]
    assert espn.parse_event(event(home="STARS")) is None


def test_box_score():
    names = ["MIN", "PTS", "FG", "3PT", "FT", "REB", "AST", "TO", "STL", "BLK", "OREB", "DREB", "PF", "+/-"]
    data = {"boxscore": {"players": [{"team": {"abbreviation": "POR"}, "statistics": [{"names": names, "athletes": [
        {"athlete": {"id": "4431736", "displayName": "Toumani Camara", "position": {"abbreviation": "F"}}, "starter": True, "didNotPlay": False, "reason": "COACH'S DECISION",
         "stats": ["35", "16", "7-17", "2-9", "0-1", "7", "2", "1", "2", "0", "1", "6", "3", "-1"]},
        {"athlete": {"id": "4592435", "displayName": "Branden Carlson", "position": {"abbreviation": "C"}}, "starter": False, "didNotPlay": True, "reason": "COACH'S DECISION", "stats": []}]}]}]}}
    played, bench = espn.parse_box(data, 1)
    assert (played["min"], played["pts"], played["fg3m"], played["fga"], played["oreb"], played["dreb"], played["tov"], played["pf"]) == (35, 16, 2, 17, 1, 6, 1, 3)
    assert played["starter"] and not played["dnp"]
    assert bench["dnp"] and bench["min"] is None


def test_roster_flat_and_grouped():
    p = {"id": "3112335", "displayName": "Nikola Jokic", "position": {"abbreviation": "C"}}
    want = [dict(pid=3112335, name="Nikola Jokic", position="C")]
    assert espn.parse_roster({"athletes": [p]}) == want
    assert espn.parse_roster({"athletes": [{"position": "centers", "items": [p]}]}) == want


def injury(status="Out", note="", returns=None, date="2026-12-26T21:00Z", pid=3112335):
    return {"injuries": [{"displayName": "Denver Nuggets", "injuries": [{
        "status": status, "shortComment": note, "date": date, "details": {"type": "Ankle", "detail": "Sprain", "side": "Left", "returnDate": returns},
        "athlete": {"displayName": "Nikola Jokic", "links": [{"href": f"https://www.espn.com/nba/player/_/id/{pid}/nikola-jokic"}]}}]}]}


@pytest.mark.parametrize("status, note, returns, game, want", [
    ("Out", "Jokic (ankle) has been ruled out for Sunday's game against the Pacers.", "2026-12-30", "2026-12-27", "Out"),
    ("Out", "Jokic (ankle) is questionable for Sunday's game against the Pacers.", "2026-12-27", "2026-12-27", "Questionable"),   # listed out, really a game-time decision
    ("Day-To-Day", "Jokic (ankle) is probable for Sunday's game against the Pacers.", "2026-12-27", "2026-12-27", "Probable"),
    ("Out", "Jokic (ankle) was ruled out for Saturday's game.", "2026-12-27", "2026-12-27", "Waiting"),                           # the note is about the game before
    ("Out", "Jokic (ankle) was ruled out for Saturday's game.", "2027-01-10", "2026-12-27", "Out"),
    ("Out", "Jokic underwent surgery and will be re-evaluated in four weeks.", None, "2026-12-27", "Out"),
    ("Day-To-Day", "Jokic (ankle) was limited in practice.", "2026-12-27", "2026-12-27", "Day-To-Day")])
def test_espn_injury_is_read_for_the_right_game(status, note, returns, game, want):
    entry = espn.parse_injuries(injury(status, note, returns))[3112335]
    assert entry["why"] == "Left Ankle Sprain" and entry["team"] == "DEN"
    assert av.espn_status(entry, game) == want


REPORT = """Injury Report: 12/27/26 02:45 PM
Page 1 of 3
Game Date Game Time Matchup Team Player Name Current Status Reason
12/27/2026 09:00 (ET) IND@DEN Indiana Pacers Haliburton, Tyrese Out Injury/Illness - Right Hamstring; Strain
Injury/Illness - Left Ankle; Injury
Siakam, Pascal Questionable
Management
Denver Nuggets Holmes II, DaRon Out G League - On Assignment
Jokic, Nikola Probable Injury/Illness - Left Ankle; Sprain
10:00 (ET) PHI@LAC Philadelphia 76ers NOT YET SUBMITTED
LA Clippers NOT YET SUBMITTED
"""


def test_league_report():
    r = av.parse_report(REPORT)
    ind = r[("2026-12-27", "IND")]
    assert ind["submitted"] and ind["players"]["tyresehaliburton"][0] == "Out" and ind["players"]["pascalsiakam"][0] == "Questionable"
    den = r[("2026-12-27", "DEN")]["players"]
    assert den["nikolajokic"][0] == "Probable" and den["daronholmes"][0] == "Out"
    assert not r[("2026-12-27", "PHI")]["submitted"] and not r[("2026-12-27", "LAC")]["submitted"]


def test_league_report_without_spaces():
    r = av.parse_report("12/27/2026 09:00(ET) IND@DEN IndianaPacers Haliburton,TyreseOutInjury/Illness-RightHamstring;Strain\nDenverNuggets Jokic,NikolaProbableInjury/Illness")
    assert r[("2026-12-27", "IND")]["players"]["tyresehaliburton"][0] == "Out"
    assert r[("2026-12-27", "DEN")]["players"]["nikolajokic"][0] == "Probable"


GAME = dict(date_et="2026-12-27", tip="2026-12-28T02:00:00Z")
ROSTER = [dict(pid=1, name="Nikola Jokić", position="C"), dict(pid=2, name="DaRon Holmes II", position="F"), dict(pid=3, name="Jamal Murray", position="G")]


def status(espn_list=None, league=None, nightly=None):
    return av.players_status(GAME, "DEN", ROSTER, NOW, espn_list or {}, league or {}, nightly or {}, {1: 101, 2: 102, 3: 103}, "0022600450")


def test_league_report_comes_first():
    s = status(league=av.parse_report(REPORT))
    assert (s[1]["status"], s[2]["status"], s[3]["status"]) == ("Probable", "Out", "None")
    assert s[1]["p"] > 0.9 and s[2]["p"] < 0.01 and s[3]["p"] > 0.95


def test_fresh_scratch_beats_the_report():
    out = espn.parse_injuries(injury("Out", "ruled out for Sunday's game", "2026-12-30", "2026-12-27T19:50Z", pid=3))
    assert status(out, av.parse_report(REPORT))[3]["status"] == "Out"
    old = espn.parse_injuries(injury("Out", "ruled out for Friday's game", "2026-12-27", "2026-12-24T19:50Z", pid=3))
    assert status(old, av.parse_report(REPORT))[3]["status"] == "None"             # healthy again: not in the league's report


def test_night_report_catches_players_sent_to_the_g_league():
    s = status(nightly={("0022600450", 102): ("Out", "G League - Two-Way")})
    assert s[2]["status"] == "Out" and s[2]["why"].startswith("G League") and s[1]["status"] == "None"


def test_long_absence_makes_a_return_unlikely():
    """ESPN puts the next game as the return date when nobody knows: the games already missed say more."""
    entry = espn.parse_injuries(injury("Out", "Jokic (ankle) was ruled out for Saturday's game.", "2026-12-27", "2026-12-26T21:00Z"))
    p = [av.players_status(GAME, "DEN", [dict(pid=3112335, name="Nikola Jokic", position="C")], NOW, entry, {}, {}, {}, None, {3112335: k})[3112335]["p"] for k in (0, 1, 2, 5, 12, 40)]
    assert p == sorted(p, reverse=True) and p[0] > 0.55 and 0.4 < p[1] < 0.55 and p[3] < 0.13 and p[-1] < 0.03


def test_picks_wait_for_both_reports():
    game = dict(date_et="2026-12-27", tip="2026-12-28T07:00:00Z", home="DEN", away="IND")
    league = av.parse_report(REPORT)
    assert av.line_ups_known(game, league, NOW) and not av.line_ups_known(game | dict(home="LAC", away="PHI"), league, NOW)
    late = dict(home="LAC", away="PHI")                                             # not submitted: Embiid on the second of two nights
    assert not av.line_ups_known(game | late, league, NOW + timedelta(hours=9.5)) and av.line_ups_known(game | late, league, NOW + timedelta(hours=10.2))
    assert not av.line_ups_known(game, {}, NOW + timedelta(hours=7.5)) and av.line_ups_known(game, {}, NOW + timedelta(hours=8.1))


def test_second_night_without_a_report():
    """Nobody has said yet who rests: a star who always does must not be counted as playing."""
    waiting = {("2026-12-27", "DEN"): dict(submitted=False, players={})}
    ask = lambda league, rest: av.players_status(GAME, "DEN", ROSTER, NOW, {}, league, {}, {1: 101, 2: 102, 3: 103}, "0022600450", None, rest)  # noqa: E731
    rest = {1: 0.58, 3: 0.03}
    s = ask(waiting, rest)
    assert s[1]["p"] == pytest.approx(0.42) and s[1]["status"] == "Unconfirmed" and s[2]["p"] > 0.9
    assert s[3]["p"] <= 0.97 and ask(waiting, None)[1]["p"] > 0.9
    assert ask(av.parse_report(REPORT), rest)[3]["status"] == "None" and ask(av.parse_report(REPORT), rest)[1]["status"] == "Probable"       # the report is in


def test_rest_risk_learns_from_earlier_second_nights():
    day = lambda n: 7300 + n  # noqa: E731
    games, players, gid = [], [], 0
    for k in range(12):
        for shift in (0, 1):                                                       # pairs of nights, four days apart
            gid += 1
            games.append(dict(gid=gid, day=day(4 * k + shift), season=2027, home="DEN", away="IND", final=True))
            for pid, rests in ((1, True), (2, False), (3, False)):
                players.append(dict(gid=gid, pid=pid, team="DEN", season=2027, mm=30.0 if pid < 3 else 8.0, played=not (rests and shift)))
    r = av.rest_risk(pd.DataFrame(games), pd.DataFrame(players), 2027)
    assert set(r) == {1, 2} and r[1] == pytest.approx((12 + 0.86) / (12 + 6.55)) and r[2] == pytest.approx(0.86 / 18.55)


# ---------------------------------------------------------------- the bookmaker's lines
def prop_bet(pid, kind, line, american):
    return {"athlete": {"$ref": f"http://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/seasons/2027/athletes/{pid}?lang=en"}, "type": {"name": kind},
            "odds": {"american": {"value": american}}, "current": {"target": {"value": line, "displayValue": str(line)}}}


def test_bookmaker_without_his_margin():
    assert bk.price("-110") == pytest.approx(0.5238, abs=1e-4) and bk.price("+150") == 0.4 and bk.price("EVEN") == 0.5 and bk.price(None) is None and bk.price("") is None
    assert bk.fair("-110", "-110") == pytest.approx(0.5) and bk.fair(-200, 165) == pytest.approx(0.645, abs=0.002)
    assert bk.fair("-110", None) is None and bk.fair("-500", "-500") is None and bk.fair("+300", "+300") is None


def test_bookmaker_game_lines():
    item = dict(spread=-3.5, overUnder=226.5, overOdds=-105.0, underOdds=-115.0, homeTeamOdds=dict(moneyLine=-160, spreadOdds=-110.0), awayTeamOdds=dict(moneyLine=135, spreadOdds=-110.0))
    g = bk.parse_game(item)
    assert g["spread"] == (3.5, pytest.approx(0.5)) and g["total"][0] == 226.5 and g["total"][1] < 0.5 and 0.57 < g["ml"][1] < 0.62
    assert bk.parse_game({}) == {} and bk.parse_game(item | dict(spread=None)).keys() == {"ml", "total"}
    assert bk.price(dict(american=dict(value="-110"))) == bk.price("-110") and bk.price(dict(decimal=dict(value="2.5"))) == 0.4 and bk.price({}) is None


def test_bookmaker_player_lines():
    items = [prop_bet(7, "Total Points", 24.5, "-120"), prop_bet(7, "Total Points", 24.5, "-110"), prop_bet(7, "Points Milestones", 25, "-120"), prop_bet(7, "Points Milestones", 30, "+240"),
             prop_bet(7, "Total Rebounds", 6.5, "+105"), prop_bet(7, "Total Rebounds", 6.5, "-135"),
             prop_bet(9, "Total Points", 9.5, "+105"), prop_bet(9, "Total Points", 9.5, "-135"), prop_bet(9, "Points Milestones", 10, "-135"),       # contradicts the order: left out
             prop_bet(8, "Total Assists", 4.5, "-110"), prop_bet(8, "First Basket", 0.5, "+600"), {"type": {}, "athlete": None}]
    p = bk.parse_props(items)
    assert set(p) == {(7, "pts"), (7, "reb")}                                          # one side alone says nothing
    assert p[(7, "pts")] == (24.5, pytest.approx(0.511, abs=0.002)) and p[(7, "reb")][1] < 0.5
    turned = [prop_bet(k, *x) for k in (1, 2) for x in (("Total Points", 9.5, "+105"), ("Total Points", 9.5, "-135"), ("Points Milestones", 10, "-135"))]
    assert all(x[1] > 0.5 for x in bk.parse_props(turned).values()) and len(bk.parse_props(turned)) == 2


def test_bookmaker_on_another_line():
    """His 24.5 tells about our 21.5: the model is moved until it agrees with him on his line."""
    curve = lambda stat, k: {25: 0.44, 22: 0.60}[k]  # noqa: E731
    g = SimpleNamespace(players={7: SimpleNamespace(plays=0.9, at_least=curve)}, home_covers=lambda x: 0.5 - 0.03 * (x - 3.5), over=lambda x: 0.5 - 0.02 * (x - 226.5))
    ref = bk.anchor(g, dict(game=dict(ml=(None, 0.58), spread=(3.5, 0.55), total=(226.5, 0.48)), props={(7, "pts"): (24.5, 0.50)}))
    same, lower = (ref(dict(kind="prop", pid=7, stat="pts", line=x)) for x in (24.5, 21.5))
    assert same == pytest.approx(0.45, abs=1e-3) and lower == pytest.approx(0.9 * bk.expit(bk.logit(0.60) - bk.logit(0.44)), abs=1e-3)
    assert ref(dict(kind="prop", pid=7, stat="reb", line=5.5)) is None and ref(dict(kind="prop", pid=None, stat="pts", line=5.5)) is None
    assert ref(dict(kind="ml", line=None)) == 0.58 and ref(dict(kind="spread", line=3.5)) == pytest.approx(0.55) and ref(dict(kind="spread", line=5.5)) < 0.55
    assert ref(dict(kind="total", line=226.5)) == pytest.approx(0.48) and ref(dict(kind="team_total", line=110.5, team="DEN")) is None
    assert bk.anchor(g, None)(dict(kind="ml", line=None)) is None
    margins = {x: 1 - x / 10 for x in (3.5, 2.5)}                                       # 65% above 3, 10% exactly 3, 25% below
    assert bk.decided(margins.get, 3) == pytest.approx(0.65 / 0.90)


def test_chance_grows_with_status():
    p = [av.chance(s, 3) for s in ("Out", "Doubtful", "Questionable", "Day-To-Day", "Probable", "None")]
    assert p == sorted(p) and p[0] < 0.01 and p[-1] > 0.97


# ---------------------------------------------------------------- Polymarket
def market(kind, question, outcomes, line=None, bid=0.40, ask=0.42, **k):
    import json
    return dict({"id": "1", "question": question, "groupItemTitle": question, "sportsMarketType": kind, "line": line, "outcomes": json.dumps(outcomes), "bestBid": bid, "bestAsk": ask, "liquidityNum": 5000,
                 "clobTokenIds": json.dumps(["111", "222"]), "closed": False, "acceptingOrders": True, "feesEnabled": True, "feeSchedule": {"exponent": 1, "rate": 0.05, "takerOnly": True}}, **k)


def parse(*a, **k):
    return pm.parse_market(market(*a, **k), "GSW", "DEN")


def test_moneyline_is_turned_to_the_home_side():
    m = parse("moneyline", "Nuggets vs. Warriors", ["Nuggets", "Warriors"], bid=0.63, ask=0.64)
    assert m["kind"] == "ml" and m["bid"] == pytest.approx(0.36) and m["ask"] == pytest.approx(0.37) and m["tokens"] == ["222", "111"] and m["ok"]


def test_spreads_become_one_scale_of_home_margins():
    home = parse("spreads", "Spread: Warriors (-1.5)", ["Warriors", "Nuggets"], -1.5, 0.34, 0.36)
    assert home["line"] == 1.5 and home["bid"] == 0.34                                    # Warriors win by 2 or more
    away = parse("spreads", "Spread: Nuggets (-4.5)", ["Nuggets", "Warriors"], -4.5, 0.49, 0.50)
    assert away["line"] == -4.5 and away["bid"] == pytest.approx(0.50) and away["ask"] == pytest.approx(0.51)     # "yes": Warriors lose by at most 4


def test_totals_team_totals_and_props():
    assert parse("totals", "Nuggets vs. Warriors: O/U 236.5", ["Over", "Under"], 236.5)["kind"] == "total"
    t = parse("team_totals", "Warriors Team Total: O/U 117.5", ["Over", "Under"], 117.5)
    assert (t["kind"], t["team"], t["line"]) == ("team_total", "GSW", 117.5)
    p = parse("threes", "Jamal Murray: 3-Pointers Made O/U 2.5", ["Yes", "No"], 2.5)
    assert (p["kind"], p["stat"], p["player"], p["line"]) == ("prop", "fg3m", "Jamal Murray", 2.5)
    for kind in ("first_half_totals", "q1_spreads", "exact_margin"):
        assert parse(kind, "x", ["Over", "Under"], 50.5) is None


def test_books_with_an_offer_on_one_side():
    line = lambda bid, ask, **k: parse("points", "Nikola Jokić: Points O/U 9.5", ["Yes", "No"], 9.5, bid, ask, **k)  # noqa: E731
    assert not line(0.05, 0.97)["ok"] and not line(None, None)["ok"]
    assert not line(0.40, 0.42, liquidityNum=20)["ok"]
    assert line(0.40, 0.42)["book"] == "both" and line(0.40, 0.42)["mid"] == pytest.approx(0.41, abs=1e-3)
    over = line(None, 0.42)
    assert over["ok"] and over["book"] == "yes" and 0.37 < over["mid"] < 0.40
    assert line(0.01, 0.42)["mid"] == over["mid"]                                         # a placeholder of 1 cent changes nothing
    assert line(0.01, 0.10)["mid"] > 0.08                                                 # and is not half of a price
    assert not line(0.40, 0.42, acceptingOrders=False)["ok"]


def test_event():
    ev = {"id": "1543104", "slug": "nba-den-gsw-2026-12-25", "title": "Nuggets vs. Warriors", "startTime": "2026-12-26T03:30:00Z", "closed": False,
          "teams": [{"name": "Nuggets", "abbreviation": "den", "ordering": "away"}, {"name": "Warriors", "abbreviation": "gsw", "ordering": "home"}],
          "markets": [market("moneyline", "Nuggets vs. Warriors", ["Nuggets", "Warriors"])]}
    e = pm.parse_event(ev)
    assert (e["home"], e["away"], e["date_et"], len(e["markets"])) == ("GSW", "DEN", "2026-12-25", 1)
    assert pm.parse_event({**ev, "teams": []})["home"] == "GSW"                           # titles read "away vs. home"
    assert pm.parse_event({**ev, "slug": "nba-den-gsw-2026-12-25-exact-margin"}) is None
    assert pm.parse_event({**ev, "closed": True}) is None


def test_fee_is_highest_in_the_middle():
    assert pm.fee(0.5, 0.05) == pytest.approx(0.0125) and pm.fee(0.9, 0.05) == pytest.approx(0.0045)
