"""New picks on Discord: what is sent, when, and that nothing is sent twice."""
import io
import json
import zipfile
from pathlib import Path

import pytest
import requests

from nbaedge import discord
from nbaedge.common import parse_time

URL = "https://discord.com/api/webhooks/123/secret-part"
NOW = parse_time("2026-12-30T12:00:00Z")

PICK = dict(gid=1, market="m", kind="prop", stat="pts", pid=5, player="Devin Booker", team=None, line=29.5, side="no", price=0.5, cost=0.5125, odds=1.951, fair=0.5436, model=0.6017, edge=0.0311, ev=0.0607, mid=0.495,
            units=1.6, url="https://polymarket.com/event/nba-gsw-phx-2026-12-30", home="PHX", away="GSW", tip="2026-12-31T02:00:00Z", at="2026-12-30T12:00:00Z", status="pending")
LOST = dict(status="lost", profit=-1.0, profit_units=-1.6, actual=32.0, score="107-110", tip="2026-12-30T02:00:00Z")


class Answer:
    def __init__(self, code=200, body=None):
        self.status_code, self.body = code, body or {}

    def json(self):
        return self.body


class Channel:
    def __init__(self, *answers):
        self.answers, self.got = list(answers), []

    def __call__(self, url, params, files, timeout):
        a = self.answers.pop(0) if self.answers else Answer()
        if isinstance(a, Exception):
            raise a
        if a.status_code < 300:
            self.got.append((json.loads(files["payload_json"][1]), set(files)))
        return a


def pick(**more):
    return dict(PICK) | more


def book(*picks):
    return dict(version=1, at="2026-12-30T12:00:00Z", picks=list(picks))


def tell(j, channel, **kw):
    return discord.announce(j, URL, NOW, channel, lambda s: None, **kw)


OLD = dict(at="2026-12-29T10:00:00Z")


def test_first_time_old_picks_are_not_announced():
    c, j = Channel(), book(pick(**OLD), pick())
    assert tell(j, c) == 1
    assert len(c.got) == 2 and "powiadomienia działają" in c.got[0][0]["content"] and not c.got[0][0]["embeds"]
    assert "Nowy typ" in c.got[1][0]["content"] and len(c.got[1][0]["embeds"]) == 1
    assert all(x["told"] for x in j["picks"])
    assert tell(j, c) == 0 and len(c.got) == 2


def test_new_pick_comes_with_the_link_to_all():
    c, j = Channel(), book(pick(told="x", **OLD), pick())
    assert tell(j, c) == 1
    body, files = c.got[0]
    assert files == {"payload_json"} and discord.SHEET in body["content"] and body["allowed_mentions"] == {"parse": []}


def test_workbook_and_its_address():
    sheet = zipfile.ZipFile(io.BytesIO(discord.workbook([pick(), pick(**LOST)], NOW))).read("xl/worksheets/sheet1.xml").decode()
    assert sheet.count("<row ") == 4                            # summary, names of the columns, two picks
    page = (Path(discord.__file__).parent.parent / "web" / "app.js").read_text(encoding="utf-8")
    assert discord.SITE + discord.FILE in page                  # the button on the page opens the same file
    assert discord.workbook([], NOW)


def test_many_picks_are_split():
    c, j = Channel(), book(pick(told="x", **OLD), *[pick() for _ in range(12)])
    assert tell(j, c) == 12
    assert [len(b["embeds"]) for b, _ in c.got] == [10, 2] and [discord.SHEET in b["content"] for b, _ in c.got] == [False, True]


def test_started_or_graded_match_is_not_announced():
    c, j = Channel(), book(pick(told="x", **OLD), pick(tip="2026-12-30T11:00:00Z"), pick(**LOST))
    assert tell(j, c) == 0 and not c.got and all(x["told"] for x in j["picks"])


def test_failure_is_tried_again_and_the_address_stays_secret():
    j = book(pick(told="x", **OLD), pick())
    with pytest.raises(discord.DiscordError) as e:
        tell(j, Channel(*[requests.ConnectionError(URL)] * 4))
    assert "secret-part" not in str(e.value) and "told" not in j["picks"][1]
    with pytest.raises(discord.DiscordError):
        tell(j, Channel(Answer(404)))
    c = Channel(Answer(429, {"retry_after": 1}), Answer(500))
    assert tell(j, c) == 1 and len(c.got) == 1


def test_names_cannot_format_or_mention():
    assert discord.plain("@everyone [x](http://a) *b*") == r"\@everyone \[x\]\(http://a\) \*b\*"


@pytest.mark.parametrize("url, ok", [(URL, True), ("https://discordapp.com/api/v10/webhooks/1/a-b_c", True), ("https://example.com/api/webhooks/1/a", False), ("https://discord.gg/abc", False)])
def test_address(url, ok):
    assert bool(discord.WEBHOOK.fullmatch(url)) == ok


def test_without_the_secret_nothing_happens(monkeypatch, tmp_path):
    monkeypatch.delenv("DISCORD_WEBHOOK", raising=False)
    monkeypatch.setattr("sys.argv", ["discord", "--data", str(tmp_path)])
    assert discord.main() == 0 and not list(tmp_path.iterdir())


def test_told_is_saved_for_the_next_refresh(monkeypatch, tmp_path):
    data, kept = tmp_path / "data", tmp_path / "kept"
    discord.write_json(data / "journal.json", book(pick(told="x", **OLD), pick()))
    c = Channel()
    monkeypatch.setenv("DISCORD_WEBHOOK", URL + "\n")
    monkeypatch.setattr("sys.argv", ["discord", "--data", str(data), "--kept", str(kept)])
    monkeypatch.setattr(discord, "utcnow", lambda: NOW)
    monkeypatch.setattr(discord.announce, "__defaults__", (c, lambda s: None, lambda: None))
    assert discord.main() == 0 and len(c.got) == 1
    assert all(x["told"] for p in (data, kept) for x in discord.journal.load(p / "journal.json")["picks"])


@pytest.mark.parametrize("more, words", [
    ({}, "Devin Booker poniżej 29.5 pkt"), (dict(kind="ml", side="yes"), "Suns wygra"), (dict(kind="ml"), "Warriors wygra"),
    (dict(kind="spread", side="yes", line=7.5), "Suns −7.5"), (dict(kind="spread", line=7.5), "Warriors +7.5"), (dict(kind="total", side="yes", line=230.5), "Suma punktów powyżej 230.5"),
    (dict(kind="team_total", team="PHX", line=110.5), "Suns poniżej 110.5 pkt")])
def test_words(more, words):
    assert discord.bet(pick(**more)) == words
    assert discord.embed(pick(**more))["fields"]


def test_statistics_have_words():
    from nbaedge.forecast import STATS
    assert set(STATS) <= set(discord.STAT)


def test_balance():
    b = discord.balance([pick(status="won", profit=0.951, profit_units=1.5216), pick(**LOST), pick()])
    assert b["Propsy"]["n"] == 2 and b["Mecze"]["n"] == 0 and b["Wszystkie"]["kelly"] == pytest.approx(-0.0784)


def test_roi_above_the_table():
    assert discord.summary([])[0].endswith("brak rozliczonych typów")
    lines = discord.summary([pick(status="won", profit=0.951, profit_units=1.9, units=2.0), pick(**LOST), pick()])
    assert lines[0] == "ROI: −2,5% (1 j.), +8,4% (¼ Kelly)" and lines[-1] == "Trafione 1 z 2, czekają na wynik: 1"
