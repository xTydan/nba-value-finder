"""The model: distributions, line-ups, no look-ahead, and a whole refresh on an invented league without any network."""
import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from nbaedge import bookmaker, build as B, espn, forecast as fc, history, polymarket, shapes
from nbaedge.book import replay
from nbaedge.common import CODES, MODELS, TEAMS, day_number, iso, read_json
from nbaedge.history import STATS

PARAMS = read_json(MODELS / "params.json")
NOW = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------- distributions
def features(n):
    return dict(pmin=np.full(n, 30.0), um=np.full(n, 30.0), sd10=np.full(n, 5.0), gw120=np.full(n, 30.0), r120_fga=np.full(n, 0.2), r120_fg3a=np.full(n, 0.08), r120_fta=np.full(n, 0.05))


@pytest.mark.parametrize("stat, mu", [("pts", 5.0), ("pts", 14.0), ("pts", 29.0), ("reb", 7.0), ("ast", 4.0), ("fg3m", 1.8), ("stl", 0.9), ("blk", 0.3), ("tov", 2.0), ("pra", 35.0), ("bs", 1.4)])
def test_statistic_distribution(stat, mu):
    k = np.arange(0, 90)
    m = np.full(len(k), mu)
    a, b = shapes.params(stat, PARAMS["stats"][stat]["shape"], features(len(k)), m)
    p = shapes.at_least(stat, k, m, a, b)
    assert p[0] == 1 and (np.diff(p) <= 1e-9).all() and p[-1] < 0.001
    assert p[1:].sum() == pytest.approx(mu, rel=0.06, abs=0.05)                    # the average of the distribution is the forecast
    q = np.exp(shapes.log_prob(stat, k, m, a, b))
    assert q.sum() == pytest.approx(1, abs=0.01) and np.allclose(q[:40], p[:40] - p[1:41], atol=1e-6)


def test_final_score():
    s, m = fc.GameShape(PARAMS["game"]), np.linspace(-25, 25, 51)
    assert s.home_wins(np.array([0.0]))[0] == pytest.approx(0.5)
    assert np.allclose(s.home_wins(m) + s.home_wins(-m), 1)
    assert np.allclose(s.home_covers(m, -0.5), s.home_wins(m)) and np.allclose(s.home_covers(m, 0.5), s.home_wins(m))      # no game ends level
    covers = np.array([s.home_covers(m, x) for x in np.arange(-60.5, 61)])
    assert (np.diff(covers, axis=0) <= 1e-12).all() and (np.diff(covers, axis=1) >= -1e-12).all()
    over = np.array([s.over(np.array([225.0]), np.array([3.0]), x)[0] for x in np.arange(150.5, 300)])
    assert (np.diff(over) < 0).all() and 0.48 < over[int(225 - 150)] < 0.56
    # overtime counts, so the average total is a little above the forecast for 48 minutes
    assert s.expected_total(np.array([225.0]), np.array([0.0]))[0] > 225.5


def test_margin_fit_finds_the_gap_at_zero():
    rng = np.random.default_rng(1)
    forecast = rng.normal(2, 6, 6000)
    margin = np.round(forecast + rng.normal(0, 13, 6000))
    margin = np.where(margin == 0, rng.choice([-3, 3], 6000), margin)               # overtime
    fit = fc.fit_margin(forecast, margin)
    s = fc.GameShape(PARAMS["game"] | dict(margin_shape=fit))
    for line in (-6.5, -1.5, 0.5, 2.5, 9.5):
        assert s.home_covers(forecast, line).mean() == pytest.approx((margin > line).mean(), abs=0.012)


def test_team_minutes_are_evened_out():
    unit = np.repeat([0, 1], 10)
    pmin = np.r_[np.linspace(38, 10, 10), np.linspace(30, 4, 10)]
    out = fc.even_out(pmin, np.ones(20), unit, share=1.0)
    for u in (0, 1):
        assert out[unit == u].sum() == pytest.approx(fc.TEAM_MINUTES, rel=0.03)
        assert (np.diff(out[unit == u]) < 0).all() and out.max() < 48


