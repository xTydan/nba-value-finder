/* The betting rules of nbaedge/market.py in the browser, so that renewed prices are judged exactly like on the server.
   tests/test_rules_js.py compares the two. */
(root => {
  'use strict';
  const logit = p => { p = Math.min(.995, Math.max(.005, p)); return Math.log(p / (1 - p)); };
  const blend = (model, market, w) => 1 / (1 + Math.exp(-(w * logit(model) + (1 - w) * logit(market))));
  const cost = (price, rate) => price > 0 && price < 1 ? price + rate * price * (1 - price) : null;
  /* middle of the book, fair chance and the better side of a market; prices are those of "yes" (home, over) */
  function judge(m, rules) {
    m.mid = m.spread = m.fair = m.best = null; m.ok = false;
    if (m.bid == null || m.ask == null || m.bid >= m.ask) return m;
    m.mid = (m.bid + m.ask) / 2; m.spread = m.ask - m.bid;
    m.ok = m.spread <= rules.max_spread + 1e-9 && m.liquidity >= rules.min_liquidity;
    if (!m.ok || m.model == null) return m;
    m.fair = blend(m.model, m.mid, m.w);
    for (const [side, p, q, price] of [['yes', m.fair, m.model, m.ask], ['no', 1 - m.fair, 1 - m.model, 1 - m.bid]]) {
      const c = cost(price, m.fee);
      if (c && c < 1 && (!m.best || p - c > m.best.edge)) m.best = { side, price, cost: c, odds: 1 / c, fair: p, model: q, edge: p - c, ev: p / c - 1 };
    }
    return m;
  }
  const isValue = (m, rules, plays = 1) => Boolean(m.best && m.best.edge >= rules.min_edge && m.best.odds >= rules.min_odds && m.best.odds <= rules.max_odds && (m.kind !== 'prop' || plays >= rules.plays));
  /* quarter Kelly in units of 1% of the bankroll */
  function stake(p, c, rules) { const o = 1 / c, k = (p * o - 1) / (o - 1); return Math.min(rules.stake[1], Math.max(rules.stake[0], rules.kelly * k / .01)); }
  const api = { blend, cost, judge, isValue, stake };
  if (typeof module === 'object' && module.exports) module.exports = api; else root.Rules = api;
})(this);
