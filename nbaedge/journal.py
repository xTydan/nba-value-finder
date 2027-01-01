"""The record: every forecast is stored before the game, frozen at the start and graded afterwards.

data/journal.json    games (last forecast and market price before the start) and picks (as they first appeared)
data/lines/*.csv     one line per player and statistic with a trustworthy price, to check and later re-fit the blend

A pick counts from the moment it first appears, at the price of that moment, whatever happens later. That is what somebody
following the list would have got. The closing line value compares it with the last price of the same offer before the start:
above zero, the market has moved towards the pick.

A pick on a player who did not take the court is given back, as most bookmakers do. Polymarket settles both sides at the last
fair market price, which nobody publishes; it is close to a refund, a little more or less.
"""
from __future__ import annotations

import csv
import math
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .common import clean, iso, parse_time, read_json, write_json
from .live import GameForecast
from .market import KELLY, STAKE, UNIT, blend, cost

LINE_COLUMNS = ["date", "gid", "pid", "stat", "line", "model", "mid", "bid", "ask", "plays", "actual", "hit", "ref"]
VOID_AFTER = timedelta(days=3)
LATE_START = timedelta(minutes=20)      # so long after the scheduled time a game that has not begun still counts as coming
COMMIT_EVERY = timedelta(hours=11, minutes=30)


def load(path: Path) -> dict[str, Any]:
    j = read_json(path, {}) or {}
    return dict(version=1, at=j.get("at"), games=j.get("games") or {}, picks=j.get("picks") or [])


def save(j: dict[str, Any], path: Path, now: datetime) -> None:
    j["at"] = iso(now)
    write_json(path, j, indent=None)


def copy(source: Path, target: Path) -> None:
    """The journal and its lines belong together, so they are always copied as one."""
    shutil.rmtree(target / "lines", ignore_errors=True)
    if (source / "lines").exists():
        shutil.copytree(source / "lines", target / "lines")
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / "journal.json", target / "journal.json")


def take_newer(kept: Path, data: Path, now: datetime) -> bool:
    """The record goes into the repository twice a day and is kept in the cache in between. Bring the newer copy into `data`
    and tell whether it is time to commit again."""
    committed, cached = (load(p / "journal.json")["at"] for p in (data, kept))
    if cached and (not committed or cached > committed):
        copy(kept, data)
    return not committed or now - parse_time(committed) >= COMMIT_EVERY


# ---------------------------------------------------------------- before the start
def record(j: dict[str, Any], g: GameForecast, markets: list[dict[str, Any]], picks: list[dict[str, Any]], now: datetime, weight: float) -> None:
    """Store the present forecast of a game that has not started, and picks seen for the first time. The caller passes only
    games that have not begun; the ball goes up about 10 minutes after the scheduled time, so prices are followed until then."""
    game = g.game
    if parse_time(game["tip"]) + LATE_START <= now:
        return
    late = parse_time(game["tip"]) <= now                        # only the closing price is still of interest
    ml = next((m for m in markets if m["kind"] == "ml"), None)
    mid = ml["mid"] if ml and ml["ok"] else None
    old = j["games"].get(str(game["gid"])) or {}
    # what a bet on either team costs, fee included; kept from the last refresh that had a price
    home = cost(ml["ask"], ml["fee"]) if mid is not None and ml["book"] in ("both", "yes") else None
    away = cost(1 - ml["bid"], ml["fee"]) if mid is not None and ml["book"] in ("both", "no") else None
    p = g.home_wins()
    lines = []
    by: dict[tuple[int, str], dict[str, Any]] = {}
    for m in markets:
        if m["kind"] == "prop" and m["ok"] and m["model"] is not None:
            k = (m["pid"], m["stat"])
            if k not in by or abs(m["mid"] - 0.5) < abs(by[k]["mid"] - 0.5):
                by[k] = m
    for (pid, stat), m in sorted(by.items()):
        lines.append([pid, stat, m["line"], m["model"], m["mid"], m["bid"], m["ask"], clean(g.players[pid].plays, 3), m.get("ref")])
    j["games"][str(game["gid"])] = dict(
        tip=game["tip"], date=game["date_et"], home=game["home"], away=game["away"], p=clean(p), margin=clean(g.margin, 2), total=clean(g.total, 1),
        mid=mid if mid is not None else old.get("mid"), fair=clean(blend(p, mid, weight)) if mid is not None else old.get("fair"),
        cost_home=clean(home) if mid is not None else old.get("cost_home"), cost_away=clean(away) if mid is not None else old.get("cost_away"),
        at=iso(now), status="pending", lines=lines or old.get("lines") or [])
    prices = {m["id"]: m for m in markets}
    seen = {}
    for x in j["picks"]:
        if x["gid"] == game["gid"] and x["status"] == "pending":
            seen[x["pid"] if x["kind"] == "prop" else "game"] = x
            m = prices.get(x["market"])
            if m and m["ok"] and m["book"] in ("both", x["side"]):
                x["close"] = clean(m["ask"] if x["side"] == "yes" else 1 - m["bid"])      # the same offer that was bought
                x["close_at"] = iso(now)
    current = {(x["market"], x["side"]) for x in picks}
    for x in seen.values():
        if not late:
            x["live"] = (x["market"], x["side"]) in current      # still a value pick at the present price
    for x in [] if late else picks:
        key = x["pid"] if x["kind"] == "prop" else "game"
        if key not in seen:
            keep = ("gid", "market", "kind", "stat", "pid", "player", "team", "line", "side", "price", "cost", "odds", "fair", "model", "edge", "ev", "mid", "ref", "units", "url")
            j["picks"].append({k: x.get(k) for k in keep} | dict(home=game["home"], away=game["away"], tip=game["tip"], date=game["date_et"], at=iso(now),
                                                                 status="pending", live=True, close=x["price"], close_at=iso(now)))


