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
  const STATUS = { Out: 'nie zagra', Doubtful: 'raczej nie zagra', Questionable: 'niepewny', 'Day-To-Day': 'niepewny', Waiting: 'opuścił ostatni mecz', Probable: 'raczej zagra', Available: 'zagra' };
  let D = null, PROPS = null, live = { at: null, ok: null };
  const detail = new Map(), ui = { stat: 'pts', game: '', q: '', value: false, all: false, sort: 'ev', open: null, calc: {} };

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
  const { cost } = Rules, judge = m => Rules.judge(m, D.rules), isValue = (m, plays) => !m.hold && Rules.isValue(m, D.rules, plays), units = p => Rules.stake(p.fair, p.cost, D.rules) * (p.scale ?? 1);
  const PROP = ['pid', 'stat', 'line', 'bid', 'ask', 'model', 'fee', 'liquidity', 'token'];
  const propOf = row => judge({ kind: 'prop', w: D.blend.props, ...Object.fromEntries(PROP.map((k, i) => [k, row[i]])) });
  const yesOdds = m => m && m.ok && m.book !== 'no' ? 1 / cost(m.ask, m.fee) : null, noOdds = m => m && m.ok && m.book !== 'yes' ? 1 / cost(1 - m.bid, m.fee) : null;
  // how far a line is from even; a line without a price has to be clearly closer to win
  const off = m => Math.abs((m.ok ? m.mid : m.model ?? 0) - .5) + (m.ok ? 0 : .08);
  // the market's chance, with a mark when it is read from an offer on one side only
  const marketPct = (m, side = 'yes') => m.ok ? (m.book === 'both' ? '' : '~') + pct(side === 'yes' ? m.mid : 1 - m.mid) : '–';

  // what is bet on, in words. p: kind, line, side, home, away, team, stat, player
  // the same split for narrow tables: [subject, condition]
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

  // ---------------------------------------------------------------- small pieces
  const chip = (v, val, title = '') => v == null ? '<span class="odds none">–</span>' : `<span class="odds${val ? ' val' : ''}"${title ? ` title="${esc(title)}"` : ''}>${odds(v)}</span>`;
  const head = (eyebrow, title, lead = '', right = '') => `<div class="top"><div><p class="eyebrow">${eyebrow}</p><h1>${title}<em>.</em></h1>${lead ? `<p class="lead">${lead}</p>` : ''}</div>${right}</div>`;
  const stat = (label, value, small) => `<div class="stat"><span>${label}</span><strong>${value}</strong><small>${small}</small></div>`;
  const empty = (a, b) => `<div class="card empty"><strong>${a}</strong>${b}</div>`;
  const teamH = (c, extra = '') => `<div class="team-h" style="--c:${T(c).color}"><i></i><h3>${esc(T(c).name)}</h3>${extra}</div>`;

  function gameCard(g) {
    const fav = g.p >= .5 ? 'home' : 'away', v = g.ml && isValue(g.ml) ? g.ml.best.side : null, over = g.state === 'post', started = g.state !== 'pre';
    const row = side => {
      const c = g[side], home = side === 'home', p = home ? g.p : 1 - g.p, o = home ? yesOdds(g.ml) : noOdds(g.ml), val = v === (home ? 'yes' : 'no');
      const pts = started ? `<span class="pt score num">${(home ? g.hs : g.as_) ?? ''}</span>` : `<span class="pt num">${g.home_pts == null ? '' : Math.round(home ? g.home_pts : g.away_pts)}</span>`;
      return `<div class="side${fav === side ? ' fav' : ''}" style="--c:${T(c).color}"><span class="bar5"></span><span class="tn">${esc(T(c).nick)}</span>${pts}<span class="wp num">${g.p == null ? '' : pct(p)}</span><span class="od">${started ? '' : chip(o, val, 'Kurs Polymarket z opłatą')}</span></div>`;
    };
    const sp = g.margin == null ? '' : Math.abs(g.margin) < .5 ? 'wyrównany mecz' : `${esc(T(fav === 'home' ? g.home : g.away).nick)} ${line(-Math.abs(g.margin))}`;
    const right = [over && g.p != null ? `<span class="tag ${(g.hs > g.as_) === (g.p >= .5) ? 'won">trafiony' : 'lost">nietrafiony'}</span>` : '', g.state === 'in' ? `<span class="tag live">trwa${g.clock ? ' · ' + esc(g.clock) : ''}</span>` : '',
      g.picks ? `<span class="tag val">${g.picks} ${plural(g.picks, 'typ', 'typy', 'typów')}</span>` : '', !started && g.doubts ? `<span class="tag doubt">${g.doubts} ${plural(g.doubts, 'niepewny', 'niepewnych', 'niepewnych')}</span>` : ''].join('');
    const body = `<div class="gtop"><b class="num">${time(g.tip)}</b>${over ? '<span>koniec</span>' : ''}<span class="right">${right}</span></div>
      <div class="ghead"><span></span><span></span><span>${started ? 'Wynik' : 'Punkty'}</span><span>${g.p == null ? '' : 'Szansa'}</span><span>${started ? '' : 'Kurs'}</span></div>${row('away')}${row('home')}
      ${g.p == null ? '<p class="gfoot">Ten mecz zaczął się przed pierwszą prognozą.</p>' : `<div class="split"><i style="width:${(1 - g.p) * 100}%;--c:${T(g.away).color}"></i><i style="flex:1;--c:${T(g.home).color}"></i></div><p class="gfoot">Prognoza: ${sp}, suma ${pl(g.total, 1)}</p>`}`;
    return g.detail ? `<a class="game" href="#/mecz/${g.gid}">${body}</a>` : `<div class="game">${body}</div>`;
  }

  // ---------------------------------------------------------------- games
  function pageGames() {
    const next = D.games.filter(g => g.state === 'pre'), active = D.games.filter(g => g.state !== 'post'), over = D.games.filter(g => g.state === 'post' && g.p != null), days = [...new Set(active.map(g => g.date))], r = D.report?.games?.recent, rec = D.record?.picks?.all;
    const value = livePicks().length;
    let h = head('Model kontra Polymarket', 'Mecze NBA', 'Szanse liczone ze składów, które mają zagrać dziś, a nie z samych wyników drużyn.');
    h += `<div class="stats">${stat('Prognozy', next.length, plural(next.length, 'nadchodzący mecz', 'nadchodzące mecze', 'nadchodzących meczów'))}${stat('Typy z value', value, value ? 'przy obecnych kursach' : 'teraz żadnego')}
      ${r ? stat('Trafieni zwycięzcy', pct(r.model.accuracy, 1), `test na ${pl(r.model.games)} meczach od 2024 r.`) : stat('Mecze w bazie', pl(D.games_known), 'od 2016 r.')}
      ${rec ? stat('Wynik typów', spct(rec.roi), `${rec.bets} ${plural(rec.bets, 'typ', 'typy', 'typów')}, stawka 1 j.`) : stat('Wynik typów', '–', 'pierwsze rozliczenia po meczach')}</div>`;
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
    const side = k => { const t = g.teams[k], c = T(t.code); return `<div class="t"><span class="city">${esc(c.city)}</span><span class="nick">${esc(c.nick)}</span><span class="rec">${t.record.w}–${t.record.l}${t.b2b ? ' · drugi mecz z rzędu' : ''}</span><span class="pts num">${Math.round(k === 'home' ? g.home_pts : g.away_pts)}</span></div>`; };
    let h = `<a class="back" href="#/">← Mecze</a><div class="card" style="margin-top:12px"><div class="gtop"><b class="num">${time(g.tip)}</b><span>${dmy(g.tip)}</span><span class="right">${state === 'in' ? `<span class="tag live">trwa · ${as_}:${hs}</span>` : state === 'post' ? `<span class="tag">koniec · ${as_}:${hs}</span>` : ''}</span></div>
      <div class="duel">${side('away')}<span class="mid">prognoza<br>wyniku</span>${side('home')}</div>
      <div class="big num"><span>${pct(1 - g.p)}</span><span>${pct(g.p)}</span></div><div class="split"><i style="width:${(1 - g.p) * 100}%;--c:${T(g.away).color}"></i><i style="flex:1;--c:${T(g.home).color}"></i></div>
      <div class="facts"><div><span>Przewaga</span><b>${Math.abs(g.margin) < .05 ? 'remis' : esc((g.margin > 0 ? g.home : g.away)) + ' ' + line(-Math.abs(g.margin))}</b></div><div><span>Suma</span><b>${pl(g.total, 1)}</b></div><div><span>Tempo</span><b>${pl(g.pace, 1)}</b></div></div>
      ${live_ ? '<p class="note">Prognoza z ostatniej chwili przed meczem. W trakcie gry się nie zmienia.</p>' : g.known === false ? '<p class="note">NBA nie podała jeszcze raportu o kontuzjach na ten mecz, więc skład jest przybliżony. Typy pojawią się po raporcie: zwykle wieczorem dzień przed meczem, a gdy któraś drużyna gra dzień po dniu, w dniu gry.</p>' : ''}</div>
      <nav class="subtabs" aria-label="Części analizy">${tabs.map(([k, n]) => `<a href="#/mecz/${id}/${k}" class="${k === tab ? 'on' : ''}"${k === tab ? ' aria-current="page"' : ''}>${n}</a>`).join('')}</nav>`;
    h += tab === 'zawodnicy' ? tabPlayers(g) : tab === 'propsy' ? tabProps(g) : tabGame(g, state);
    view.innerHTML = h;
  }

  function tabGame(g, state) {
    const A = g.teams.away, H = g.teams.home, picks = state === 'pre' ? livePicks().filter(p => p.gid === g.gid) : [];
    const cmp = (label, a, b, high = true, f = v => pl(v, 1)) => `<div class="cmp"><b class="${(a > b) === high || a === b ? '' : 'dim'}">${f(a)}</b><span>${label}</span><b class="${(b > a) === high || a === b ? '' : 'dim'}">${f(b)}</b></div>`;
    const wins = t => t.record.last.filter(x => x[3] > x[4]).length;
    const strength = `<div class="card"><h3>Siła składów na ten mecz</h3><p class="sub">Punkty na 100 akcji względem przeciętnej drużyny, z uwzględnieniem nieobecnych.</p><div style="margin-top:8px"><div class="cmp"><b>${g.away}</b><span></span><b>${g.home}</b></div>${cmp('Razem', A.rating, H.rating, true, v => signed(v))}${cmp('Atak', A.offence, H.offence, true, v => signed(v))}${cmp('Obrona', A.defence, H.defence, true, v => signed(v))}${cmp('Dni od ostatniego meczu', A.rest, H.rest, true, v => v >= 10 ? '10+' : pl(v))}${cmp('Wygrane w ostatnich 10', wins(A), wins(H), true, v => pl(v))}</div></div>`;
    const people = k => { const t = g.teams[k], doubt = t.players.filter(p => p.doubt), out = t.out.filter(p => p.status !== 'None'); const row = (p, tag, cls) => `<div class="out"><div><b>${esc(p.name)}</b>${p.why ? `<small>${esc(p.why)}</small>` : ''}</div><span><span class="tag ${cls}">${tag}</span></span></div>`;
      return `<div class="card">${teamH(t.code)}<div style="margin-top:8px">${doubt.map(p => row(p, `${STATUS[p.status] || 'niepewny'}, ${pct(p.plays)}`, 'doubt')).join('')}${out.map(p => row(p, STATUS[p.status] || 'nie zagra', '')).join('') || (doubt.length ? '' : '<p class="sub">Nikt nie jest zgłoszony jako nieobecny.</p>')}</div></div>`; };
    return `${picks.length ? picks.map(pickCard).join('') + '<div style="height:16px"></div>' : ''}${gameMarkets(g)}<div class="grid">${strength}${calcGame(g)}</div><div class="day"><h2>Nieobecni i niepewni</h2><span>model liczy mecz osobno dla każdego wariantu składu</span></div><div class="grid">${people('away')}${people('home')}</div>`;
  }

  function gameMarkets(g) {
    const rows = [market(g, 'ml', 0), market(g, 'spread', g.margin), market(g, 'total', g.total), market(g, 'team_total', g.away_pts, m => m.team === g.away), market(g, 'team_total', g.home_pts, m => m.team === g.home)].filter(Boolean);
    if (!rows.length) return `<div class="card empty" style="margin-bottom:16px"><strong>Brak kursów Polymarket na ten mecz</strong>Prognoza działa bez nich, value pojawi się, gdy rynek ruszy.</div>`;
    const tr = (m, side) => { const b = m.ok ? { yes: [m.model, m.fair, yesOdds(m)], no: [1 - m.model, 1 - m.fair, noOdds(m)] }[side] : [side === 'yes' ? m.model : 1 - m.model, null, null], val = isValue(m) && m.best.side === side;
      const [a, c] = betParts({ ...m, side, home: g.home, away: g.away });
      return `<tr><td>${esc(a)}${c ? `<br><b>${c}</b>` : ''}</td><td><b>${pct(b[0])}</b></td><td>${marketPct(m, side)}</td><td class="wide">${pct(b[1])}</td><td>${chip(b[2], val)}</td><td class="${val ? 'pos' : 'dim'}">${b[2] == null ? 'brak' : spct(b[1] * b[2] - 1)}</td></tr>`; };
    return `<div class="card" style="margin-bottom:16px"><h3>Kursy na mecz</h3><p class="sub">Najbliższe linie. Kurs zawiera opłatę Polymarket. ${live.at ? 'Ceny z ' + live.at.toLocaleTimeString('pl-PL', { hour: '2-digit', minute: '2-digit' }) + '.' : ''}</p><div class="scroll"><table><thead><tr><th>Zakład</th><th>Model</th><th>Rynek</th><th class="wide">Razem</th><th>Kurs</th><th>Zysk</th></tr></thead><tbody>${rows.map(m => tr(m, 'yes') + tr(m, 'no')).join('')}</tbody></table></div></div>`;
  }

  function calcGame(g) {
    const c = ui.calc['g' + g.gid] ??= { kind: 'margin', line: { margin: -(Math.round(g.margin) + .5), total: Math.round(g.total) + .5, home: Math.round(g.home_pts) + .5, away: Math.round(g.away_pts) + .5 } };
    const kinds = { margin: 'Handicap: ' + T(g.home).nick, total: 'Suma punktów', home: 'Punkty: ' + T(g.home).nick, away: 'Punkty: ' + T(g.away).nick };
    return `<div class="card" id="calc"><h3>Twoja linia</h3><p class="sub">Sprawdź dowolny handicap albo sumę, na przykład z innego bukmachera.</p>
      <div class="calc" data-calc="g${g.gid}"><select aria-label="Rodzaj zakładu" data-k="kind">${Object.entries(kinds).map(([k, n]) => `<option value="${k}"${k === c.kind ? ' selected' : ''}>${esc(n)}</option>`).join('')}</select>${stepper(c.line[c.kind], true)}</div><div class="answers" data-answers>${answersGame(g, c)}</div></div>`;
  }
  const stepper = (v, neg) => `<button class="step" data-step="-1" aria-label="Mniej">−</button><input type="text" inputmode="${neg ? 'text' : 'decimal'}" data-k="line" aria-label="Linia" value="${String(v)}"><button class="step" data-step="1" aria-label="Więcej">+</button>`;
  // a whole-number line that is hit exactly gives the stake back, so the fair odds compare winning with losing only
  const answers = (over, win, under, lose) => [[over, win, lose], [under, lose, win]].map(([label, p, q], i) => `<div class="${(i ? p > q : p >= q) ? 'lead2' : ''}"><span>${label}</span><b class="num">${pct(p, 1)}</b><small>uczciwy kurs ${p > .001 ? odds(1 + q / p) : '–'}</small></div>`).join('') + (win + lose < .9985 ? `<p class="sub" style="grid-column:1/-1">Dokładnie tyle: ${pct(1 - win - lose, 1)}, zwrot stawki.</p>` : '');
  function answersGame(g, c) {
    const l = c.line[c.kind], half = l === Math.floor(l) ? .5 : 0, t = g.chance[c.kind];
    if (c.kind !== 'margin') return answers('Powyżej ' + l, more(t, l + half), 'Poniżej ' + l, 1 - more(t, l - half));
    return answers(`${esc(T(g.home).nick)} ${line(l)}`, more(t, -l + half), `${esc(T(g.away).nick)} ${line(-l)}`, 1 - more(t, -l - half));
  }

  // ---------------------------------------------------------------- players of a game
  const COLS = ['pts', 'reb', 'ast', 'fg3m', 'stl', 'blk', 'tov'];
  function tabPlayers(g) {
    const table = k => { const t = g.teams[k]; return `<div class="card">${teamH(t.code)}<p class="sub">Średnie, jeśli zagra. Dotknij zawodnika, żeby sprawdzić linie.</p><div class="scroll"><table><thead><tr><th>Zawodnik</th><th>Min</th>${COLS.map((c, i) => `<th${i > 3 ? ' class="wide"' : ''} title="${STAT[c][0]}">${STAT[c][1]}</th>`).join('')}</tr></thead><tbody>${t.players.filter(p => p.p).map(p => {
      const open = ui.open === p.pid; return `<tr data-row="${p.pid}" class="${open ? 'open' : ''}"><td><span class="who"><button class="namebtn" aria-expanded="${open}">${esc(p.name)}</button>${p.doubt ? `<small>${STATUS[p.status] || 'niepewny'}, szansa na grę ${pct(p.plays)}</small>` : ''}</span></td><td>${Math.round(p.min)}</td>${COLS.map((c, i) => `<td${i > 3 ? ' class="wide"' : ''}>${c === 'pts' ? '<b>' : ''}${pl(p.avg[c], 1)}${c === 'pts' ? '</b>' : ''}</td>`).join('')}</tr>${open ? `<tr><td class="cell" colspan="9">${playerPanel(g, p)}</td></tr>` : ''}`; }).join('')}</tbody></table></div></div>`; };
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
    return `<div class="last" role="img" aria-label="Ostatnie mecze: ${v.join(', ')}">${v.map((x, i) => `<span class="c${x > c.line ? ' over' : ''}" title="${esc(dmy(g[i][0]))} ${g[i][2] ? 'z' : 'w'} ${g[i][1]}, ${g[i][3]} min"><b>${x}</b><i style="height:${x / top * area}px"></i><em>${g[i][1]}</em></span>`).join('')}<span class="ln" style="bottom:${21 + c.line / top * area}px"></span></div><p class="sub">Powyżej linii w ${n} z ${v.length} ostatnich meczów. Sama ta liczba słabo przewiduje, model patrzy szerzej.</p>`;
  }

  // ---------------------------------------------------------------- props
  function propTable(rows, names = true) {
    if (!rows.length) return '';
    return `<div class="scroll"><table><thead><tr><th>${names ? 'Zawodnik' : 'Linia'}</th><th class="wide">Średnia</th><th>Model</th><th class="wide">Rynek</th><th>Pow.</th><th>Pon.</th><th>Zysk</th></tr></thead><tbody>${rows.map(m => {
      const p = m._p || m, plays = p.plays ?? 1, v = isValue(m, plays), b = m.best, avg = m._p ? m._p.avg[m.stat] : m.avg;
      const label = `${STAT[m.stat][0]} ${m.line.toFixed(1)}`;
      return `<tr${names ? ` data-go="#/mecz/${m.gid}/zawodnicy" data-pid="${m.pid}" data-stat="${m.stat}" data-line="${m.line}" data-row` : ''}><td>${names ? `<span class="who"><b>${esc(m.name)}</b><small>${m.pteam}, ${label.toLowerCase()}<span class="thin">, śr. ${pl(avg, 1)}</span></small></span>` : label}</td><td class="wide">${pl(avg, 1)}</td><td><b>${pct(m.model)}</b></td><td class="wide">${marketPct(m)}</td><td>${chip(yesOdds(m), v && b.side === 'yes')}</td><td>${chip(noOdds(m), v && b.side === 'no')}</td><td class="${v ? 'pos' : 'dim'}">${b ? spct(b.ev) : 'brak'}</td></tr>`; }).join('')}</tbody></table></div>`;
  }
  const note = '<p class="note">Model i rynek pokazują szansę na wynik powyżej linii. Zawodnik, który nie zagra, przegrywa na Polymarket każde „powyżej”, dlatego szansa zawiera też ryzyko nieobecności. Zwykle da się tam kupić tylko „powyżej”, stąd puste „Pon.”. Szansa rynku ze znakiem ~ to wtedy cena bez typowego narzutu sprzedawcy. „Brak” oznacza, że nie ma ceny, której można ufać.</p>';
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
      <select id="sort" aria-label="Kolejność">${[['ev', 'Najlepsza cena'], ['model', 'Najpewniejsze'], ['avg', 'Najwyższa średnia']].map(([k, n]) => `<option value="${k}"${ui.sort === k ? ' selected' : ''}>${n}</option>`).join('')}</select>
      <label class="check"><input type="checkbox" id="onlyValue"${ui.value ? ' checked' : ''}>Tylko value</label><label class="check"><input type="checkbox" id="allLines"${ui.all ? ' checked' : ''}>Wszystkie linie</label></div>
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
    return `<article class="card pick"><div><p class="what">${esc(betName(p))}</p><p class="where"><a href="#/mecz/${p.gid}">${esc(T(p.away).nick)} – ${esc(T(p.home).nick)}</a>, ${dmy(p.tip)} ${time(p.tip)}${extra ? '<br>' + extra : ''}</p></div>
      <div class="price"><b class="num">${odds(1 / p.cost)}</b><small>kurs z opłatą</small></div>
      <div class="row3 num"><div><span>Zysk</span><b class="pos">${spct(p.ev)}</b></div><div><span>Model</span><b>${pct(p.model)}</b></div><div><span>Rynek</span><b>${p._m && p._m.book === 'yes' ? '~' : ''}${pct(p.mid)}</b></div><div><span>Razem</span><b>${pct(p.fair)}</b></div><div><span>Stawka</span><b>${pl(units(p), 1)} j.</b></div></div>
      <div class="go"><span>Warto do ceny ${pl(p.limit * 100, 1)}¢${p.depth != null ? `, dostępne za ok. $${pl(p.depth)}` : ''}</span>${p.url ? `<a class="btn" href="${esc(p.url)}" target="_blank" rel="noopener">Otwórz Polymarket</a>` : ''}</div></article>`;
  }
  function pagePicks() {
    const list = livePicks(), r = D.rules, w = D.blend;
    view.innerHTML = head('Model kontra rynek', 'Typy z value', 'Zakłady, w których cena na Polymarket jest niższa niż uczciwa szansa.' + (list.length ? ` Teraz ${list.length} ${plural(list.length, 'typ', 'typy', 'typów')}, razem ${pl(list.reduce((n, p) => n + units(p), 0), 0)} j.` : '')) + (list.length ? list.map(pickCard).join('') : empty('Teraz żaden kurs nie daje value', 'To częste: rynek NBA jest mocny. Lista odświeża się sama, najwięcej dzieje się po ogłoszeniu składów.')) +
      `<div class="card" style="margin-top:16px"><h3>Skąd biorą się typy</h3><ol class="steps"><li><div><b>Uczciwa szansa („Razem”)</b><p>Model i rynek połączone w jedną liczbę. Waga modelu to ${pct(w.game)} przy meczach i ${pct(w.props)} przy propsach. W testach taka mieszanka przewidywała lepiej niż sam model i sam rynek.</p></div></li><li><div><b>Zysk</b><p>Średni wynik zakładu za 1 zł stawki, gdyby uczciwa szansa była dokładna. Pojedynczy typ wciąż często przegrywa.</p></div></li><li><div><b>Pełny koszt</b><p>Najlepsza cena w arkuszu plus opłata Polymarket (do 1,25¢ za udział).</p></div></li><li><div><b>Znany skład</b><p>Typ powstaje dopiero, gdy NBA poda raport o kontuzjach obu drużyn: zwykle wieczorem dzień przed meczem, a gdy któraś gra dzień po dniu, w dniu gry. Propsy Polymarket wystawia rano w dniu meczu. Bez raportu rynek wie o składach więcej niż model.</p></div></li><li><div><b>Zapas</b><p>Typ musi mieć co najmniej ${pl(r.min_edge * 100)} punkty procentowe przewagi, kurs do ${odds(r.max_odds)} i rynek, na którym da się kupić. Z linii jednego zawodnika zostaje najlepsza.</p></div></li><li><div><b>Stawka</b><p>Jedna czwarta stawki Kelly'ego, najwyżej ${pl(r.stake[1])} jednostki na typ i ok. ${pl(r.night)} na całą noc. Jednostka to 1% budżetu.</p></div></li></ol></div>`;
  }

  // ---------------------------------------------------------------- history
  function pageHistory() {
    const r = D.record || {}, a = r.picks?.all, done = D.history.picks.filter(p => p.status !== 'pending'), open = D.history.picks.filter(p => p.status === 'pending');
    const kind = (n, x) => x ? `<tr><td>${n}</td><td>${x.bets}</td><td>${pct(x.won / x.bets)}</td><td class="${x.roi >= 0 ? 'pos' : 'neg'}">${spct(x.roi)}</td><td class="wide ${x.roi_units >= 0 ? 'pos' : 'neg'}">${spct(x.roi_units)}</td><td>${x.clv == null ? '–' : spct(x.clv)}</td></tr>` : '';
    const row = p => `<tr><td><span class="who"><b>${esc(betName(p))}</b><small>${p.away} – ${p.home}, ${dmy(p.tip)}${p.actual != null ? ', wynik ' + p.actual : p.score && p.kind !== 'prop' ? ', wynik ' + p.score.replace('-', ':') : p.status !== 'pending' && p.status !== 'void' && p.kind === 'prop' ? ', nie zagrał' : ''}</small></span></td><td>${odds(1 / p.cost)}</td><td class="wide">${pl(p.units, 1)} j.</td><td>${{ won: '<span class="tag won">trafiony</span>', lost: '<span class="tag lost">nietrafiony</span>', void: '<span class="tag">zwrot</span>', pending: '<span class="tag">czeka</span>' }[p.status]}</td><td class="${p.profit > 0 ? 'pos' : p.profit < 0 ? 'neg' : 'dim'}">${p.status === 'pending' ? '' : signed(p.profit, 2)}</td></tr>`;
    const table = list => `<div class="scroll"><table><thead><tr><th>Typ</th><th>Kurs</th><th class="wide">Stawka</th><th>Wynik</th><th>Zysk</th></tr></thead><tbody>${list.map(row).join('')}</tbody></table></div>`;
    let h = head('Każda prognoza zapisana przed meczem', 'Historia', 'Typ liczy się od chwili, gdy pierwszy raz pojawił się na liście, po kursie z tej chwili.');
    h += `<div class="stats">${a ? stat('Rozliczone typy', a.bets, `${pct(a.won / a.bets)} trafionych`) + stat('Zwrot, stawka 1 j.', spct(a.roi), signed(a.profit, 2) + ' j.') + stat('Zwrot, stawki Kelly', spct(a.roi_units), signed(a.profit_units, 2) + ' j.') : stat('Rozliczone typy', 0, open.length + ' czeka na wynik') + stat('Zwrot', '–', 'po pierwszych meczach') + stat('Zwrot, stawki Kelly', '–', 'po pierwszych meczach')}${r.games ? stat('Trafieni zwycięzcy', pct(r.accuracy, 1), `${r.games} ${plural(r.games, 'mecz', 'mecze', 'meczów')} na żywo`) : stat('Trafieni zwycięzcy', '–', 'liczone od uruchomienia')}</div><div style="height:16px"></div>`;
    if (a) h += `<div class="card"><h3>Według rodzaju</h3><p class="sub">CLV pokazuje, o ile lepsza była cena typu od ostatniej ceny przed meczem.</p><div class="scroll"><table><thead><tr><th></th><th>Typy</th><th>Trafione</th><th>Zwrot</th><th class="wide">Zwrot Kelly</th><th>CLV</th></tr></thead><tbody>${kind('Razem', a)}${kind('Propsy', r.picks.props)}${kind('Mecze', r.picks.games)}</tbody></table></div></div>`;
    if (r.priced || r.lines) h += `<div class="card"><h3>Model, rynek i mieszanka</h3><p class="sub">Średni błąd prognoz (log loss) na tych samych zakładach. Mniej znaczy lepiej.</p><div class="scroll"><table><thead><tr><th></th><th>Liczba</th><th>Model</th><th>Rynek</th><th>Razem</th></tr></thead><tbody>${r.priced ? `<tr><td>Zwycięzcy meczów</td><td>${pl(r.priced.games)}</td><td>${pl(r.priced.model, 4)}</td><td>${pl(r.priced.market, 4)}</td><td>${pl(r.priced.fair, 4)}</td></tr>` : ''}${r.lines ? `<tr><td>Linie propsów</td><td>${pl(r.lines.lines)}</td><td>${pl(r.lines.model, 4)}</td><td>${pl(r.lines.market, 4)}</td><td>${pl(r.lines.fair, 4)}</td></tr>` : ''}</tbody></table></div></div>`;
    if (open.length) h += `<div class="card"><h3>Czekają na mecz</h3>${table(open)}</div>`;
    h += done.length ? `<div class="card"><h3>Rozliczone typy</h3>${table(done.slice(0, 150))}</div>` : '';
    if (D.history.games.length) h += `<div class="card"><h3>Mecze</h3><div class="scroll"><table><thead><tr><th>Mecz</th><th>Prognoza</th><th>Wynik</th><th>Zwycięzca</th></tr></thead><tbody>${D.history.games.slice(0, 150).map(g => `<tr><td><span class="who"><b>${esc(T(g.away).nick)} – ${esc(T(g.home).nick)}</b><small>${dmy(g.tip)}</small></span></td><td>${g.p >= .5 ? g.home : g.away} ${pct(Math.max(g.p, 1 - g.p))}</td><td>${g.as_}:${g.hs}</td><td>${g.correct ? '<span class="tag won">trafiony</span>' : '<span class="tag lost">nietrafiony</span>'}</td></tr>`).join('')}</tbody></table></div></div>`;
    else if (!done.length && !open.length) h += empty('Historia zaczyna się dziś', 'Prognozy zapisują się przed każdym meczem i rozliczają po końcowym gwizdku.');
    view.innerHTML = h;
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
    h += g ? `<div class="card"><h3>Zwycięzcy meczów</h3><p class="sub">${pl(g.model.games)} meczów od sezonu 2024/25. Log loss i Brier: mniej znaczy lepiej.</p><div class="scroll"><table><thead><tr><th></th><th>Trafność</th><th>Log loss</th><th>Brier</th></tr></thead><tbody>${tr('<b>Model</b>', g.model)}${tr('Elo (prosty ranking)', g.elo)}${tr('Kurs zamknięcia bukmacherów', g.market)}${tr('Model + rynek', g.fair)}</tbody></table></div>
      <p class="note">Średni błąd przewagi: model ${pl(g.margin_mae, 2)} pkt, bukmacherzy ${pl(g.market_margin_mae, 2)} pkt. Rynek jest minimalnie lepszy od samego modelu, ale razem są lepsi od niego.${all ? ` Od 2019 r. to samo na ${pl(all.model.games)} meczach: trafność ${pct(all.model.accuracy, 1)}.` : ''}</p>
      ${R.calibration ? `<h3 style="margin-top:20px">Czy 70% znaczy 70%</h3><p class="sub">Pasek: jak często faworyt wygrał. Kreska: ile dawał mu model.</p>${bars(R.calibration, 'games')}` : ''}</div></div>` : '</div>';
    const st = R.stats;
    if (st) h += `<div class="card"><h3>Statystyki zawodników</h3><p class="sub">Średni błąd prognozy obok średniej z ostatnich 10 meczów. Kalibracja: o ile szanse na linie różniły się od rzeczywistości w dwóch ostatnich sezonach i obecnym.</p><div class="scroll"><table><thead><tr><th>Statystyka</th><th class="wide">Mecze</th><th>Model</th><th>Śr. z 10</th><th>Lepiej o</th><th class="wide">Kalibracja</th></tr></thead><tbody>${Object.keys(STAT).filter(s => st[s]).map(s => `<tr><td>${STAT[s][0]}</td><td class="wide">${pl(st[s].games)}</td><td><b>${pl(st[s].rmse, 2)}</b></td><td>${pl(st[s].last10_rmse, 2)}</td><td class="pos">${pl((1 - st[s].rmse / st[s].last10_rmse) * 100, 1)}%</td><td class="wide">±${pl(st[s].calibration_error * 100, 1)} pkt proc.</td></tr>`).join('')}</tbody></table></div></div>`;
    if (R.archive) h += archive(R.archive);
    h += `<div class="card"><h3>Siła drużyn</h3><p class="sub">Punkty na 100 akcji względem przeciętnej drużyny. „Dziś” uwzględnia skład na najbliższy mecz.</p><div class="scroll"><table><thead><tr><th>Drużyna</th><th class="wide">Bilans</th><th>Razem</th><th>Atak</th><th>Obrona</th><th class="wide">Tempo</th><th>Dziś</th></tr></thead><tbody>${D.ratings.map((t, i) => `<tr><td>${i + 1}. <b>${esc(T(t.code).nick)}</b></td><td class="wide">${t.w}–${t.l}</td><td><b>${signed(t.rating)}</b></td><td>${signed(t.offence)}</td><td>${signed(t.defence)}</td><td class="wide">${pl(t.pace, 1)}</td><td>${t.today == null ? '–' : signed(t.today)}</td></tr>`).join('')}</tbody></table></div></div>`;
    h += `<div class="card"><h3>Źródła danych</h3><p class="sub">Stan z ostatniego odświeżenia, ${ago(D.generated_at)}. Model wyuczony ${dmy(D.trained_at)}.</p><div style="margin-top:8px">${D.sources.map(s => `<div class="src${s.ok ? '' : ' bad'}"><i></i><div><b>${esc(s.name)}</b> <span>${esc(s.note)}</span></div></div>`).join('')}</div></div>`;
    view.innerHTML = h;
  }
  const archive = a => `<div class="card"><h3>Test na prawdziwych liniach bukmacherów</h3><p class="sub">${pl(a.lines)} propsów zapisanych przez poprzednią wersję serwisu (${dmy(a.from + 'T12:00:00Z')} – ${dmy(a.to + 'T12:00:00Z')}), policzonych jeszcze raz wyłącznie z tego, co było wiadomo w chwili zapisu kursu.</p><div class="scroll"><table><thead><tr><th></th><th>Log loss</th></tr></thead><tbody><tr><td>Model</td><td>${pl(a.log_loss.model, 4)}</td></tr><tr><td>Bukmacher</td><td>${pl(a.log_loss.bookmaker, 4)}</td></tr><tr><td><b>Model + bukmacher</b></td><td><b>${pl(a.log_loss.blend, 4)}</b></td></tr></tbody></table></div>${a.note ? `<p class="note">${esc(a.note)}</p>` : ''}</div>`;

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
  function quietRender() { const el = document.activeElement; if (el && view.contains(el) && /INPUT|SELECT/.test(el.tagName)) return; const y = scrollY; render(false); scrollTo(0, y); }

  // ---------------------------------------------------------------- frame
  async function getJson(url) { const r = await fetch(url, { cache: 'no-cache' }); if (!r.ok) throw new Error(r.status); return r.json(); }
  const route = () => decodeURIComponent(location.hash.replace(/^#\/?/, '')).split('/').filter(Boolean).concat('').slice(0, 4);
  function status() {
    const m = (Date.now() - new Date(D.generated_at)) / 60000, old = m > 120, el = $('#fresh'); el.className = 'fresh ' + (old ? 'old' : 'ok'); el.title = 'Ostatnie przeliczenie modelu'; $('span', el).textContent = (innerWidth < 860 ? '' : 'Model: ') + ago(D.generated_at);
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
    D.picks.forEach(p => { if (p.token) p._m = judge({ kind: p.kind, bid: p.bid, ask: p.ask, model: p.model, w: D.blend[p.kind === 'prop' ? 'props' : p.kind === 'ml' || p.kind === 'spread' ? 'game' : 'total'], fee: p.fee, liquidity: p.liquidity, token: p.token }); });
  }
  async function refresh() { try { const d = await getJson('data/index.json'); if (!D || d.generated_at !== D.generated_at) { adopt(d); quietRender(); renew(); } } catch { /* keep what is on the page */ } }

  view.addEventListener('click', e => {
    const step = e.target.closest('[data-step]'), pill = e.target.closest('.pill[data-stat]'), row = e.target.closest('tr[data-row]');
    if (step) { const i = $('input', step.parentElement); i.value = String(Math.round((parse(i.value) + +step.dataset.step) * 2) / 2); setCalc(i); return; }
    if (pill) { ui.stat = pill.dataset.stat; pageProps(); return; }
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
  view.addEventListener('change', e => { const t = e.target; if (t.closest('[data-calc]')) setCalc(t); else if (t.id === 'game') { ui.game = t.value; pageProps(); } else if (t.id === 'sort') { ui.sort = t.value; pageProps(); } else if (t.id === 'onlyValue') { ui.value = t.checked; pageProps(); } else if (t.id === 'allLines') { ui.all = t.checked; pageProps(); } });
  view.addEventListener('input', e => { if (e.target.id === 'q') { ui.q = e.target.value; const at = e.target.selectionStart; pageProps().then(() => { const q = $('#q'); if (q) { q.focus(); q.setSelectionRange(at, at); } }); } });
  addEventListener('hashchange', () => { render(); renew(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { refresh(); renew(); } });

  getJson('data/index.json').then(d => { adopt(d); render(); renew(); setInterval(renew, 60000); setInterval(refresh, 300000); }).catch(() => { view.innerHTML = '<div style="margin-top:28px">' + `<div class="card empty"><strong>Nie udało się wczytać prognoz</strong>Sprawdź połączenie i odśwież stronę.</div></div>`; $('#fresh span').textContent = 'Brak danych'; });
})();