# ---------------------------------------------------------------- an invented league
def league(start="2026-10-20", days=66, seed=5):
    """30 teams of 12 players, a game every other day, with possessions; the last two days have no results yet."""
    rng = np.random.default_rng(seed)
    first = datetime.fromisoformat(start)
    skill = {t: rng.normal(0, 0.02, 12) for t in CODES}
    games, players, stints = [], [], []
    gid = 1000
    for d in range(0, days, 2):
        date = first + timedelta(days=d)
        order = rng.permutation(CODES)
        for h, a in zip(order[:15], order[15:]):
            gid += 1
            tip = date.replace(hour=23, tzinfo=timezone.utc)
            final = tip < NOW - timedelta(hours=4)
            pts = {h: 0, a: 0}
            for own, opp in ((h, a), (a, h)):
                for k in range(8):
                    five = np.sort(rng.choice(12, 5, replace=False, p=np.r_[np.full(8, 0.11), np.full(4, 0.03)]))
                    other = np.sort(rng.choice(12, 5, replace=False))
                    n = int(rng.integers(8, 17))
                    made = int(rng.binomial(n, 0.55 + skill[own][five].sum() / 2) * 2)
                    pts[own] += made
                    if final:
                        stints.append(dict(gid=gid, **{f"o{i}": 10 * TEAMS[own][0] * 100 + int(x) for i, x in enumerate(five)}, **{f"d{i}": 10 * TEAMS[opp][0] * 100 + int(x) for i, x in enumerate(other)},
                                           garbage=False, n=n, pts=made, fg3a=n // 3, fg3m=n // 9, off=own, day=day_number(date.date()), season=2027, hf=1.0 if own == h else -1.0))
            if pts[h] == pts[a]:
                pts[h] += 2
            games.append(dict(gid=gid, nba_gid=f"00226{gid:05d}", season=2027, day=day_number(date.date()), date_et=date.strftime("%Y-%m-%d"), tip=iso(tip), stype=2, neutral=False, home=h, away=a,
                              hs=float(pts[h]) if final else np.nan, as_=float(pts[a]) if final else np.nan, periods=4.0 if final else 0.0, final=final))
            if not final:
                continue
            for own, opp in ((h, a), (a, h)):
                for i in range(12):
                    mm = max(0.0, float([36, 34, 32, 30, 28, 22, 18, 16, 12, 6, 4, 2][i] + rng.normal(0, 3)))
                    made = rng.poisson(np.array([0.42, 0.03, 0.12, 0.09, 0.03, 0.02, 0.05, 0.05, 0.14, 0.16, 0.34, 0.07, 0.09, 0.08]) * mm)
                    players.append(dict(gid=gid, season=2027, day=day_number(date.date()), date_et=date.strftime("%Y-%m-%d"), stype=2, pid=10 * TEAMS[own][0] * 1000 + i, nid=float(10 * TEAMS[own][0] * 100 + i),
                                        name=f"Player{chr(97 + i)} {TEAMS[own][3].split()[0]}", team=own, opp=opp, home_f=int(own == h), pos=i % 3, starter=i < 5, played=mm > 0, avail=True,
                                        mm=mm, nm=mm, po=mm * 2.07, **{c: float(v) for c, v in zip(STATS, made)}))
    return pd.DataFrame(games), pd.DataFrame(players).sort_values(["day", "gid", "team", "pid"], kind="stable").reset_index(drop=True), pd.DataFrame(stints)


@pytest.fixture(scope="module")
def world():
    return league()


def test_features_never_see_the_future(world):
    _, players, _ = world
    cut = int(np.median(players.day.unique()))
    _, full, _ = replay(players)
    _, early, _ = replay(players[players.day <= cut])
    n = len(early)
    assert 1000 < n < len(full)
    pd.testing.assert_frame_equal(full.iloc[:n], early)                              # later games change nothing before them


def schedule_of(games, now):
    out = []
    for g in games.itertuples():
        t = datetime.fromisoformat(g.tip.replace("Z", "+00:00"))
        if abs((t - now).total_seconds()) <= 3 * 86400:
            out.append(dict(gid=g.gid, tip=g.tip, date_et=g.date_et, home=g.home, away=g.away, state="post" if g.final else "pre" if t > now else "in", final=bool(g.final), hs=int(g.hs) if g.final else None,
                            as_=int(g.as_) if g.final else None, periods=4, clock="", neutral=False, stype=2, season=2027, time_known=True))
    return out


def prices(games, now):
    """Order books of the next games, in Polymarket's own format, one winner market and a few props."""
    out = []
    for g in games.itertuples():
        if g.final:
            continue
        h, a = TEAMS[g.home][3], TEAMS[g.away][3]
        def m(i, kind, title, outcomes, line, bid, ask):
            return dict(id=f"{g.gid}{i}", question=title, groupItemTitle=title, sportsMarketType=kind, line=line, outcomes=json.dumps(outcomes), bestBid=bid, bestAsk=ask, liquidityNum=9000,
                        clobTokenIds=json.dumps([f"{g.gid}{i}1", f"{g.gid}{i}2"]), closed=False, acceptingOrders=True, feesEnabled=True, feeSchedule=dict(rate=0.05))
        star = f"Playera {h.split()[0]}"
        ms = [m(0, "moneyline", f"{a} vs. {h}", [a, h], None, 0.49, 0.50), m(1, "spreads", f"Spread: {h} (-4.5)", [h, a], -4.5, 0.40, 0.42), m(2, "totals", f"{a} vs. {h}: O/U 200.5", ["Over", "Under"], 200.5, 0.10, 0.12),
              m(3, "points", f"{star}: Points O/U 4.5", ["Yes", "No"], 4.5, 0.55, 0.57), m(4, "points", f"{star}: Points O/U 30.5", ["Yes", "No"], 30.5, 0.10, 0.90), m(5, "points", "Nobody Known: Points O/U 9.5", ["Yes", "No"], 9.5, 0.5, 0.52)]
        slug = f"nba-{g.away.lower()}-{g.home.lower()}-{g.date_et}"
        out.append(polymarket.parse_event(dict(id=str(g.gid), slug=slug, title=f"{a} vs. {h}", startTime=g.tip, closed=False, teams=[], markets=ms)))
    return [e for e in out if e]


def bookmaker_lines(games):
    """A bookmaker who agrees with the model of the invented league on its stars and on the winner's price."""
    return lambda gids: {g.gid: dict(game=dict(ml=(None, 0.55), spread=(4.5, 0.45), total=(200.5, 0.8)), props={(10 * TEAMS[g.home][0] * 1000, "pts"): (5.5, 0.93)}) for g in games.itertuples() if g.gid in gids}


@pytest.fixture
def refresh(world, tmp_path, monkeypatch):
    games, players, stints = world
    folders = dict(data=tmp_path / "data", details=tmp_path / "details")

    def run(now=NOW, **broken):
        monkeypatch.setattr(history, "load", lambda last=None: tuple(x.copy() for x in broken.get("tables", (games, players, stints))))
        monkeypatch.setattr(history, "official_report", lambda *a, **k: {})
        reports = {} if "espn" in broken or "no_reports" in broken else {(g.date_et, t): dict(submitted=True, players={}) for g in games.itertuples() for t in (g.home, g.away)}
        monkeypatch.setattr(B, "league_report", lambda n: (reports, iso(now) if reports else None))
        monkeypatch.setattr(polymarket, "depth", broken.get("depth", lambda wanted: {t: 500.0 for t, _ in wanted}))

        def fail(error):
            def f(*a, **k):
                raise error("no answer")
            return f
        monkeypatch.setattr(bookmaker, "all_lines", (lambda gids: {g: dict(game={}, props={}, failed=True) for g in gids}) if "bookmaker" in broken else bookmaker_lines(games))
        monkeypatch.setattr(espn, "schedule", fail(espn.ESPNError) if "espn" in broken else lambda n, back, ahead: broken.get("fixtures") or schedule_of(games, now))
        monkeypatch.setattr(espn, "injuries", fail(espn.ESPNError) if "espn" in broken else lambda: broken.get("injuries", {}))
        monkeypatch.setattr(espn, "rosters", lambda codes: {} if "espn" in broken else {c: B.recent_roster(players, c) for c in codes})
        monkeypatch.setattr(espn, "box_scores", broken.get("box_scores", lambda gids: pd.DataFrame()))
        monkeypatch.setattr(polymarket, "events", fail(polymarket.PolymarketError) if "polymarket" in broken else lambda n: prices(games, now))
        out = tmp_path / "site"
        result = B.build(now, out, **folders)
        assert json.loads((out / "data" / "index.json").read_text()) == json.loads(json.dumps(result, allow_nan=False))
        return result, out, folders
    return run


def test_refresh(refresh, world):
    r, out, folders = refresh()
    coming = [g for g in r["games"] if g["state"] == "pre"]
    assert len(coming) >= 15 and all(0.02 < g["p"] < 0.98 and 150 < g["total"] < 290 for g in coming)
    assert all(s["ok"] for s in r["sources"]) and all(g["known"] for g in coming)
    g = json.loads((out / "data" / f"game-{coming[0]['gid']}.json").read_text())
    assert g["chance"]["margin"][0] == -39.5 and len(g["chance"]["margin"][1]) == 81
    i = int(0.5 - g["chance"]["margin"][0])
    assert g["chance"]["margin"][1][i] / 1000 == pytest.approx(g["p"], abs=0.002)
    for side in ("home", "away"):
        minutes = sum(p["min"] * p["plays"] for p in g["teams"][side]["players"])
        assert 225 < minutes < 258                                                   # five on court for 48 minutes
    props = json.loads((out / "data" / "props.json").read_text())["games"]
    assert props and all(len(row) == 10 for x in props for row in x["lines"])
    assert r["picks"] and all(p["edge"] >= 0.02 and p["ev"] >= 0.05 and p["odds"] <= 4 and p["ref"] >= p["cost"] - 1e-9 and p["units"] <= 1 and p["url"].startswith("https://polymarket.com/event/nba-") for p in r["picks"])
    j = read_json(folders["data"] / "journal.json")
    assert len(j["games"]) == len(coming) and all(x["status"] == "pending" and x["url"] for x in j["picks"])


def test_a_line_with_nothing_on_offer_gives_way_to_the_next_one(refresh):
    first, out, _ = refresh()
    gone = {p["token"] for p in first["picks"] if p["kind"] == "prop"}
    assert gone and all(len(row) == 10 for x in json.loads((out / "data" / "props.json").read_text())["games"] for row in x["lines"])
    r, out, _ = refresh(depth=lambda wanted: {t: 1.5 if t in gone else 500.0 for t, _ in wanted})
    assert not gone & {p["token"] for p in r["picks"]}
    assert len({(p["gid"], p["pid"]) for p in r["picks"] if p["kind"] == "prop"}) == sum(p["kind"] == "prop" for p in r["picks"])      # still one line of a player
    thin = [row for x in json.loads((out / "data" / "props.json").read_text())["games"] for row in x["lines"] if len(row) == 11]
    assert len(thin) == len(gone) and all(row[10] == 1.5 for row in thin)              # and the page does not show them as value


def test_no_picks_before_the_injury_reports(refresh):
    r, *_ = refresh(no_reports=True)
    coming = [g for g in r["games"] if g["state"] == "pre"]
    assert coming and not any(g["known"] for g in coming) and all(g["p"] is not None for g in coming) and not r["picks"]


def test_no_picks_without_the_bookmaker(refresh):
    r, out, _ = refresh(bookmaker=True)
    coming = [g for g in r["games"] if g["state"] == "pre"]
    assert coming and all(g["p"] is not None for g in coming) and not r["picks"] and not next(s for s in r["sources"] if "DraftKings" in s["name"])["ok"]
    assert all(row[9] is None for x in json.loads((out / "data" / "props.json").read_text())["games"] for row in x["lines"])


def test_next_refresh():
    game = lambda hours, state="pre": dict(tip=iso(NOW + timedelta(hours=hours)), state=state)  # noqa: E731
    assert B.next_refresh([], NOW) is None and B.next_refresh([game(20)], NOW) is None
    assert B.next_refresh([game(8), game(20)], NOW) == 27 and B.next_refresh([game(2), game(8)], NOW) == 12
    assert B.next_refresh([game(-1, "in"), game(20)], NOW) is None
    assert B.next_refresh([game(5 / 60)], NOW) == 9                                    # prices again 7 minutes after the scheduled time
    assert B.next_refresh([game(-8 / 60), game(0.5)], NOW) == 12 and B.next_refresh([game(-8 / 60)], NOW) is None


def test_no_price_from_a_running_game(refresh, world, monkeypatch):
    games, *_ = world
    r, _, folders = refresh()
    tip = min(g["tip"] for g in r["games"] if g["state"] == "pre")
    now = datetime.fromisoformat(tip.replace("Z", "+00:00")) + timedelta(minutes=7)
    fixtures = schedule_of(games, now)
    mine = [f for f in fixtures if f["tip"] == tip]
    for f in mine:
        f["state"] = "pre"
    begun = [f | dict(state="in") if f["gid"] == mine[0]["gid"] else f for f in fixtures]
    from nbaedge import build
    real, calls = build.load_history, []
    monkeypatch.setattr(build, "load_history", lambda *a: (real(*a), calls.append(1), monkeypatch.setattr(espn, "schedule", lambda *b: begun))[0])
    later, *_ = refresh(now=now, fixtures=fixtures)
    j = read_json(folders["data"] / "journal.json")["games"]
    assert calls and j[str(mine[0]["gid"])]["at"] == iso(NOW) and j[str(mine[1]["gid"])]["at"] == iso(now)
    assert not [p for p in later["picks"] if p["tip"] == tip]


def test_event_of_the_right_day():
    game = dict(home="ORL", away="MIL", date_et="2026-12-28", tip="2026-12-29T00:00:00Z")
    first = dict(home="ORL", away="MIL", date_et="2026-12-26", starts="2026-12-27T00:00:00Z")
    second = dict(home="ORL", away="MIL", date_et="2026-12-28", starts="2026-12-29T00:00:00Z")
    assert B.find_event([first, second], game) is second and B.find_event([first], game) is None
    assert B.find_event([second | dict(date_et="2026-12-29")], game)["starts"] == second["starts"]
    assert B.find_event([second | dict(home="MIL", away="BOS")], game) is None


def test_refresh_when_sources_are_down(refresh):
    r, *_ = refresh(espn=True, polymarket=True)
    assert [g for g in r["games"] if g["state"] == "pre" and g["p"] is not None] and not r["picks"]
    assert sum(not s["ok"] for s in r["sources"]) >= 3


def test_refresh_without_games(refresh, world):
    games, *_ = world
    r, *_ = refresh(now=NOW + timedelta(days=30))
    assert r["games"] == [] and r["picks"] == [] and len(r["ratings"]) == 30


def test_injured_player_changes_the_forecast(refresh, world):
    games, players, _ = world
    base, *_ = refresh()
    g = next(x for x in base["games"] if x["state"] == "pre")
    stars = [p["pid"] for p in B.recent_roster(players, g["home"])][:3]
    out = {p: dict(name="", team=g["home"], status="Out", listed="Out", why="Knee", returns="2027-02-01", updated="2026-12-20T15:00Z", note="") for p in stars}
    changed, site, _ = refresh(injuries=out)
    d = json.loads((site / "data" / f"game-{g['gid']}.json").read_text())
    assert {p["pid"] for p in d["teams"]["home"]["out"]} >= set(stars) and not {p["pid"] for p in d["teams"]["home"]["players"]} & set(stars)
    assert next(x for x in changed["games"] if x["gid"] == g["gid"])["margin"] != g["margin"]


def test_results_are_graded_and_fresh_box_scores_added(refresh, world):
    games, players, stints = world
    r, _, folders = refresh()
    first = min(g["tip"] for g in r["games"] if g["state"] == "pre")
    now = datetime.fromisoformat(first.replace("Z", "+00:00")) + timedelta(hours=5)
    played = [g for g in r["games"] if g["tip"] == first]
    fixtures = schedule_of(games, now)
    for f in fixtures:
        if f["gid"] in {g["gid"] for g in played}:
            f.update(state="post", final=True, hs=111, as_=101)

    def boxes(gids):
        rows = []
        for f in fixtures:
            if f["gid"] in gids:
                for team in (f["home"], f["away"]):
                    for i, p in enumerate(B.recent_roster(players, team)):
                        rows.append(dict(gid=f["gid"], pid=p["pid"], name=p["name"], team=team, position=p["position"], starter=i < 5, dnp=i == 11, reason="COACH'S DECISION" if i == 11 else None,
                                         **dict.fromkeys(STATS, 1.0), min=None if i == 11 else 20.0) | dict(pts=12.0))
        return pd.DataFrame(rows)
    later, site, _ = refresh(now=now, fixtures=fixtures, box_scores=boxes)
    j = read_json(folders["data"] / "journal.json")
    done = [e for e in j["games"].values() if e["status"] == "final"]
    assert len(done) == len(played) and all(e["hs"] == 111 for e in done)
    assert later["record"]["games"] == len(played) and later["record"]["picks"]["all"]["bets"] == sum(p["status"] in ("won", "lost") for p in j["picks"]) > 0
    assert list((folders["data"] / "lines").glob("*.csv"))
    ended = next(g for g in later["games"] if g["gid"] == played[0]["gid"])
    assert ended["state"] == "post" and ended["hs"] == 111 and ended["p"] == played[0]["p"] and ended["detail"]       # the forecast from before the game stays
    assert (site / "data" / f"game-{played[0]['gid']}.json").exists()
    again, *_ = refresh(now=now, fixtures=fixtures, box_scores=boxes)
    assert again["record"] == later["record"]                                        # nothing is counted twice