# ---------------------------------------------------------------- after the game
def yes_won(x: dict[str, Any], home: str, hs: int, as_: int, actual: float | None) -> bool | None:
    """Did "yes" win? actual: the player's statistic, None when he did not play (then "yes" loses)."""
    if x["kind"] == "ml":
        return hs > as_
    if x["kind"] == "spread":
        return hs - as_ > x["line"]
    if x["kind"] == "total":
        return hs + as_ > x["line"]
    if x["kind"] == "team_total":
        return (hs if x["team"] == home else as_) > x["line"]
    return actual is not None and actual > x["line"]


def grade(j: dict[str, Any], finals: dict[int, dict[str, Any]], boxes: dict[int, dict[int, dict[str, float]]], now: datetime, lines_dir: Path) -> int:
    """finals: finished games (hs, as_); boxes: statistics of the players who took part, per game. Returns games graded."""
    done = 0
    for gid, e in j["games"].items():
        if e["status"] != "pending" or parse_time(e["tip"]) > now:
            continue
        final, box = finals.get(int(gid)), boxes.get(int(gid))
        if final is None or not box:
            if now - parse_time(e["tip"]) > VOID_AFTER:
                e["status"], e["lines"] = "void", []
            continue
        hs, as_ = int(final["hs"]), int(final["as_"])
        y = 1 if hs > as_ else 0
        e.update(status="final", hs=hs, as_=as_, correct=(e["p"] >= 0.5) == bool(y), brier=clean((e["p"] - y) ** 2))
        rows = []
        for pid, stat, line, model, mid, bid, ask, plays, *ref in e.pop("lines", []):
            v = (box.get(pid) or {}).get(stat)
            rows.append([e["date"], gid, pid, stat, line, model, mid, bid, ask, plays, "" if v is None else int(v), "" if v is None else int(v > line), *(ref or [None])])
        _append(lines_dir / f"{e['date'][:7]}.csv", rows)
        done += 1
    for x in j["picks"]:
        if x["status"] != "pending" or parse_time(x["tip"]) > now:
            continue
        e = j["games"].get(str(x["gid"])) or {}
        if e.get("status") == "void":
            x.update(status="void", profit=0.0, profit_units=0.0)
        elif e.get("status") == "final":
            actual = ((boxes.get(x["gid"]) or {}).get(x["pid"]) or {}).get(x["stat"]) if x["kind"] == "prop" else None
            won = yes_won(x, e["home"], e["hs"], e["as_"], actual) == (x["side"] == "yes")
            gain = 1 / x["cost"] - 1
            x.update(status="won" if won else "lost", actual=actual if x["kind"] == "prop" else None, score=f"{e['as_']}-{e['hs']}",
                     profit=clean(gain if won else -1.0, 3), profit_units=clean(x["units"] * (gain if won else -1.0), 3),
                     clv=clean(x["close"] / x["price"] - 1) if x.get("close") and x["close_at"] > x["at"] else None)
            x.pop("live", None)
    give_back(j)
    return done


def give_back(j: dict[str, Any]) -> None:
    """Picks on players who did not take the court count as returned, also those graded before this rule."""
    for x in j["picks"]:
        if x["kind"] == "prop" and x["status"] in ("won", "lost") and x.get("actual") is None:
            x.update(dnp=True, status="void", profit=0.0, profit_units=0.0, clv=None)


