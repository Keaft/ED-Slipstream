// Zoomable credits-over-time chart for the Ledger tab.
//
// Two zoom controls are miniature copies of the data: a timeline strip under the chart
// (the whole history) and a height strip beside it (all values in view). A blue window
// in each marks what the main chart shows: drag it to pan, drag its edges to zoom,
// click outside it to jump there. Hand-built SVG, no chart library.
//
// Data is one value per hour ("step"). State:
//   zw   = [a, b]     the steps in view (fractional indices into 0..N-1)
//   zy   = [lo, hi]   height window, or null = fit to the data in view
//   hist = earlier {zw, zy}, for Back (only deliberate zooms push)
// Values are handled in "plot space": plain credits, or log10(credits) when Log is on.
// Every control goes through zSet / vSet / zAt, which do all the clamping.
(function () {
  'use strict';
  const PADL = 72, PADR = 58, STRIP_W = 40;              // shared by chart, flow panel and timeline
  const TOP = 8, MAIN_H = 300;                           // main panel
  const FLOW_T = TOP + MAIN_H + 30, FLOW_H = 110;        // flow panel
  const AXIS_Y = FLOW_T + FLOW_H + 18;                   // date labels
  const TL_T = AXIS_Y + 12, TL_H = 40;                   // timeline strip
  const H = TL_T + TL_H + 4;
  const MIN_STEPS = 6;                                   // smallest time window: 6 hours
  const HIST_MAX = 20;
  const COLORS = { line: '#3987e5', inflow: '#199e70', outflow: '#d95926', ship: '#9085e9', rebuy: '#d55181', carrier: '#c98500' };
  const FLAG_NAMES = { ship: 'Ship bought / sold', rebuy: 'Rebuy', carrier: 'Carrier' };

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  function compact(n) {
    if (n == null || !isFinite(n)) return '—';
    const a = Math.abs(n), s = n < 0 ? '−' : '';
    if (a >= 1e9) return s + +(a / 1e9).toFixed(a >= 1e10 ? 1 : 2) + 'B';
    if (a >= 1e6) return s + +(a / 1e6).toFixed(a >= 1e8 ? 0 : 1) + 'M';
    if (a >= 1e3) return s + +(a / 1e3).toFixed(a >= 1e5 ? 0 : 1) + 'k';
    return s + Math.round(a);
  }
  const fmtCr = n => Math.round(n).toLocaleString() + ' cr';
  const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const store = {
    get(k, d) { try { const v = localStorage.getItem('edlb.chart.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem('edlb.chart.' + k, JSON.stringify(v)); } catch { /* private mode */ } },
  };

  // Indices of a sorted [[i, ...], ...] list that fall inside [a, b]
  function sliceSparse(list, a, b) {
    let lo = 0, hi = list.length;
    while (lo < hi) { const m = (lo + hi) >> 1; if (list[m][0] < a) lo = m + 1; else hi = m; }
    const out = [];
    for (let k = lo; k < list.length && list[k][0] <= b; k++) out.push(list[k]);
    return out;
  }

  function niceStep(raw) {
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    return [1, 2, 2.5, 5, 10].map(s => s * mag).find(s => s >= raw);
  }

  class LedgerChart {
    constructor(el, opts = {}) {
      this.el = el;
      this.opts = opts;                    // onWindow(startMs, endMs), entriesAt(step) -> list|null
      this.log = opts.noLog ? false : store.get('log', false);
      this.hist = [];
      this.zy = null;
      this.zw = null;
      this.armed = false;
      this.lastPageScroll = 0;
      this.pending = false;
      el.classList.add('lc');
      el.innerHTML = `
        <div class="lc-head">
          <div><div class="lc-range" aria-live="polite"></div>
            <div class="lc-hint">Shift+scroll: zoom time · Ctrl/⌘+scroll: zoom height · Alt+scroll: sideways · Shift+drag: box zoom · scroll: up/down once zoomed in height</div></div>
          <div class="lc-buttons">
            <button class="btn" data-act="back" title="Undo the last zoom">Back</button>
            <button class="btn" data-act="out" title="Zoom out (time)">−</button>
            <button class="btn" data-act="in" title="Zoom in (time)">+</button>
            <button class="btn" data-act="fit" title="Fit the height to the data in view">Fit height</button>
            <span class="seg" role="group" aria-label="Time range">
              <button data-preset="day">24h</button><button data-preset="week">Week</button><button data-preset="month">Month</button><button data-preset="year">This year</button><button data-preset="all">All</button>
            </span>
            <label class="lc-log" style="${opts.noLog ? 'display:none' : ''}" title="Logarithmic scale: equal steps for ×10 changes, so early and late career are both readable"><input type="checkbox" data-act="log"> Log</label>
          </div>
        </div>
        <div class="lc-legend"></div>
        <div class="lc-box"></div>`;
      this.box = el.querySelector('.lc-box');
      this.box.style.height = H + 'px';
      el.querySelector('[data-act="log"]').checked = this.log;
      this._bind();
    }

    // ------------------------------------------------------------ data
    setData(d) {
      const oldN = this.N, oldZw = this.zw;
      this.N = d.n || 0;
      this.t0 = d.t0; this.step = d.step || 3600;
      this.flags = d.flags || [];
      this.inflow = d.inflow || []; this.outflow = d.outflow || [];
      const N = this.N;
      // Dense balance, last value carried forward through hours with no transactions
      const bal = new Float64Array(N);
      let k = 0, cur = d.balance && d.balance.length ? d.balance[0][1] : 0;
      for (let i = 0; i < N; i++) {
        while (k < d.balance.length && d.balance[k][0] <= i) cur = d.balance[k++][1];
        bal[i] = cur;
      }
      this.bal = bal;
      this.hasFlow = new Uint8Array(N);
      for (const [i] of this.inflow) if (i < N) this.hasFlow[i] = 1;
      for (const [i] of this.outflow) if (i < N) this.hasFlow[i] = 1;
      this._recomputeTransformed();
      this._tlCache = null;

      if (!N) { this.zw = null; this.render(); return; }
      if (oldZw && oldN) {
        // Live update: keep the window. If it was showing "now", keep following now.
        let [a, b] = oldZw;
        if (b >= oldN - 1.5 && N > oldN) { a += N - oldN; b += N - oldN; if (oldZw[0] <= 0.001) a = 0; }
        this.zSet(a, b, false, true);
      } else {
        this.preset(store.get('preset', 'month'), false);
      }
    }

    _recomputeTransformed() {
      const N = this.N, tv = new Float64Array(N);
      for (let i = 0; i < N; i++) tv[i] = this.T(this.bal[i]);
      this.tv = tv;
    }
    T(v) { return this.log ? Math.log10(Math.max(v, 1)) : v; }
    Ti(t) { return this.log ? Math.pow(10, t) : t; }
    ms(i) { return (this.t0 + i * this.step) * 1000; }
    idx(ms) { return (ms / 1000 - this.t0) / this.step; }

    // ------------------------------------------------------------ the setters
    zSet(a, b, push, silent) {
      const N = this.N; if (!N) return;
      const minS = Math.min(MIN_STEPS, N - 1);
      const s = Math.max(minS, Math.min(N - 1, b - a));
      a = Math.max(0, Math.min(N - 1 - s, a));
      if (push && this.zw) this._push();
      this.zw = [a, a + s];
      this._changed(silent);
    }
    vSet(lo, hi, push) {
      const fit = this.fit; if (!fit) return;
      const s0 = fit.max - fit.min;
      const minS = this.log ? s0 / 2000 : Math.max(50, s0 / 2000);
      const s = Math.max(minS, Math.min(s0, hi - lo));
      lo = Math.max(fit.min, Math.min(fit.max - s, lo));
      if (push) this._push();
      this.zy = s >= s0 * 0.995 ? null : [lo, lo + s];
      this._changed();
    }
    zAt(frac, factor, push) {
      const [a, b] = this.zw, span = b - a, c = a + frac * span;
      const ns = clamp(span * factor, Math.min(MIN_STEPS, this.N - 1), this.N - 1);
      this.zSet(c - frac * ns, c - frac * ns + ns, push);
    }
    _push() { this.hist = this.hist.concat([{ zw: this.zw.slice(), zy: this.zy && this.zy.slice(), log: this.log }]).slice(-HIST_MAX); }
    back() {
      const h = this.hist.pop(); if (!h) return;
      if (h.log !== this.log) { this.log = h.log; this._recomputeTransformed(); this._tlCache = null; this.el.querySelector('[data-act="log"]').checked = this.log; }
      this.zw = h.zw; this.zy = h.zy; this._changed();
    }
    preset(name, push = true) {
      const N = this.N; if (!N) return;
      store.set('preset', name);
      const last = N - 1, perDay = 86400 / this.step;
      const spans = { day: perDay, week: 7 * perDay, month: 30 * perDay };
      if (push && this.zw) this._push();
      this.zy = null;
      if (name === 'all') this.zw = null, this.zSet(0, last, false);
      else if (name === 'year') this.zSet(Math.max(0, this.idx(new Date(new Date().getFullYear(), 0, 1).getTime())), last, false);
      else this.zSet(last - (spans[name] || spans.month), last, false);
    }

    _changed(silent) {
      if (!this.pending) {
        this.pending = true;
        requestAnimationFrame(() => { this.pending = false; this.render(); });
      }
      if (this.opts.onWindow && this.zw && !silent) {
        clearTimeout(this._winTimer);
        this._winTimer = setTimeout(() => this.opts.onWindow(this.ms(this.zw[0]), this.ms(this.zw[1] + 1)), 180);
      } else if (this.opts.onWindow && this.zw && silent) {
        this.opts.onWindow(this.ms(this.zw[0]), this.ms(this.zw[1] + 1));
      }
    }

    // ------------------------------------------------------------ geometry
    get W() { return Math.max(420, this.box.clientWidth || 900); }
    get PW() { return this.W - PADL - PADR; }
    x(i) { const [a, b] = this.zw; return PADL + (i - a) / (b - a) * this.PW; }
    xi(px) { const [a, b] = this.zw; return a + (px - PADL) / this.PW * (b - a); }
    xT(i) { return PADL + i / Math.max(1, this.N - 1) * this.PW; }
    y(t) { const sc = this.sc; return TOP + (1 - (t - sc.min) / (sc.max - sc.min)) * MAIN_H; }
    yH(t) { const f = this.fit; return TOP + (1 - (t - f.min) / (f.max - f.min)) * MAIN_H; }

    _computeFit() {
      const [a, b] = this.zw, tv = this.tv;
      let lo = Infinity, hi = -Infinity;
      for (let i = Math.max(0, Math.floor(a)); i <= Math.min(this.N - 1, Math.ceil(b)); i++) {
        const v = tv[i]; if (v < lo) lo = v; if (v > hi) hi = v;
      }
      const rawLo = lo;
      const minSpan = this.log ? 0.02 : Math.max(1000, Math.abs(hi) * 0.01);
      if (hi - lo < minSpan) { const m = (lo + hi) / 2; lo = m - minSpan / 2; hi = m + minSpan / 2; }
      const pad = (hi - lo) * 0.06;
      lo -= pad; hi += pad;
      if (!this.log && rawLo >= 0 && lo < 0) lo = 0;      // credits never go below zero
      this.fit = { min: lo, max: hi };
      // keep a height zoom inside the new fit range (it can drift when the days change)
      if (this.zy) {
        const s = this.zy[1] - this.zy[0], s0 = hi - lo;
        if (s >= s0 * 0.995) this.zy = null;
        else { const l = clamp(this.zy[0], lo, hi - s); this.zy = [l, l + s]; }
      }
      this.sc = this.zy ? { min: this.zy[0], max: this.zy[1] } : this.fit;
    }

    // ------------------------------------------------------------ labels
    _timeTicks(a, b, pw) {
      const t0 = this.ms(a), t1 = this.ms(b), days = (t1 - t0) / 864e5;
      const out = [];
      const start = new Date(t0);
      let tier;
      if (days > 1100) tier = 'year';
      else if (days > 160) tier = 'month';
      else if (days > 40) tier = 'week';
      else if (days > 2) tier = 'day';
      else tier = 'hour';
      if (tier === 'year') {
        for (let y = start.getFullYear(); y <= new Date(t1).getFullYear() + 1; y++) out.push([new Date(y, 0, 1).getTime(), String(y)]);
      } else if (tier === 'month') {
        let d = new Date(start.getFullYear(), start.getMonth(), 1), first = true;
        while (d.getTime() <= t1) {
          if (d.getTime() >= t0) {
            const yy = (d.getMonth() === 0 || first) ? ` '${String(d.getFullYear()).slice(2)}` : '';
            out.push([d.getTime(), MON[d.getMonth()] + yy]); first = false;
          }
          d = new Date(d.getFullYear(), d.getMonth() + 1, 1);
        }
      } else if (tier === 'week' || tier === 'day') {
        let d = new Date(start.getFullYear(), start.getMonth(), start.getDate());
        if (tier === 'week') while (d.getDay() !== 1) d = new Date(d.getFullYear(), d.getMonth(), d.getDate() + 1);
        const every = tier === 'week' ? 7 : (days > 16 ? 2 : 1);
        while (d.getTime() <= t1) {
          if (d.getTime() >= t0) out.push([d.getTime(), `${MON[d.getMonth()]} ${d.getDate()}`]);
          d = new Date(d.getFullYear(), d.getMonth(), d.getDate() + every);
        }
      } else {
        const hrs = (t1 - t0) / 36e5;
        const every = [1, 2, 3, 6, 12].find(h => h / hrs * pw >= 56) || 12;
        let d = new Date(start.getFullYear(), start.getMonth(), start.getDate(), start.getHours());
        while (d.getTime() <= t1) {
          if (d.getTime() >= t0 && d.getHours() % every === 0) {
            const label = d.getHours() === 0 ? `${MON[d.getMonth()]} ${d.getDate()}` : `${String(d.getHours()).padStart(2, '0')}:00`;
            out.push([d.getTime(), label]);
          }
          d = new Date(d.getTime() + 36e5);
        }
      }
      return { tier, ticks: out };
    }

    _valueTicks() {
      const { min, max } = this.sc;
      if (this.log) {
        const out = [];
        for (let e = Math.floor(min); e <= Math.ceil(max); e++) {
          for (const m of [1, 2, 5]) { const t = e + Math.log10(m); if (t >= min && t <= max) out.push(t); }
        }
        if (out.length > 7) return out.filter(t => Math.abs(t - Math.round(t)) < 1e-9);
        if (out.length >= 2) return out;
        // a narrow log window: fall back to plain nice steps of the real values
        const lo = this.Ti(min), hi = this.Ti(max), st = niceStep((hi - lo) / 4), r = [];
        for (let v = Math.ceil(lo / st) * st; v <= hi; v += st) r.push(this.T(v));
        return r;
      }
      const st = niceStep((max - min) / 4), r = [];
      for (let v = Math.ceil(min / st) * st; v <= max + 1e-6; v += st) r.push(v);
      return r;
    }

    // ------------------------------------------------------------ flow buckets
    _bucketOf(ms, size) {
      const d = new Date(ms);
      if (size === 'hour') { const s = new Date(d.getFullYear(), d.getMonth(), d.getDate(), d.getHours()); return [s.getTime(), s.getTime() + 36e5]; }
      if (size === 'day') { const s = new Date(d.getFullYear(), d.getMonth(), d.getDate()); return [s.getTime(), new Date(d.getFullYear(), d.getMonth(), d.getDate() + 1).getTime()]; }
      if (size === 'week') { const back = (d.getDay() + 6) % 7; const s = new Date(d.getFullYear(), d.getMonth(), d.getDate() - back); return [s.getTime(), new Date(s.getFullYear(), s.getMonth(), s.getDate() + 7).getTime()]; }
      const s = new Date(d.getFullYear(), d.getMonth(), 1); return [s.getTime(), new Date(d.getFullYear(), d.getMonth() + 1, 1).getTime()];
    }
    _flowBuckets() {
      const [a, b] = this.zw, hours = (b - a) * this.step / 3600, days = hours / 24;
      const size = hours <= 72 ? 'hour' : days <= 45 ? 'day' : days <= 400 ? 'week' : 'month';
      const map = new Map();
      const add = (list, key) => {
        for (const [i, v] of sliceSparse(list, Math.floor(a) - 800, Math.ceil(b) + 800)) {
          const [s, e] = this._bucketOf(this.ms(i), size);
          let bk = map.get(s); if (!bk) map.set(s, bk = { s, e, inflow: 0, outflow: 0 });
          bk[key] += v;
        }
      };
      add(this.inflow, 'inflow'); add(this.outflow, 'outflow');
      const all = [...map.values()].filter(bk => this.idx(bk.e) > a && this.idx(bk.s) < b + 1);
      return { size, buckets: all };
    }

    // ------------------------------------------------------------ render
    render() {
      const box = this.box;
      if (!this.N || !this.zw) {
        box.innerHTML = '<div class="empty">No transactions yet. Once you earn or spend credits, they show up here.</div>';
        this.el.querySelector('.lc-range').textContent = '';
        return;
      }
      this._computeFit();
      const W = this.W, PW = this.PW, [a, b] = this.zw, N = this.N, tv = this.tv;
      const plotR = PADL + PW;
      let g = '';

      // --- defs / clip
      g += `<defs><clipPath id="lc-clip-main"><rect x="${PADL}" y="${TOP}" width="${PW}" height="${MAIN_H}"/></clipPath>
             <clipPath id="lc-clip-flow"><rect x="${PADL}" y="${FLOW_T - 2}" width="${PW}" height="${FLOW_H + 4}"/></clipPath></defs>`;

      // --- y grid + labels
      const vt = this._valueTicks();
      g += '<g class="lc-grid">' + vt.map(t => `<line x1="${PADL}" x2="${plotR}" y1="${this.y(t).toFixed(1)}" y2="${this.y(t).toFixed(1)}"/>`).join('') + '</g>';
      g += vt.map(t => `<text class="lc-ylab" x="${PADL - 8}" y="${(this.y(t) + 4).toFixed(1)}" text-anchor="end">${compact(this.Ti(t))}</text>`).join('');

      // --- main line: per-pixel min/max columns when dense, a step line otherwise
      const i0 = Math.max(0, Math.floor(a)), i1 = Math.min(N - 1, Math.ceil(b));
      const count = i1 - i0 + 1;
      let d = '';
      if (count > PW * 1.5) {
        const cols = Math.ceil(PW);
        let col = -1, mn = 0, mx = 0, last = 0;
        const flush = () => {
          const X = (PADL + col + 0.5).toFixed(1);
          d += (d ? 'L' : 'M') + X + ',' + this.y(mn).toFixed(1) + 'L' + X + ',' + this.y(mx).toFixed(1) + 'L' + X + ',' + this.y(last).toFixed(1);
        };
        for (let i = i0; i <= i1; i++) {
          const c = clamp(Math.floor((i - a) / (b - a) * cols), 0, cols - 1), v = tv[i];
          if (c !== col) { if (col >= 0) flush(); col = c; mn = mx = last = v; }
          else { if (v < mn) mn = v; if (v > mx) mx = v; last = v; }
        }
        if (col >= 0) flush();
      } else {
        d = `M${this.x(i0).toFixed(1)},${this.y(tv[i0]).toFixed(1)}`;
        for (let i = i0 + 1; i <= i1; i++) {
          if (tv[i] !== tv[i - 1]) d += `H${this.x(i).toFixed(1)}V${this.y(tv[i]).toFixed(1)}`;
        }
        d += `H${this.x(i1 + 1).toFixed(1)}`;
      }
      const startX = (count > PW * 1.5 ? PADL + 0.5 : this.x(i0)).toFixed(1);
      const endX = (count > PW * 1.5 ? plotR - 0.5 : this.x(i1 + 1)).toFixed(1);
      g += `<g clip-path="url(#lc-clip-main)">
              <path class="lc-area" d="${d}L${endX},${TOP + MAIN_H}L${startX},${TOP + MAIN_H}Z"/>
              <path class="lc-line" d="${d}"/>`;
      // dots: individual hours with transactions, once zoomed in to a week or less
      if ((b - a) * this.step <= 7 * 86400) {
        for (let i = i0; i <= i1; i++) if (this.hasFlow[i]) g += `<circle class="lc-dot" cx="${this.x(i + 0.5).toFixed(1)}" cy="${this.y(tv[i]).toFixed(1)}" r="4"/>`;
      }
      g += '</g>';

      // --- flags (ship bought/sold, rebuy, carrier)
      const flagsIn = this.flags.filter(f => f[0] >= a - 1 && f[0] <= b + 1);
      g += '<g class="lc-flags">' + flagsIn.map(([i, kind, label]) => {
        const X = this.x(i + 0.5).toFixed(1), c = COLORS[kind] || '#888';
        return `<line x1="${X}" x2="${X}" y1="${TOP}" y2="${FLOW_T + FLOW_H}" stroke="${c}" stroke-dasharray="2 3"/>
                <path d="M${X},${TOP} l5,0 l-5,7 l-5,-7Z" fill="${c}"><title>${esc(label)}</title></path>`;
      }).join('') + '</g>';

      // --- flow panel
      const { size, buckets } = this._flowBuckets();
      let fmaxIn = 0, fmaxOut = 0;
      for (const bk of buckets) { fmaxIn = Math.max(fmaxIn, bk.inflow); fmaxOut = Math.max(fmaxOut, bk.outflow); }
      if (!fmaxIn && !fmaxOut) fmaxIn = 1;
      const tot = fmaxIn + fmaxOut, zeroY = FLOW_T + FLOW_H * (fmaxIn / tot);
      const fy = v => zeroY - v / tot * FLOW_H;
      this._flow = { size, buckets, zeroY, fy };
      g += `<text class="lc-panel-label" x="${PADL - 72}" y="${FLOW_T - 10}">${{ hour: 'HOURLY', day: 'DAILY', week: 'WEEKLY', month: 'MONTHLY' }[size]} FLOW</text>`;
      const showTop = fmaxIn > 1 && zeroY - FLOW_T >= 14, showBot = fmaxOut > 0 && FLOW_T + FLOW_H - zeroY >= 14;
      g += `<text class="lc-ylab" x="${PADL - 8}" y="${FLOW_T + 4}" text-anchor="end">${showTop ? '+' + compact(fmaxIn) : ''}</text>
            <text class="lc-ylab" x="${PADL - 8}" y="${(zeroY + 4).toFixed(1)}" text-anchor="end">0</text>
            <text class="lc-ylab" x="${PADL - 8}" y="${FLOW_T + FLOW_H + 4}" text-anchor="end">${showBot ? '−' + compact(fmaxOut) : ''}</text>`;
      g += `<g clip-path="url(#lc-clip-flow)">`;
      for (const bk of buckets) {
        let x0 = this.x(this.idx(bk.s)), x1 = this.x(this.idx(bk.e));
        const w = x1 - x0, gap = Math.min(2, w * 0.25);
        x0 += gap / 2; x1 -= gap / 2;
        const bw = Math.max(1, x1 - x0).toFixed(1);
        if (bk.inflow) g += `<rect class="lc-in" x="${x0.toFixed(1)}" y="${fy(bk.inflow).toFixed(1)}" width="${bw}" height="${Math.max(1, zeroY - fy(bk.inflow)).toFixed(1)}" rx="1.5"/>`;
        if (bk.outflow) g += `<rect class="lc-out" x="${x0.toFixed(1)}" y="${zeroY.toFixed(1)}" width="${bw}" height="${Math.max(1, fy(-bk.outflow) - zeroY).toFixed(1)}" rx="1.5"/>`;
      }
      g += `</g><line class="lc-zero" x1="${PADL}" x2="${plotR}" y1="${zeroY.toFixed(1)}" y2="${zeroY.toFixed(1)}"/>`;

      // --- date labels (shared by both panels)
      const { ticks } = this._timeTicks(a, b + 1, PW);
      let lastX = -1e9;
      for (const [t, label] of ticks) {
        const X = this.x(this.idx(t));
        if (X < PADL - 1 || X > plotR + 1 || X - lastX < 44) continue;
        lastX = X;
        g += `<line class="lc-tick" x1="${X.toFixed(1)}" x2="${X.toFixed(1)}" y1="${FLOW_T + FLOW_H}" y2="${FLOW_T + FLOW_H + 5}"/>
              <text class="lc-xlab" x="${X.toFixed(1)}" y="${AXIS_Y}" text-anchor="middle">${esc(label)}</text>`;
      }

      // --- timeline strip (whole history)
      g += this._timelineStrip(W);
      // --- height strip (values in view)
      g += this._heightStrip(W);

      // --- hover layer + box-zoom rectangle
      g += `<g class="lc-hover" style="display:none"><line class="lc-guide" y1="${TOP}" y2="${FLOW_T + FLOW_H}"/><circle class="lc-hdot" r="5"/></g>
            <rect class="lc-sel" style="display:none"/>
            <rect data-part="plot" class="lc-hit" x="${PADL}" y="${TOP}" width="${PW}" height="${FLOW_T + FLOW_H - TOP}"/>`;

      box.innerHTML = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="Credits over time. The transaction table below lists the same data.">${g}</svg>`;
      this.svg = box.firstChild;
      this.svg.style.cursor = this._zoomed() ? 'grab' : 'crosshair';
      this._header();
      if (this._lastEv && this._inside && !this.drag) this._hover(this._lastEv);
    }

    _timelineStrip(W) {
      const N = this.N, PW = this.PW, [a, b] = this.zw;
      if (!this._tlCache || this._tlCache.W !== W) {
        // the whole period, stepping through the series (~500 points), scaled to its own range
        const stepK = Math.max(1, Math.floor(N / 500));
        let lo = Infinity, hi = -Infinity;
        for (let i = 0; i < N; i += stepK) { lo = Math.min(lo, this.tv[i]); hi = Math.max(hi, this.tv[i]); }
        lo = Math.min(lo, this.tv[N - 1]); hi = Math.max(hi, this.tv[N - 1]);
        if (hi === lo) { hi += 1; lo -= 1; }
        const yy = t => TL_T + 4 + (1 - (t - lo) / (hi - lo)) * (TL_H - 8);
        let d = '';
        for (let i = 0; i < N; i += stepK) d += (d ? 'L' : 'M') + this.xT(i).toFixed(1) + ',' + yy(this.tv[i]).toFixed(1);
        d += 'L' + this.xT(N - 1).toFixed(1) + ',' + yy(this.tv[N - 1]).toFixed(1);
        // year marks for long histories, months otherwise
        const days = (N * this.step) / 86400, marks = [];
        const s = new Date(this.ms(0)), e = this.ms(N - 1);
        let m = days > 400 ? new Date(s.getFullYear() + 1, 0, 1) : new Date(s.getFullYear(), s.getMonth() + 1, 1);
        while (m.getTime() <= e) {
          marks.push([this.idx(m.getTime()), days > 400 ? String(m.getFullYear()) : MON[m.getMonth()]]);
          m = days > 400 ? new Date(m.getFullYear() + 1, 0, 1) : new Date(m.getFullYear(), m.getMonth() + 1, 1);
        }
        let last = -1e9, mk = '';
        for (const [i, label] of marks) {
          const X = this.xT(i); if (X - last < 28) continue; last = X;
          mk += `<line class="lc-tlmark" x1="${X.toFixed(1)}" x2="${X.toFixed(1)}" y1="${TL_T}" y2="${TL_T + TL_H}"/><text class="lc-tllab" x="${(X + 3).toFixed(1)}" y="${TL_T + 11}">${label}</text>`;
        }
        this._tlCache = { W, html: `<path class="lc-tlarea" d="${d}L${this.xT(N - 1).toFixed(1)},${TL_T + TL_H}L${PADL},${TL_T + TL_H}Z"/><path class="lc-tlline" d="${d}"/>${mk}` };
      }
      const xa = this.xT(a), xb = this.xT(b);
      return `<g data-part="tl">
        <rect class="lc-strip-bg" data-part="tl" x="${PADL}" y="${TL_T}" width="${PW}" height="${TL_H}" rx="4"/>
        ${this._tlCache.html}
        <rect class="lc-shade" x="${PADL}" y="${TL_T}" width="${Math.max(0, xa - PADL).toFixed(1)}" height="${TL_H}" pointer-events="none"/>
        <rect class="lc-shade" x="${xb.toFixed(1)}" y="${TL_T}" width="${Math.max(0, PADL + PW - xb).toFixed(1)}" height="${TL_H}" pointer-events="none"/>
        <rect class="lc-win" data-part="tl-win" x="${xa.toFixed(1)}" y="${TL_T}" width="${Math.max(2, xb - xa).toFixed(1)}" height="${TL_H}" rx="4"/>
        <rect class="lc-handle" data-part="tl-l" x="${(xa - 4).toFixed(1)}" y="${TL_T + 8}" width="8" height="${TL_H - 16}" rx="3"/>
        <rect class="lc-handle" data-part="tl-r" x="${(xb - 4).toFixed(1)}" y="${TL_T + 8}" width="8" height="${TL_H - 16}" rx="3"/>
      </g>`;
    }

    _heightStrip(W) {
      const x0 = W - STRIP_W, [a, b] = this.zw, f = this.fit;
      const i0 = Math.max(0, Math.floor(a)), i1 = Math.min(this.N - 1, Math.ceil(b));
      const stepK = Math.max(1, Math.floor((i1 - i0) / 200));
      let d = '';
      for (let i = i0; i <= i1; i += stepK) {
        const X = x0 + 3 + (i - i0) / Math.max(1, i1 - i0) * (STRIP_W - 6);
        d += (d ? 'L' : 'M') + X.toFixed(1) + ',' + this.yH(this.tv[i]).toFixed(1);
      }
      const zy = this.zy || [f.min, f.max];
      const ya = this.yH(zy[1]), yb = this.yH(zy[0]);
      return `<g data-part="hs">
        <rect class="lc-strip-bg" data-part="hs" x="${x0}" y="${TOP}" width="${STRIP_W}" height="${MAIN_H}" rx="4"/>
        <path class="lc-tlline" d="${d}" pointer-events="none"/>
        <rect class="lc-shade" x="${x0}" y="${TOP}" width="${STRIP_W}" height="${Math.max(0, ya - TOP).toFixed(1)}" pointer-events="none"/>
        <rect class="lc-shade" x="${x0}" y="${yb.toFixed(1)}" width="${STRIP_W}" height="${Math.max(0, TOP + MAIN_H - yb).toFixed(1)}" pointer-events="none"/>
        <rect class="lc-win" data-part="hs-win" x="${x0}" y="${ya.toFixed(1)}" width="${STRIP_W}" height="${Math.max(2, yb - ya).toFixed(1)}" rx="4"/>
        <rect class="lc-handle" data-part="hs-t" x="${x0 + 8}" y="${(ya - 4).toFixed(1)}" width="${STRIP_W - 16}" height="8" rx="3"/>
        <rect class="lc-handle" data-part="hs-b" x="${x0 + 8}" y="${(yb - 4).toFixed(1)}" width="${STRIP_W - 16}" height="8" rx="3"/>
      </g>`;
    }

    _header() {
      const [a, b] = this.zw, t0 = this.ms(a), t1 = this.ms(b + 1);
      const days = (t1 - t0) / 864e5;
      const opts = days <= 2 ? { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' } : { month: 'short', day: 'numeric', year: 'numeric' };
      const fmt = t => new Date(t).toLocaleString([], opts);
      const about = days < 2 ? `${Math.round(days * 24)} hours` : days < 60 ? `${Math.round(days)} days` : days < 700 ? `about ${Math.round(days / 30.4)} months` : `about ${(days / 365).toFixed(1)} years`;
      this.el.querySelector('.lc-range').innerHTML = `<strong>${esc(fmt(t0))} – ${esc(fmt(t1))}</strong> <span class="muted">${about}${this.zy ? ' · zoomed in height' : ''}</span>`;
      this.el.querySelector('[data-act="back"]').disabled = !this.hist.length;
      this.el.querySelector('[data-act="fit"]').disabled = !this.zy;
      const preset = store.get('preset', 'month');
      this.el.querySelectorAll('[data-preset]').forEach(btn => btn.classList.toggle('on', btn.dataset.preset === preset && this._isPreset(preset)));
      const flagsKinds = [...new Set(this.flags.map(f => f[1]))];
      this.el.querySelector('.lc-legend').innerHTML =
        `<span><i class="sw line"></i>${this.opts.seriesName || "Credits"}</span><span><i class="sw" style="background:${COLORS.inflow}"></i>Money in</span><span><i class="sw" style="background:${COLORS.outflow}"></i>Money out</span>` +
        flagsKinds.map(k => `<span><i class="sw flag" style="border-color:${COLORS[k]}"></i>${FLAG_NAMES[k] || k}</span>`).join('');
    }
    _isPreset(name) {
      const [a, b] = this.zw, N = this.N, perDay = 86400 / this.step;
      if (this.zy) return false;
      if (name === 'all') return a <= 0.01 && b >= N - 1.01;
      if (b < N - 1.01) return false;
      if (name === 'year') return Math.abs(a - Math.max(0, this.idx(new Date(new Date().getFullYear(), 0, 1).getTime()))) < 1;
      const span = { day: perDay, week: 7 * perDay, month: 30 * perDay }[name];
      return Math.abs((b - a) - Math.min(span, N - 1)) < 1;
    }
    _zoomed() { return this.zy || (this.zw && (this.zw[0] > 0.01 || this.zw[1] < this.N - 1.01)); }

    // ------------------------------------------------------------ hover
    _hover(ev) {
      if (!this.svg || !this.zw) return;
      const r = this.svg.getBoundingClientRect(), px = ev.clientX - r.left, py = ev.clientY - r.top;
      const hover = this.svg.querySelector('.lc-hover'), tip = document.getElementById('tooltip');
      if (px < PADL || px > PADL + this.PW || py < TOP || py > FLOW_T + FLOW_H) { hover.style.display = 'none'; tip.hidden = true; return; }
      const i = clamp(Math.floor(this.xi(px)), 0, this.N - 1);
      const X = this.x(i + 0.5);
      hover.style.display = '';
      hover.querySelector('.lc-guide').setAttribute('x1', X); hover.querySelector('.lc-guide').setAttribute('x2', X);
      const dot = hover.querySelector('.lc-hdot');
      dot.setAttribute('cx', X); dot.setAttribute('cy', clamp(this.y(this.tv[i]), TOP, TOP + MAIN_H));
      const t = this.ms(i);
      let html;
      if (py > FLOW_T - 10 && this._flow) {
        const ms = this.ms(this.xi(px)), bk = this._flow.buckets.find(k => ms >= k.s && ms < k.e);
        const [s, e] = bk ? [bk.s, bk.e] : this._bucketOf(ms, this._flow.size);
        const label = { hour: d => d.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }),
          day: d => d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' }),
          week: d => 'Week of ' + d.toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' }),
          month: d => d.toLocaleDateString([], { month: 'long', year: 'numeric' }) }[this._flow.size](new Date(s));
        const inn = bk ? bk.inflow : 0, out = bk ? bk.outflow : 0;
        const signed = v => (v > 0 ? '+' : v < 0 ? '−' : '') + fmtCr(Math.abs(v));
        html = `<div class="t">${esc(label)}</div>
          <div class="lc-tiprow"><i class="sw" style="background:${COLORS.inflow}"></i><span>Money in</span><b class="num">${signed(inn)}</b></div>
          <div class="lc-tiprow"><i class="sw" style="background:${COLORS.outflow}"></i><span>Money out</span><b class="num">${signed(-out)}</b></div>
          <div class="lc-tiprow"><i class="sw"></i><span>Net</span><b class="num">${signed(inn - out)}</b></div>`;
        void e;
      } else {
        const d = new Date(t), d2 = new Date(t + this.step * 1000);
        const inn = (sliceSparse(this.inflow, i, i)[0] || [0, 0])[1], out = (sliceSparse(this.outflow, i, i)[0] || [0, 0])[1];
        html = `<div class="t">${esc(d.toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' }))}, ${String(d.getHours()).padStart(2, '0')}:00–${String(d2.getHours()).padStart(2, '0')}:00</div>
          <div class="num" style="font-weight:600">${fmtCr(this.bal[i])}</div>`;
        if (inn || out) html += `<div class="muted num">+${compact(inn)} in · −${compact(out)} out</div>`;
        for (const f of this.flags.filter(f => f[0] === i)) html += `<div><i class="sw flag" style="border-color:${COLORS[f[1]]}"></i>${esc(f[2])}</div>`;
        const entries = this.opts.entriesAt ? this.opts.entriesAt(t, t + this.step * 1000) : null;
        if (entries && entries.length) {
          html += '<table class="lc-tipt">' + entries.slice(0, 8).map(e => `<tr><td>${esc(e.note || e.category)}</td><td class="r num">${e.amount > 0 ? '+' : '−'}${compact(Math.abs(e.amount))}</td></tr>`).join('') + '</table>';
          if (entries.length > 8) html += `<div class="muted">and ${entries.length - 8} more</div>`;
        } else if ((inn || out) && entries === null) {
          html += '<div class="muted" style="font-size:12px">Zoom in to see each transaction</div>';
        }
      }
      tip.innerHTML = html; tip.hidden = false;
      const tw = tip.offsetWidth;
      tip.style.left = (ev.clientX + 16 + tw > innerWidth ? ev.clientX - tw - 16 : ev.clientX + 16) + 'px';
      tip.style.top = Math.min(ev.clientY + 16, innerHeight - tip.offsetHeight - 8) + 'px';
    }

    // ------------------------------------------------------------ input
    _bind() {
      const el = this.el;
      el.addEventListener('click', ev => {
        const b = ev.target.closest('[data-act],[data-preset]'); if (!b || !this.zw) return;
        const act = b.dataset.act;
        if (b.dataset.preset) this.preset(b.dataset.preset);
        else if (act === 'back') this.back();
        else if (act === 'in') this.zAt(0.5, 0.5, true);
        else if (act === 'out') this.zAt(0.5, 2, true);
        else if (act === 'fit') { this._push(); this.zy = null; this._changed(); }
      });
      el.addEventListener('change', ev => {
        if (ev.target.dataset.act !== 'log') return;
        this._push();
        this.log = ev.target.checked; store.set('log', this.log);
        this.zy = null; this._recomputeTransformed(); this._tlCache = null; this._changed();
      });

      const box = this.box;
      // wheel arbitration: a plain wheel belongs to the page unless the chart can use it
      window.addEventListener('scroll', () => { this.lastPageScroll = performance.now(); this.armed = false; }, { passive: true, capture: true });
      box.addEventListener('pointerenter', ev => { this.armStart = [ev.clientX, ev.clientY]; this.armed = false; this._inside = true; });
      box.addEventListener('pointerleave', () => {
        this.armed = false; this._inside = false;
        const h = this.svg && this.svg.querySelector('.lc-hover'); if (h) h.style.display = 'none';
        const tip = document.getElementById('tooltip'); if (tip) tip.hidden = true;
      });
      box.addEventListener('pointermove', ev => {
        if (!this.armed && this.armStart) {
          const moved = Math.hypot(ev.clientX - this.armStart[0], ev.clientY - this.armStart[1]);
          if (moved >= 6 && performance.now() - this.lastPageScroll >= 200) this.armed = true;
        }
        this._lastEv = { clientX: ev.clientX, clientY: ev.clientY };
        if (!this.drag) this._hover(ev);
      });
      box.addEventListener('wheel', ev => this._wheel(ev), { passive: false });
      box.addEventListener('pointerdown', ev => this._down(ev));
      window.addEventListener('resize', () => { this._tlCache = null; if (this.zw) this.render(); });
    }

    _part(ev) {
      const t = ev.target.closest && ev.target.closest('[data-part]');
      return t ? t.dataset.part : null;
    }

    _wheel(ev) {
      if (!this.zw || !this.svg) return;
      const part = this._part(ev) || '';
      const r = this.svg.getBoundingClientRect(), px = ev.clientX - r.left, py = ev.clientY - r.top;
      const inStrip = part.startsWith('tl') || part.startsWith('hs');
      const dy = ev.deltaY || ev.deltaX, dir = dy > 0 ? 1 : -1;
      const sideways = Math.abs(ev.deltaX) > Math.abs(ev.deltaY) * 1.5 && !ev.shiftKey;
      const span = this.zw[1] - this.zw[0];
      if (ev.shiftKey) {
        ev.preventDefault();
        const frac = inStrip ? 0.5 : clamp((px - PADL) / this.PW, 0, 1);
        this.zAt(frac, dir > 0 ? 1.25 : 0.8, false);
      } else if (ev.ctrlKey || ev.metaKey) {
        ev.preventDefault();
        const sc = this.sc, range = sc.max - sc.min;
        const frac = inStrip || py > TOP + MAIN_H ? 0.5 : clamp((py - TOP) / MAIN_H, 0, 1);
        const c = sc.max - frac * range, nr = range * (ev.deltaY > 0 ? 1.25 : 0.8);
        this.vSet(c - (1 - frac) * nr, c - (1 - frac) * nr + nr, false);
      } else if (ev.altKey || sideways) {
        ev.preventDefault();
        const d = ev.altKey ? dy : ev.deltaX;
        this.zSet(this.zw[0] + Math.sign(d) * span * 0.12, this.zw[1] + Math.sign(d) * span * 0.12, false);
      } else if (this.zy && this.armed) {
        ev.preventDefault();
        const s = this.zy[1] - this.zy[0], sh = -dir * s * 0.12;
        this.vSet(this.zy[0] + sh, this.zy[1] + sh, false);
      }
      // otherwise: let the page scroll
    }

    _down(ev) {
      if (ev.button !== 0 || !this.zw || !this.svg) return;
      const part = this._part(ev); if (!part) return;
      const r = this.svg.getBoundingClientRect();
      const px = ev.clientX - r.left, py = ev.clientY - r.top;
      const N = this.N, PW = this.PW, fit = this.fit, fitR = fit.max - fit.min;
      const tlVal = cx => (cx - r.left - PADL) / PW * (N - 1);
      const hsVal = cy => fit.max - (cy - r.top - TOP) / MAIN_H * fitR;
      const [a0, b0] = this.zw, zy0 = this.zy ? this.zy.slice() : [fit.min, fit.max];
      const minS = Math.min(MIN_STEPS, N - 1), gap = fitR * 0.02;
      let move = null, up = null;
      ev.preventDefault();

      if (part === 'tl-win') { const v0 = tlVal(ev.clientX); move = e => { const d = tlVal(e.clientX) - v0; this.zSet(a0 + d, b0 + d); }; }
      else if (part === 'tl-l') move = e => this.zSet(Math.min(tlVal(e.clientX), b0 - minS), b0);
      else if (part === 'tl-r') move = e => { const v = Math.max(tlVal(e.clientX), a0 + minS); this.zSet(a0, v); };
      else if (part === 'tl') { const v = tlVal(ev.clientX), s = b0 - a0; this.zSet(v - s / 2, v + s / 2); const v0 = v; move = e => { const d = tlVal(e.clientX) - v0; this.zSet(v0 - s / 2 + d, v0 + s / 2 + d); }; }
      else if (part === 'hs-win') { if (!this.zy) return; const v0 = hsVal(ev.clientY); move = e => { const d = hsVal(e.clientY) - v0; this.vSet(zy0[0] + d, zy0[1] + d); }; }
      else if (part === 'hs-t') move = e => this.vSet(zy0[0], Math.max(hsVal(e.clientY), zy0[0] + gap));
      else if (part === 'hs-b') move = e => this.vSet(Math.min(hsVal(e.clientY), zy0[1] - gap), zy0[1]);
      else if (part === 'hs') { if (!this.zy) return; const v = hsVal(ev.clientY), s = zy0[1] - zy0[0]; this.vSet(v - s / 2, v + s / 2); }
      else if (part === 'plot' && ev.shiftKey) {
        // box zoom: width zooms time; 16px+ tall inside the top panel also zooms height
        const sel = this.svg.querySelector('.lc-sel');
        const sx = px, sy = py;
        sel.style.display = '';
        move = e => {
          const cx = clamp(e.clientX - r.left, PADL, PADL + PW), cy = clamp(e.clientY - r.top, TOP, FLOW_T + FLOW_H);
          sel.setAttribute('x', Math.min(sx, cx)); sel.setAttribute('y', Math.min(sy, cy));
          sel.setAttribute('width', Math.abs(cx - sx)); sel.setAttribute('height', Math.abs(cy - sy));
        };
        up = e => {
          sel.style.display = 'none';
          const cx = clamp(e.clientX - r.left, PADL, PADL + PW), cy = clamp(e.clientY - r.top, TOP, FLOW_T + FLOW_H);
          if (Math.abs(cx - sx) < 4) return;
          this._push();
          const ia = this.xi(Math.min(sx, cx)), ib = this.xi(Math.max(sx, cx));
          const y0 = Math.max(Math.min(sy, cy), TOP), y1 = Math.min(Math.max(sy, cy), TOP + MAIN_H);
          const sc = this.sc, val = Y => sc.max - (Y - TOP) / MAIN_H * (sc.max - sc.min);
          const tall = y1 - y0 >= 16 && Math.min(sy, cy) < TOP + MAIN_H;
          this.zSet(ia, ib, false);
          if (tall) { this._computeFit(); this.vSet(val(y1), val(y0), false); }
        };
      } else if (part === 'plot') {
        if (!this._zoomed()) return;
        const sc = this.sc, perPx = (b0 - a0) / PW, valPerPx = (sc.max - sc.min) / MAIN_H, zyStart = this.zy && this.zy.slice();
        this.svg.style.cursor = 'grabbing';
        move = e => {
          const dx = e.clientX - ev.clientX, dy = e.clientY - ev.clientY;
          this.zSet(a0 - dx * perPx, b0 - dx * perPx);
          if (zyStart) { this._computeFit(); this.vSet(zyStart[0] + dy * valPerPx, zyStart[1] + dy * valPerPx); }
        };
      }
      if (!move && !up) return;
      this.drag = true;
      const tip = document.getElementById('tooltip'); if (tip) tip.hidden = true;
      const mm = e => { if (move) move(e); };
      const mu = e => {
        document.removeEventListener('pointermove', mm); document.removeEventListener('pointerup', mu);
        this.drag = false;
        if (up) up(e);
        if (this.svg) this.svg.style.cursor = this._zoomed() ? 'grab' : 'crosshair';
      };
      document.addEventListener('pointermove', mm); document.addEventListener('pointerup', mu);
    }
  }

  window.LedgerChart = LedgerChart;
})();
