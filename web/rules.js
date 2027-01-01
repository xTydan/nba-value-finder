/* The betting rules of nbaedge/market.py in the browser, so that renewed prices are judged exactly like on the server.
   tests/test_rules_js.py compares the two. */
(root => {
  'use strict';
  const logit = p => { p = Math.min(.995, Math.max(.005, p)); return Math.log(p / (1 - p)); };
  const blend = (model, market, w) => 1 / (1 + Math.exp(-(w * logit(model) + (1 - w) * logit(market))));
  const cost = (price, rate) => price > 0 && price < 1 ? price + rate * price * (1 - price) : null;
  const lo = p => Math.log(p / (1 - p)), ex = z => 1 / (1 + Math.exp(-z));
  /* What the market thinks (mid), which sides have a real offer (book: both, yes, no), fair chance and the better side; prices are
     those of "yes" (home, over). See polymarket.judge: when only one side is on offer, the chance is read a margin below that offer. */
  function judge(m, rules) {
    m.mid = m.fair = m.best = m.book = null; m.ok = false;
    const bid = m.bid > 0 && m.bid < 1 ? m.bid : null, ask = m.ask > 0 && m.ask < 1 ? m.ask : null, e = 1e-9;
    if (bid != null && ask != null && bid >= ask) return m;
    if (bid != null && ask != null && lo(ask) - lo(bid) <= rules.max_gap + e) { m.book = 'both'; m.mid = ex((lo(ask) + lo(bid)) / 2); }
    else if (ask != null && ask <= 1 - rules.far + e) { m.book = 'yes'; m.mid = ex(lo(ask) - rules.margin); }
    else if (bid != null && bid >= rules.far - e) { m.book = 'no'; m.mid = ex(lo(bid) + rules.margin); }
    else return m;
    m.ok = m.liquidity >= rules.min_liquidity;
    if (!m.ok || m.model == null) return m;
    // the market's opinion: a bookmaker without his margin (ref), on games together with a two-sided book; see market.opinion
    m.fair = blend(m.model, m.ref == null ? m.mid : m.kind === 'prop' || m.book !== 'both' ? m.ref : blend(m.ref, m.mid, .5), m.w);
    for (const [side, p, q, price] of [['yes', m.fair, m.model, m.ask], ['no', 1 - m.fair, 1 - m.model, 1 - m.bid]]) {
      if (m.book !== 'both' && m.book !== side) continue;
      const c = cost(price, m.fee);
      if (c && c < 1 && (!m.best || p - c > m.best.edge)) m.best = { side, price, cost: c, odds: 1 / c, fair: p, model: q, edge: p - c, ev: p / c - 1 };
    }
    return m;
  }
  const isValue = (m, rules, plays = 1) => Boolean(m.best && m.best.edge >= rules.min_edge && m.best.ev >= rules.min_ev && m.best.odds >= rules.min_odds && m.best.odds <= rules.max_odds && m.ref != null && (m.best.side === 'yes' ? m.ref : 1 - m.ref) >= m.best.cost && (m.kind !== 'prop' || plays >= rules.plays));
  /* quarter Kelly in units of 1% of the bankroll */
  function stake(p, c, rules) { const o = 1 / c, k = (p * o - 1) / (o - 1); return Math.min(rules.stake[1], Math.max(rules.stake[0], rules.kelly * k / .01)); }
  const api = { blend, cost, judge, isValue, stake };
  if (typeof module === 'object' && module.exports) module.exports = api; else root.Rules = api;
})(this);
