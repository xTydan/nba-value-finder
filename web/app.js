/* NBAEDGE page. Data: data/index.json (games, picks, history, report), data/game-<id>.json (one game), data/props.json.
   Polymarket prices are renewed in the browser every minute; the chances of the model come only from the server run. */
(() => {
  'use strict';
  const $ = (s, el = document) => el.querySelector(s), view = $('#view');
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const CLOB = 'https://clob.polymarket.com/prices';
  const STAT = { pts: ['Punkty', 'PKT'], reb: ['Zbiórki', 'ZB'], ast: ['Asysty', 'AS'], fg3m: ['Trójki', '3PT'], stl: ['Przechwyty', 'PRZ'], blk: ['Bloki', 'BLK'], tov: ['Straty', 'STR'],
    pra: ['Punkty + zbiórki + asysty', 'PRA'], pr: ['Punkty + zbiórki', 'P+Z'], pa: ['Punkty + asysty', 'P+A'], ra: ['Zbiórki + asysty', 'Z+A'], bs: ['Bloki + przechwyty', 'B+P'] };
  const GEN = { pts: 'pkt', reb: 'zb.', ast: 'as.', fg3m: 'trójek', stl: 'przechw.', blk: 'bl.', tov: 'strat', pra: 'pkt+zb+as', pr: 'pkt+zb', pa: 'pkt+as', ra: 'zb+as', bs: 'bl+przechw.' };
  const STATUS = { Out: 'nie zagra', Doubtful: 'raczej nie zagra', Questionable: 'niepewny', 'Day-To-Day': 'niepewny', Waiting: 'opuścił ostatni mecz', Probable: 'raczej zagra', Available: 'zagra', Unconfirmed: 'może odpocząć' };
  let D = null, PROPS = null, live = { at: null, ok: null };
  const detail = new Map(), ui = { stat: 'pts', game: '', q: '', value: false, all: false, sort: 'ev', open: null, calc: {}, hist: 'value', period: 'week' };

  // ---------------------------------------------------------------- numbers and dates
  const pl = (v, d = 0) => Number(v).toLocaleString('pl-PL', { minimumFractionDigits: d, maximumFractionDigits: d });
  const pct = (p, d = 0) => p == null ? '–' : pl(p * 100, d) + '%';
  const signed = (v, d = 1) => (v > 0 ? '+' : v < 0 ? '−' : '') + pl(Math.abs(v), d);
  const spct = (p, d = 1) => signed(p * 100, d) + '%';
  const odds = v => v == null || !isFinite(v) ? '–' : v >= 20 ? v.toFixed(0) : v.toFixed(2);
  const line = v => (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v).toFixed(1);
  const T = c => D.teams[c] || { name: c, nick: c, city: '', color: '#888' };
  const time = t => new Date(t).toLocaleTimeString('pl-PL', { hour: '2-digit', minute: '2-digit' });
  const dmy = t => new Date(t).toLocaleDateString('pl-PL', { day: 'numeric', month: 'short' });
  const plural = (n, a, b, c) => n === 1 ? a : n % 10 >= 2 && n % 10 <= 4 && !(n % 100 >= 12 && n % 100 <= 14) ? b : c;
  const ago = t => { const m = Math.max(0, Math.round((Date.now() - new Date(t)) / 60000)); return m < 1 ? 'przed chwilą' : m < 60 ? m + ' min temu' : m < 2880 ? Math.round(m / 60) + ' godz. temu' : Math.round(m / 1440) + ' dni temu'; };
  const nightName = d => {
    const a = new Date(d + 'T12:00:00Z'), b = new Date(a.getTime() + 864e5), w = a.toLocaleDateString('pl-PL', { weekday: 'long', timeZone: 'UTC' });
    const f = (x, o) => x.toLocaleDateString('pl-PL', { ...o, timeZone: 'UTC' }), same = a.getUTCMonth() === b.getUTCMonth();
    return [w[0].toUpperCase() + w.slice(1) + ', ' + f(a, { day: 'numeric', month: 'long' }), 'noc z ' + (same ? a.getUTCDate() : f(a, { day: 'numeric', month: 'long' })) + ' na ' + f(b, { day: 'numeric', month: 'long' })];
  };

  // ---------------------------------------------------------------- prices and value (rules.js)
  const { cost } = Rules, judge = m => Rules.judge(m, D.rules), isValue = (m, plays) => !m.hold && m.thin == null && Rules.isValue(m, D.rules, plays), units = p => Rules.stake(p.fair, p.cost, D.rules) * (p.scale ?? 1);
  const PROP = ['pid', 'stat', 'line', 'bid', 'ask', 'model', 'fee', 'liquidity', 'token', 'ref', 'thin'];
  const propOf = row => judge({ kind: 'prop', w: D.blend.props, ...Object.fromEntries(PROP.map((k, i) => [k, row[i]])) });
  const yesOdds = m => m && m.ok && m.book !== 'no' ? 1 / cost(m.ask, m.fee) : null, noOdds = m => m && m.ok && m.book !== 'yes' ? 1 / cost(1 - m.bid, m.fee) : null;
  // how far a line is from even; a line without a price has to be clearly closer to win
  const off = m => Math.abs((m.ok ? m.mid : m.model ?? 0) - .5) + (m.ok ? 0 : .08);
  // the market's chance, with a mark when it is read from an offer on one side only
  // a bookmaker's line without his margin; where he has none, Polymarket's price, which on player lines says little
  const marketPct = (m, side = 'yes') => { const v = m.ref ?? (m.ok ? m.mid : null); return v == null ? '–' : (m.ref == null && m.book !== 'both' ? '~' : '') + pct(side === 'yes' ? v : 1 - v); };

  // what is bet on, in words. p: kind, line, side, home, away, team, stat, player
  // the same split for narrow tables: [subject, condition]
  /* team logos come from ESPN, like the schedule; when one does not load, the bar in the team's colour stays */
  const ESPN_LOGO = { GSW: 'gs', NOP: 'no', NYK: 'ny', SAS: 'sa', UTA: 'utah', WAS: 'wsh' };
  const logo = (c, size = 20) => `<span class="logo" style="--c:${T(c).color};--s:${size}px">${D.teams[c] ? `<img src="https://a.espncdn.com/combiner/i?img=/i/teamlogos/nba/500/${ESPN_LOGO[c] || c.toLowerCase()}.png&amp;w=${size > 40 ? 160 : 96}&amp;h=${size > 40 ? 160 : 96}" alt="" width="${size}" height="${size}">` : ''}</span>`;
  const duo = g => `${logo(g.away)}${esc(T(g.away).nick)} – ${logo(g.home)}${esc(T(g.home).nick)}`;
  function betParts(p) { const yes = p.side === 'yes', w = (yes ? 'powyżej ' : 'poniżej ') + (p.line ?? 0).toFixed(1); return p.kind === 'total' ? ['Suma punktów', w] : p.kind === 'team_total' ? ['Punkty: ' + T(p.team).nick, w] : [betName(p), '']; }
  function betName(p) {
    const yes = p.side === 'yes', n = c => T(c).nick;
    if (p.kind === 'ml') return n(yes ? p.home : p.away) + ' wygra';
    if (p.kind === 'spread') return n(yes ? p.home : p.away) + ' ' + line(yes ? -p.line : p.line);
    const w = (yes ? 'powyżej ' : 'poniżej ') + p.line.toFixed(1);
    if (p.kind === 'total') return 'Suma punktów ' + w;
    if (p.kind === 'team_total') return n(p.team) + ' ' + w + ' pkt';
    return (p.player || p.name) + ' ' + w + ' ' + GEN[p.stat];
  }

  // ---------------------------------------------------------------- explanations
  /* What the words on the page mean. Shown over a word with a dotted line (mouse, keyboard) or after a tap on it. */
  const TIPS = {
    // chances and prices
    model: 'Szansa według samego modelu, zanim spojrzy na kursy.',
    modelOver: 'Szansa według samego modelu, że zawodnik przekroczy linię. Uwzględnia też ryzyko, że nie zagra.',
    market: 'Szansa według linii DraftKings bez marży, przeliczona na tę linię. Znak ~ oznacza, że DraftKings jej nie ma i widać tylko cenę z Polymarket, która na propsach niewiele mówi.',
    fair: 'Uczciwa szansa: model i rynek połączone w jedną liczbę. W testach myliła się mniej niż sam model i sam rynek.',
    odds: 'Kurs z Polymarket po doliczeniu opłaty. Zielony oznacza value. Kreska: nie ma ceny, po której da się kupić.',
    over: 'Kurs na wynik powyżej linii, z opłatą Polymarket. Zielony oznacza value.',
    under: 'Kurs na wynik poniżej linii, z opłatą. Kreska: nikt nie sprzedaje tej strony, na propsach to częste.',
    ev: 'Średni zysk na 1 zł stawki, gdyby uczciwa szansa była dokładna. Zielony: value. Pojedynczy zakład i tak często przegrywa.',
    avg: 'Ile średnio prognozuje model na ten mecz, jeśli zawodnik zagra. To nie jest średnia z sezonu.',
    player: 'Zawodnik, jego drużyna, statystyka i linia z Polymarket.', line: 'Statystyka i linia z Polymarket.',
    bet: 'Na co jest zakład. Każda linia ma dwa wiersze, po jednym na stronę.',
    price: 'Kurs, jaki naprawdę dostajesz: najlepsza cena sprzedaży plus opłata Polymarket.',
    stake: "Ile jednostek postawić według ¼ Kelly'ego. Jednostka (j.) to 1% budżetu.",
    limit: 'Najwyższa cena na Polymarket (przed opłatą), przy której typ nadal ma wymaganą przewagę. Powyżej niej przestaje być value.',
    onlyValue: 'Zostawia tylko linie, których kurs daje value: co najmniej 5% zysku i 2 punkty procentowe przewagi nad ceną.',
    allLines: 'Pokazuje wszystkie linie zawodnika, a nie tylko tę z szansą najbliższą 50%.',
    sort: 'Najlepsza cena: value na górze, potem największa przewaga nad kursem. Najpewniejsze: szansa modelu najdalej od 50%. Najwyższa średnia: według prognozy statystyki.',
    // a game
    points: 'Ile punktów średnio prognozuje model. To środek możliwych wyników, a nie dokładny wynik.',
    score: 'Punkty zdobyte w meczu.', win: 'Szansa na wygraną według samego modelu, bez kursów.',
    winOdds: 'Kurs Polymarket na wygraną, z opłatą. Zielony oznacza value.',
    margin: 'O ile punktów średnio wygra faworyt według modelu.', total: 'Ile punktów średnio zdobędą obie drużyny razem.',
    pace: 'Ile akcji powinna rozegrać każda z drużyn. Więcej akcji to więcej punktów i statystyk.',
    rating: 'O ile punktów na 100 akcji drużyna jest lepsza od przeciętnej. Suma ataku i obrony.',
    offence: 'O ile więcej punktów na 100 akcji zdobywa niż przeciętna drużyna.', defence: 'O ile mniej punktów na 100 akcji traci niż przeciętna drużyna. Plus oznacza dobrą obronę.',
    rest: 'Mniej odpoczynku zwykle oznacza słabszą grę. Model to uwzględnia.', wins: 'Ile z ostatnich 10 meczów drużyna wygrała.',
    b2b: 'Drużyna grała też dzień wcześniej. Prognoza to uwzględnia.',
    doubts: 'Zawodnicy, których występ nie jest pewny. Model liczy mecz z nimi i bez nich.',
    gamePicks: 'Tyle zakładów z tego meczu jest teraz na liście typów.', live: 'Mecz trwa. Prognoza jest sprzed meczu i już się nie zmienia.',
    hit: 'Model wskazał zwycięzcę.', miss: 'Model wskazał drugą drużynę.',
    calc: 'Wpisz linię, a model poda szansę obu stron. Możesz tak sprawdzić kurs od dowolnego bukmachera.',
    fairOdds: 'Kurs, przy którym zakład wychodzi na zero według samego modelu. Wyższy kurs u bukmachera to przewaga po Twojej stronie.',
    min: 'Przewidywane minuty, jeśli zawodnik zagra.', plays: 'Szansa, że zawodnik zagra. Wynika ze statusu w raporcie i czasu do meczu.',
    // history
    settled: 'Typy z meczów, które już się skończyły.', waiting: 'Typy zapisane, ale mecz jeszcze się nie skończył.',
    flat: 'Zysk, gdyby na każdy typ stawiać tyle samo: 1 jednostkę.', kelly: "Zysk przy stawkach ¼ Kelly'ego: więcej na typy z większą przewagą.",
    staked: 'Suma wszystkich stawek w jednostkach.', profit: 'Wygrane minus przegrane, w jednostkach (j.). Jednostka to 1% budżetu.',
    roi: 'Zysk podzielony przez postawione jednostki. +5% znaczy 5 gr zysku na każdą postawioną złotówkę.', drop: 'Największa strata od najwyższego punktu. Pokazuje, jaką złą serię trzeba było przetrzymać.',
    range: 'Przy tej liczbie typów prawdziwy zwrot najpewniej (95%) leży w tym zakresie. Dopóki obejmuje zero, wynik może być szczęściem lub pechem.',
    clv: 'O ile zmieniła się cena od chwili typu do startu meczu. Plus oznacza, że rynek przesunął się w stronę typu.',
    pick: 'Zakład, mecz i wynik statystyki lub meczu.', pickOdds: 'Kurs z opłatą z chwili, gdy typ pojawił się pierwszy raz.', result: 'Trafiony, nietrafiony albo zwrot, gdy mecz się nie odbył lub zawodnik nie zagrał.',
    won: 'Ile typów weszło z ilu rozliczonych.', forecast: 'Drużyna wskazana przez model i jej szansa.', winner: 'Czy drużyna wskazana przez model wygrała.', final: 'Wynik końcowy: goście, potem gospodarze.', count: 'Ile prognoz porównano.',
    favFlat: 'Wynik zakładu 1 j. na drużynę wskazaną przez model, po ostatnim kursie przed startem.', favKelly: "Wynik przy stawce ¼ Kelly'ego liczonej z szansy modelu. 0 j.: bez zakładu, bo kurs był gorszy niż ta szansa.",
    // the model
    accuracy: 'Jak często wygrywała drużyna wskazana jako faworyt.', record: 'Wygrane i przegrane w tym sezonie.',
    logloss: 'Błąd podanych szans, mniej znaczy lepiej. Mocno karze pewność, która się nie sprawdziła. Rzut monetą daje 0,693.', brier: 'Średni kwadrat błędu szansy, mniej znaczy lepiej. Rzut monetą daje 0,25.',
    rmse: 'Typowy błąd prognozy modelu, w jednostkach statystyki. Mniej znaczy lepiej.', last10: 'Ten sam błąd, gdyby prognozą była zwykła średnia z ostatnich 10 meczów.', better: 'O ile mniejszy jest błąd modelu niż błąd średniej z 10 meczów.',
    calibration: 'O ile szanse podawane przez model różniły się od tego, jak często się sprawdzały. Im bliżej zera, tym lepiej.', sample: 'Ile występów zawodników sprawdzono w teście.',
    teamPace: 'Ile akcji na mecz zwykle rozgrywa drużyna.', today: 'Siła ze składem przewidzianym na najbliższy mecz. Kreska: brak meczu w najbliższych dniach.',
    upcoming: 'Mecze, na które model ma już prognozę.', value: 'Zakłady, w których kurs jest wyraźnie lepszy niż uczciwa szansa.', picksRoi: 'Zwrot z rozliczonych typów przy stałej stawce 1 jednostki.',
    fresh: 'Ostatnie przeliczenie modelu na serwerze. Od popołudnia do ostatniego meczu odbywa się co ok. 15–30 minut. Same kursy strona pobiera co minutę.',
  };
  const tipOf = t => ` data-tip="${esc(TIPS[t] || t)}"`;
  // a word with an explanation; inside a link it must not take the keyboard focus
  const q = (label, t, focus = true) => `<span class="q"${focus ? ' tabindex="0"' : ''}${tipOf(t)}>${label}</span>`;
  const th = (label, t = '', cls = '') => `<th${cls ? ` class="${cls}"` : ''}${t ? tipOf(t) : ''}>${t ? `<span class="q" tabindex="0">${label}</span>` : label}</th>`;
  const cents = v => pl(v * 100, 1) + '¢', sideName = (m, side) => m.kind === 'prop' || m.kind === 'total' || m.kind === 'team_total' ? (side === 'yes' ? '„powyżej”' : '„poniżej”') : 'tę stronę';
  const NOPRICE = 'Nie ma teraz ceny, której można ufać: oferta jest za mała albo za daleka od rozsądnej.';
  function oddsTip(m, side) {
    if (!m || !m.ok) return NOPRICE;
    const o = side === 'yes' ? yesOdds(m) : noOdds(m), price = side === 'yes' ? m.ask : 1 - m.bid;
    return o == null ? 'Nikt teraz nie sprzedaje tej strony po rozsądnej cenie.' : `Kupujesz ${sideName(m, side)} po ${cents(price)}, z opłatą ${cents(1 / o)}. Udział wypłaca 100¢ po wygranej, stąd kurs ${odds(o)}.`;
  }
  const marketTip = (m, side = 'yes') => m.ref != null ? `DraftKings bez marży: ${pct(side === 'yes' ? m.ref : 1 - m.ref, 1)}.${m.ok ? ` Polymarket: ${m.book === 'both' ? '' : 'ok. '}${pct(side === 'yes' ? m.mid : 1 - m.mid)}.` : ''}` : !m.ok ? NOPRICE : m.book === 'both' ? `Środek między ofertą kupna ${cents(side === 'yes' ? m.bid : 1 - m.ask)} a sprzedaży ${cents(side === 'yes' ? m.ask : 1 - m.bid)}.` : 'Ofertę ma tylko jedna strona. Szansa to jej cena bez typowego narzutu sprzedawcy, dlatego jest przybliżona (~).';
  /* where the number in "Zysk" comes from and why it is or is not value */
  function evTip(m, side, plays = 1) {
    const o = side === 'yes' ? yesOdds(m) : noOdds(m); if (!m.ok || o == null || m.fair == null) return oddsTip(m, side);
    const f = v => side === 'yes' ? v : 1 - v, fair = f(m.fair), edge = fair - 1 / o, r = D.rules, pp = v => pl(Math.abs(v) * 100, 1) + ' pkt proc.';
    const why = isValue(m, plays) && m.best.side === side ? `Zapas nad ceną to ${pp(edge)}, więc to value.` : edge <= 0 ? 'Cena jest wyższa niż szansa, więc się nie opłaca.' : edge < r.min_edge ? `Zapas nad ceną to tylko ${pp(edge)}, a value zaczyna się od ${pl(r.min_edge * 100)}.` : fair * o - 1 < r.min_ev ? `Zysk to tylko ${spct(fair * o - 1)}, a typ zaczyna się od ${spct(r.min_ev, 0)}.` : m.ref == null ? 'DraftKings nie ma takiej linii, więc nie ma jak tego potwierdzić i to nie jest value.' : f(m.ref) < 1 / o ? 'Według samych linii DraftKings ta cena się nie opłaca, więc to nie jest value.'
      : o > r.max_odds || o < r.min_odds ? `Kurs jest poza zakresem ${odds(r.min_odds)}–${odds(r.max_odds)}, w którym szukam value.` : m.kind === 'prop' && plays < r.plays ? `Szansa na grę to tylko ${pct(plays)}, więc to nie jest value.` : m.thin != null ? `Zapas wystarcza, ale po tej cenie da się kupić najwyżej za $${pl(m.thin, m.thin < 10 ? 2 : 0)}, więc to nie jest value.` : m.hold ? 'Value poczeka na raport NBA o kontuzjach.' : '';
    return `${m.kind === 'prop' ? (side === 'yes' ? 'Powyżej: m' : 'Poniżej: m') : 'M'}odel ${pct(f(m.model))} i rynek ${marketPct(m, side)} dają razem ${pct(fair, 1)}. Cena z opłatą to ${cents(1 / o)}. ${why}`;
  }

  // ---------------------------------------------------------------- small pieces
  /* mark: true or 'val' = value (green), 'best' = the side the profit is about (blue) */
  const chip = (v, mark, title = '') => v == null ? `<span class="odds none"${title ? tipOf(title) : ''}>–</span>` : `<span class="odds${mark ? ' ' + (mark === 'best' ? 'best' : 'val') : ''}"${title ? tipOf(title) : ''}>${odds(v)}</span>`;
  const head = (eyebrow, title, lead = '', right = '') => `<div class="top"><div><p class="eyebrow">${eyebrow}</p><h1>${title}<em>.</em></h1>${lead ? `<p class="lead">${lead}</p>` : ''}</div>${right}</div>`;
  const stat = (label, value, small, t = '') => `<div class="stat"><span>${t ? q(label, t) : label}</span><strong>${value}</strong><small>${small}</small></div>`;
  const empty = (a, b) => `<div class="card empty"><strong>${a}</strong>${b}</div>`;
  const teamH = (c, extra = '') => `<div class="team-h" style="--c:${T(c).color}">${logo(c, 28)}<h3>${esc(T(c).name)}</h3>${extra}</div>`;

  function gameCard(g) {
    const fav = g.p >= .5 ? 'home' : 'away', v = g.ml && isValue(g.ml) ? g.ml.best.side : null, over = g.state === 'post', started = g.state !== 'pre';
    const row = side => {
      const c = g[side], home = side === 'home', p = home ? g.p : 1 - g.p, o = home ? yesOdds(g.ml) : noOdds(g.ml), val = v === (home ? 'yes' : 'no');
      const pts = started ? `<span class="pt score num">${(home ? g.hs : g.as_) ?? ''}</span>` : `<span class="pt num">${g.home_pts == null ? '' : Math.round(home ? g.home_pts : g.away_pts)}</span>`;
      return `<div class="side${fav === side ? ' fav' : ''}" style="--c:${T(c).color}">${logo(c, 32)}<span class="tn">${esc(T(c).nick)}</span>${pts}<span class="wp num">${g.p == null ? '' : pct(p)}</span><span class="od">${started ? '' : chip(o, val, oddsTip(g.ml, home ? 'yes' : 'no'))}</span></div>`;
    };
    const sp = g.margin == null ? '' : Math.abs(g.margin) < .5 ? 'wyrównany mecz' : `${esc(T(fav === 'home' ? g.home : g.away).nick)} ${line(-Math.abs(g.margin))}`;
    const right = [over && g.p != null ? (g.hs > g.as_) === (g.p >= .5) ? `<span class="tag won"${tipOf('hit')}>trafiony</span>` : `<span class="tag lost"${tipOf('miss')}>nietrafiony</span>` : '', g.state === 'in' ? `<span class="tag live"${tipOf('live')}>trwa${g.clock ? ' · ' + esc(g.clock) : ''}</span>` : '',
      g.picks ? `<span class="tag val"${tipOf('gamePicks')}>${g.picks} ${plural(g.picks, 'typ', 'typy', 'typów')}</span>` : '', !started && g.doubts ? `<span class="tag doubt"${tipOf('doubts')}>${g.doubts} ${plural(g.doubts, 'niepewny', 'niepewnych', 'niepewnych')}</span>` : ''].join('');
    const body = `<div class="gtop"><b class="num">${time(g.tip)}</b>${over ? '<span>koniec</span>' : ''}<span class="right">${right}</span></div>
      <div class="ghead"><span></span><span></span><span>${started ? q('Wynik', 'score', false) : q('Punkty', 'points', false)}</span><span>${g.p == null ? '' : q('Szansa', 'win', false)}</span><span>${started ? '' : q('Kurs', 'winOdds', false)}</span></div>${row('away')}${row('home')}
      ${g.p == null ? '<p class="gfoot">Ten mecz zaczął się przed pierwszą prognozą.</p>' : `<div class="split"><i style="width:${(1 - g.p) * 100}%;--c:${T(g.away).color}"></i><i style="flex:1;--c:${T(g.home).color}"></i></div><p class="gfoot">Prognoza: ${sp}, suma ${pl(g.total, 1)}</p>`}`;
    return g.detail ? `<a class="game" href="#/mecz/${g.gid}">${body}</a>` : `<div class="game">${body}</div>`;
  }

  // ---------------------------------------------------------------- games
  function pageGames() {
    const next = D.games.filter(g => g.state === 'pre'), active = D.games.filter(g => g.state !== 'post'), over = D.games.filter(g => g.state === 'post' && g.p != null), days = [...new Set(active.map(g => g.date))], r = D.report?.games?.recent, rec = D.record?.picks?.all;
    const value = livePicks().length;
    let h = head('Model kontra Polymarket', 'Mecze NBA', 'Szanse liczone ze składów, które mają zagrać dziś, a nie z samych wyników drużyn.');
    h += `<div class="stats">${stat('Prognozy', next.length, plural(next.length, 'nadchodzący mecz', 'nadchodzące mecze', 'nadchodzących meczów'), 'upcoming')}${stat('Typy z value', value, value ? 'przy obecnych kursach' : 'teraz żadnego', 'value')}
      ${r ? stat('Trafieni zwycięzcy', pct(r.model.accuracy, 1), `test na ${pl(r.model.games)} meczach od 2024 r.`, 'accuracy') : stat('Mecze w bazie', pl(D.games_known), 'od 2016 r.')}
      ${rec ? stat('Wynik typów', spct(rec.roi), `${rec.bets} ${plural(rec.bets, 'typ', 'typy', 'typów')}, stawka 1 j.`, 'picksRoi') : stat('Wynik typów', '–', 'pierwsze rozliczenia po meczach', 'picksRoi')}</div>`;
    if (!active.length) h += '<div style="margin-top:16px">' + empty('Brak meczów w najbliższych dniach', 'Prognozy pojawią się, gdy ESPN poda kolejne spotkania.') + '</div>';
    for (const d of days) { const [a, b] = nightName(d); h += `<div class="day"><h2>${a}</h2><span>${b}</span></div><div class="games">${active.filter(g => g.date === d).map(gameCard).join('')}</div>`; }
    if (over.length) h += `<div class="day"><h2>Zakończone</h2><span>prognoza sprzed meczu i wynik</span></div><div class="games">${over.reverse().map(gameCard).join('')}</div>`;
    view.innerHTML = h;
  }

  // ---------------------------------------------------------------- one game
  const market = (g, kind, near, f = () => true) => g.game_markets.filter(m => m.kind === kind && f(m)).sort((a, b) => (b.ok - a.ok) || Math.abs((a.mid ?? 0) - .5) - Math.abs((b.mid ?? 0) - .5) || Math.abs(a.line - near) - Math.abs(b.line - near))[0];
  // a ladder is [first line, chance of more than it, than the next line ...] in thousandths
  const more = ([first, p], l) => { const i = Math.round(l - first); return i < 0 ? 1 : i >= p.length ? 0 : p[i] / 1000; };

  function expand(g) { g.game_markets = (g.game_markets || []).map(judge); g.prop_markets = (g.prop_markets || []).map(propOf); if (g.known === false) [...g.game_markets, ...g.prop_markets].forEach(m => m.hold = true); return g; }
  async function pageGame(id, tab = 'mecz') {
    if (!detail.has(id)) {
      view.innerHTML = '<div class="loading">Wczytuję mecz…</div>';
      try { detail.set(id, expand(await getJson(`data/game-${id}.json`))); } catch { view.innerHTML = '<a class="back" href="#/">← Mecze</a>' + empty('Nie ma już danych tego meczu', 'Szczegóły są dostępne od prognozy do dnia po meczu.'); return; }
      if (route()[1] !== id) return;
      renew();
    }
    const g = detail.get(id), s = D.games.find(x => String(x.gid) === id) || {}, state = s.state || g.state, tabs = [['mecz', 'Mecz'], ['zawodnicy', 'Zawodnicy'], ['propsy', 'Propsy']];
    const live_ = state !== 'pre', hs = s.hs ?? g.hs, as_ = s.as_ ?? g.as_;
    const side = k => { const t = g.teams[k], c = T(t.code); return `<div class="t">${logo(t.code, 60)}<span class="city">${esc(c.city)}</span><span class="nick">${esc(c.nick)}</span><span class="rec">${t.record.w}–${t.record.l}${t.b2b ? ' · ' + q('drugi mecz z rzędu', 'b2b') : ''}</span><span class="pts num">${Math.round(k === 'home' ? g.home_pts : g.away_pts)}</span></div>`; };
    let h = `<a class="back" href="#/">← Mecze</a><div class="card" style="margin-top:12px"><div class="gtop"><b class="num">${time(g.tip)}</b><span>${dmy(g.tip)}</span><span class="right">${state === 'in' ? `<span class="tag live">trwa · ${as_}:${hs}</span>` : state === 'post' ? `<span class="tag">koniec · ${as_}:${hs}</span>` : ''}</span></div>
      <div class="duel">${side('away')}<span class="mid">${q('prognoza<br>wyniku', 'points')}</span>${side('home')}</div>
      <div class="big num"><span>${pct(1 - g.p)}</span><span>${pct(g.p)}</span></div><div class="split"><i style="width:${(1 - g.p) * 100}%;--c:${T(g.away).color}"></i><i style="flex:1;--c:${T(g.home).color}"></i></div>
      <div class="facts"><div><span>${q('Przewaga', 'margin')}</span><b>${Math.abs(g.margin) < .05 ? 'remis' : esc((g.margin > 0 ? g.home : g.away)) + ' ' + line(-Math.abs(g.margin))}</b></div><div><span>${q('Suma', 'total')}</span><b>${pl(g.total, 1)}</b></div><div><span>${q('Tempo', 'pace')}</span><b>${pl(g.pace, 1)}</b></div></div>
      ${live_ ? '<p class="note">Prognoza z ostatniej chwili przed meczem. W trakcie gry się nie zmienia.</p>' : g.known === false ? '<p class="note">NBA nie podała jeszcze raportu o kontuzjach na ten mecz, więc skład jest przybliżony. Typy pojawią się po raporcie: zwykle wieczorem dzień przed meczem, a gdy któraś drużyna gra dzień po dniu, w dniu gry.</p>' : ''}</div>
      <nav class="subtabs" aria-label="Części analizy">${tabs.map(([k, n]) => `<a href="#/mecz/${id}/${k}" class="${k === tab ? 'on' : ''}"${k === tab ? ' aria-current="page"' : ''}>${n}</a>`).join('')}</nav>`;
    h += tab === 'zawodnicy' ? tabPlayers(g) : tab === 'propsy' ? tabProps(g) : tabGame(g, state);
    view.innerHTML = h;
  }

  function tabGame(g, state) {
    const A = g.teams.away, H = g.teams.home, picks = state === 'pre' ? livePicks().filter(p => p.gid === g.gid) : [];
    const cmp = (label, a, b, high = true, f = v => pl(v, 1)) => `<div class="cmp"><b class="${(a > b) === high || a === b ? '' : 'dim'}">${f(a)}</b><span>${label}</span><b class="${(b > a) === high || a === b ? '' : 'dim'}">${f(b)}</b></div>`;
    const wins = t => t.record.last.filter(x => x[3] > x[4]).length;
    const strength = `<div class="card"><h3>Siła składów na ten mecz</h3><p class="sub">Punkty na 100 akcji względem przeciętnej drużyny, z uwzględnieniem nieobecnych.</p><div style="margin-top:8px"><div class="cmp"><b>${logo(g.away)} ${g.away}</b><span></span><b>${g.home} ${logo(g.home)}</b></div>${cmp(q('Razem', 'rating'), A.rating, H.rating, true, v => signed(v))}${cmp(q('Atak', 'offence'), A.offence, H.offence, true, v => signed(v))}${cmp(q('Obrona', 'defence'), A.defence, H.defence, true, v => signed(v))}${cmp(q('Dni od ostatniego meczu', 'rest'), A.rest, H.rest, true, v => v >= 10 ? '10+' : pl(v))}${cmp(q('Wygrane w ostatnich 10', 'wins'), wins(A), wins(H), true, v => pl(v))}</div></div>`;
    const people = k => { const t = g.teams[k], doubt = t.players.filter(p => p.doubt), out = t.out.filter(p => p.status !== 'None'); const row = (p, tag, cls) => `<div class="out"><div><b>${esc(p.name)}</b>${p.why ? `<small>${esc(p.why)}</small>` : ''}</div><span><span class="tag ${cls}">${tag}</span></span></div>`;
      return `<div class="card">${teamH(t.code)}<div style="margin-top:8px">${doubt.map(p => row(p, q(`${STATUS[p.status] || 'niepewny'}, ${pct(p.plays)}`, 'plays'), 'doubt')).join('')}${out.map(p => row(p, STATUS[p.status] || 'nie zagra', '')).join('') || (doubt.length ? '' : '<p class="sub">Nikt nie jest zgłoszony jako nieobecny.</p>')}</div></div>`; };
    return `${picks.length ? picks.map(pickCard).join('') + '<div style="height:16px"></div>' : ''}${gameMarkets(g)}<div class="grid">${strength}${calcGame(g)}</div><div class="day"><h2>Nieobecni i niepewni</h2><span>model liczy mecz osobno dla każdego wariantu składu</span></div><div class="grid">${people('away')}${people('home')}</div>`;
  }

  function gameMarkets(g) {
    const rows = [market(g, 'ml', 0), market(g, 'spread', g.margin), market(g, 'total', g.total), market(g, 'team_total', g.away_pts, m => m.team === g.away), market(g, 'team_total', g.home_pts, m => m.team === g.home)].filter(Boolean);
    if (!rows.length) return `<div class="card empty" style="margin-bottom:16px"><strong>Brak kursów Polymarket na ten mecz</strong>Prognoza działa bez nich, value pojawi się, gdy rynek ruszy.</div>`;
    const tr = (m, side) => { const b = m.ok ? { yes: [m.model, m.fair, yesOdds(m)], no: [1 - m.model, 1 - m.fair, noOdds(m)] }[side] : [side === 'yes' ? m.model : 1 - m.model, null, null], val = isValue(m) && m.best.side === side;
      const [a, c] = betParts({ ...m, side, home: g.home, away: g.away });
      return `<tr><td>${esc(a)}${c ? `<br><b>${c}</b>` : ''}</td><td><b>${pct(b[0])}</b></td><td${tipOf(marketTip(m, side))}>${marketPct(m, side)}</td><td class="wide">${pct(b[1])}</td><td>${chip(b[2], val, oddsTip(m, side))}</td><td class="${val ? 'pos' : 'dim'}"${tipOf(evTip(m, side))}>${b[2] == null ? 'brak' : spct(b[1] * b[2] - 1)}</td></tr>`; };
    return `<div class="card" style="margin-bottom:16px"><h3>Kursy na mecz</h3><p class="sub">Najbliższe linie. Kurs zawiera opłatę Polymarket. ${live.at ? 'Ceny z ' + live.at.toLocaleTimeString('pl-PL', { hour: '2-digit', minute: '2-digit' }) + '.' : ''}</p><div class="scroll"><table><thead><tr>${th('Zakład', 'bet')}${th('Model', 'model')}${th('Rynek', 'market')}${th('Razem', 'fair', 'wide')}${th('Kurs', 'odds')}${th('Zysk', 'ev')}</tr></thead><tbody>${rows.map(m => tr(m, 'yes') + tr(m, 'no')).join('')}</tbody></table></div></div>`;
  }

  function calcGame(g) {
    const c = ui.calc['g' + g.gid] ??= { kind: 'margin', line: { margin: -(Math.round(g.margin) + .5), total: Math.round(g.total) + .5, home: Math.round(g.home_pts) + .5, away: Math.round(g.away_pts) + .5 } };
    const kinds = { margin: 'Handicap: ' + T(g.home).nick, total: 'Suma punktów', home: 'Punkty: ' + T(g.home).nick, away: 'Punkty: ' + T(g.away).nick };
    return `<div class="card" id="calc"><h3>${q('Twoja linia', 'calc')}</h3><p class="sub">Sprawdź dowolny handicap albo sumę, na przykład z innego bukmachera.</p>
      <div class="calc" data-calc="g${g.gid}"><select aria-label="Rodzaj zakładu" data-k="kind">${Object.entries(kinds).map(([k, n]) => `<option value="${k}"${k === c.kind ? ' selected' : ''}>${esc(n)}</option>`).join('')}</select>${stepper(c.line[c.kind], true)}</div><div class="answers" data-answers>${answersGame(g, c)}</div></div>`;
  }
  const stepper = (v, neg) => `<button class="step" data-step="-1" aria-label="Mniej">−</button><input type="text" inputmode="${neg ? 'text' : 'decimal'}" data-k="line" aria-label="Linia" value="${String(v)}"><button class="step" data-step="1" aria-label="Więcej">+</button>`;
  // a whole-number line that is hit exactly gives the stake back, so the fair odds compare winning with losing only
  const answers = (over, win, under, lose) => [[over, win, lose], [under, lose, win]].map(([label, p, against], i) => `<div class="${(i ? p > against : p >= against) ? 'lead2' : ''}"><span>${label}</span><b class="num">${pct(p, 1)}</b><small>${q('uczciwy kurs', 'fairOdds')} ${p > .001 ? odds(1 + against / p) : '–'}</small></div>`).join('') + (win + lose < .9985 ? `<p class="sub" style="grid-column:1/-1">Dokładnie tyle: ${pct(1 - win - lose, 1)}, zwrot stawki.</p>` : '');
  function answersGame(g, c) {
    const l = c.line[c.kind], half = l === Math.floor(l) ? .5 : 0, t = g.chance[c.kind];
    if (c.kind !== 'margin') return answers('Powyżej ' + l, more(t, l + half), 'Poniżej ' + l, 1 - more(t, l - half));
    return answers(`${esc(T(g.home).nick)} ${line(l)}`, more(t, -l + half), `${esc(T(g.away).nick)} ${line(-l)}`, 1 - more(t, -l - half));
  }

  // ---------------------------------------------------------------- players of a game
  const COLS = ['pts', 'reb', 'ast', 'fg3m', 'stl', 'blk', 'tov'];
  function tabPlayers(g) {
    const table = k => { const t = g.teams[k]; return `<div class="card">${teamH(t.code)}<p class="sub">Średnie, jeśli zagra. Dotknij zawodnika, żeby sprawdzić linie.</p><div class="scroll"><table><thead><tr><th>Zawodnik</th>${th('Min', 'min')}${COLS.map((c, i) => th(STAT[c][1], STAT[c][0] + ': średnia prognoza modelu na ten mecz, jeśli zagra.', i > 3 ? 'wide' : '')).join('')}</tr></thead><tbody>${t.players.filter(p => p.p).map(p => {
      const open = ui.open === p.pid; return `<tr data-row="${p.pid}" class="${open ? 'open' : ''}"><td><span class="who"><button class="namebtn" aria-expanded="${open}">${esc(p.name)}</button>${p.doubt ? `<small>${STATUS[p.status] || 'niepewny'}, ${q('szansa na grę', 'plays')} ${pct(p.plays)}</small>` : ''}</span></td><td>${Math.round(p.min)}</td>${COLS.map((c, i) => `<td${i > 3 ? ' class="wide"' : ''}>${c === 'pts' ? '<b>' : ''}${pl(p.avg[c], 1)}${c === 'pts' ? '</b>' : ''}</td>`).join('')}</tr>${open ? `<tr><td class="cell" colspan="9">${playerPanel(g, p)}</td></tr>` : ''}`; }).join('')}</tbody></table></div></div>`; };
    return table('away') + table('home');
  }
  function playerPanel(g, p) {
    const c = ui.calc['p' + p.pid] ??= { stat: 'pts' }, lines = g.prop_markets.filter(m => m.pid === p.pid && m.stat === c.stat), main = [...lines].sort((a, b) => off(a) - off(b))[0];
    c.line ??= main?.line ?? Math.max(.5, Math.floor(p.avg[c.stat]) + .5);
    return `<div class="panel" data-player="${p.pid}"><b>${esc(p.name)}</b><p class="sub thin">${COLS.slice(4).map(s => `${STAT[s][0].toLowerCase()} ${pl(p.avg[s], 1)}`).join(', ')}</p><div class="calc" data-calc="p${p.pid}"><select data-k="stat" aria-label="Statystyka">${Object.keys(STAT).map(s => `<option value="${s}"${s === c.stat ? ' selected' : ''}>${STAT[s][0]}</option>`).join('')}</select>${stepper(c.line)}</div><div class="answers" data-answers>${answersPlayer(p, c)}</div>${lastGames(p, c)}${lines.length ? propTable(lines.map(m => ({ ...m, _p: p })), false) : ''}</div>`;
  }
  const overP = (p, s, l) => { const k = Math.floor(l); return k < 0 ? 1 : (p.p[s][k] ?? 0) / 1000; };
  function answersPlayer(p, c) {
    const o = overP(p, c.stat, c.line), whole = c.line === Math.floor(c.line), u = whole ? 1 - overP(p, c.stat, c.line - 1) : 1 - o;
    return answers(`Powyżej ${c.line} ${GEN[c.stat]}`, o, `Poniżej ${c.line} ${GEN[c.stat]}`, u);
  }
  const lastValue = (x, s) => { const [, , , , pts, reb, ast, t3, stl, blk, tov] = x; return { pts, reb, ast, fg3m: t3, stl, blk, tov, pra: pts + reb + ast, pr: pts + reb, pa: pts + ast, ra: reb + ast, bs: blk + stl }[s]; };
  function lastGames(p, c) {
    if (!p.last?.length) return '';
    const v = p.last.map(x => lastValue(x, c.stat)).reverse(), g = [...p.last].reverse(), top = Math.max(...v, c.line, 1) * 1.08, area = 132 - 21 - 19;
    const n = v.filter(x => x > c.line).length;
    return `<div class="last" role="img" aria-label="Ostatnie mecze: ${v.join(', ')}">${v.map((x, i) => `<span class="c${x > c.line ? ' over' : ''}"${tipOf(`${dmy(g[i][0])}, ${g[i][2] ? 'u siebie z' : 'na wyjeździe z'} ${T(g[i][1]).nick}, ${g[i][3]} min: ${x}`)}><b>${x}</b><i style="height:${x / top * area}px"></i><em>${g[i][1]}</em></span>`).join('')}<span class="ln" style="bottom:${21 + c.line / top * area}px"></span></div><p class="sub">Powyżej linii w ${n} z ${v.length} ostatnich meczów. Sama ta liczba słabo przewiduje, model patrzy szerzej.</p>`;
  }

  // ---------------------------------------------------------------- props
  function propTable(rows, names = true) {
    if (!rows.length) return '';
    return `<div class="scroll"><table><thead><tr>${names ? th('Zawodnik', 'player') : th('Linia', 'line')}${th('Średnia', 'avg', 'wide')}${th('Model', 'modelOver')}${th('Rynek', 'market', 'wide')}${th('Pow.', 'over')}${th('Pon.', 'under')}${th('Zysk', 'ev')}</tr></thead><tbody>${rows.map(m => {
      const p = m._p || m, plays = p.plays ?? 1, v = isValue(m, plays), b = m.best, avg = m._p ? m._p.avg[m.stat] : m.avg;
      const label = `${STAT[m.stat][0]} ${m.line.toFixed(1)}`, mark = side => !b || b.side !== side ? '' : v ? 'val' : b.ev > 0 ? 'best' : '';
      return `<tr${names ? ` data-go="#/mecz/${m.gid}/zawodnicy" data-pid="${m.pid}" data-stat="${m.stat}" data-line="${m.line}" data-row` : ''}><td>${names ? `<span class="who"><b>${esc(m.name)}</b><small>${logo(m.pteam, 16)}${m.pteam}, ${label.toLowerCase()}<span class="thin">, śr. ${pl(avg, 1)}</span></small></span>` : label}</td><td class="wide">${pl(avg, 1)}</td><td${tipOf(`Powyżej ${m.line.toFixed(1)}: ${pct(m.model)}, poniżej: ${pct(1 - m.model)}.${plays < .995 ? ` Szansa, że zawodnik w ogóle zagra: ${pct(plays)}.` : ''}`)}><b>${pct(m.model)}</b></td><td class="wide"${tipOf(marketTip(m))}>${marketPct(m)}</td><td>${chip(yesOdds(m), mark('yes'), oddsTip(m, 'yes'))}</td><td>${chip(noOdds(m), mark('no'), oddsTip(m, 'no'))}</td><td class="${v ? 'pos' : 'dim'}"${tipOf(b ? evTip(m, b.side, plays) : NOPRICE)}>${b ? `${spct(b.ev)}<small class="sd">${b.side === 'yes' ? 'powyżej' : 'poniżej'}</small>` : 'brak'}</td></tr>`; }).join('')}</tbody></table></div>`;
  }
  const note = '<p class="note">Zysk dotyczy strony, która jest pod nim podpisana. Jej kurs ma niebieską ramkę, gdy cena się opłaca, a zieloną, gdy to value. Model i rynek pokazują szansę na wynik powyżej linii. Rynek to linia DraftKings bez marży. Zawodnik, który nie zagra, przegrywa na Polymarket każde „powyżej”, dlatego szansa zawiera też ryzyko nieobecności. Zwykle da się tam kupić tylko „powyżej”, stąd puste „Pon.”. Szansa rynku ze znakiem ~ to cena z Polymarket, gdy DraftKings nie ma linii. „Brak” oznacza, że nie ma ceny, której można ufać.</p>';
  function tabProps(g) {
    const by = new Map(), all = [...g.teams.away.players, ...g.teams.home.players];
    g.prop_markets.forEach(m => { const k = m.pid + m.stat; const o = by.get(k); if (!o || better(m, o)) by.set(k, m); });
    if (!by.size) return empty('Brak propsów na ten mecz', 'Polymarket zwykle dodaje je w dniu meczu. Linie sprawdzisz teraz w zakładce Zawodnicy.');
    const out = ['away', 'home'].map(k => { const pids = new Map(g.teams[k].players.map((p, i) => [p.pid, i])); const rows = [...by.values()].filter(m => pids.has(m.pid)).sort((a, b) => pids.get(a.pid) - pids.get(b.pid) || Object.keys(STAT).indexOf(a.stat) - Object.keys(STAT).indexOf(b.stat)).map(m => { const p = all.find(x => x.pid === m.pid); return { ...m, gid: g.gid, name: p.name, pteam: g.teams[k].code, avg: p.avg[m.stat], plays: p.plays }; }); return rows.length ? `<div class="card">${teamH(g.teams[k].code)}<p class="sub">Dla każdej statystyki linia najbliżej połowy.</p>${propTable(rows)}</div>` : ''; }).join('');
    return out + note;
  }
  const better = (a, b) => off(a) < off(b);                   // the line a bookmaker would hang

  async function pageProps() {
    if (!PROPS) {
      view.innerHTML = '<div class="loading">Wczytuję propsy…</div>';
      try { PROPS = (await getJson('data/props.json')).games.flatMap(g => g.lines.map(l => { const m = propOf(l), p = g.players[m.pid]; return Object.assign(m, { hold: g.known === false, gid: g.gid, name: p.name, pteam: p.team, plays: p.plays, avg: p.avg[m.stat] }); })); } catch { PROPS = []; }
      if (route()[0] !== 'propsy') return;
      renew();
    }
    const stats = Object.keys(STAT).filter(s => PROPS.some(m => m.stat === s)), games = D.games.filter(g => PROPS.some(m => m.gid === g.gid));
    const top = head('Statystyki zawodników', 'Propsy', 'Linie z Polymarket obok prognozy modelu.');
    if (!PROPS.length) { view.innerHTML = top + empty('Polymarket nie ma teraz propsów NBA', 'Zwykle pojawiają się w dniu meczu. Prognozy zawodników i kalkulator linii są już przy każdym meczu.'); return; }
    if (ui.stat && !stats.includes(ui.stat)) ui.stat = '';
    let rows = PROPS.filter(m => (!ui.stat || m.stat === ui.stat) && (!ui.game || String(m.gid) === ui.game) && (!ui.q || norm(m.name).includes(norm(ui.q))));
    if (ui.value) rows = rows.filter(m => isValue(m, m.plays)); else if (!ui.all) { const by = new Map(); rows.forEach(m => { const k = m.gid + '|' + m.pid + m.stat, o = by.get(k); if (!o || better(m, o)) by.set(k, m); }); rows = [...by.values()]; }
    const ev = m => m.best ? (isValue(m, m.plays) ? 10 : 0) + m.best.edge : -9;
    rows.sort(ui.sort === 'ev' ? (a, b) => ev(b) - ev(a) : ui.sort === 'model' ? (a, b) => Math.abs(b.model - .5) - Math.abs(a.model - .5) : (a, b) => b.avg - a.avg);
    view.innerHTML = top + `<div class="pills" role="group" aria-label="Statystyka"><button class="pill${ui.stat ? '' : ' on'}" data-stat="">Wszystkie</button>${stats.map(s => `<button class="pill${ui.stat === s ? ' on' : ''}" data-stat="${s}">${STAT[s][0]}</button>`).join('')}</div>
      <div class="tools"><input type="search" id="q" placeholder="Szukaj zawodnika" aria-label="Szukaj zawodnika" value="${esc(ui.q)}"><select id="game" aria-label="Mecz"><option value="">Wszystkie mecze</option>${games.map(g => `<option value="${g.gid}"${ui.game === String(g.gid) ? ' selected' : ''}>${g.away} – ${g.home}</option>`).join('')}</select>
      <select id="sort" aria-label="Kolejność"${tipOf('sort')}>${[['ev', 'Najlepsza cena'], ['model', 'Najpewniejsze'], ['avg', 'Najwyższa średnia']].map(([k, n]) => `<option value="${k}"${ui.sort === k ? ' selected' : ''}>${n}</option>`).join('')}</select>
      <label class="check"${tipOf('onlyValue')}><input type="checkbox" id="onlyValue"${ui.value ? ' checked' : ''}>Tylko value</label><label class="check"${tipOf('allLines')}><input type="checkbox" id="allLines"${ui.all ? ' checked' : ''}>Wszystkie linie</label></div>
      <div class="card" id="propCard">${rows.length ? `<p class="sub">${rows.length > 150 ? 'Pierwsze 150 z ' + pl(rows.length) : pl(rows.length)} ${plural(rows.length, 'linia', 'linie', 'linii')}. Dotknij wiersza, żeby zobaczyć zawodnika.</p>${propTable(rows.slice(0, 150))}` : '<div class="empty"><strong>Nic nie pasuje do filtrów</strong>Zmień statystykę albo wyłącz „Tylko value”.</div>'}</div>${note}`;
  }
  const norm = s => String(s).normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

  // ---------------------------------------------------------------- picks
  // current picks at the newest prices; a pick whose price has moved too far disappears
  function livePicks() {
    const now = Date.now();
    return D.picks.filter(p => new Date(p.tip) > now && (!p._m || isValue(p._m, p.plays ?? 1) && p._m.best.side === 'yes')).map(p => p._m ? { ...p, ...p._m.best, side: p.side, mid: p._m.mid } : p).sort((a, b) => b.ev - a.ev);
  }
  function pickCard(p) {
    const extra = p.kind === 'prop' ? `${p.pteam}, prognoza ${pl(p.average, 1)} w ${Math.round(p.minutes)} min` : '';
    return `<article class="card pick"><div><p class="what">${esc(betName(p))}</p><p class="where"><a href="#/mecz/${p.gid}">${duo(p)}</a>, ${dmy(p.tip)} ${time(p.tip)}${extra ? '<br>' + extra : ''}</p></div>
      <div class="price"><b class="num">${odds(1 / p.cost)}</b><small>${q('kurs z opłatą', 'price')}</small></div>
      <div class="row3 num"><div><span>${q('Zysk', 'ev')}</span><b class="pos">${spct(p.ev)}</b></div><div><span>${q('Model', 'model')}</span><b>${pct(p.model)}</b></div><div><span>${q('Rynek', 'market')}</span><b>${pct(p.ref ?? p.mid)}</b></div><div><span>${q('Razem', 'fair')}</span><b>${pct(p.fair)}</b></div><div><span>${q('Stawka', 'stake')}</span><b>${pl(units(p), 1)} j.</b></div></div>
      <div class="go"><span>${q('Warto do ceny', 'limit')} ${pl(p.limit * 100, 1)}¢${p.depth != null ? `, dostępne za ok. $${pl(p.depth)}` : ''}</span>${p.url ? `<a class="btn" href="${esc(p.url)}" target="_blank" rel="noopener">Otwórz Polymarket</a>` : ''}</div></article>`;
  }
  function pagePicks() {
    const list = livePicks(), r = D.rules, w = D.blend;
    view.innerHTML = head('Model kontra rynek', 'Typy z value', 'Zakłady, w których cena na Polymarket jest niższa niż uczciwa szansa.' + (list.length ? ` Teraz ${list.length} ${plural(list.length, 'typ', 'typy', 'typów')}, razem ${pl(list.reduce((n, p) => n + units(p), 0), 0)} j.` : '')) + (list.length ? list.map(pickCard).join('') : empty('Teraz żaden kurs nie daje value', 'To częste: rynek NBA jest mocny. Lista odświeża się sama, najwięcej dzieje się po ogłoszeniu składów.')) +
      '<p style="margin:14px 2px"><a href="#/historia"><b>Historia typów i porównanie stawek →</b></a></p>' + `<div class="card"><h3>Skąd biorą się typy</h3><ol class="steps"><li><div><b>Uczciwa szansa („Razem”)</b><p>Model i rynek połączone w jedną liczbę. Waga modelu to ${pct(w.game)} przy meczach i ${pct(w.props)} przy propsach. W testach taka mieszanka przewidywała lepiej niż sam model i sam rynek. Rynkiem są linie DraftKings bez marży, a przy meczach także Polymarket.</p></div></li><li><div><b>Potwierdzenie u bukmachera</b><p>Cena musi się opłacać także według samych linii DraftKings. Gdy nie mają takiej linii, typu nie ma.</p></div></li><li><div><b>Zysk</b><p>Średni wynik zakładu za 1 zł stawki, gdyby uczciwa szansa była dokładna. Pojedynczy typ wciąż często przegrywa.</p></div></li><li><div><b>Pełny koszt</b><p>Najlepsza cena w arkuszu plus opłata Polymarket (do 1,25¢ za udział).</p></div></li><li><div><b>Znany skład</b><p>Typ powstaje dopiero, gdy NBA poda raport o kontuzjach obu drużyn: zwykle wieczorem dzień przed meczem, a gdy któraś gra dzień po dniu, w dniu gry. Propsy Polymarket wystawia rano w dniu meczu. Bez raportu rynek wie o składach więcej niż model.</p></div></li><li><div><b>Zapas</b><p>Typ musi dawać co najmniej ${pl(r.min_ev * 100)}% zysku i mieć ${pl(r.min_edge * 100)} punkty procentowe przewagi, kurs do ${odds(r.max_odds)} i rynek, na którym da się kupić. Z linii jednego zawodnika zostaje najlepsza.</p></div></li><li><div><b>Stawka</b><p>Jedna czwarta stawki Kelly'ego, najwyżej ${pl(r.stake[1])} ${r.stake[1] === 1 ? 'jednostka' : 'jednostki'} na typ i ok. ${pl(r.night)} na całą noc.${r.trial && r.stake[1] <= r.trial[1] ? ` Wyższe stawki wrócą po ${r.trial[0]} rozliczonych typach.` : ''} Jednostka to 1% budżetu.</p></div></li></ol></div>`;
  }

  // ---------------------------------------------------------------- history
  const HTABS = [['value', 'Value typy'], ['model', 'Trafność modelu']];
  const tone = v => v > 0 ? 'pos' : v < 0 ? 'neg' : 'dim';
  /* both staking systems on the same settled picks, oldest first */
  function tally(list) {
    const drop = xs => { let peak = 0, run = 0, worst = 0; for (const x of xs) { run += x; peak = Math.max(peak, run); worst = Math.max(worst, peak - run); } return worst; };
    const sum = f => list.reduce((n, p) => n + f(p), 0), n = list.length, flat = sum(p => p.profit), kelly = sum(p => p.profit_units), staked = sum(p => p.units), clv = list.filter(p => p.clv != null);
    const roi = n ? flat / n : null, sd = n > 1 ? Math.sqrt(sum(p => (p.profit - roi) ** 2) / (n - 1)) : null;
    return { n, won: list.filter(p => p.status === 'won').length, flat, kelly, staked, roi, kroi: staked ? kelly / staked : null, drop: drop(list.map(p => p.profit)), kdrop: drop(list.map(p => p.profit_units)), ev: n ? sum(p => p.ev) / n : null,
      half: sd == null ? null : 1.96 * sd / Math.sqrt(n), clv: clv.length ? clv.reduce((s, p) => s + p.clv, 0) / clv.length : null, up: clv.length ? clv.filter(p => p.clv > 0).length / clv.length : null, nclv: clv.length };
  }
  /* running profit after each night; two lines, one scale */
  function curve(list, sub = 'Suma po każdej nocy, te same typy przy dwóch sposobach stawkowania.') {
    const nights = [...new Set(list.map(p => p.date))].sort(); let f = 0, k = 0;
    const pts = [{ f: 0, k: 0 }, ...nights.map(d => { for (const p of list) if (p.date === d) { f += p.profit; k += p.profit_units; } return { d, f, k }; })];
    const W = 640, H = 220, L = 44, R = 12, Y = 14, B = 26, all = pts.flatMap(p => [p.f, p.k]), raw = Math.max(1, Math.max(...all) - Math.min(...all)) / 4, mag = 10 ** Math.floor(Math.log10(raw)), st = [1, 2, 5, 10].find(m => m * mag >= raw) * mag;
    const lo = Math.floor(Math.min(...all) / st) * st, hi = Math.max(lo + st, Math.ceil(Math.max(...all) / st) * st), x = i => L + i * (W - L - R) / (pts.length - 1), y = v => Y + (hi - v) * (H - Y - B) / (hi - lo);
    let grid = ''; for (let v = lo; v <= hi + st / 2; v += st) grid += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" class="${Math.abs(v) < st / 2 ? 'zero' : ''}"/><text x="${L - 7}" y="${y(v) + 4}" text-anchor="end">${signed(Math.abs(v) < st / 2 ? 0 : v, st < 1 ? 1 : 0)}</text>`;
    const path = c => pts.map((p, i) => (i ? 'L' : 'M') + x(i).toFixed(1) + ' ' + y(p[c]).toFixed(1)).join(''), end = pts.length - 1, day = d => dmy(d + 'T12:00:00Z');
    return `<div class="card"><h3>Zysk w jednostkach</h3><p class="sub">${sub}</p><div class="legend"><span><i class="f"></i>Płaska 1 j.: <b>${signed(f, 2)} j.</b></span><span><i class="k"></i>¼ Kelly: <b>${signed(k, 2)} j.</b></span></div>
      <div class="curve" data-curve='${JSON.stringify(pts.map((p, i) => [+(x(i) / W * 100).toFixed(2), p.d ? day(p.d) : 'start', signed(p.f, 2), signed(p.k, 2)]))}'><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Zysk narastająco: płaska stawka ${signed(f, 2)} j., ćwierć Kelly ${signed(k, 2)} j.">${grid}<path class="k" d="${path('k')}"/><path class="f" d="${path('f')}"/><circle class="k" cx="${x(end)}" cy="${y(k)}" r="4"/><circle class="f" cx="${x(end)}" cy="${y(f)}" r="4"/>
      <text x="${x(1)}" y="${H - 6}" text-anchor="${end > 1 ? 'start' : 'end'}">${day(nights[0])}</text>${end > 1 ? `<text x="${W - R}" y="${H - 6}" text-anchor="end">${day(nights[end - 1])}</text>` : ''}</svg><u hidden></u><div class="tip" hidden></div></div></div>`;
  }
  function sense(t) {
    const need = 100, lo = t.roi - t.half, hi = t.roi + t.half;
    const [cls, word, why] = !t.n ? ['', 'Jeszcze nie wiadomo', 'Pierwsze typy rozliczą się po meczach.'] : t.n < need ? ['', `Za wcześnie, ${t.n} z ${need} typów`, 'Przy tak małej liczbie wynik zależy głównie od szczęścia.']
      : lo > 0 ? ['won', 'Na razie ma sens', 'Zysk jest większy, niż dałoby się łatwo wytłumaczyć szczęściem.'] : hi < 0 ? ['lost', 'Na razie nie ma sensu', 'Strata jest większa, niż dałoby się łatwo wytłumaczyć pechem.'] : ['', 'Jeszcze nie widać', 'Wynik mieści się w granicach zwykłego szczęścia i pecha.'];
    const row = (n, v, s) => `<tr><td><span class="who"><b>${n}</b><small>${s}</small></span></td><td>${v}</td></tr>`;
    return `<div class="card"><h3>Czy to ma sens</h3><p class="verdict"><span class="tag ${cls}">${word}</span> ${why}</p><table class="plain"><tbody>
      ${row(q('Zwrot przy stawce 1 j.', 'roi'), t.n ? `<b class="${tone(t.roi)}">${spct(t.roi)}</b>` : '–', t.ev != null ? `model spodziewał się ${spct(t.ev)}` : 'obok tego, czego spodziewał się model')}
      ${row(q('Prawdopodobny zakres', 'range'), t.n >= 20 ? `${spct(lo, 0)} do ${spct(hi, 0)}` : '–', t.n >= 20 ? 'im więcej typów, tym węższy' : 'od 20 typów')}
      ${row(q('Ruch ceny przed meczem (CLV)', 'clv'), t.clv == null ? '–' : `<b class="${tone(t.clv)}">${spct(t.clv)}</b>`, t.clv == null ? 'ostatnia cena przed startem wobec ceny typu' : `cena wzrosła w ${pct(t.up)} z ${pl(t.nclv)} typów`)}</tbody></table>
      <p class="note">CLV mówi najszybciej: jeśli cena po typie zwykle rośnie, rynek przyznaje modelowi rację, zanim wynik zdąży to pokazać.</p></div>`;
  }
  function historyValue() {
    const away = D.history.picks.filter(p => p.dnp), list = D.history.picks, done = list.filter(p => p.status === 'won' || p.status === 'lost').sort((a, b) => a.tip < b.tip ? -1 : 1), closed = list.filter(p => p.status !== 'pending'), open = list.filter(p => p.status === 'pending'), t = tally(done), dash = '–';
    const pair = x => `<td class="${tone(x.flat)}">${signed(x.flat, 2)}<small>${spct(x.roi)}</small></td><td class="${tone(x.kelly)}">${signed(x.kelly, 2)}<small>${spct(x.kroi)}</small></td>`;
    const system = (n, s, staked, profit, roi, drop) => `<tr><td><span class="who"><b>${n}</b><small>${s}</small></span></td><td class="wide">${t.n ? pl(staked, 1) + ' j.' : dash}</td><td class="${tone(profit)}">${t.n ? signed(profit, 2) + ' j.' : dash}</td><td class="${tone(roi)}">${t.n ? spct(roi) : dash}</td><td>${t.n ? (drop ? '−' : '') + pl(drop, 2) + ' j.' : dash}</td></tr>`;
    const row = p => { const end = p.status === 'won' || p.status === 'lost'; return `<tr><td><span class="who"><b>${esc(betName(p))}</b><small>${logo(p.away, 16)}${p.away} – ${logo(p.home, 16)}${p.home}, ${dmy(p.tip)}${p.actual != null ? ', wynik ' + p.actual : p.score && p.kind !== 'prop' ? ', wynik ' + p.score.replace('-', ':') : p.dnp ? ', nie zagrał' : ''}</small></span></td><td>${odds(1 / p.cost)}</td><td>${pl(p.units, 1)}</td><td class="wide">${{ won: '<span class="tag won">trafiony</span>', lost: '<span class="tag lost">nietrafiony</span>', void: `<span class="tag">${p.dnp ? 'nie zagrał' : 'zwrot'}</span>`, pending: '<span class="tag">czeka</span>' }[p.status]}</td>${end ? `<td class="${tone(p.profit)}">${signed(p.profit, 2)}</td><td class="${tone(p.profit)}">${signed(p.profit_units, 2)}</td>` : `<td class="dim">${p.status === 'void' ? 'zwrot' : ''}</td><td class="dim">${p.status === 'void' ? 'zwrot' : ''}</td>`}</tr>`; };
    const table = xs => `<div class="scroll"><table><thead><tr>${th('Typ', 'pick')}${th('Kurs', 'pickOdds')}${th('Stawka', 'stake')}${th('Wynik', 'result', 'wide')}${th('1 j.', 'flat')}${th('Kelly', 'kelly')}</tr></thead><tbody>${xs.map(row).join('')}</tbody></table></div>`;
    let h = `<div class="stats">${stat('Rozliczone typy', t.n, t.n ? `${t.won} trafionych (${pct(t.won / t.n)})` : 'pierwsze po meczach', 'settled')}${stat('Zysk, stawka 1 j.', t.n ? signed(t.flat, 2) + ' j.' : dash, t.n ? 'zwrot ' + spct(t.roi) : 'jednostka to 1% budżetu', 'flat')}${stat('Zysk, ¼ Kelly', t.n ? signed(t.kelly, 2) + ' j.' : dash, t.n ? 'zwrot ' + spct(t.kroi) : 'stawka zależna od przewagi', 'kelly')}${stat('Czekają na wynik', open.length, open.length ? 'razem ' + pl(open.reduce((n, p) => n + p.units, 0), 1) + ' j.' : 'teraz żaden', 'waiting')}</div><div style="height:16px"></div>`;
    if (t.n) h += curve(done);
    h += `<div class="grid"><div class="card"><h3>Porównanie stawek</h3><p class="sub">Te same typy, dwa sposoby. Zwrot to zysk podzielony przez postawione jednostki.</p><div class="scroll"><table class="duo"><thead><tr><th>Sposób</th>${th('Postawione', 'staked', 'wide')}${th('Zysk', 'profit')}${th('Zwrot', 'roi')}${th('Spadek', 'drop')}</tr></thead><tbody>${system('Płaska', '1 j. na każdy typ', t.n, t.flat, t.roi, t.drop)}${system('¼ Kelly', 'więcej przy większej przewadze', t.staked, t.kelly, t.kroi, t.kdrop)}</tbody></table></div><p class="note">Spadek: największa strata od najwyższego punktu. Tyle trzeba było przetrzymać.${away.length ? ` Zwroty: ${away.length} ${plural(away.length, 'typ', 'typy', 'typów')}, bo zawodnik nie zagrał. Polymarket nie oddaje wtedy pieniędzy, więc tam wynik byłby inny o ${signed(away.reduce((n, p) => n + p.dnp.profit, 0), 2)} j. (stawka 1 j.) i ${signed(away.reduce((n, p) => n + p.dnp.profit_units, 0), 2)} j. (¼ Kelly).` : ''}</p></div>${sense(t)}</div>`;
    if (t.n) {
      const kinds = [['Propsy', done.filter(p => p.kind === 'prop')], ['Mecze', done.filter(p => p.kind !== 'prop')]];
      const monday = p => { const d = new Date(p.date + 'T12:00:00Z'); if (ui.period === 'month') return p.date.slice(0, 7); d.setUTCDate(d.getUTCDate() - (d.getUTCDay() + 6) % 7); return d.toISOString().slice(0, 10); };
      const name = k => ui.period === 'month' ? new Date(k + '-15T12:00:00Z').toLocaleDateString('pl-PL', { month: 'long', year: 'numeric' }) : 'od ' + dmy(k + 'T12:00:00Z');
      const groups = [...new Set(done.map(monday))].sort().reverse().map(k => [name(k), done.filter(p => monday(p) === k)]), body = gs => gs.filter(([, l]) => l.length).map(([n, l]) => { const x = tally(l); return `<tr><td>${n}</td><td>${x.won}/${x.n}</td>${pair(x)}</tr>`; }).join('');
      h += `<div class="card"><h3>Według okresu i rodzaju</h3><div class="pills" style="margin:10px 0" role="group" aria-label="Okres">${[['week', 'Tygodnie'], ['month', 'Miesiące']].map(([k, n]) => `<button class="pill${ui.period === k ? ' on' : ''}" aria-pressed="${ui.period === k}" data-period="${k}">${n}</button>`).join('')}</div><div class="scroll"><table class="duo"><thead><tr><th></th>${th('Trafione', 'won')}${th('1 j.', 'flat')}${th('Kelly', 'kelly')}</tr></thead><tbody>${body([['<b>Razem</b>', done], ...kinds, ...groups])}</tbody></table></div></div>`;
    }
    if (open.length) h += `<div class="card"><h3>Czekają na mecz</h3>${table(open)}</div>`;
    h += closed.length ? `<div class="card"><h3>Rozliczone typy</h3><p class="sub">Dwie ostatnie kolumny to zysk w jednostkach przy obu sposobach.${closed.length > 200 ? ` Ostatnie 200 z ${closed.length}.` : ''}</p>${table(closed.slice(0, 200))}</div>` : open.length ? '' : empty('Historia typów zaczyna się dziś', 'Każdy typ zapisze się tu sam i rozliczy po końcowym gwizdku.');
    return h + '<p class="note">Zapisuje się każdy typ, także przegrany i taki, który potem zniknął z listy, po kursie z opłatą z chwili pierwszego pojawienia się. Z jednego meczu może być kilka propsów różnych zawodników.</p>';
  }
  /* every game on the team the model favours, in the shape tally() and curve() take */
  function historyFavourites() {
    const list = D.history.games.filter(g => g.flat != null).map(g => ({ date: g.date, tip: g.tip, status: g.correct ? 'won' : 'lost', profit: g.flat, profit_units: g.kelly, units: g.stake, ev: 0 })).sort((a, b) => a.tip < b.tip ? -1 : 1);
    if (!list.length) return '';
    const t = tally(list), kelly = list.filter(p => p.units > 0), about = D.history.games.filter(g => g.about).length;
    const line = (n, s, xs, profit, roi, drop) => `<tr><td><span class="who"><b>${n}</b><small>${s}</small><small>trafione ${xs.filter(p => p.status === 'won').length} z ${xs.length}</small></span></td><td class="${tone(profit)}">${signed(profit, 2)} j.</td><td class="${tone(roi)}">${roi == null ? '–' : spct(roi)}</td><td>${drop ? '−' : ''}${pl(drop, 2)} j.</td></tr>`;
    return `<div class="card"><h3>Gdyby zawsze stawiać na faworyta modelu</h3><p class="sub">Każdy mecz, na drużynę z większą szansą według modelu, po ostatnim kursie Polymarket przed startem, z opłatą.</p><div class="scroll"><table><thead><tr><th>Sposób</th>${th('Zysk', 'profit')}${th('Zwrot', 'roi')}${th('Spadek', 'drop')}</tr></thead><tbody>${line('Płaska', '1 j. na każdy mecz', list, t.flat, t.roi, t.drop)}${line('¼ Kelly', 'według szansy modelu, do 3 j.', kelly, t.kelly, t.kroi, t.kdrop)}</tbody></table></div>
      <p class="note">Kelly pomija mecz, gdy kurs jest gorszy niż szansa modelu. To inna gra niż „Value typy”: tu liczy się każdy mecz, bez sprawdzania przewagi nad kursem.${about ? ` W ${about} ${about === 1 ? 'meczu' : 'meczach'} kurs jest przybliżony (~), bo wtedy zapisywała się tylko cena środkowa.` : ''}</p></div>` + curve(list, 'Suma po każdej nocy, zawsze na faworyta modelu.');
  }
  function historyModel() {
    const r = D.record || {}; let h = '';
    h += `<div class="stats">${stat('Rozliczone mecze', r.games || 0, 'od uruchomienia')}${stat('Trafieni zwycięzcy', r.games ? pct(r.accuracy, 1) : '–', D.report?.games?.recent ? `w testach ${pct(D.report.games.recent.model.accuracy, 1)}` : '', 'accuracy')}</div><div style="height:16px"></div>`;
    if (r.priced || r.lines) h += `<div class="card"><h3>Model, rynek i mieszanka</h3><p class="sub">Średni błąd prognoz (log loss) na tych samych zakładach. Mniej znaczy lepiej.</p><div class="scroll"><table><thead><tr><th></th>${th('Liczba', 'count')}${th('Model', 'logloss')}${th('Rynek', 'logloss')}${th('Razem', 'logloss')}</tr></thead><tbody>${r.priced ? `<tr><td>Zwycięzcy meczów</td><td>${pl(r.priced.games)}</td><td>${pl(r.priced.model, 4)}</td><td>${pl(r.priced.market, 4)}</td><td>${pl(r.priced.fair, 4)}</td></tr>` : ''}${r.lines ? `<tr><td>Linie propsów</td><td>${pl(r.lines.lines)}</td><td>${pl(r.lines.model, 4)}</td><td>${pl(r.lines.market, 4)}</td><td>${pl(r.lines.fair, 4)}</td></tr>` : ''}</tbody></table></div></div>`;
    return h + historyFavourites() + (D.history.games.length ? `<div class="card"><h3>Mecze</h3><div class="scroll"><table class="games2"><thead><tr><th>Mecz</th>${th('Prognoza', 'forecast')}${th('Wynik', 'final', 'wide')}${th('Zwycięzca', 'winner', 'wide')}${th('1 j.', 'favFlat')}${th('Kelly', 'favKelly')}</tr></thead><tbody>${D.history.games.slice(0, 150).map(g => `<tr><td><span class="who"><b class="pair"><span>${logo(g.away)}${esc(T(g.away).nick)}</span><i> – </i><span>${logo(g.home)}${esc(T(g.home).nick)}</span></b><small>${dmy(g.tip)}<span class="thin">, ${g.as_}:${g.hs}</span></small></span></td><td>${g.p >= .5 ? g.home : g.away} ${pct(Math.max(g.p, 1 - g.p))}<small>${g.cost ? `kurs ${g.about ? '~' : ''}${odds(1 / g.cost)}` : 'bez kursu'}</small></td><td class="wide">${g.as_}:${g.hs}</td><td class="wide">${g.correct ? '<span class="tag won">trafiony</span>' : '<span class="tag lost">nietrafiony</span>'}</td>${g.flat == null ? '<td class="dim">–</td><td class="dim">–</td>' : `<td class="${tone(g.flat)}">${signed(g.flat, 2)}</td><td class="${g.stake ? tone(g.kelly) : 'dim'}">${g.stake ? signed(g.kelly, 2) : '–'}<small>${g.stake ? `z ${pl(g.stake, 1)} j.` : '0 j.'}</small></td>`}</tr>`).join('')}</tbody></table></div></div>` : empty('Historia zaczyna się dziś', 'Prognozy zapisują się przed każdym meczem i rozliczają po końcowym gwizdku.'));
  }
  function pageHistory() {
    view.innerHTML = head('Każda prognoza zapisana przed meczem', 'Historia', ui.hist === 'value' ? 'Czy granie typów z listy się opłaca, przy dwóch sposobach stawkowania.' : 'Jak często model trafia zwycięzców i linie, także bez typów.') +
      `<div class="pills" style="margin-bottom:14px" role="group" aria-label="Część historii">${HTABS.map(([k, n]) => `<button class="pill${ui.hist === k ? ' on' : ''}" aria-pressed="${ui.hist === k}" data-hist="${k}">${n}</button>`).join('')}</div>` + (ui.hist === 'value' ? `<p style="margin:0 0 14px"><a class="btn" target="_blank" rel="noopener" href="https://view.officeapps.live.com/op/view.aspx?src=${encodeURIComponent('https://xtydan.github.io/nba-value-finder/nbaedge-typy.xlsx')}">Otwórz w Excelu</a></p>` + historyValue() : historyModel());
  }
  function pointCurve(box, clientX) {
    const pts = JSON.parse(box.dataset.curve), r = box.getBoundingClientRect(), at = (clientX - r.left) / r.width * 100, p = pts.reduce((a, b) => Math.abs(b[0] - at) < Math.abs(a[0] - at) ? b : a), mark = $('u', box), tip = $('.tip', box);
    mark.hidden = tip.hidden = false; mark.style.left = p[0] + '%'; tip.innerHTML = `<b>${esc(p[1])}</b><br>1 j.: ${p[2]}<br>Kelly: ${p[3]}`; tip.style.left = Math.min(82, Math.max(18, p[0])) + '%';
  }

  // ---------------------------------------------------------------- model
  function pageModel() {
    const R = D.report || {}, g = R.games?.recent, all = R.games?.all, tr = (n, x) => `<tr><td>${n}</td><td>${pct(x.accuracy, 1)}</td><td>${pl(x.log_loss, 4)}</td><td>${pl(x.brier, 4)}</td></tr>`;
    const bars = (rows, n) => rows.map(c => `<div class="cal"><span>${c.range.replace('-', '–')}</span><span class="track"><i style="width:${c.actual * 100}%"></i><u style="left:calc(${c.predicted * 100}% - 1px)"></u></span><span>${pct(c.actual)} z ${pl(c[n])}</span></div>`).join('');
    let h = head('Jak to działa i czy działa', 'Model', `Uczony na ${pl(D.games_known)} meczach i ${pl(D.possessions / 1e6, 1)} mln akcji od 2016 r. Ostatni mecz w bazie: ${dmy(D.last_game + 'T12:00:00Z')}.`);
    h += `<div class="grid"><div class="card"><h3>Od wyników do szansy</h3><ol class="steps">
      <li><div><b>Wspólny rating wszystkich zawodników</b><p>Jak w CS2EDGE: wszystkie akcje ostatnich lat dopasowane naraz, nowsze ważą więcej. Wynik przenosi się przez wspólnych rywali, więc ogrywanie słabych nie winduje oceny.</p></div></li>
      <li><div><b>Skład na dziś</b><p>Siła drużyny to zawodnicy, którzy mają zagrać, razy przewidywane minuty. Niepewni są liczeni w obu wariantach.</p></div></li>
      <li><div><b>Statystyki poprawione o rywala</b><p>Punkty z dziurawą obroną znaczą mniej niż z dobrą. Do tego tempo, rola i kto nie gra obok.</p></div></li>
      <li><div><b>Pełny rozkład</b><p>Dla każdej statystyki model liczy szansę każdego wyniku, dlatego odpowiada na dowolną linię.</p></div></li>
      <li><div><b>Uczciwy test</b><p>Każdy sezon prognozuje model, który widział tylko wcześniejsze sezony.</p></div></li></ol></div>`;
    h += g ? `<div class="card"><h3>Zwycięzcy meczów</h3><p class="sub">${pl(g.model.games)} meczów od sezonu 2024/25. Log loss i Brier: mniej znaczy lepiej.</p><div class="scroll"><table><thead><tr><th></th>${th('Trafność', 'accuracy')}${th('Log loss', 'logloss')}${th('Brier', 'brier')}</tr></thead><tbody>${tr('<b>Model</b>', g.model)}${tr('Elo (prosty ranking)', g.elo)}${tr('Kurs zamknięcia bukmacherów', g.market)}${tr('Model + rynek', g.fair)}</tbody></table></div>
      <p class="note">Średni błąd przewagi: model ${pl(g.margin_mae, 2)} pkt, bukmacherzy ${pl(g.market_margin_mae, 2)} pkt. Rynek jest minimalnie lepszy od samego modelu, ale razem są lepsi od niego.${all ? ` Od 2019 r. to samo na ${pl(all.model.games)} meczach: trafność ${pct(all.model.accuracy, 1)}.` : ''}</p>
      ${R.calibration ? `<h3 style="margin-top:20px">Czy 70% znaczy 70%</h3><p class="sub">Pasek: jak często faworyt wygrał. Kreska: ile dawał mu model.</p>${bars(R.calibration, 'games')}` : ''}</div></div>` : '</div>';
    const st = R.stats;
    if (st) h += `<div class="card"><h3>Statystyki zawodników</h3><p class="sub">Średni błąd prognozy obok średniej z ostatnich 10 meczów. Kalibracja: o ile szanse na linie różniły się od rzeczywistości w dwóch ostatnich sezonach i obecnym.</p><div class="scroll"><table><thead><tr><th>Statystyka</th>${th('Mecze', 'sample', 'wide')}${th('Model', 'rmse')}${th('Śr. z 10', 'last10')}${th('Lepiej o', 'better')}${th('Kalibracja', 'calibration', 'wide')}</tr></thead><tbody>${Object.keys(STAT).filter(s => st[s]).map(s => `<tr><td>${STAT[s][0]}</td><td class="wide">${pl(st[s].games)}</td><td><b>${pl(st[s].rmse, 2)}</b></td><td>${pl(st[s].last10_rmse, 2)}</td><td class="pos">${pl((1 - st[s].rmse / st[s].last10_rmse) * 100, 1)}%</td><td class="wide">±${pl(st[s].calibration_error * 100, 1)} pkt proc.</td></tr>`).join('')}</tbody></table></div></div>`;
    if (R.archive) h += archive(R.archive);
    h += `<div class="card"><h3>Siła drużyn</h3><p class="sub">Punkty na 100 akcji względem przeciętnej drużyny. „Dziś” uwzględnia skład na najbliższy mecz.</p><div class="scroll"><table><thead><tr><th>Drużyna</th>${th('Bilans', 'record', 'wide')}${th('Razem', 'rating')}${th('Atak', 'offence')}${th('Obrona', 'defence')}${th('Tempo', 'teamPace', 'wide')}${th('Dziś', 'today')}</tr></thead><tbody>${D.ratings.map((t, i) => `<tr><td><span class="rank">${i + 1}.</span>${logo(t.code, 22)}<b>${esc(T(t.code).nick)}</b></td><td class="wide">${t.w}–${t.l}</td><td><b>${signed(t.rating)}</b></td><td>${signed(t.offence)}</td><td>${signed(t.defence)}</td><td class="wide">${pl(t.pace, 1)}</td><td>${t.today == null ? '–' : signed(t.today)}</td></tr>`).join('')}</tbody></table></div></div>`;
    h += `<div class="card"><h3>Źródła danych</h3><p class="sub">Stan z ostatniego odświeżenia, ${ago(D.generated_at)}. Model wyuczony ${dmy(D.trained_at)}.</p><div style="margin-top:8px">${D.sources.map(s => `<div class="src${s.ok ? '' : ' bad'}"><i></i><div><b>${esc(s.name)}</b> <span>${esc(s.note)}</span></div></div>`).join('')}</div></div>`;
    view.innerHTML = h;
  }
  const archive = a => `<div class="card"><h3>Test na prawdziwych liniach bukmacherów</h3><p class="sub">${pl(a.lines)} propsów zapisanych przez poprzednią wersję serwisu (${dmy(a.from + 'T12:00:00Z')} – ${dmy(a.to + 'T12:00:00Z')}), policzonych jeszcze raz wyłącznie z tego, co było wiadomo w chwili zapisu kursu.</p><div class="scroll"><table><thead><tr><th></th>${th('Log loss', 'logloss')}</tr></thead><tbody><tr><td>Model</td><td>${pl(a.log_loss.model, 4)}</td></tr><tr><td>Bukmacher</td><td>${pl(a.log_loss.bookmaker, 4)}</td></tr><tr><td><b>Model + bukmacher</b></td><td><b>${pl(a.log_loss.blend, 4)}</b></td></tr></tbody></table></div>${a.note ? `<p class="note">${esc(a.note)}</p>` : ''}</div>`;

  // ---------------------------------------------------------------- renewed prices
  function shown() {
    const [r, id] = route(), list = [];
    if (r === 'mecz' && detail.has(id)) { const g = detail.get(id); if (new Date(g.tip) > Date.now()) list.push(...g.game_markets, ...g.prop_markets); }
    if (r === 'propsy' && PROPS) list.push(...PROPS);
    D.games.forEach(g => g.state === 'pre' && g.ml && list.push(g.ml));
    D.picks.forEach(p => { if (p._m) list.push(p._m); });
    return list.filter(m => m.token);
  }
  let busy = false, again = false;
  async function renew() {
    if (document.hidden || !D) return;
    if (busy) { again = true; return; }                       // a page opened meanwhile gets its prices right after
    const list = shown(), tokens = [...new Set(list.map(m => m.token))].slice(0, 1500); if (!tokens.length) return;
    busy = true;
    try {
      const got = {};
      for (let i = 0; i < tokens.length; i += 100) {
        const r = await fetch(CLOB, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(tokens.slice(i, i + 100).flatMap(t => [{ token_id: t, side: 'BUY' }, { token_id: t, side: 'SELL' }])) });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        Object.assign(got, await r.json());
      }
      list.forEach(m => { const p = got[m.token]; if (!p) return; const x = parseFloat(p.BUY), y = parseFloat(p.SELL); if (!isFinite(x) || !isFinite(y)) return; m.bid = Math.min(x, y) || null; m.ask = Math.max(x, y) || null; judge(m); });
      live = { at: new Date(), ok: true };
      quietRender();
    } catch { live.ok = false; } finally { busy = false; status(); }
    if (again) { again = false; renew(); }
  }
  // do not redraw under the user's fingers
  function quietRender() { const el = document.activeElement; if (el && view.contains(el) && /INPUT|SELECT/.test(el.tagName)) return; const y = scrollY; render(false); scrollTo(0, y); hint.again(); }

  // ---------------------------------------------------------------- frame
  async function getJson(url) { const r = await fetch(url, { cache: 'no-cache' }); if (!r.ok) throw new Error(r.status); return r.json(); }
  const route = () => decodeURIComponent(location.hash.replace(/^#\/?/, '')).split('/').filter(Boolean).concat('').slice(0, 4);
  function status() {
    const m = (Date.now() - new Date(D.generated_at)) / 60000, old = m > 120, el = $('#fresh'); el.className = 'fresh ' + (old ? 'old' : 'ok'); el.dataset.tip = TIPS.fresh; $('span', el).textContent = (innerWidth < 860 ? '' : 'Model: ') + ago(D.generated_at);
    const n = livePicks().length, c = $('#pickCount'); c.hidden = !n; c.textContent = n;
  }
  function render(top = true) {
    const [r, a, b] = route(), page = { mecz: () => pageGame(a, b || 'mecz'), typy: pagePicks, propsy: pageProps, historia: pageHistory, model: pageModel }[r] || pageGames;
    const tab = { mecz: 'mecze', typy: 'typy', propsy: 'propsy', historia: 'historia', model: 'model' }[r] || 'mecze';
    document.querySelectorAll('.tabs a').forEach(x => { x.classList.toggle('on', x.dataset.tab === tab); x.dataset.tab === tab ? x.setAttribute('aria-current', 'page') : x.removeAttribute('aria-current'); });
    document.title = { typy: 'Typy · ', propsy: 'Propsy · ', historia: 'Historia · ', model: 'Model · ' }[r] ? { typy: 'Typy · ', propsy: 'Propsy · ', historia: 'Historia · ', model: 'Model · ' }[r] + 'NBAEDGE' : 'NBAEDGE';
    if (top) scrollTo(0, 0);
    page(); status();
  }
  function adopt(d) {
    D = d; PROPS = null; detail.clear();
    D.games.forEach(g => g.ml && Object.assign(judge(g.ml), { hold: g.known === false }));
    // a pick is watched through the token it buys, so "yes" of this small market is the pick itself
    D.picks.forEach(p => { if (p.token) p._m = judge({ kind: p.kind, bid: p.bid, ask: p.ask, model: p.model, w: D.blend[p.kind === 'prop' ? 'props' : p.kind === 'ml' || p.kind === 'spread' ? 'game' : 'total'], fee: p.fee, liquidity: p.liquidity, token: p.token, ref: p.ref }); });
  }
  async function refresh() { try { const d = await getJson('data/index.json'); if (!D || d.generated_at !== D.generated_at) { adopt(d); quietRender(); renew(); } } catch { /* keep what is on the page */ } }

  view.addEventListener('click', e => {
    const step = e.target.closest('[data-step]'), pill = e.target.closest('.pill[data-stat]'), row = e.target.closest('tr[data-row]');
    if (step) { const i = $('input', step.parentElement); i.value = String(Math.round((parse(i.value) + +step.dataset.step) * 2) / 2); setCalc(i); return; }
    if (pill) { ui.stat = pill.dataset.stat; pageProps(); return; }
    const pick = e.target.closest('[data-hist],[data-period]');
    if (pick) { const y = scrollY, k = pick.dataset.hist ? 'hist' : 'period', v = pick.dataset[k]; ui[k] = v; pageHistory(); scrollTo(0, y); $(`[data-${k}="${v}"]`)?.focus({ preventScroll: true }); return; }
    if (row) {
      if (row.dataset.go) { ui.open = +row.dataset.pid; ui.calc['p' + row.dataset.pid] = { stat: row.dataset.stat, line: +row.dataset.line }; location.hash = row.dataset.go; setTimeout(() => $(`tr[data-row="${ui.open}"]`)?.scrollIntoView({ block: 'start' }), 350); return; }
      const id = +row.dataset.row; ui.open = ui.open === id ? null : id; const y = scrollY; render(false); scrollTo(0, y); $(`tr[data-row="${id}"] .namebtn`)?.focus({ preventScroll: true });
    }
  });
  const parse = v => { const x = parseFloat(String(v).replace(',', '.').replace('−', '-').replace('+', '')); return isFinite(x) ? x : 0; };
  function setCalc(el) {
    const box = el.closest('[data-calc]'), id = box.dataset.calc, c = ui.calc[id], g = detail.get(route()[1]); if (!c || !g) return;
    if (id[0] === 'g') { if (el.dataset.k === 'kind') { c.kind = el.value; $('input', box).value = c.line[c.kind]; } else c.line[c.kind] = parse(el.value); $('[data-answers]', box.parentElement).innerHTML = answersGame(g, c); return; }
    const p = [...g.teams.away.players, ...g.teams.home.players].find(x => 'p' + x.pid === id); if (!p) return;
    if (el.dataset.k === 'stat') { c.stat = el.value; c.line = null; } else c.line = Math.max(0, parse(el.value));
    if (el.dataset.k === 'stat') { const panel = box.closest('.panel'); panel.outerHTML = playerPanel(g, p); $(`.panel[data-player="${p.pid}"] select`)?.focus(); return; }
    const panel = box.closest('.panel'); $('[data-answers]', panel).innerHTML = answersPlayer(p, c); const l = $('.last', panel); if (l) { l.nextElementSibling.remove(); l.outerHTML = lastGames(p, c); }
  }
  for (const ev of ['pointermove', 'pointerdown']) view.addEventListener(ev, e => { const c = e.target.closest('[data-curve]'); if (c) pointCurve(c, e.clientX); });
  view.addEventListener('pointerout', e => { const c = e.target.closest('[data-curve]'); if (c && e.pointerType === 'mouse' && !c.contains(e.relatedTarget)) { $('u', c).hidden = $('.tip', c).hidden = true; } });
  view.addEventListener('error', e => { if (e.target.closest?.('.logo')) e.target.remove(); }, true);
  view.addEventListener('change', e => { const t = e.target; if (t.closest('[data-calc]')) setCalc(t); else if (t.id === 'game') { ui.game = t.value; pageProps(); } else if (t.id === 'sort') { ui.sort = t.value; pageProps(); } else if (t.id === 'onlyValue') { ui.value = t.checked; pageProps(); } else if (t.id === 'allLines') { ui.all = t.checked; pageProps(); } });
  view.addEventListener('input', e => { if (e.target.id === 'q') { ui.q = e.target.value; const at = e.target.selectionStart; pageProps().then(() => { const q = $('#q'); if (q) { q.focus(); q.setSelectionRange(at, at); } }); } });
  /* One bubble for the whole page. A mouse gets it over the word, the keyboard on focus, a finger by tapping a word that does nothing else. */
  const hint = (() => {
    const box = $('#hint'); let on = null, timer = 0, at = null, byKey = false;
    const hide = () => { clearTimeout(timer); on?.removeAttribute('aria-describedby'); on = null; byKey = false; box.hidden = true; };
    const show = el => {
      if (on && on !== el) on.removeAttribute('aria-describedby');
      on = el; box.textContent = el.closest('[data-tip]').dataset.tip; box.hidden = false; box.style.left = box.style.top = '0'; el.setAttribute('aria-describedby', 'hint');
      const r = el.getBoundingClientRect(), b = box.getBoundingClientRect(), roof = innerWidth < 860 ? 8 : ($('.bar').contains(el) ? 0 : $('.bar').getBoundingClientRect().bottom + 6), above = r.top - b.height - 8;
      box.style.left = Math.max(8, Math.min(document.documentElement.clientWidth - b.width - 8, r.left + r.width / 2 - b.width / 2)) + 'px'; box.style.top = (above >= roof ? above : r.bottom + 8) + 'px';
    };
    const word = t => t.closest?.('[data-tip]');
    document.addEventListener('pointerover', e => { if (e.pointerType !== 'mouse') return; const el = word(e.target); if (el === on && el) return; clearTimeout(timer); if (!el) { if (!byKey) hide(); return; } const quick = !box.hidden; timer = setTimeout(() => { if (el.isConnected) { byKey = false; show(el); } }, quick ? 60 : 280); });
    document.addEventListener('pointermove', e => { if (e.pointerType === 'mouse') at = [e.clientX, e.clientY]; });
    document.addEventListener('pointerdown', e => { if (e.pointerType === 'mouse') hide(); });
    document.documentElement.addEventListener('pointerleave', hide);
    document.addEventListener('click', e => { if (e.pointerType === 'mouse') return; const el = word(e.target), busy = e.target.closest('a, button, label, select, tr[data-row]'); if (!el || busy && busy.contains(el)) { hide(); return; } if (el === on) hide(); else show(el); });
    document.addEventListener('focusin', e => { const el = e.target; if (el.matches('[tabindex="0"]') && word(el) && el.matches(':focus-visible')) { byKey = true; show(el); } });
    document.addEventListener('focusout', () => { if (byKey) hide(); });
    document.addEventListener('keydown', e => { if (e.key === 'Escape') hide(); });
    addEventListener('scroll', hide, { passive: true, capture: true });
    // new prices redraw the page: the bubble under a resting mouse stays, with the new numbers
    return { hide, again() { if (!on) return; if (on.isConnected) { return; } const el = at && word(document.elementFromPoint(...at) || document.body); hide(); if (el) show(el); } };
  })();
  addEventListener('hashchange', () => { hint.hide(); render(); renew(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { refresh(); renew(); } });

  getJson('data/index.json').then(d => { adopt(d); render(); renew(); setInterval(renew, 60000); setInterval(refresh, 300000); }).catch(() => { view.innerHTML = '<div style="margin-top:28px">' + `<div class="card empty"><strong>Nie udało się wczytać prognoz</strong>Sprawdź połączenie i odśwież stronę.</div></div>`; $('#fresh span').textContent = 'Brak danych'; });
})();