def _append(path: Path, rows: list[list[Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    if not new:
        with path.open(encoding="utf-8", newline="") as fh:
            head, *old = list(csv.reader(fh)) or [[]]
        if head != LINE_COLUMNS:                                # written before a column was added
            with path.open("w", newline="", encoding="utf-8") as fh:
                csv.writer(fh, lineterminator="\n").writerows([LINE_COLUMNS] + [r + [""] * (len(LINE_COLUMNS) - len(r)) for r in old])
    with path.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        if new:
            w.writerow(LINE_COLUMNS)
        w.writerows(rows)


# ---------------------------------------------------------------- always on the model's favourite
HALF_SPREAD, FEE = 0.005, 0.05          # for games recorded before both costs were kept: a typical book of a game


def favourite(e: dict[str, Any]) -> dict[str, Any]:
    """What a bet on the team the model favours would have brought, whatever the price: 1 unit flat, and a quarter Kelly on the
    model's own chance (nothing when the price is worse than that chance). Empty when the game had no price."""
    home = e["p"] >= 0.5
    c, about = e.get("cost_home" if home else "cost_away"), False
    if c is None and "cost_home" not in e and e.get("mid") is not None:
        c, about = cost((e["mid"] if home else 1 - e["mid"]) + HALF_SPREAD, FEE), True
    if c is None or not 0 < c < 1:
        return {}
    p, gain = max(e["p"], 1 - e["p"]), 1 / c - 1 if e["correct"] else -1.0
    units = round(min(STAKE[1], max(0.0, KELLY * (p - c) / (1 - c) / UNIT)), 1)
    return dict(cost=clean(c), about=about, stake=units, flat=clean(gain, 3), kelly=clean(units * gain, 3))


# ---------------------------------------------------------------- summary
def _loss(p: float, y: int) -> float:
    p = min(0.999, max(0.001, p))
    return -math.log(p if y else 1 - p)


def _totals(bets: list[dict[str, Any]]) -> dict[str, Any]:
    staked = sum(b["units"] for b in bets)
    clv = [b["clv"] for b in bets if b.get("clv") is not None]
    return dict(bets=len(bets), won=sum(b["status"] == "won" for b in bets), profit=clean(sum(b["profit"] for b in bets), 2), roi=clean(sum(b["profit"] for b in bets) / len(bets)),
                units=clean(staked, 1), profit_units=clean(sum(b["profit_units"] for b in bets), 2), roi_units=clean(sum(b["profit_units"] for b in bets) / staked) if staked else None,
                expected=clean(sum(b["ev"] for b in bets) / len(bets)), clv=clean(sum(clv) / len(clv)) if clv else None, beat_close=clean(sum(c > 0 for c in clv) / len(clv)) if clv else None)


def summary(j: dict[str, Any], lines_dir: Path, weight: float = 0.45) -> dict[str, Any]:
    done = [e for e in j["games"].values() if e["status"] == "final"]
    out: dict[str, Any] = dict(pending=sum(e["status"] == "pending" for e in j["games"].values()), games=len(done))
    if done:
        ys = [int(e["hs"] > e["as_"]) for e in done]
        out.update(accuracy=clean(sum(e["correct"] for e in done) / len(done)), brier=clean(sum(e["brier"] for e in done) / len(done)), log_loss=clean(sum(_loss(e["p"], y) for e, y in zip(done, ys)) / len(done)))
        priced = [(e, y) for e, y in zip(done, ys) if e.get("mid") is not None]
        if priced:
            out["priced"] = dict(games=len(priced), model=clean(sum(_loss(e["p"], y) for e, y in priced) / len(priced)), market=clean(sum(_loss(e["mid"], y) for e, y in priced) / len(priced)),
                                 fair=clean(sum(_loss(e["fair"], y) for e, y in priced) / len(priced)))
    bets = [x for x in j["picks"] if x["status"] in ("won", "lost")]
    if bets:
        out["picks"] = dict(all=_totals(bets), props=_totals(p) if (p := [b for b in bets if b["kind"] == "prop"]) else None, games=_totals(p) if (p := [b for b in bets if b["kind"] != "prop"]) else None)
    n, s = 0, [0.0, 0.0, 0.0]
    for path in sorted(lines_dir.glob("*.csv")):
        with path.open(encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                if not r["actual"]:                             # he did not play, so the line was not decided
                    continue
                p, m, y = float(r["model"]), float(r.get("ref") or r["mid"]), int(r["hit"])
                n += 1
                for i, q in enumerate((p, m, blend(p, m, weight))):
                    s[i] += _loss(q, y)
    if n:
        out["lines"] = dict(lines=n, model=clean(s[0] / n), market=clean(s[1] / n), fair=clean(s[2] / n))
    return out
