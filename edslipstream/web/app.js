// ED Slipstream dashboard. Plain JavaScript, no build step.
(function () {
  'use strict';
  const $ = (s, el = document) => el.querySelector(s);
  const view = $('#view');
  const tip = $('#tooltip');
  const store = {
    get(k, d) { try { const v = localStorage.getItem('edlb.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem('edlb.' + k, JSON.stringify(v)); } catch { /* ignore */ } },
  };
  // Tell the program this page is open. When the last page closes, the program quits.
  const TAB_ID = Math.random().toString(36).slice(2) + Date.now().toString(36);
  const beat = () => fetch('/api/heartbeat?id=' + TAB_ID, { method: 'POST', keepalive: true }).catch(() => { /* server gone */ });
  beat(); setInterval(beat, 5000);
  addEventListener('pagehide', () => { try { navigator.sendBeacon('/api/bye?id=' + TAB_ID); } catch { /* ignore */ } });
  addEventListener('pageshow', ev => { if (ev.persisted) beat(); });

  let tab = store.get('tab', 'overview');
  if (tab === 'massacre') tab = 'combat';
  let cmdr = null;            // null = follow whoever is playing
  let lastVersion = -1, lastJournalVersion = -1, lastLedgerVersion = '', lastCarrierVersion = -1, ledgerHour = 0;
  let showEnded = false;
  let editing = false;        // don't re-render while typing a calibration

  // ------------------------------------------------------------ formatting
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const cr = n => n == null ? '—' : Math.round(n).toLocaleString() + ' cr';
  function compact(n) {
    if (n == null) return '—';
    const a = Math.abs(n), sign = n < 0 ? '−' : '';
    if (a >= 1e9) return sign + (a / 1e9).toFixed(a >= 1e10 ? 1 : 2) + 'B';
    if (a >= 1e6) return sign + (a / 1e6).toFixed(a >= 1e8 ? 0 : 1) + 'M';
    if (a >= 1e3) return sign + (a / 1e3).toFixed(0) + 'k';
    return sign + Math.round(a);
  }
  const date = ts => ts ? new Date(ts) : null;
  const fmtTime = ts => ts ? date(ts).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—';
  function dur(hours) {
    const m = Math.round(hours * 60);
    return m < 60 ? `${m} min` : `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, '0')}m`;
  }
  function until(ts) {
    if (!ts) return '';
    const ms = date(ts) - Date.now();
    if (ms <= 0) return 'expired';
    const h = ms / 36e5;
    return h >= 48 ? `${Math.floor(h / 24)}d left` : h >= 1 ? `${Math.floor(h)}h left` : `${Math.ceil(ms / 6e4)}m left`;
  }
  const pct = (a, b) => b ? Math.max(0, Math.min(100, 100 * a / b)) : 0;

  async function api(path) {
    const sep = path.includes('?') ? '&' : '?';
    const r = await fetch(path + (cmdr ? `${sep}cmdr=${encodeURIComponent(cmdr)}` : ''));
    if (!r.ok) throw new Error(`${path}: ${r.status}`);
    return r.json();
  }

  // ------------------------------------------------------------ shared bits
  function barList(obj, { spend = false, max } = {}) {
    const entries = Object.entries(obj || {}).filter(([, v]) => v > 0);
    if (!entries.length) return '<div class="empty">Nothing yet</div>';
    const m = max || Math.max(...entries.map(([, v]) => v));
    return `<div class="bars">${entries.map(([k, v]) => `
      <div>${esc(k)}</div>
      <div class="track" title="${esc(k)}: ${cr(v)}"><div class="fill ${spend ? 'spend' : ''}" style="width:${pct(v, m)}%"></div></div>
      <div class="v num">${compact(v)}</div>`).join('')}</div>`;
  }

  function meter(done, total, cls = '') {
    return `<div class="meter ${cls}" role="progressbar" aria-valuenow="${done}" aria-valuemax="${total}"><div style="width:${pct(done, total)}%"></div></div>`;
  }

  function banner(live) {
    const b = $('#banner');
    const ing = live.ingest;
    if (ing.importing && ing.total) {
      b.hidden = false;
      b.textContent = `Importing your journal history — ${ing.done} of ${ing.total} files. This only happens once.`;
    } else if (!live.commanders.length) {
      b.hidden = false;
      b.textContent = 'No journals found yet. If the game has run on this PC, restart ED Slipstream with --journal-dir pointing at your journal folder (see README).';
    } else b.hidden = true;
  }

  function fillCmdrs(live) {
    const sel = $('#cmdr');
    const opts = [`<option value="">Auto (${esc(live.cmdr || 'none')})</option>`]
      .concat(live.commanders.map(c => `<option value="${esc(c.name)}" ${c.name === cmdr ? 'selected' : ''}>${esc(c.name)}</option>`));
    const html = opts.join('');
    if (sel.dataset.html !== html) { sel.innerHTML = html; sel.dataset.html = html; }
  }

  // ------------------------------------------------------------ overview
  function padCard(d) {
    if (!d) return `<section class="card"><h2>Landing pad</h2><div class="empty">No docking request.<br>Request docking and your pad appears here.</div></section>`;
    const flipped = store.get('padFlip', false);
    const pic = window.Pads.forStation(d.station_type, d.pad, d.station, { size: 220, flipped });
    return `<section class="card"><h2>Landing pad <button class="btn" id="padflip" title="Mirror the diagram if green lights are on your left">⇄ Flip</button></h2>
      <div class="pad-wrap">${pic ? pic.svg : ''}
        <div><div class="muted">Pad</div><div class="pad-num num">${esc(d.pad)}</div>
        <div class="sub">${esc(pic ? pic.desc : '')}</div>
        <div class="sub">${esc(d.station)}<br><span class="muted">${esc(d.station_type || '')}</span></div></div>
      </div></section>`;
  }

  // ------------------------------------------------------------ live money graph
  let money = null, moneyHours = +store.get('moneyHours', 6) || 6;
  function moneyCard() {
    const m = money;
    const btns = [1, 3, 6, 24].map(h => `<button class="btn ${h === moneyHours ? 'on' : ''}" data-money-h="${h}" style="padding:2px 8px;font-size:12px">${h}h</button>`).join(' ');
    const head = `<h2>Credits <span class="spacer"></span>${btns}</h2>`;
    if (!m || !m.points || m.points.length < 2) return `<section class="card wide">${head}<div class="empty">Not enough balance changes yet. The graph fills in as you play.</div></section>`;
    const W = 900, H = 200, L = 58, R = 12, T = 10, B = 24;
    const t0 = m.start, t1 = m.end;
    const vals = m.points.flatMap(p => [p[1], p[2]]);
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (hi === lo) { hi += 1; lo -= 1; }
    const pad = (hi - lo) * 0.08; lo -= pad; hi += pad;
    const X = t => L + (t - t0) / (t1 - t0) * (W - L - R), Y = v => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
    // both lines are step lines: a balance holds until the next change
    const path = i => m.points.map((p, k) => { const prev = m.points[k - 1]; return (k ? `H${X(p[0]).toFixed(1)}V${Y(p[i]).toFixed(1)}` : `M${X(p[0]).toFixed(1)},${Y(p[i]).toFixed(1)}`); }).join('');
    const real = path(1), est = path(2);
    const area = est + m.points.slice().reverse().map((p, k, a) => `${k ? 'H' : 'L'}${X(p[0]).toFixed(1)}V${Y(p[1]).toFixed(1)}`).join('') + 'Z';
    const ticks = [0, 1, 2, 3].map(k => { const v = lo + (hi - lo) * k / 3; return `<g><line x1="${L}" x2="${W - R}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}" stroke="var(--border)" stroke-width="1"/><text x="${L - 6}" y="${(Y(v) + 4).toFixed(1)}" text-anchor="end" fill="var(--text-muted)" font-size="11">${compact(Math.round(v))}</text></g>`; }).join('');
    const hrs = m.hours <= 3 ? 0.5 : m.hours <= 6 ? 1 : 4;
    let xt = ''; for (let t = Math.ceil(t0 / (hrs * 3600)) * hrs * 3600; t <= t1; t += hrs * 3600) xt += `<text x="${X(t).toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="var(--text-muted)" font-size="11">${esc(new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }))}</text>`;
    const last = m.points[m.points.length - 1];
    return `<section class="card wide">${head}
      <div class="row" style="gap:18px;flex-wrap:wrap;margin-bottom:6px">
        <span class="num" style="font-size:22px;font-weight:600">${compact(m.balance)}<small class="muted"> cr</small></span>
        ${m.pending > 0 ? `<span class="num" style="color:var(--warning)" title="Pending vouchers, bonds and missions">≈ ${compact(m.potential)} if you handed in everything</span>` : ''}
      </div>
      <svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Credit balance over the last ${m.hours} hours" style="display:block">
        ${ticks}${xt}
        <path d="${area}" fill="var(--warning)" opacity="0.14"/>
        <path d="${est}" fill="none" stroke="var(--warning)" stroke-width="1.6" stroke-dasharray="5 4"/>
        <path d="${real}" fill="none" stroke="var(--series-1)" stroke-width="2.2"/>
        <circle cx="${X(last[0]).toFixed(1)}" cy="${Y(last[1]).toFixed(1)}" r="3.5" fill="var(--series-1)"/>
      </svg>
      <div class="sub muted" style="font-size:12px;margin-top:4px"><span style="color:var(--series-1)">━</span> your balance · <span style="color:var(--warning)">╌</span> with what is pending. When a voucher or mission is handed in, the blue line climbs up to where the dashed one already was.${m.stale > 0 ? ` <span style="color:var(--warning)" title="Vouchers the journal never showed being handed in, so they are not counted">${compact(m.stale)} of vouchers older than ${m.stale_days} days left out.</span>` : ''}</div>
    </section>`;
  }

  function overview(live) {
    if (!live.cmdr) return '<div class="empty">Waiting for journals…</div>';
    const c = live.commander || {}, s = live.status || {}, inc = live.income || {}, ses = inc.session;
    const loc = c.docked && c.station ? `${esc(c.station)} · ${esc(c.system)}` : esc(c.system || 'Unknown');
    const flags = (s.flags || []).filter(f => !['In main ship', 'Shields up'].includes(f));
    const cmdrCard = `<section class="card"><h2>Commander ${live.is_current ? '<span class="chip good">live</span>' : '<span class="chip">last seen ' + esc(fmtTime(c.last_seen)) + '</span>'}</h2>
      <div class="hero num">${compact(live.balance)}<small>cr</small></div>
      <div class="sub num">${cr(live.balance)}</div>
      <dl class="kv"><dt>CMDR</dt><dd>${esc(c.name)}</dd>
        <dt>Ship</dt><dd>${esc(c.ship_name || '')} ${c.ship_ident ? '<span class="muted">' + esc(c.ship_ident) + '</span>' : ''}<br><span class="muted">${esc(c.ship_type || '')}</span></dd>
        <dt>Location</dt><dd>${loc}</dd>
        ${s.legal_state && s.legal_state !== 'Clean' ? `<dt>Legal</dt><dd>${esc(s.legal_state)}</dd>` : ''}
        ${s.destination ? `<dt>Target</dt><dd>${esc(s.destination)}</dd>` : ''}</dl>
      ${s.fuel_main != null ? `<div class="sub muted" style="margin:8px 0 2px">Fuel ${(+s.fuel_main).toFixed(1)} t${s.pips ? ` · pips SYS ${s.pips[0] / 2} · ENG ${s.pips[1] / 2} · WEP ${s.pips[2] / 2}` : ''}</div>` : ''}
      ${flags.length ? `<div class="chips">${flags.map(f => `<span class="chip ${/danger|Overheat|low/i.test(f) ? 'bad' : ''}">${esc(f)}</span>`).join('')}</div>` : ''}
    </section>`;

    const incCard = `<section class="card"><h2>Income ${ses ? (ses.active ? '<span class="chip good">this session</span>' : '<span class="chip">last session</span>') : ''}</h2>
      ${ses ? (() => {
        const pe = ses.pending || {}, any = (pe.total || 0) > 0;
        return `<div class="hero num">${compact(ses.per_hour)}<small>cr / play hour handed in</small></div>
        <div class="sub" style="margin-top:2px"><label title="Recent play averages every session of the last ${(ses.recent || {}).days || 7} days (a running average); this session counts only the current one, or the current one plus a restart soon after a crash. Either way only time played counts: time the game was down and stretches of 20+ minutes with nothing in the journal are left out."><select id="rate-scope"><option value="recent" ${ses.scope === 'recent' ? 'selected' : ''}>Recent play${ses.recent ? ' (' + ses.recent.sessions + ' session' + (ses.recent.sessions === 1 ? '' : 's') + ', ' + dur(ses.recent.play_hours) + ')' : ''}</option><option value="session" ${ses.scope === 'session' ? 'selected' : ''}>This session only</option></select> <span class="muted">${ses.scope === 'recent' ? 'this session: ' + compact(ses.per_hour_session) : 'recent: ' + compact((ses.recent || {}).per_hour || 0)}</span></label></div>
        ${any ? `<div class="sub num" style="margin-top:2px" title="Handed-in income plus pending bounties, bonds and missions, as if you handed everything in right now">≈ ${compact(ses.potential_per_hour)} cr / hour if you handed in everything now</div>` : ''}
        <div class="stats">
          <div class="stat"><div class="label">Earned</div><div class="value num">${compact(ses.earned)}</div></div>
          ${any ? `<div class="stat"><div class="label">Pending</div><div class="value num" style="color:var(--warn,#ffb347)">${compact(pe.total)}</div></div>` : ''}
          <div class="stat"><div class="label">Played</div><div class="value" title="Session length ${dur(ses.hours)}">${dur(ses.play_hours || ses.hours)}</div></div>
          ${ses.active ? `<div class="stat"><div class="label">Last 60 min</div><div class="value num">${compact(inc.last_hour)}</div></div>` : ''}
        </div>${barList(ses.by_category)}
        ${any ? `<div class="pend"><div class="label">Pending, not handed in yet</div>
          <table><tbody>
            ${pe.bounty ? `<tr><td>Bounty vouchers</td><td class="r num">${cr(pe.bounty)}</td></tr>` : ''}
            ${pe.bond ? `<tr><td>Combat bonds</td><td class="r num">${cr(pe.bond)}</td></tr>` : ''}
            ${pe.missions_ready ? `<tr><td>Missions ready to hand in (${pe.missions_ready_n})</td><td class="r num">${cr(pe.missions_ready)}</td></tr>` : ''}
            ${pe.missions_progress ? `<tr><td>Missions in progress (${pe.missions_open_n}), by kills so far</td><td class="r num">≈ ${cr(pe.missions_progress)}</td></tr>` : ''}
          </tbody></table></div>` : ''}
        ${ses.died ? `<div class="sub" style="margin-top:8px;color:var(--bad,#f27878)">You died this session with ${cr(ses.died.vouchers)} in vouchers${ses.died.missions ? ' and about ' + cr(ses.died.missions) + ' of missions' : ''} not yet handed in: what could have been, if they are lost.</div>` : ''}
        <div class="sub muted" style="margin-top:10px;font-size:12px">Bounties and combat bonds count when you hand them in (until then they are pending). Missions count when completed; the in-progress figure is an estimate from kills. Trade counts profit.</div>`;
      })()
        : '<div class="empty">No sessions yet</div>'}
    </section>`;

    const cg = live.cargo || {};
    const cap = cg.capacity || 0;
    const cargoCard = `<section class="card"><h2>Cargo <span class="num muted">${cg.count}${cap ? ' / ' + cap : ''} t</span></h2>
      ${cap ? meter(cg.count, cap, cg.count >= cap ? 'full' : '') : ''}
      ${cg.items.length ? `<table style="margin-top:10px"><tbody>${cg.items.map(i => `<tr><td>${esc(i.name)}
          ${i.mission ? '<span class="badge">mission</span>' : ''}${i.stolen ? '<span class="badge bad">stolen</span>' : ''}</td>
          <td class="r num">${i.count} t</td></tr>`).join('')}</tbody></table>` : '<div class="empty">Hold is empty</div>'}
    </section>`;

    const ms = (live.massacre || {}).stacks || [];
    const massCard = `<section class="card"><h2>Massacre stacks <a href="#" data-go="combat" class="muted" style="font-size:12px">details →</a></h2>
      ${ms.length ? ms.map(st => `<div style="margin-bottom:14px">
          <div class="row"><strong>${esc(st.target)}</strong><span class="spacer"></span><span class="num">${compact(st.reward)} cr</span></div>
          <div class="sub">${st.kills_remaining ? `<span class="num">${st.kills_remaining}</span> kills to go of ${st.kills_total}` : 'All kills done'} · ${st.missions} missions${st.ready ? ` · ${st.ready} ready` : ''}</div>
          <div style="margin-top:6px">${meter(st.kills_total - st.kills_remaining, st.kills_total, st.kills_remaining ? '' : 'done')}</div>
        </div>`).join('') : '<div class="empty">No massacre missions active</div>'}
    </section>`;

    const lk = live.locker || {};
    const lkRows = ['consumables', 'items', 'components', 'data'].flatMap(k => (lk[k] || []).map(x => `<tr><td>${esc(x.name)}</td><td class="r num">${x.count.toLocaleString()}</td></tr>`));
    const lockerCard = lkRows.length ? `<section class="card"><h2>Ship locker <span class="num muted">${(lk.total || 0).toLocaleString()}</span></h2><div class="scroll" style="max-height:220px"><table><tbody>${lkRows.join('')}</tbody></table></div></section>` : '';
    return `<div class="grid">${cmdrCard}${incCard}${moneyCard()}${padCard(live.docking)}${cargoCard}${massCard}${lockerCard}${logCard()}</div>`;
  }

  // The newest few lines of the journal log, using the same filters as the Log tab.
  function logCard() {
    const shown = [];
    for (let i = lg.rows.length - 1; i >= 0 && shown.length < OV_LINES; i--) if (lgVisible(lg.rows[i])) shown.push(lg.rows[i]);
    return `<section class="card wide"><h2>Journal log ${lg.isCurrent ? '<span class="chip good">live</span>' : ''}
        <a href="#" data-go="log" class="muted" style="font-size:12px">full log and filters →</a></h2>
      ${shown.length ? `<div class="lg-list-ov">${shown.map(r => `<div class="lg-row"><span class="lg-time num muted">${esc(lgClock(r.ts))}</span><span class="lg-evn">${esc(r.event)}</span><span class="lg-sum">${esc(r._sum)}</span></div>`).join('')}</div>`
        : `<div class="empty">${lg.rows.length ? 'Everything recent is filtered out. Open the log to change filters.' : 'Nothing logged yet. Events appear here as you play.'}</div>`}
    </section>`;
  }

  // ------------------------------------------------------------ massacre
  function massacre(data) {
    const stacks = data.stacks || [];
    const acc = data.accuracy || {};
    let html = '';
    if (!stacks.length) html += '<section class="card"><div class="empty">No massacre missions active. Accept some and they show up here.</div></section>';
    for (const st of stacks) {
      html += `<section class="card" style="margin-bottom:16px">
        <div class="stack-head">
          <div><h2 style="margin-bottom:4px">Target faction</h2><div style="font-size:20px;font-weight:600">${esc(st.target)}</div>
            <div class="sub">${st.systems.map(esc).join(', ') || ''}</div></div>
          <div class="stats" style="margin-top:0">
            <div class="stat"><div class="label">Kills to go</div><div class="value num" style="font-size:28px">${st.kills_remaining}</div></div>
            <div class="stat"><div class="label">Stack size</div><div class="value num">${st.kills_total}</div></div>
            <div class="stat"><div class="label">Payout</div><div class="value num">${compact(st.reward)}</div></div>
            <div class="stat" title="All mission kills ÷ kills you actually need. 1.0 = one faction only; higher is better."><div class="label">Stack ratio</div><div class="value num">${(st.ratio || 0).toFixed(2)}</div></div>
            <div class="stat" title="Total payout ÷ kills you actually need"><div class="label">Reward / kill</div><div class="value num">${compact(st.reward_per_kill || 0)}</div></div>
            <div class="stat"><div class="label">Ready to hand in</div><div class="value num">${st.ready} / ${st.missions}</div></div>
            <div class="stat" title="The game lets you hold 20 missions at once, of any type"><div class="label">Mission slots</div><div class="value num">${data.open_missions} / 20</div></div>
          </div>
        </div>
        ${st.untracked ? `<div class="sub" style="margin-top:10px"><span class="badge warn">heads up</span> ${st.untracked} mission(s) here don't target pirates. Kills can't be tracked for those, so they're kept out of the count.</div>` : ''}
        <div style="margin-top:12px">${st.givers.map(g => giverRow(g, st)).join('')}</div>
        <div class="sub" style="margin-top:8px"><b>Sum</b> · ${st.sum_kills} mission kills · ${compact(st.reward)} cr · ratio ${(st.ratio || 0).toFixed(2)}</div>
      </section>`;
    }
    html += `<div class="grid">
      <section class="card"><h2>How accurate is this?</h2>
        <div class="sub">The game doesn't say which mission a kill counted for. ED Slipstream assumes each kill of the target faction advances the oldest unfinished mission from <em>each</em> mission giver. When the game marks a mission complete, the count snaps to the truth.</div>
        ${acc.checked ? `<div class="stats"><div class="stat"><div class="label">Exactly right at completion</div><div class="value num">${acc.exact} / ${acc.checked}</div></div>
          <div class="stat"><div class="label">Average miss</div><div class="value num">${acc.avg_off} kills</div></div></div>` : '<div class="sub muted" style="margin-top:8px">No completed massacres to compare yet.</div>'}
        <div class="sub muted" style="margin-top:8px">Off by a few? Type the in-game progress into a mission's box and press Enter. Calibrations are kept.</div>
      </section>
      <section class="card"><h2>Recent bounties</h2>${(data.recent_kills || []).length ? `<div class="scroll" style="max-height:300px"><table><tbody>
        ${data.recent_kills.map(k => `<tr><td class="muted">${esc(fmtTime(k.ts))}</td><td>${esc(k.victim_faction)}<br><span class="muted">${esc(k.target || '')}</span></td><td class="r num">${compact(k.reward)}</td></tr>`).join('')}
        </tbody></table></div>` : '<div class="empty">No bounties yet</div>'}</section></div>`;
    return html;
  }

  function giverRow(g, st) {
    const isLimit = g.faction === st.limiting_giver;
    return `<div class="giver">
      <div><div class="name">${esc(g.faction)} ${isLimit ? '<span class="badge warn">sets the pace</span>' : ''}</div>
        <div class="meta">${g.missions.length} mission${g.missions.length > 1 ? 's' : ''} · ${compact(g.reward)} cr</div></div>
      <div>${meter(g.done, g.needed, g.remaining ? '' : 'done')}</div>
      <div class="r num">${g.done} / ${g.needed}<div class="meta" title="Difference to the biggest stack">Δmax ${g.delta > 0 ? '+' : ''}${g.delta}</div></div>
      <details class="missions" ${store.get('open.' + g.faction, false) ? 'open' : ''} data-faction="${esc(g.faction)}"><summary>missions</summary>
        <table><thead><tr><th>Order</th><th>Progress</th><th class="r">Reward</th><th>Expires</th><th>Status</th><th>Set progress</th></tr></thead><tbody>
        ${g.missions.map((m, i) => `<tr>
          <td>#${i + 1}${m.wing ? ' <span class="badge">wing</span>' : ''}</td>
          <td class="num">${m.tracked ? `${m.progress} / ${m.kill_count}` : `<span class="badge warn">${esc(m.target_type || 'not tracked')}</span>`}</td>
          <td class="r num">${compact(m.reward)}</td>
          <td>${m.expired ? '<span class="badge bad">expired</span>' : esc(until(m.expiry))}</td>
          <td>${m.status === 'active' && m.tracked && m.progress >= m.kill_count ? '<span class="badge">kills done, awaiting game</span>' : ''}${m.status === 'redirected' ? `<span class="badge good">done</span>${m.drift ? ` <span class="muted" title="Tracker was off by this much when the game marked it done">(${m.drift > 0 ? '+' : ''}${m.drift})</span>` : ''}` : (m.tracked && m.progress >= m.kill_count ? '' : 'in progress')}</td>
          <td>${m.tracked && m.status === 'active' ? `<input class="calib num" type="number" min="0" max="${m.kill_count}" value="${m.progress}" data-mid="${m.mission_id}" aria-label="Progress for mission ${i + 1}">` : ''}</td>
        </tr>`).join('')}</tbody></table></details>
    </div>`;
  }

  // ------------------------------------------------------------ missions
  function missions(data) {
    const ms = data.missions || [];
    return `<section class="card"><h2>Missions <label class="muted" style="text-transform:none;letter-spacing:0"><input type="checkbox" id="ended" ${showEnded ? 'checked' : ''}> include finished</label></h2>
      ${ms.length ? `<div class="scroll" style="max-height:none"><table><thead><tr><th>Mission</th><th>Giver</th><th>Destination</th><th class="r">Reward</th><th>Expires</th><th>Status</th></tr></thead><tbody>
      ${ms.map(m => `<tr><td>${esc(m.title)}${m.is_massacre ? ` <span class="badge">${m.progress ?? 0}/${m.kill_count ?? '?'}</span>` : ''}</td>
        <td>${esc(m.faction || '')}</td><td>${esc(m.dest_station || '')}${m.dest_station ? '<br>' : ''}<span class="muted">${esc(m.dest_system || '')}</span></td>
        <td class="r num">${compact(m.reward)}</td>
        <td>${m.status === 'active' ? (m.expired ? '<span class="badge bad">expired</span>' : esc(until(m.expiry))) : ''}</td>
        <td>${statusBadge(m.status)}</td></tr>`).join('')}
      </tbody></table></div>` : '<div class="empty">No missions</div>'}</section>`;
  }
  function statusBadge(s) {
    const map = { active: ['', 'active'], redirected: ['good', 'ready to hand in'], completed: ['good', 'completed'],
      failed: ['bad', 'failed'], abandoned: ['warn', 'abandoned'], gone: ['', 'gone'] };
    const [cls, label] = map[s] || ['', s];
    return `<span class="badge ${cls}">${esc(label)}</span>`;
  }

  // ------------------------------------------------------------ ships
  let shipSel = null, shipActive = null, fleetOpen = false;       // the picked ship is not remembered: the page opens on the ship you are flying
  const HP_SIZE = { 0: 'U', 1: 'S', 2: 'M', 3: 'L', 4: 'H' };
  const q1 = () => cmdr ? `?cmdr=${encodeURIComponent(cmdr)}` : '';

  function modRow(m, group) {
    const cls = group === 'hardpoints' || group === 'utility' ? (HP_SIZE[m.size] || '')
      : (m.size != null ? m.size : '') + (m.rating || '');
    const e = m.engineering;
    const tip = e ? `${e.engineer || ''}\n` + e.modifiers.map(x => `${x.label}: ${x.original ?? '?'} → ${x.value ?? '?'}`).join('\n') : '';
    const eng = e ? `<span class="badge eng" title="${esc(tip)}">G${esc(e.level)} ${esc(e.blueprint)}${e.experimental ? ' · ' + esc(e.experimental) : ''}</span>` : '';
    const hurt = m.health != null && m.health < 0.995 ? `<span class="badge ${m.health < 0.5 ? 'bad' : 'warn'}">${Math.round(m.health * 100)}%</span>` : '';
    return `<tr class="${m.on ? '' : 'off'}"><td class="mod-cls num">${esc(cls)}</td>
      <td>${esc(m.name)}${m.mount ? ` <span class="muted">${esc(m.mount)}</span>` : ''}${m.on ? '' : ' <span class="badge">off</span>'}${eng}${hurt}</td>${m.power != null ? `<td class="r num muted" title="Power draw${m.power_group ? ', priority group ' + m.power_group : ''}">${m.power ? m.power.toFixed(2) : '—'}${m.power_group ? ` <span class="badge">P${m.power_group}</span>` : ''}</td>` : ''}</tr>`;
  }
  function modCard(title, rows, group) {
    if (!rows || !rows.length) return '';
    return `<section class="card"><h2>${esc(title)} <span class="muted num">${rows.length}</span></h2><table><tbody>${rows.map(m => modRow(m, group)).join('')}</tbody></table></section>`;
  }

  function shipDetail(d) {
    const st = d.stats || {};
    const fmt = (v, u, dp = 1) => v == null ? '—' : `${(+v).toFixed(dp)} ${u}`;
    const head = `<div class="row"><div><h2 style="margin-bottom:4px">${esc(d.type || 'Ship')}</h2>
        <div style="font-size:20px;font-weight:600">${esc(d.name || '(unnamed)')} <span class="muted" style="font-size:14px">${esc(d.ident || '')}</span></div></div>
        <span class="spacer"></span>
        ${d.has_loadout ? `<div class="row" style="gap:8px">
          <a class="btn" href="/export/coriolis/${d.ship_id}${q1()}" target="_blank" rel="noopener" title="Opens this build in Coriolis">Open in Coriolis</a>
          <a class="btn" href="/export/edsy/${d.ship_id}${q1()}" target="_blank" rel="noopener" title="Sends this build to EDSY">Open in EDSY</a>
          <button class="btn" data-copy="${d.ship_id}" title="Copy the loadout JSON to paste into any Import box">Copy loadout</button>
          <a class="btn" href="/api/ships/${d.ship_id}/loadout.json?download=1${cmdr ? '&cmdr=' + encodeURIComponent(cmdr) : ''}" download>Download .json</a></div>` : ''}</div>`;
    if (!d.has_loadout) {
      return `<section class="card wide" style="margin-bottom:16px">${head}
        <div class="empty">No loadout saved for this ship yet.<br>The game only writes a ship's loadout while you're in it. Switch to it in the shipyard (or fly it) and it appears here.</div></section>`;
    }
    const m = d.modules || {};
    return `<section class="card wide" style="margin-bottom:16px">${head}
        <div class="stats">
          <div class="stat"><div class="label">Jump range</div><div class="value num">${fmt(st.jump_range, 'ly', 2)}</div></div>
          <div class="stat"><div class="label">Cargo</div><div class="value num">${st.cargo ?? '—'} t</div></div>
          <div class="stat"><div class="label">Fuel</div><div class="value num">${fmt(st.fuel_main, 't')}</div></div>
          <div class="stat"><div class="label">Unladen mass</div><div class="value num">${fmt(st.unladen_mass, 't')}</div></div>
          <div class="stat"><div class="label">Rebuy</div><div class="value num">${compact(st.rebuy)}</div></div>
          <div class="stat"><div class="label">Value</div><div class="value num">${compact(d.value)}</div></div>
          ${d.power ? `<div class="stat"><div class="label" title="Total of every module's draw, from the game's ModulesInfo file">Power draw</div><div class="value num">${d.power.draw.toFixed(2)} MW</div></div>` : ''}
        </div>
        <div class="sub muted" style="margin-top:10px">Loadout as of ${esc(fmtTime(d.loadout_ts))}.
          Coriolis and EDSY open in a new tab. If a site doesn't take the link, use <em>Copy loadout</em> and paste it into that site's Import box.</div></section>
      <div class="grid">${modCard('Hardpoints', m.hardpoints, 'hardpoints')}${modCard('Utility mounts', m.utility, 'utility')}
        ${modCard('Core internals', (m.core || []).concat(m.armour || []), 'core')}${modCard('Optional internals', m.optional, 'optional')}${modCard('Other', m.other, 'other')}</div>`;
  }

  async function ships() {
    const f = await api('/api/ships');
    if (!f.ships.length) return '<section class="card"><div class="empty">No ships yet. Your fleet appears once the game writes a loadout or you open the shipyard.</div></section>';
    if (f.active_id !== shipActive) { shipActive = f.active_id; shipSel = null; }       // you switched ships: follow
    const sel = f.ships.some(s => s.ship_id === shipSel) ? shipSel : (f.active_id ?? f.ships[0].ship_id);
    const detail = (await api(`/api/ships/${sel}`)).ship;
    const where = s => s.in_transit ? '<span class="badge warn">in transit</span>'
      : s.active && !s.station ? `In flight · ${esc(s.system || '?')}`
      : [s.station, s.system].filter(Boolean).map(esc).join(' · ') || '<span class="muted">unknown</span>';
    const rows = f.ships.map(s => `<tr class="ship-row ${s.ship_id === sel ? 'sel' : ''}" data-ship="${s.ship_id}" tabindex="0">
        <td><strong>${esc(s.type || 'Ship')}</strong> ${s.active ? '<span class="badge good">flying</span>' : ''}<br><span class="muted">${esc(s.name || '')} ${esc(s.ident || '')}</span></td>
        <td>${where(s)}</td>
        <td class="r num">${compact(s.value)}</td>
        <td class="r num">${s.jump_range != null ? s.jump_range.toFixed(1) + ' ly' : '—'}</td>
        <td class="r num">${s.cargo != null ? s.cargo + ' t' : '—'}</td>
        <td class="r num">${s.has_loadout ? `${s.engineered}/${s.modules}` : '—'}</td>
        <td>${s.has_loadout ? '<span class="badge good">loadout</span>' : '<span class="badge warn" title="Switch to this ship in the shipyard so the game writes its loadout">no loadout yet</span>'}</td></tr>`).join('');
    const pick = `<div class="row" style="margin-bottom:12px;gap:10px"><label class="muted" style="display:flex;gap:8px;align-items:center">Ship
        <select id="ship-pick" style="min-width:320px">${f.ships.map(x => `<option value="${x.ship_id}" ${x.ship_id === sel ? 'selected' : ''}>${esc(x.type || 'Ship')}${x.name || x.ident ? ' · ' + esc([x.name, x.ident].filter(Boolean).join(' ')) : ''}${x.active ? ' (flying)' : ''}</option>`).join('')}</select></label></div>`;
    const fleet = `<details class="card wide fleet" id="fleet-list" ${fleetOpen ? 'open' : ''} style="margin-top:16px"><summary><h2 style="display:inline">Fleet <span class="muted num">${f.ships.length} ships · ${compact(f.total_value)} cr</span></h2></summary>
        <div class="scroll" style="max-height:none;margin-top:10px"><table><thead><tr><th>Ship</th><th>Location</th><th class="r">Value</th><th class="r">Jump</th><th class="r">Cargo</th><th class="r" title="Engineered modules out of all modules">Eng.</th><th>Loadout</th></tr></thead><tbody>${rows}</tbody></table></div>
        ${f.no_loadout ? `<div class="sub muted" style="margin-top:8px">${f.no_loadout} ship${f.no_loadout > 1 ? 's have' : ' has'} no saved loadout yet. The game only writes a ship's loadout while you're in it.</div>` : ''}</details>`;
    return pick + (detail ? shipDetail(detail) : '') + fleet;
  }

  // ------------------------------------------------------------ ledger
  // The chart owns the time window; everything under it follows that window.
  let lchart = null, lchartCmdr = undefined, winData = null, winReq = 0;

  function ledgerShell() {
    return `<section class="card wide" style="margin-bottom:16px"><h2>Credits over time <span class="chip good" id="ledger-live" hidden title="New transactions appear as they happen">live</span></h2>
        <div class="sub muted" style="margin:-6px 0 12px">Your wallet balance, hour by hour. Bars below show money in and out. Dashed markers are ship purchases and sales, rebuys and carrier purchases.</div>
        <div id="lchart"></div></section>
      <div class="grid">
        <section class="card"><h2>Earned <span class="muted" style="text-transform:none;letter-spacing:0">value created, in view</span></h2><div id="lw-earned"></div></section>
        <section class="card"><h2>Money in <span class="muted" style="text-transform:none;letter-spacing:0">in view</span></h2><div id="lw-in"></div></section>
        <section class="card"><h2>Money out <span class="muted" style="text-transform:none;letter-spacing:0">in view</span></h2><div id="lw-out"></div></section>
        <section class="card wide"><h2>Transactions in view <span class="muted num" id="lw-count"></span></h2><div id="lw-table"></div></section>
      </div>`;
  }

  function sumVals(o) { return Object.values(o || {}).reduce((a, b) => a + b, 0); }

  let txKeys = new Set();
  const txKey = e => `${e.ts}|${e.event}|${e.amount}|${e.balance}`;

  function fillWindow(d) {
    // Same range as last time = a live refresh, so flag rows we haven't shown before.
    const sameRange = winData && winData.start === d.start && winData.end === d.end;
    const before = sameRange ? txKeys : null;
    txKeys = new Set((d.entries || []).map(txKey));
    winData = d;
    const tin = sumVals(d.income_by_category), tout = sumVals(d.spend_by_category);
    $('#lw-earned').innerHTML = barList(d.earned_by_category);
    $('#lw-in').innerHTML = `<div class="hero num" style="font-size:24px">+${compact(tin)}</div>` + barList(d.income_by_category);
    $('#lw-out').innerHTML = `<div class="hero num" style="font-size:24px">−${compact(tout)}</div>` + barList(d.spend_by_category, { spend: true });
    $('#lw-count').textContent = d.entry_count ? d.entry_count.toLocaleString() : '';
    $('#lw-table').innerHTML = (d.entries || []).length ? `<div class="scroll"><table><thead><tr><th>When</th><th>Category</th><th>Detail</th><th class="r">Amount</th><th class="r">Balance</th></tr></thead><tbody>
      ${d.entries.map(e => `<tr class="${before && !before.has(txKey(e)) ? 'new-row' : ''}"><td class="muted">${esc(fmtTime(e.ts))}</td><td>${esc(e.category)}</td><td>${esc(e.note || e.event.replace(/([a-z])([A-Z])/g, '$1 $2'))}</td>
        <td class="r num ${e.amount > 0 ? 'pos' : 'neg'}">${e.amount > 0 ? '+' : '−'}${Math.abs(e.amount).toLocaleString()}</td>
        <td class="r num muted">${e.balance != null ? e.balance.toLocaleString() : ''}</td></tr>`).join('')}
      </tbody></table></div>${d.entry_count > d.entries.length ? `<div class="sub muted">Showing the newest ${d.entries.length.toLocaleString()}. Zoom in to see the rest.</div>` : ''}`
      : '<div class="empty">No transactions in this range</div>';
  }

  async function loadWindow(startMs, endMs) {
    const req = ++winReq;
    const iso = ms => new Date(ms).toISOString().slice(0, 19) + 'Z';
    try {
      const d = await api(`/api/ledger/window?from=${iso(startMs)}&to=${iso(endMs)}`);
      if (req === winReq && tab === 'ledger') fillWindow(d);
    } catch { /* the banner reports lost contact */ }
  }

  function entriesAt(t0, t1) {
    if (!winData || winData.entry_count > winData.entries.length) return null;   // not all loaded: say "zoom in"
    return winData.entries.filter(e => { const t = Date.parse(e.ts); return t >= t0 && t < t1; });
  }

  async function ledgerRender(force, live) {
    if (force || !lchart || lchartCmdr !== cmdr || !document.getElementById('lchart')) {
      view.innerHTML = ledgerShell(); view.dataset.html = '';
      lchart = new window.LedgerChart($('#lchart'), { onWindow: loadWindow, entriesAt });
      lchartCmdr = cmdr; winData = null; txKeys = new Set();
    }
    ledgerHour = Math.floor(Date.now() / 36e5);
    const chip = $('#ledger-live'); if (chip && live) chip.hidden = !live.is_current;
    lchart.setData(await api('/api/ledger/series'));
  }


  // ------------------------------------------------------------ combat
  let kchart = null, kchartCmdr, kwin = null, kwinReq = 0, kKeys = new Set();

  function combatShell() {
    const sub = t => `<span class="muted" style="text-transform:none;letter-spacing:0">${t}</span>`;
    return `<section class="card wide" style="margin-bottom:16px"><h2>Combat profit over time</h2>
        <div class="sub muted" style="margin:-6px 0 12px">Running net of everything combat: bounties, bonds and combat missions, less ammo, repairs and rebuys. Dashed markers are rebuys.</div>
        <div id="kchart"></div></section>
      <div class="grid">
        <section class="card"><h2>Net ${sub('in view')}</h2><div id="kw-net"></div></section>
        <section class="card"><h2>Kills ${sub('in view')}</h2><div id="kw-kills"></div></section>
        <section class="card"><h2>Income ${sub('in view')}</h2><div id="kw-in"></div></section>
        <section class="card"><h2>Running costs ${sub('ammo, repairs, rebuys')}</h2><div id="kw-out"></div></section>
        <section class="card"><h2>Unredeemed ${sub('vouchers on hand')}</h2><div id="kw-pend"></div></section>
        <section class="card"><h2>Targets ${sub('by type')}</h2><div id="kw-type"></div></section>
        <section class="card"><h2>Factions ${sub('victims')}</h2><div id="kw-fac"></div></section>
        <section class="card"><h2>Systems ${sub('where the kills were')}</h2><div id="kw-sys"></div></section>
        <section class="card wide"><h2>Recent kills</h2><div id="kw-recent"></div></section>
        <section class="card wide"><h2>Combat transactions ${sub('in view')} <span class="muted num" id="kw-count"></span></h2><div id="kw-table"></div></section>
      </div>
      <h2 style="margin:24px 0 10px">Massacre missions</h2><div id="kmass"></div>`;
  }

  function killBars(rows) {
    const o = {}; (rows || []).forEach(r => { o[r.name] = r.kills; });
    return barList(o);
  }

  function fillCombat(d) {
    const same = kwin && kwin.start === d.start && kwin.end === d.end;
    const before = same ? kKeys : null;
    kKeys = new Set((d.entries || []).map(txKey));
    kwin = d;
    const [bn, bv] = d.kills.bounty, [on, ov] = d.kills.bond;
    $('#kw-net').innerHTML = `<div class="hero num ${d.net < 0 ? 'neg' : 'pos'}" style="font-size:24px">${d.net < 0 ? '−' : '+'}${compact(Math.abs(d.net))}</div>
      <div class="sub">${compact(d.income)} in · ${compact(d.costs)} out${d.cost_per_kill != null ? ` · ${compact(d.cost_per_kill)} costs per kill` : ''}</div>`;
    $('#kw-kills').innerHTML = `<div class="hero num" style="font-size:24px">${d.kills.total.toLocaleString()}</div>
      <div class="sub">${bn.toLocaleString()} bounties (${compact(bv)}) · ${on.toLocaleString()} bond kills (${compact(ov)})</div>`;
    $('#kw-in').innerHTML = barList(d.income_by_category);
    $('#kw-out').innerHTML = barList(d.cost_by_category, { spend: true });
    const pv = d.pending || {};
    $('#kw-pend').innerHTML = pv.vouchers > 0 ? `<div class="hero num" style="font-size:24px">${compact(pv.vouchers)}</div>
      <div class="sub">${compact(pv.bounty)} bounties · ${compact(pv.bond)} combat bonds · ${pv.kills} voucher${pv.kills === 1 ? '' : 's'}</div>
      ${pv.missions > 0 ? `<div class="sub">plus ${compact(pv.missions)} from combat and other missions on the way</div>` : ''}
      <div class="sub muted">Hand them in at a station that takes them.</div>` : '<div class="empty">All handed in</div>';
    $('#kw-type').innerHTML = killBars(d.by_type);
    $('#kw-fac').innerHTML = killBars(d.by_faction);
    $('#kw-sys').innerHTML = killBars(d.by_system);
    $('#kw-recent').innerHTML = (d.recent || []).length ? `<div class="scroll" style="max-height:300px"><table><tbody>
      ${d.recent.map(k => `<tr><td class="muted">${esc(fmtTime(k.ts))}</td><td>${esc(k.victim_faction || '')}<br><span class="muted">${esc(k.target || (k.kind === 'bond' ? 'Combat zone' : ''))}</span></td><td class="muted">${esc(k.system || '')}</td><td class="r num">${compact(k.reward || 0)}</td></tr>`).join('')}
      </tbody></table></div>` : '<div class="empty">No kills in this range</div>';
    $('#kw-count').textContent = d.entry_count ? d.entry_count.toLocaleString() : '';
    $('#kw-table').innerHTML = (d.entries || []).length ? `<div class="scroll"><table><thead><tr><th>When</th><th>Category</th><th>Detail</th><th class="r">Amount</th></tr></thead><tbody>
      ${d.entries.map(e => `<tr class="${before && !before.has(txKey(e)) ? 'new-row' : ''}"><td class="muted">${esc(fmtTime(e.ts))}</td><td>${esc(e.category)}</td><td>${esc(e.note || e.event.replace(/([a-z])([A-Z])/g, '$1 $2'))}</td>
        <td class="r num ${e.amount > 0 ? 'pos' : 'neg'}">${e.amount > 0 ? '+' : '−'}${Math.abs(e.amount).toLocaleString()}</td></tr>`).join('')}
      </tbody></table></div>${d.entry_count > d.entries.length ? `<div class="sub muted">Showing the newest ${d.entries.length.toLocaleString()}. Zoom in to see the rest.</div>` : ''}`
      : '<div class="empty">No combat transactions in this range</div>';
  }

  async function combatLoadWindow(startMs, endMs) {
    const req = ++kwinReq;
    const iso = ms => new Date(ms).toISOString().slice(0, 19) + 'Z';
    try {
      const d = await api(`/api/combat/window?from=${iso(startMs)}&to=${iso(endMs)}`);
      if (req === kwinReq && tab === 'combat') fillCombat(d);
    } catch { /* the banner reports lost contact */ }
  }

  function combatEntriesAt(t0, t1) {
    if (!kwin || kwin.entry_count > kwin.entries.length) return null;
    return kwin.entries.filter(e => { const t = Date.parse(e.ts); return t >= t0 && t < t1; });
  }

  async function combatRender(force) {
    if (force || !kchart || kchartCmdr !== cmdr || !document.getElementById('kchart')) {
      view.innerHTML = combatShell(); view.dataset.html = '';
      kchart = new window.LedgerChart($('#kchart'), { onWindow: combatLoadWindow, entriesAt: combatEntriesAt, noLog: true, seriesName: 'Net profit' });
      kchartCmdr = cmdr; kwin = null; kKeys = new Set();
    }
    kchart.setData(await api('/api/combat/series'));
    const m = $('#kmass');
    if (m) { const h = massacre(await api('/api/massacre')); if (m.dataset.html !== h) { m.innerHTML = h; m.dataset.html = h; } }
  }

  // ------------------------------------------------------------ fleet carrier
  let carMode = store.get('carMode', 'ledger');     // 'ledger' | 'calc'
  let cchart = null, cchartKey = '', cwin = null, cwinReq = 0, carrierSel = null, carKeys = new Set();
  let calcState = null, calcTimer = 0, calcReq = 0;

  const carQ = () => carrierSel ? `carrier=${carrierSel}` : '';
  const withCar = path => path + (carrierSel ? (path.includes('?') ? '&' : '?') + carQ() : '');

  function frChips(f) {
    if (!f) return '<span class="chip" title="Needs EDMarketConnector">Exact upkeep: use ED Slipstream as an EDMarketConnector plugin</span>';
    const fin = f.finance || {}, m = f.market || {}, n = v => (v == null ? null : (+v).toLocaleString());
    const bits = [['Upkeep', fin.maintenance], ['Services', fin.servicesCost], ['Jumps', fin.jumpsCost], ['All-time trade profit', m.allTimeProfit]]
      .filter(([, v]) => v != null).map(([k, v]) => `<span class="chip" title="From Frontier">${k} ${n(v)} cr</span>`);
    return `<span class="chip good" title="Read from Frontier's servers">From Frontier${f.ts ? ' ' + esc(fmtTime(f.ts)) : ''}</span>` + bits.join('');
  }

  function carStatus(info) {
    const c = info.carrier;
    if (!c) return `<section class="card wide"><h2>Fleet carrier</h2><div class="empty">No fleet carrier seen yet for this commander. Open your carrier management screen in game (or make a deposit) and it will show up here.
      The trade calculator below works without one.</div></section>`;
    const used = (c.capacity || 0) - (c.free_space || 0);
    const taxes = Object.entries(c.taxes || {}).filter(([, v]) => v > 0).map(([k, v]) => `${k} ${v}%`);
    const crew = (c.crew || []).filter(x => x.on).map(x => x.role);
    const orders = c.orders || [];
    return `<section class="card wide"><h2>${esc(c.name || 'Fleet carrier')} <span class="muted" style="text-transform:none;letter-spacing:0">${esc(c.callsign || '')}</span></h2>
      <div class="stats">
        <div class="stat"><div class="label">Balance</div><div class="value num">${c.balance != null ? c.balance.toLocaleString() + ' cr' : '—'}</div></div>
        <div class="stat"><div class="label">Available (above reserve)</div><div class="value num">${c.available != null ? compact(c.available) : '—'}</div></div>
        <div class="stat"><div class="label">Reserve</div><div class="value num">${c.reserve != null ? compact(c.reserve) : '—'}${c.reserve_pct != null ? ` <span class="muted" style="font-size:12px">${c.reserve_pct}%</span>` : ''}</div></div>
        <div class="stat"><div class="label">Tritium</div><div class="value num">${c.fuel != null ? c.fuel.toLocaleString() + ' t' : '—'}</div></div>
        <div class="stat"><div class="label">Location</div><div class="value">${esc(c.system || '—')}</div></div>
        <div class="stat"><div class="label">Jump range</div><div class="value num">${c.jump_range ? Math.round(c.jump_range) + ' ly' : '—'}</div></div>
      </div>
      ${c.capacity ? `<div style="margin-top:14px"><div class="sub muted" style="margin:0 0 4px">Space used: ${used.toLocaleString()} of ${c.capacity.toLocaleString()} t
        · crew ${(c.crew_space || 0).toLocaleString()} · cargo ${(c.cargo || 0).toLocaleString()}${c.cargo_reserved ? ` (+${c.cargo_reserved.toLocaleString()} reserved)` : ''}${c.ship_packs || c.module_packs ? ` · packs ${(c.ship_packs || 0) + (c.module_packs || 0)}` : ''}</div>${meter(used, c.capacity)}</div>` : ''}
      <div class="chips">
        ${c.docking ? `<span class="chip">Docking: ${esc(c.docking)}${c.notorious ? ' + notorious' : ''}</span>` : ''}
        ${taxes.length ? `<span class="chip">Service tax: ${esc(taxes.join(', '))}</span>` : ''}
        ${crew.length ? `<span class="chip" title="Active crew">${esc(crew.join(' · '))}</span>` : ''}
        ${c.decommission ? '<span class="chip bad">Decommission pending</span>' : ''}
        ${frChips(info.frontier)}
        ${c.ts ? `<span class="chip" title="The game only reports this when you open the carrier screens">Last reading ${esc(fmtTime(c.ts))}</span>` : ''}
      </div>
      ${info.station && info.station.ships ? `<table style="margin-top:12px"><thead><tr><th>Shipyard on the carrier</th><th class="r">Price</th></tr></thead><tbody>${info.station.ships.map(x => `<tr><td>${esc(x.type)}</td><td class="r num">${(x.price || 0).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : ''}
      ${orders.length ? `<table class="car-orders" style="margin-top:12px"><thead><tr><th>Open trade order</th><th></th><th class="r">Amount</th><th class="r">Price</th></tr></thead><tbody>
        ${orders.map(o => `<tr><td>${esc(o.commodity)}${o.black ? ' <span class="muted">(black market)</span>' : ''}</td><td>${o.kind === 'buy' ? 'carrier buys' : 'carrier sells'}</td>
          <td class="r num">${(o.qty || 0).toLocaleString()} t</td><td class="r num">${(o.price || 0).toLocaleString()}</td></tr>`).join('')}</tbody></table>` : ''}
      </section>`;
  }

  function carLedgerShell() {
    return `<section class="card wide" style="margin-bottom:16px"><h2>Carrier balance over time <span class="chip good" id="car-live" hidden>live</span></h2>
        <div class="sub muted" style="margin:-6px 0 12px">Hour by hour. The game reports the carrier's balance only when you open its screens, so earnings from freighters and upkeep show up as one
        <b>inferred</b> line between two readings. Deposits and withdrawals are exact. Dashed markers are jumps.</div>
        <div id="cchart"></div></section>
      <div class="grid">
        <section class="card"><h2>Money in <span class="muted" style="text-transform:none;letter-spacing:0">in view</span></h2><div id="cw-in"></div></section>
        <section class="card"><h2>Money out <span class="muted" style="text-transform:none;letter-spacing:0">in view</span></h2><div id="cw-out"></div></section>
        <section class="card wide"><h2>Carrier transactions in view <span class="muted num" id="cw-count"></span></h2><div id="cw-table"></div></section>
      </div>`;
  }

  const carKey = e => `${e.ts}|${e.event}|${e.amount}|${e.balance}`;
  function carFillWindow(d) {
    const same = cwin && cwin.start === d.start && cwin.end === d.end;
    const before = same ? carKeys : null;
    carKeys = new Set((d.entries || []).map(carKey)); cwin = d;
    const tin = sumVals(d.income_by_category), tout = sumVals(d.spend_by_category);
    $('#cw-in').innerHTML = `<div class="hero num" style="font-size:24px">+${compact(tin)}</div>` + barList(d.income_by_category);
    $('#cw-out').innerHTML = `<div class="hero num" style="font-size:24px">−${compact(tout)}</div>` + barList(d.spend_by_category, { spend: true });
    $('#cw-count').textContent = d.entry_count ? d.entry_count.toLocaleString() : '';
    $('#cw-table').innerHTML = (d.entries || []).length ? `<div class="scroll"><table><thead><tr><th>When</th><th>Category</th><th>Detail</th><th class="r">Amount</th><th class="r">Balance</th></tr></thead><tbody>
      ${d.entries.map(e => `<tr class="${before && !before.has(carKey(e)) ? 'new-row' : ''}"><td class="muted">${esc(fmtTime(e.ts))}</td><td>${esc(e.category)}</td><td>${esc(e.note || '')}</td>
        <td class="r num ${e.amount > 0 ? 'pos' : e.amount < 0 ? 'neg' : 'muted'}">${e.amount ? (e.amount > 0 ? '+' : '−') + Math.abs(e.amount).toLocaleString() : ''}</td>
        <td class="r num muted">${e.balance != null ? e.balance.toLocaleString() : ''}</td></tr>`).join('')}
      </tbody></table></div>${d.entry_count > d.entries.length ? `<div class="sub muted">Showing the newest ${d.entries.length.toLocaleString()}. Zoom in to see the rest.</div>` : ''}`
      : '<div class="empty">No carrier transactions in this range</div>';
  }
  async function carLoadWindow(startMs, endMs) {
    const req = ++cwinReq, iso = ms => new Date(ms).toISOString().slice(0, 19) + 'Z';
    try {
      const d = await api(withCar(`/api/carrier/window?from=${iso(startMs)}&to=${iso(endMs)}`));
      if (req === cwinReq && tab === 'carrier' && carMode === 'ledger') carFillWindow(d);
    } catch { /* banner reports it */ }
  }
  function carEntriesAt(t0, t1) {
    if (!cwin || cwin.entry_count > cwin.entries.length) return null;
    return cwin.entries.filter(e => { const t = Date.parse(e.ts); return t >= t0 && t < t1; });
  }

  // ---- calculator
  const CC_NUM = ['commission', 'cargo', 'freighter_cargo', 'current_cargo'];
  const numShow = v => (v === 0 || v === '0' || v == null) ? '' : String(+v);      // 0.0 -> blank, 10.0 -> 10
  function ccField(id, label, val, attrs = '') { return `<label>${label}<input id="cc-${id}" value="${esc(val)}" ${attrs}></label>`; }
  function ccSelect(id, label, val, names) {       // a drop-down of every commodity (a name saved earlier that is not on the list is kept)
    const all = val && !names.includes(val) ? [val, ...names] : names;
    return `<label>${label}<select id="cc-${id}"><option value="">Choose a commodity…</option>${all.map(n => `<option ${n === val ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></label>`;
  }
  function ccRead() {
    const v = id => { const el = document.getElementById('cc-' + id); return el ? el.value : ''; };
    const chk = id => { const el = document.getElementById('cc-' + id); return el ? el.checked : true; };
    const arr = v('arrival');
    return {
      commission: v('commission'), cargo: v('cargo'), cargo_auto: chk('cargo_auto'), auto_state: chk('auto_state'), freighter_cargo: v('freighter_cargo'), current_cargo: v('current_cargo'),
      system1: v('system1'), station1: v('station1'), system2: v('system2'), station2: v('station2'),
      arrival: arr ? Math.floor(new Date(arr).getTime() / 1000) : null, state: v('state'),
      c1: { name: v('c1-name'), buy: v('c1-buy'), sell: v('c1-sell') },
      c2: { name: v('c2-name'), buy: v('c2-buy'), sell: v('c2-sell') },
    };
  }
  function localInput(epoch) {            // epoch seconds -> value for <input type=datetime-local> (browser's own time zone)
    if (!epoch) return '';
    const d = new Date(epoch * 1000), p = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
  }
  function calcShell(d) {
    const p = d.params;
    const stationOpts = d.stations.map(s => `<option value="${esc(s.station)}">${esc(s.system || '')}</option>`).join('');
    return `<section class="card wide"><h2>Trade calculator <span class="muted" style="text-transform:none;letter-spacing:0">pick the goods; the stations, prices and where to jump are worked out</span></h2>
      <div class="ccf cc-pick">
        ${ccSelect('c1-name', 'Take this from station 1 to station 2', p.c1.name, d.commodity_names)}
        ${ccSelect('c2-name', 'Bring this back', p.c2.name, d.commodity_names)}
      </div>
      <div class="cc-note" id="cc-alts" style="margin-top:10px"></div>
      <div class="cc-note" id="cc-route"></div></section>
      <div id="cc-out"></div>
      <details class="card wide cc-more"><summary>Prices, stations and options</summary>
        <div class="sub muted" style="margin:8px 0">Everything here is filled in for you; change it only if you want something different. Saved as you type.</div>
        <div class="ccf">
          ${ccField('commission', 'Carrier commission %', numShow(p.commission), 'inputmode="decimal"')}
          ${ccField('cargo', 'Carrier cargo moved (t)', numShow(p.cargo), 'inputmode="numeric"' + (p.cargo_auto && d.space ? ' disabled' : ''))}
          ${ccField('freighter_cargo', 'One freighter holds (t)', numShow(p.freighter_cargo), 'inputmode="numeric"')}
          ${ccField('current_cargo', 'Delivered so far (t)', numShow(p.current_cargo), 'inputmode="numeric"')}
        </div>
        <div class="cc-chk" style="margin:8px 0 2px"><label style="display:flex;gap:6px;align-items:center"><input type="checkbox" id="cc-cargo_auto" ${p.cargo_auto ? 'checked' : ''}> Work out the cargo moved from the carrier's free space</label></div>
        <div class="cc-note" id="cc-space" style="margin:0 0 12px">${ccSpace(d)}</div>
        <div class="cc-block"><h3>Stations</h3><div class="ccf">
          ${ccField('station1', 'Station 1', p.station1, 'list="cc-stations" autocomplete="off"')}
          ${ccField('system1', 'System 1', p.system1)}
          ${ccField('station2', 'Station 2', p.station2, 'list="cc-stations" autocomplete="off"')}
          ${ccField('system2', 'System 2', p.system2)}
          <datalist id="cc-stations">${stationOpts}</datalist>
        </div></div>
        <div class="cc-block"><h3>Prices</h3><div class="ccf">
          ${ccField('c1-buy', 'Commodity 1: buy at station 1 (cr)', numShow(p.c1.buy), 'inputmode="numeric"')}
          ${ccField('c1-sell', 'Commodity 1: sell at station 2 (cr)', numShow(p.c1.sell), 'inputmode="numeric"')}
          ${ccField('c2-buy', 'Commodity 2: buy at station 2 (cr)', numShow(p.c2.buy), 'inputmode="numeric"')}
          ${ccField('c2-sell', 'Commodity 2: sell at station 1 (cr)', numShow(p.c2.sell), 'inputmode="numeric"')}
        </div>
        <div style="margin-top:10px"><button class="btn" id="cc-fill">Fill prices from market visits</button>
          <span class="cc-note" id="cc-fillnote">Uses prices from the last time you opened each station's commodity market in game.</span></div></div>
        <div class="cc-block"><h3>Where to look (EDDN prices)</h3>
          <div class="cce"><label>Look near <input id="cce-near" value="${esc(store.get('ccNear', ''))}" placeholder="my current system" style="width:200px"></label>
            <label>within <input id="cce-ly" value="${esc(store.get('ccLy', 150))}" inputmode="numeric" style="width:70px"> ly</label>
            <label style="display:flex;gap:6px;align-items:center"><input type="checkbox" id="cce-on"> Listen to EDDN</label>
            <span class="cc-note" id="cce-status"></span></div></div>
        <div class="cc-block"><h3>Status</h3><div class="ccf">
          <label>Where the carrier is now<select id="cc-state" ${p.auto_state ? 'disabled' : ''}>${d.states.map(s => `<option ${s === p.state ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select></label>
          ${ccField('arrival', 'Next arrival', localInput(p.arrival), 'type="datetime-local"' + (p.auto_state ? ' disabled' : ''))}
        </div><div class="cc-chk" style="margin-top:8px"><label style="display:flex;gap:6px;align-items:center"><input type="checkbox" id="cc-auto_state" ${p.auto_state ? 'checked' : ''}> Follow the carrier automatically: a jump booked to one of the two systems sets the trade status and arrival time (untick to set them by hand)</label></div></div>
      </details>
      <details class="card wide cc-more" id="dc-block"><summary>Discord <span class="muted" id="dc-sum"></span></summary>
        <div class="sub muted" style="margin:8px 0">Keeps <b>one</b> message in one channel up to date. In Discord: channel settings → Integrations → Webhooks → New Webhook → Copy Webhook URL, then paste it here.
          The URL works like a password for that channel, so it stays on this PC and is only shown hidden. The message is edited whenever the status, prices or cargo change, including when the carrier books or makes a jump on your route.</div>
        <div class="cce"><label>Webhook URL <input id="dc-url" type="password" autocomplete="off" placeholder="https://discord.com/api/webhooks/…" style="width:340px"></label>
          <button class="btn" id="dc-save">Connect</button>
          <label style="display:flex;gap:6px;align-items:center"><input type="checkbox" id="dc-auto"> Update it automatically</label></div>
        <div class="cce" style="margin-top:8px"><button class="btn" id="dc-send">Update the message now</button>
          <button class="btn" id="dc-new" title="Leave the old message alone and post a fresh one">Post it as a new message</button>
          <button class="btn" id="dc-off">Disconnect</button><span class="cc-note" id="dc-status"></span></div>
      </details>`;
  }
  const M = n => Math.round(n).toLocaleString();
  function calcOut(r) {
    const [a, b] = r.commodities, p = r.params, ins = r.instructions || { steps: [] };
    const row = (label, f) => `<tr><td>${label}</td><td class="r num">${f(a)}</td><td class="r num">${f(b)}</td></tr>`;
    const mark = { done: '✓', differs: '≈', todo: '○' };
    const steps = ins.steps.map(st => {
      const cls = `cc-step cc-${st.state}`;
      if (st.kind === 'jump') return `<div class="${cls}"><span class="cc-n"></span><b>${esc(st.text)}</b>${st.state === 'now' && ins.booked ? ' <span class="chip">jump booked</span>' : ''}</div>`;
      return `<div class="${cls}"><span class="cc-n"></span><div><b>${esc(st.title)}</b>
        ${st.lines.map(l => `<div class="cc-line ${l.status || ''}">${l.status ? `<span class="cc-mk">${mark[l.status]}</span>` : ''}${esc(l.text)}${l.note ? ` <span class="muted">(${esc(l.note)}; the figures below use that)</span>` : ''}</div>`).join('')}</div></div>`;
    }).join('');
    const where = ins.here ? `The carrier is at <b>${esc(ins.here)}</b>${ins.booked ? `, jump booked to <b>${esc(ins.booked)}</b>${p.arrival ? ' for ' + esc(fmtTime(new Date(p.arrival * 1000).toISOString())) : ''}` : ''}.` : 'No carrier position known yet.';
    const ready = p.c1.name && p.c2.name && p.station1 && p.station2;
    return `<div class="grid" style="margin-top:16px">
      <section class="card"><h2>Carrier commission</h2><div class="hero num">${compact(r.carrier_total)}<small>cr</small></div>
        <div class="sub muted num">on ${M(p.cargo)} t each way</div></section>
      <section class="card"><h2>Freighters' profit</h2><div class="hero num">${compact(r.freighter_total)}<small>cr</small></div>
        <div class="sub muted num">${M(a.freighter_cut)} and ${M(b.freighter_cut)} cr per tonne · about ${r.trips.toFixed(0)} freighter loads each way</div></section>
      <section class="card wide"><h2>Set up the carrier <span class="muted" style="text-transform:none;letter-spacing:0">${where}</span></h2>
        ${ready ? `<div class="cc-steps">${steps}</div>` : '<div class="cc-note">Choose the goods above and the stations are picked for you.</div>'}
        <div class="cc-note">${r.actual ? '≈ The game does not always take the exact price, so where the carrier\'s market has been read (through EDMC) its real prices are used for the profit and the Discord message. ' : ''}${ins.ts ? 'Market read ' + esc(fmtTime(ins.ts)) + '.' : 'Once EDMC reads the carrier\'s market, each order is ticked off here.'}</div>
        <details style="margin-top:8px"><summary class="muted">Show the numbers</summary><div class="scroll"><table><thead><tr><th></th><th class="r">${esc(p.c1.name || 'Commodity 1')}</th><th class="r">${esc(p.c2.name || 'Commodity 2')}</th></tr></thead><tbody>
        ${row('Freighter buys from station', c => M(c.buy))}
        ${row('Carrier buys from freighters at', c => M(c.carrier_buys_at))}
        ${row('Carrier sells to freighters at', c => M(c.carrier_sells_at))}
        ${row('Freighter sells to station', c => M(c.sell))}
        ${row('Carrier cut per unit', c => M(c.carrier_cut))}
        ${row('Freighter cut per unit', c => M(c.freighter_cut))}
        ${row('<b>Carrier profit</b>', c => `<b>${M(c.carrier_profit)}</b>`)}
        ${row('<b>Freighters profit</b>', c => `<b>${M(c.freighter_profit)}</b>`)}
        </tbody></table></div></details></section></div>`;
  }
  function ccRoute(p) {
    const el = document.getElementById('cc-route'); if (!el) return;
    el.innerHTML = p.station1 && p.station2 ? `Route: <b>${esc(p.station1)}</b> (${esc(p.system1)}) ⇄ <b>${esc(p.station2)}</b> (${esc(p.system2)})` : '';
  }
  function ccSpace(d) {
    const sp = d.space, p = d.params;
    if (!sp) return 'No reading of the carrier\'s space yet. Open the carrier management screen in game (or let EDMC read it) and the amount can be worked out for you.';
    const t = x => M(x) + ' t';
    return `Space ${t(sp.total)} − services ${t(sp.services)} (crew ${t(sp.crew)}${sp.ship_packs || sp.module_packs ? `, packs ${t(sp.ship_packs + sp.module_packs)}` : ''}) − tritium ${t(sp.tritium)}` +
      `${sp.tritium_order >= 1000 ? ' (your purchase order)' : ' (kept free for fuel'}${sp.tritium_order >= 1000 ? '' : sp.tritium_order ? `; your ${t(sp.tritium_order)} order fits inside it)` : ')'} = <b>${t(sp.amount)}</b> to move` +
      `${p.cargo_auto ? '' : ' (you are using your own figure)'}. From ${sp.source === 'Frontier' ? 'Frontier\'s reading ' : 'the journal, '}${esc(fmtTime(sp.ts) || '')}.`;
  }
  async function ccSync() {            // pick up what the server worked out while the page was open (jumps, new space reading)
    if (editing || !document.getElementById('cc-out')) return;
    const d = await (await fetch('/api/carrier/calc')).json(), p = d.params;
    const set = (id, v) => { const el = document.getElementById('cc-' + id); if (el && document.activeElement !== el) el.value = v; };
    set('state', p.state); set('arrival', localInput(p.arrival));
    if (p.cargo_auto && d.space) set('cargo', numShow(p.cargo));
    $('#cc-space').innerHTML = ccSpace(d); $('#cc-out').innerHTML = calcOut(d); ccRoute(p);
    dcLoad();
  }
  async function dcLoad() {
    if (!document.getElementById('dc-block')) return;
    const s = await (await fetch('/api/discord/status')).json();
    $('#dc-auto').checked = !!s.auto;
    const st = s.status || {};
    $('#dc-sum').textContent = s.connected ? '· connected' : '· not connected';
    $('#dc-status').textContent = !s.connected ? 'Not connected.' :
      `Connected to ${s.where}. ${s.has_message ? 'One message is being kept up to date. ' : 'No message posted yet. '}${st.text ? st.text : ''}`;
    $('#dc-status').className = 'cc-note' + (st.ok === false ? ' stg-err' : '');
    $('#dc-off').disabled = !s.connected; $('#dc-send').disabled = $('#dc-new').disabled = !s.connected;
  }
  async function dcPost(body, working) {
    $('#dc-status').textContent = working;
    const r = await stgPost('/api/settings/discord', body);
    if (r.ok === false) { $('#dc-status').textContent = r.error || 'Failed'; $('#dc-status').className = 'cc-note stg-err'; return; }
    dcLoad();
  }
  async function calcPost() {
    const req = ++calcReq;
    try {
      const r = await fetch('/api/carrier/calc', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(ccRead()) });
      const d = await r.json();
      if (req === calcReq && document.getElementById('cc-out')) {
        $('#cc-out').innerHTML = calcOut(d);
        const cg = $('#cc-cargo'); cg.disabled = !!(d.params.cargo_auto && d.space); if (d.params.cargo_auto && d.space) cg.value = numShow(d.params.cargo);
        $('#cc-space').innerHTML = ccSpace(d); ccRoute(d.params);
        $('#cc-state').disabled = $('#cc-arrival').disabled = !!d.params.auto_state;
      }
    } catch { /* the banner reports lost contact */ }
  }
  function calcChanged() { clearTimeout(calcTimer); calcTimer = setTimeout(calcPost, 200); }
  async function calcFill() {
    const note = $('#cc-fillnote'), p = ccRead();
    const get = async (station, system) => station ? (await (await fetch(`/api/carrier/market?station=${encodeURIComponent(station)}&system=${encodeURIComponent(system)}`)).json()) : { found: false };
    const [m1, m2] = await Promise.all([get(p.station1, p.system1), get(p.station2, p.system2)]);
    const pick = (m, name) => { if (!m.found || !name) return null; const k = Object.keys(m.prices).find(x => x.toLowerCase() === name.toLowerCase()); return k ? m.prices[k] : null; };
    const set = (id, v) => { if (v != null) $('#cc-' + id).value = v; };
    const msgs = [];
    for (const [n, m1x, m2x, bid, sid] of [[1, m1, m2, 'c1-buy', 'c1-sell'], [2, m2, m1, 'c2-buy', 'c2-sell']]) {
      const name = n === 1 ? p.c1.name : p.c2.name, from = pick(m1x, name), to = pick(m2x, name);
      if (!name) { msgs.push(`Pick commodity ${n} first.`); continue; }
      if (from && from.buy) set(bid, from.buy); else msgs.push(`No buy price for ${name} at station ${n} yet.`);
      if (to && to.sell) set(sid, to.sell); else msgs.push(`No sell price for ${name} at station ${n === 1 ? 2 : 1} yet.`);
    }
    const ages = [m1, m2].flatMap(m => m.found ? Object.values(m.prices).slice(0, 1).map(x => x.ts) : []).filter(Boolean);
    note.textContent = (msgs.length ? msgs.join(' ') + ' Open that station\'s commodity market in game and try again. ' : 'Prices filled. ') +
      (ages.length ? `Market data from ${ages.map(fmtTime).join(' and ')}.` : '');
    calcPost();
  }

  // ---- EDDN: best trades, automatic stations, and the way back
  const ccE = { items: [], back: {}, names: [] };
  const ccQ = () => `near=${encodeURIComponent(store.get('ccNear', ''))}&ly=${encodeURIComponent(store.get('ccLy', 150))}`;
  function ccFillSelect(id, groups) {      // groups: [[label, [[value, text], ...]], ...]; keeps the chosen value
    const sel = document.getElementById('cc-' + id); if (!sel) return;
    const cur = sel.value, seen = new Set();
    let html = '<option value="">Choose a commodity…</option>';
    for (const [label, opts] of groups) {
      const o = opts.filter(([v]) => !seen.has(v)); o.forEach(([v]) => seen.add(v));
      if (o.length) html += `<optgroup label="${esc(label)}">${o.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join('')}</optgroup>`;
    }
    if (cur && !seen.has(cur)) html += `<option value="${esc(cur)}">${esc(cur)}</option>`;
    sel.innerHTML = html; sel.value = cur;
  }
  const ccAll = () => ['Commonly traded', ccE.names.map(n => [n, n])];
  async function ccEddnLoad() {
    if (!document.getElementById('cce-status')) return;
    const [st, rk] = await Promise.all([api('/api/eddn/status?' + ccQ()), api('/api/eddn/ranking?' + ccQ())]);
    ccE.items = rk.items || [];
    $('#cce-on').checked = !!st.enabled;
    $('#cce-status').textContent = !st.enabled ? 'Listening is off.' :
      `${st.state}: ${st.stations} stations with prices, ${st.systems} systems known` + (st.newest ? `, newest ${fmtTime(st.newest)}` : '') +
      (rk.near ? `, looking near ${rk.near}` : ' (location unknown, so the whole galaxy is searched)') + (st.error ? ` · ${st.error}` : '');
    ccFillSelect('c1-name', [['Best trades right now (profit per tonne)', ccE.items.map(i => [i.commodity, `${i.commodity} · +${M(i.profit)} cr/t`])], ccAll()]);
    ccBack();
  }
  async function ccBack() {                // what is worth bringing back from station 2 to station 1
    const p = ccRead(); ccE.back = {};
    if (p.station1 && p.station2) {
      const r = await api(`/api/eddn/pair?buy_station=${encodeURIComponent(p.station2)}&buy_system=${encodeURIComponent(p.system2)}&sell_station=${encodeURIComponent(p.station1)}&sell_system=${encodeURIComponent(p.system1)}`);
      for (const i of r.items || []) ccE.back[i.commodity] = i;
    }
    const best = Object.values(ccE.back);
    ccFillSelect('c2-name', [[best.length ? 'Best for the way back (profit per tonne)' : 'Best for the way back', best.map(i => [i.commodity, `${i.commodity} · +${M(i.profit)} cr/t`])], ccAll()]);
  }
  async function ccPickOutbound(name) {
    const set = (id, v) => { const el = document.getElementById('cc-' + id); if (el && v != null) el.value = v; };
    if (!name) return;
    const o = await api(`/api/eddn/options?commodity=${encodeURIComponent(name)}&${ccQ()}`);
    const b = o.buy[0], sl = o.sell[0];
    if (b) { set('station1', b.station); set('system1', b.system); set('c1-buy', b.price); }
    if (sl) { set('station2', sl.station); set('system2', sl.system); set('c1-sell', sl.price); }
    const row = x => `${esc(x.station)} (${esc(x.system)}) ${M(x.price)} cr, ${M(x.qty)} t`;
    $('#cc-alts').innerHTML = (b || sl) ? `<b>${esc(name)}</b>: buy at ${o.buy.map(row).join(' · ') || 'no station with stock heard yet'}<br>sell at ${o.sell.map(row).join(' · ') || 'no station with demand heard yet'}<br>The first of each is filled in; type a different station above to change it.`
      : `No station with real stock or demand for ${esc(name)} has been heard on EDDN yet${store.get('ccLy', 150) > 0 ? ' within range' : ''}. Widen the distance, or wait a little.`;
    calcChanged(); ccBack();
  }
  async function calcRender() {
    const d = await (await fetch('/api/carrier/calc')).json();
    ccE.names = d.commodity_names;
    $('#car-body').innerHTML = calcShell(d); $('#car-body').dataset.mode = 'calc';
    $('#cc-out').innerHTML = calcOut(d); ccRoute(d.params);
    ccEddnLoad().catch(() => { /* the banner reports lost contact */ });
    dcLoad().catch(() => { /* ditto */ });
  }

  async function carrierRender(force, live) {
    const key = (cmdr || '') + '|' + (carrierSel || '');
    if (force || !$('#car-top') || cchartKey !== key) {
      view.innerHTML = '<div id="car-top"></div><div class="car-top" id="car-modes"></div><div id="car-body"></div>'; view.dataset.html = '';
      cchart = null; cchartKey = key;
    }
    ledgerHour = Math.floor(Date.now() / 36e5);
    const info = await api(withCar('/api/carrier'));
    if (info.carrier && !carrierSel) carrierSel = null;
    $('#car-top').innerHTML = carStatus(info);
    $('#car-modes').innerHTML = `<span class="seg" role="group">
        <button data-carmode="ledger" class="${carMode === 'ledger' ? 'on' : ''}">Carrier ledger</button>
        <button data-carmode="calc" class="${carMode === 'calc' ? 'on' : ''}">Trade calculator</button></span>
      ${info.carriers.length > 1 ? `<label class="muted">Carrier <select id="car-pick">${info.carriers.map(c => `<option value="${c.carrier_id}" ${info.carrier && c.carrier_id === info.carrier.carrier_id ? 'selected' : ''}>${esc(c.name || c.callsign || c.carrier_id)}</option>`).join('')}</select></label>` : ''}
      <span class="chip good" id="car-live" ${live && live.is_current ? '' : 'hidden'}>live</span>`;
    const body = $('#car-body');
    if (carMode === 'calc') {
      if (body.dataset.mode !== 'calc' || force) await calcRender(); else await ccSync();
      return;
    }
    if (body.dataset.mode !== 'ledger' || !cchart || !document.getElementById('cchart')) {
      body.innerHTML = carLedgerShell(); body.dataset.mode = 'ledger';
      cchart = new window.LedgerChart($('#cchart'), { onWindow: carLoadWindow, entriesAt: carEntriesAt });
      cwin = null; carKeys = new Set();
    }
    cchart.setData(await api(withCar('/api/carrier/series')));
  }

  document.addEventListener('click', async ev => {
    const mh = ev.target.closest('[data-money-h]');
    if (!mh) return;
    moneyHours = +mh.dataset.moneyH; store.set('moneyHours', moneyHours);
    try { money = await api('/api/money?hours=' + moneyHours); } catch { /* keep the last graph */ }
    render(true);
  });
  document.addEventListener('click', ev => {
    const m = ev.target.closest('[data-carmode]');
    if (m) { carMode = m.dataset.carmode; store.set('carMode', carMode); cchart = null; $('#car-body').dataset.mode = ''; return render(true); }
    if (ev.target.id === 'cc-fill') calcFill();
    if (ev.target.id === 'dc-save') {
      const url = $('#dc-url').value.trim();
      if (!url) { $('#dc-status').textContent = 'Paste the webhook URL first.'; return; }
      dcPost({ url, auto: $('#dc-auto').checked, action: 'send' }, 'Connecting…').then(() => { $('#dc-url').value = ''; });
    }
    if (ev.target.id === 'dc-send') dcPost({ action: 'send' }, 'Updating…');
    if (ev.target.id === 'dc-new') dcPost({ action: 'new' }, 'Posting…');
    if (ev.target.id === 'dc-off') dcPost({ action: 'disconnect' }, 'Disconnecting…');
  });
  document.addEventListener('input', ev => { if (ev.target.id && ev.target.id.startsWith('cc-') && ev.target.closest('.ccf, .cc-chk')) calcChanged(); });
  document.addEventListener('change', ev => {
    if (ev.target.id === 'ship-pick') { shipSel = +ev.target.value; render(true); }
    if (ev.target.id === 'car-pick') { carrierSel = +ev.target.value; cchart = null; render(true); }
    if (ev.target.id === 'dc-auto') dcPost({ auto: ev.target.checked }, 'Saving…');
    if (ev.target.id === 'cc-c1-name') ccPickOutbound(ev.target.value);
    if (ev.target.id === 'cc-c2-name') {
      const i = ccE.back[ev.target.value];
      if (i) { $('#cc-c2-buy').value = i.price_buy; $('#cc-c2-sell').value = i.price_sell; calcChanged(); }
    }
    if (ev.target.id === 'cce-near' || ev.target.id === 'cce-ly') {
      store.set('ccNear', $('#cce-near').value.trim()); store.set('ccLy', Math.max(0, +$('#cce-ly').value || 0)); ccEddnLoad();
    }
    if (ev.target.id === 'cce-on') stgPost('/api/settings/eddn', { enabled: ev.target.checked }).then(ccEddnLoad);
    if (ev.target.id === 'cc-station1' || ev.target.id === 'cc-station2') {     // a known station: fill in its system
      const n = ev.target.id.slice(-1), opt = [...document.querySelectorAll('#cc-stations option')].find(o => o.value === ev.target.value);
      if (opt && opt.textContent) { $('#cc-system' + n).value = opt.textContent; calcChanged(); }
    }
  });
  document.addEventListener('toggle', ev => { if (ev.target.id === 'fleet-list') fleetOpen = ev.target.open; }, true);
  document.addEventListener('focusin', ev => { if (ev.target.closest && ev.target.closest('.ccf')) editing = true; });
  document.addEventListener('focusout', ev => { if (ev.target.closest && ev.target.closest('.ccf')) editing = false; });


  // ------------------------------------------------------------ settings & connections
  let stg = { built: false, key: '', st: null };
  const stgPost = async (path, body) => {
    const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-EDLB': '1' }, body: JSON.stringify(body) });
    return r.json().catch(() => ({ ok: false, text: 'No answer' }));
  };
  const ago = ts => { if (!ts) return 'never'; const m = Math.round((Date.now() - Date.parse(ts)) / 60000); return m < 1 ? 'just now' : m < 90 ? `${m} min ago` : m < 2880 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} days ago`; };

  function stgShell(st) {
    const radio = (v, t) => `<label class="stg-opt"><input type="radio" name="ovmode" value="${v}"><span>${t}</span></label>`;
    return `<div class="stg">
      <section class="card stg-sec stg-slim"><h2>General</h2>
        <label class="stg-check"><input type="checkbox" id="stg-quit"> Quit ED Slipstream when I close the browser <span class="muted">(about 10 seconds after the last tab closes)</span></label>
        <div class="stg-msg" id="stg-quit-msg"></div></section>

      <section class="card stg-sec" id="stg-overlay"><h2>Overlay <span class="muted" style="text-transform:none;letter-spacing:0">drawn over the game or in this page</span></h2>
        <div class="stg-head"><div class="stg-seg" role="radiogroup" aria-label="Where to show the overlay"><span class="stg-lab">Show it</span>
          ${radio('off', 'Nowhere')}${radio('app', 'In this page')}${radio('game', 'Over the game')}${radio('both', 'Both')}</div>
          <div class="stg-main"><button class="btn" id="stg-ov-move">Arrange the overlay</button>
            <button class="btn" id="stg-ov-preview">Show examples</button></div></div>

        <details class="stg-det"><summary>How it works</summary>
          <p>The overlay is one movable, resizable <b>frame</b>. Each thing it can show is a <b>bubble</b>: drag a bubble into a <b>group</b>, then set how it shows (always on, or a popup when something happens). A group is one block on the screen with its own place, size, see-through level and on/off switch.</p>
          <p>While you arrange, every group shows <b>EXAMPLES</b> (taken from your latest journal entries where there are any, made up otherwise). Drag a group to place it, drag the frame's empty parts to move it, and its corner to resize it. Then press <b>Done arranging</b>.</p></details>

        <div class="ovpal" id="stg-ov-palette"></div>
        <div class="stg-h2"><h3 class="stg-h">Groups</h3>
          <span class="stg-tools"><button class="btn sm" id="stg-ov-newgroup" title="A group is one block on the screen with its own place, size, see-through level and on/off switch. Drag bubbles into it">+ Create group</button>
            <button class="btn sm" id="stg-ov-relayout" title="Put every group back to being stacked automatically from the top of the frame">Stack automatically</button></span></div>
        <div id="stg-ov-groups"></div>
        <div class="stg-msg" id="stg-ov-msg"></div>

        <details class="stg-det"><summary>Frame position and size</summary>
          <div class="stg-row"><label>Across <input type="text" id="stg-ov-fx" inputmode="numeric"></label>
            <label>Down <input type="text" id="stg-ov-fy" inputmode="numeric"></label>
            <label>Width <input type="text" id="stg-ov-fw" inputmode="numeric"></label>
            <label>Height <input type="text" id="stg-ov-fh" inputmode="numeric"></label></div>
          <div class="stg-row" style="align-items:center"><button class="btn sm" id="stg-ov-reset">Reset frame</button>
            <span class="muted" id="stg-ov-posnote">Press Enter or click away to apply</span></div></details>

        <details class="stg-det"><summary>Behaviour and window</summary>
          <label class="stg-check"><input type="checkbox" id="stg-ov-always"> Always show something (useful for setup)</label>
          <div class="stg-row"><label>Massacre stacks, when set to "always on", show <select id="stg-ov-mwhen"><option value="stations">while docked at stations (or factions) I take these missions from</option><option value="docked">whenever I am docked</option><option value="always">all the time (to follow progress)</option></select></label></div>
          <div class="stg-row">
            <label>Window type (Linux) <select id="stg-ov-style"><option value="normal">Always-on-top window</option><option value="notification">Notification (above other always-on-top windows)</option><option value="unmanaged">Unmanaged (ignored by the desktop)</option></select></label>
            <label>Positions count from <select id="stg-ov-anchor"><option value="game">the Elite window's top-left</option><option value="screen">the desktop's top-left</option></select></label></div>
          <div class="stg-row" style="align-items:center"><button class="btn sm" id="stg-ov-redetect" title="Look for the Elite window again and re-apply the overlay window settings">Re-detect game window</button></div></details>

        <details class="stg-det"><summary>Test the popups with a journal replay</summary>
          <p class="muted">Plays a recorded journal through the overlay as if it were happening now. It uses a scratch copy of the data, so your real numbers are untouched, and shows up wherever the overlay is shown above.</p>
          <div class="stg-row"><label>Journal <select id="stg-ov-rp-file"></select></label>
            <label>Speed <select id="stg-ov-rp-speed"><option value="1">1× (real time)</option><option value="3">3×</option><option value="10" selected>10×</option><option value="30">30×</option></select></label>
            <label>Skip the first (minutes) <input type="text" id="stg-ov-rp-skip" inputmode="numeric" value="0"></label></div>
          <div class="stg-row" style="margin-top:8px"><button class="btn sm" id="stg-ov-rp-start">Start replay</button><button class="btn sm" id="stg-ov-rp-stop">Stop</button></div>
          <div class="stg-msg" id="stg-ov-rp-msg"></div></details>

        <details class="stg-det"><summary>Good to know</summary><div class="stg-box" id="stg-ov-note"></div></details>
      </section>
    </div>`;
  }

  async function settingsRender(force) {
    const st = await api('/api/about');
    const key = (cmdr || '');
    if (force || !stg.built || stg.key !== key || !document.getElementById('stg-overlay')) {
      view.innerHTML = stgShell(st); view.dataset.html = ''; stg = { built: true, key, st: null };
      $('#stg-quit').checked = !!(st.general || {}).quit_with_browser; ovlSettingsFill();
      if (st.mode === 'plugin') { const q = $('#stg-quit'); if (q) q.closest('section').style.display = 'none'; }
    }
  }

  async function stgMsg(id, p, okText) { const el = $(id); el.textContent = '…'; const r = await p; el.textContent = r.text || (r.ok ? okText : (r.error || 'Failed')); el.className = 'stg-msg' + (r.ok === false ? ' stg-err' : ''); return r; }

  document.addEventListener('change', async ev => {
    if (ev.target.id === 'stg-quit') await stgMsg('#stg-quit-msg', stgPost('/api/settings/general', { quit_with_browser: ev.target.checked }), ev.target.checked ? 'ED Slipstream will quit after the last browser tab closes.' : 'ED Slipstream will keep running when you close the browser. Close its window (or press Ctrl+C) to stop it.');
  });
  document.addEventListener('focusin', ev => { if (ev.target.closest && ev.target.closest('.stg')) editing = true; });
  document.addEventListener('focusout', ev => { if (ev.target.closest && ev.target.closest('.stg')) editing = false; });

  // ------------------------------------------------------------ overlay (settings, in-page panel)
  let ovl = { snap: null, drag: null };
  const ovlPost = body => stgPost('/api/settings/overlay', body);
  const OV_MODES = { always: 'Always on', popup: 'Popup', with: 'Added to each popup' };
  const OV_WIDGETS = {
    pad: { label: 'Landing pad', modes: ['always'], mode: 'always' },
    scan: { secs: 45, label: 'Scan: pilot, ship and bounty', modes: ['popup'], mode: 'popup' },
    kill: { secs: 20, label: 'Kill: reward collected', modes: ['popup'], mode: 'popup' },
    missionkill: { secs: 25, label: 'Mission kill', modes: ['popup'], mode: 'popup' },
    session: { secs: 25, label: 'Pending vouchers', modes: ['popup', 'always'], mode: 'always' },
    rate: { secs: 25, label: 'Earnings per hour', modes: ['with', 'popup', 'always'], mode: 'with' },
    missions: { secs: 25, label: 'Mission progress and estimate', modes: ['popup', 'always'], mode: 'popup' },
    massacre: { secs: 25, label: 'Massacre stacks', modes: ['popup', 'always'], mode: 'always' },
    trade: { secs: 30, label: 'Trade: destination, item, buy/sell', modes: ['popup', 'always'], mode: 'popup' },
    cargo: { secs: 20, label: 'Cargo hold', modes: ['popup', 'always'], mode: 'popup' },
    cargomission: { secs: 30, label: 'Cargo missions progress', modes: ['popup', 'always'], mode: 'popup' },
  };
  async function ovlApplyPos(ev) {     // the frame's numbers take hold when you press Enter or leave a box
    const t = ev.target;
    const key = { 'stg-ov-fx': 'x', 'stg-ov-fy': 'y', 'stg-ov-fw': 'w', 'stg-ov-fh': 'h' }[t.id];
    if (!key) return;
    const v = parseInt(t.value, 10); if (Number.isNaN(v)) return;
    await ovlPost({ frame: { [key]: Math.max(0, v) } });
    const n = $('#stg-ov-posnote'); if (n) n.textContent = 'Applied';
  }
  document.addEventListener('change', ovlApplyPos);
  document.addEventListener('keydown', ev => { if (ev.key === 'Enter' && (/^stg-ov-f[xywh]$/.test(ev.target.id))) { ev.preventDefault(); ev.target.blur(); } });
  async function replayFill() {
    let r; try { r = await api('/api/replay'); } catch { return; }
    const sel = $('#stg-ov-rp-file'); if (!sel) return;
    const names = (r.files || []).map(f => f.name).join('|');
    if (sel.dataset.names !== names) {
      sel.innerHTML = (r.files || []).map(f => `<option value="${esc(f.name)}">${esc(f.mtime)} · ${esc(f.name.replace(/^Journal\./, '').replace(/\.log$/, ''))} · ${(f.size / 1024).toFixed(0)} KB</option>`).join('');
      sel.dataset.names = names;
    }
    const m = $('#stg-ov-rp-msg');
    m.textContent = r.error ? 'Replay failed: ' + r.error : r.running ? `Replaying ${r.file}: ${Math.round(r.progress * 100)}% (${r.speed}×)` : r.active ? 'Replay finished. The last popups stay up for a moment.' : (r.files || []).length ? '' : 'No journal files found.';
    clearTimeout(replayFill.t);
    if (r.running && $('#stg-ov-rp-msg')) replayFill.t = setTimeout(replayFill, 1000);
  }
  // Bubbles sit in a list and are never used up: drag one into a group to make a line item there. Line items can be dragged to reorder
  // them, or to another group (or onto the bubble list to remove them).
  document.addEventListener('dragstart', ev => {
    const el = ev.target.closest && ev.target.closest('[data-drag]');
    if (!el) return;
    ev.dataTransfer.setData('text/plain', JSON.stringify({ kind: el.dataset.drag, w: el.dataset.w, from: el.dataset.g || null }));
    ev.dataTransfer.effectAllowed = 'copyMove'; el.classList.add('dragging');
  });
  document.addEventListener('dragend', () => document.querySelectorAll('.dragging,.over').forEach(e => e.classList.remove('dragging', 'over')));
  document.addEventListener('dragover', ev => {
    const z = ev.target.closest && ev.target.closest('.ovg, .ovpal');
    document.querySelectorAll('.ovg.over, .ovpal.over').forEach(e => { if (e !== z) e.classList.remove('over'); });
    if (z) { ev.preventDefault(); z.classList.add('over'); }
  });
  document.addEventListener('drop', async ev => {
    const zone = ev.target.closest && ev.target.closest('.ovg, .ovpal'); if (!zone) return;
    ev.preventDefault();
    document.querySelectorAll('.over').forEach(e => e.classList.remove('over'));
    let d; try { d = JSON.parse(ev.dataTransfer.getData('text/plain')); } catch (e) { return; }
    if (!d || !OV_WIDGETS[d.w]) return;
    const gs = JSON.parse(JSON.stringify(ovl.snap.settings.groups)), patch = {};
    let item = { w: d.w, mode: OV_WIDGETS[d.w].mode };
    if (d.kind === 'item' && gs[d.from]) {
      const src = gs[d.from].items, i = src.findIndex(x => x.w === d.w);
      if (i >= 0) item = src.splice(i, 1)[0];
      patch[d.from] = { items: src };
    }
    if (zone.dataset.g && gs[zone.dataset.g]) {
      const dest = gs[zone.dataset.g].items;
      if (dest.some(x => x.w === d.w)) { if (d.kind === 'bubble') return; }      // a widget is in a group once
      else {
        const before = ev.target.closest('.ovitem'), at = before ? dest.findIndex(x => x.w === before.dataset.w) : -1;
        if (at >= 0) dest.splice(at, 0, item); else dest.push(item);
      }
      patch[zone.dataset.g] = { items: dest };
    }
    if (!Object.keys(patch).length) return;
    await ovlPost({ groups: patch });
    await ovlRefill();
  });
  const ovlRefill = async () => { $('#stg-ov-groups').innerHTML = ''; await ovlSettingsFill(); ovlTick(); };
  async function ovlSettingsFill() {
    const o = await api('/api/overlay'); ovl.snap = o;
    const c = o.settings;
    document.querySelectorAll('[name="ovmode"]').forEach(r => { r.checked = r.value === c.mode; });
    for (const [id, key] of [['fx', 'x'], ['fy', 'y'], ['fw', 'w'], ['fh', 'h']]) { const el = $('#stg-ov-' + id); if (document.activeElement !== el) el.value = c.frame[key]; }
    $('#stg-ov-style').value = c.style; $('#stg-ov-anchor').value = c.anchor; $('#stg-ov-always').checked = c.always; $('#stg-ov-mwhen').value = c.massacre_when || 'docked';
    const gb = $('#stg-ov-groups');
    if (!gb.contains(document.activeElement) || !gb.children.length) {
      gb.innerHTML = Object.entries(c.groups || {}).map(([gid, g]) => `<div class="ovg ${g.on ? '' : 'ovoff'}" data-g="${gid}">
          <div class="row" style="gap:12px;flex-wrap:wrap;align-items:center">
            <label class="ovswitch" title="Show or hide everything in this group"><input type="checkbox" data-gk="on" ${g.on ? 'checked' : ''}> <span>${g.on ? 'Shown' : 'Hidden'}</span></label>
            <input type="text" data-gk="name" value="${esc(g.name)}" style="width:150px;font-weight:600" aria-label="Group name">
            <label>Size <input type="range" data-gk="scale" min="0.5" max="3" step="0.1" value="${g.scale}" title="${g.scale}×"></label>
            <label>See-through <input type="range" data-gk="opacity" min="0.1" max="1" step="0.05" value="${g.opacity}" title="${Math.round(g.opacity * 100)}% solid"></label>
            <span>${g.fx == null ? '<span class="muted">stacked from the top</span>' : `<span class="num">${Math.round(g.fx * 100)}%, ${Math.round(g.fy * 100)}%</span> <button class="btn" data-gauto="${gid}" style="padding:1px 6px;font-size:12px">stack</button>`}</span>
            <span class="spacer"></span>${Object.keys(c.groups).length > 1 ? `<button class="btn" data-gdel="${gid}" style="padding:1px 8px;font-size:12px">Delete group</button>` : ''}</div>
          <div class="ovitems">${g.items.map(it => `<div class="ovitem" draggable="true" data-drag="item" data-w="${it.w}" data-g="${gid}">
              <span class="grab">⠿</span><span class="ovlabel">${esc(OV_WIDGETS[it.w].label)}</span>
              ${it.mode === 'popup' ? `<label class="muted" title="How long this popup stays up">stays <input type="number" min="3" max="600" step="1" data-wk="secs" data-w="${it.w}" data-g="${gid}" value="${it.secs || OV_WIDGETS[it.w].secs}" style="width:64px"> s</label>` : ''}
              <select data-wk="mode" data-w="${it.w}" data-g="${gid}" aria-label="${esc(OV_WIDGETS[it.w].label)} display">${OV_WIDGETS[it.w].modes.map(m => `<option value="${m}" ${m === it.mode ? 'selected' : ''}>${esc(OV_MODES[m])}</option>`).join('')}</select>
              <button class="btn" data-irm="${it.w}" data-g="${gid}" title="Remove from this group" style="padding:0 7px">×</button></div>`).join('')
            || '<span class="muted">Drag bubbles here from the list above. Each becomes a line item you can set up and drag into the order you like.</span>'}</div>
        </div>`).join('');
      $('#stg-ov-palette').innerHTML = `<div class="muted" style="margin-bottom:6px"><b>Bubbles.</b> Drag one into a group to add it there (it stays here, so it can go in several groups).</div><div class="ovg-members">${
        Object.keys(OV_WIDGETS).map(id => `<span class="bubble" draggable="true" data-drag="bubble" data-w="${id}">⠿ ${esc(OV_WIDGETS[id].label)}</span>`).join('')}</div>`;
    }
    $('#stg-ov-preview').textContent = o.preview ? 'Hide the examples' : 'Show examples';
    $('#stg-ov-move').textContent = o.moving ? 'Done arranging' : 'Arrange the overlay';
    const notes = [];
    if (!o.game_available) notes.push(`${esc(o.game_unavailable_reason)} The overlay uses the same Python tkinter that EDMC's own window uses. If EDMC runs from a Python without it, install your Python's tk package (Debian/Ubuntu: <code>python3-tk</code>; NixOS: a Python with <code>tkinter</code> for EDMC).`);
    if (['game', 'both'].includes(c.mode)) notes.unshift(o.window_running ? '<b class="ovl-good">The over-the-game window is running.</b> If you can\'t see it, it is behind the game: use borderless or windowed mode.' : '<b class="ovl-warn">The over-the-game window is not running.</b> ' + (o.error ? '' : 'It starts within a couple of seconds of choosing it.'));
    if (o.error) notes.push(`<span class="stg-err">${esc(o.error)}</span>`);
    notes.push('Over the game works while Elite runs <b>borderless or windowed</b>. In exclusive fullscreen nothing can be drawn over a game. It is a separate window that only reads ED Slipstream\'s own data: it never touches the game or its files.');
    if (/wayland/i.test(o.session_type)) notes.push('You are on Wayland: whether a window may stay on top of the game depends on your desktop. If it hides behind Elite, set Elite to borderless, or use an X11 session.');
    if (o.screen && o.screen.length === 2) notes.push(`The overlay window sees your desktop as <b>${o.screen[0]} × ${o.screen[1]}</b> pixels in total, across all monitors. With "Position counts from the Elite window" the overlay follows the game window wherever it is, including on another monitor. The terminal prints whether the Elite window was found and where.`);
    notes.push('To place things: press <b>Arrange the overlay</b>, drag the widgets and the frame where you want them, then press <b>Done arranging</b>. The in-page panel can always be dragged.');
    $('#stg-ov-note').innerHTML = notes.join('<br><br>');
    replayFill();
  }
  document.addEventListener('change', async ev => {
    const t = ev.target; if (!t.closest || !t.closest('#stg-overlay')) return;
    if (/^stg-ov-f[xywh]$/.test(t.id)) return;        // typed numbers are applied by ovlApplyPos, never refilled while typing
    if (t.dataset.gk) { const gid = t.closest('.ovg').dataset.g, k = t.dataset.gk; await ovlPost({ groups: { [gid]: { [k]: k === 'name' ? t.value : k === 'on' ? t.checked : +t.value } } }); await ovlRefill(); return; }
    if (t.dataset.wk) {
      const gid = t.dataset.g, items = JSON.parse(JSON.stringify(ovl.snap.settings.groups[gid].items));
      items.forEach(x => { if (x.w === t.dataset.w) { if (t.dataset.wk === 'secs') x.secs = Math.max(3, Math.min(600, Math.round(+t.value) || OV_WIDGETS[x.w].secs)); else x.mode = t.value; } });
      await ovlPost({ groups: { [gid]: { items } } }); await ovlRefill(); return;
    }
    if (t.name === 'ovmode') await ovlPost({ mode: t.value });
    else if (t.id === 'stg-ov-style') await ovlPost({ style: t.value });
    else if (t.id === 'stg-ov-anchor') await ovlPost({ anchor: t.value });
    else if (t.id === 'stg-ov-always') await ovlPost({ always: t.checked });
    else if (t.id === 'stg-ov-mwhen') await ovlPost({ massacre_when: t.value });
    await ovlSettingsFill(); ovlTick();
  });
  document.addEventListener('click', async ev => {
    const rm = ev.target.closest && ev.target.closest('[data-irm]');
    if (rm) { const gid = rm.dataset.g, items = ovl.snap.settings.groups[gid].items.filter(x => x.w !== rm.dataset.irm); await ovlPost({ groups: { [gid]: { items } } }); await ovlRefill(); return; }
    const ga = ev.target.closest && ev.target.closest('[data-gauto],[data-gdel]');
    if (ga) { await ovlPost(ga.dataset.gdel ? { delete_group: ga.dataset.gdel } : { groups: { [ga.dataset.gauto]: { fx: null, fy: null } } }); await ovlRefill(); }
  });
  document.addEventListener('click', async ev => {
    const id = ev.target.id; if (!id || !id.startsWith('stg-ov-')) return;
    if (id === 'stg-ov-preview') await ovlPost({ preview: !(ovl.snap && ovl.snap.preview) });
    if (id === 'stg-ov-rp-start') {
      const file = $('#stg-ov-rp-file').value;
      if (!file) return;
      const r = await fetch('/api/replay', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-EDLB': '1' },
        body: JSON.stringify({ action: 'start', file, speed: +$('#stg-ov-rp-speed').value, skip: parseFloat($('#stg-ov-rp-skip').value) || 0 }) });
      if (!r.ok) { $('#stg-ov-rp-msg').textContent = 'Could not start: ' + ((await r.json().catch(() => ({}))).error || r.status); return; }
      replayFill(); return;
    }
    if (id === 'stg-ov-rp-stop') { await fetch('/api/replay', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-EDLB': '1' }, body: JSON.stringify({ action: 'stop' }) }); replayFill(); return; }
    if (id === 'stg-ov-move') await ovlPost({ moving: !(ovl.snap && ovl.snap.moving) });
    if (id === 'stg-ov-redetect') { await ovlPost({ redetect: true }); const m = $('#stg-ov-msg'); if (m) m.textContent = 'Looking for the game window again…'; return; }
    if (id === 'stg-ov-newgroup') { await ovlPost({ new_group: true }); await ovlRefill(); return; }
    if (id === 'stg-ov-reset') await ovlPost({ reset_position: true });
    if (id === 'stg-ov-relayout') { await ovlPost({ reset_layout: true }); await ovlRefill(); return; }
    await ovlSettingsFill(); ovlTick();
  });

  function ovlPanel() {
    let p = document.getElementById('ovl');
    if (!p) {
      p = document.createElement('div'); p.id = 'ovl'; p.hidden = true; document.body.appendChild(p);
      p.addEventListener('pointerdown', ev => { const r = p.getBoundingClientRect(); ovl.drag = { dx: ev.clientX - r.left, dy: ev.clientY - r.top }; p.setPointerCapture(ev.pointerId); });
      p.addEventListener('pointermove', ev => { if (ovl.drag) { p.style.left = Math.max(0, ev.clientX - ovl.drag.dx) + 'px'; p.style.top = Math.max(0, ev.clientY - ovl.drag.dy) + 'px'; p.style.right = 'auto'; } });
      p.addEventListener('pointerup', async () => { if (!ovl.drag) return; ovl.drag = null; const r = p.getBoundingClientRect(); await ovlPost({ app_x: Math.round(r.left), app_y: Math.round(r.top) }); });
    }
    return p;
  }
  async function ovlTick() {
    let o; try { o = await api('/api/overlay'); } catch (e) { return; }
    ovl.snap = o;
    const p = ovlPanel(), c = o.settings;
    if (!(c.mode === 'app' || c.mode === 'both') || !o.lines.length) { p.hidden = true; return; }
    if (!ovl.drag) {
      p.innerHTML = o.lines.map(l => `<div class="ovl-${esc(l.tone)}">${esc(l.text)}</div>`).join('');
      p.style.fontSize = (14 * c.scale) + 'px';
      if (c.app_x != null) { p.style.left = c.app_x + 'px'; p.style.top = c.app_y + 'px'; p.style.right = 'auto'; }
    }
    p.hidden = false;
  }
  setInterval(ovlTick, 1500); ovlTick();

  // ------------------------------------------------------------ live journal log
  // Newest line on top. Filtering happens here in the browser so toggles feel instant; the
  // server only keeps the lines and your saved default filter.
  const OV_LINES = 12;          // lines on the Overview card
  const LOG_MEMORY = 10000;     // rows kept in the browser
  const lg = {
    rows: [], lastId: 0, cmdr: undefined, loaded: false, hasOlder: false, busy: false,
    meta: null, groupOf: {}, saved: null, hidden: new Set(), hideOther: false, filtersReady: false,
    text: '', only: null, reveal: false, paused: false, isCurrent: true, expanded: new Set(), open: new Set(), maxLines: 300, cap: 300, note: '',
  };

  const loc = (d, k) => d[k + '_Localised'] || d[k] || '';
  const SUMMARY = {
    Bounty: d => `${d.Target || 'ship'} · ${d.VictimFaction || ''} · +${compact(d.TotalReward)}`,
    FactionKillBond: d => `${d.VictimFaction || ''} · +${compact(d.Reward)} bond`,
    CapShipBond: d => `${d.VictimFaction || ''} · +${compact(d.Reward)} bond`,
    MissionAccepted: d => `${d.LocalisedName || d.Name || ''} · ${d.Faction || ''}${d.KillCount ? ' · ' + d.KillCount + ' kills' : ''}`,
    MissionCompleted: d => `${d.LocalisedName || d.Name || ''} · +${compact(d.Reward)}`,
    MissionRedirected: d => `ready to hand in · ${d.NewDestinationStation || ''} ${d.NewDestinationSystem || ''}`.trim(),
    MissionFailed: d => d.LocalisedName || d.Name || '',
    MissionAbandoned: d => d.LocalisedName || d.Name || '',
    FSDJump: d => `${d.StarSystem || ''}${d.JumpDist != null ? ' · ' + d.JumpDist.toFixed(1) + ' ly' : ''}`,
    StartJump: d => `${d.JumpType || ''} ${d.StarSystem || ''}`.trim(),
    Location: d => `${d.StarSystem || ''}${d.StationName ? ' · ' + d.StationName : d.Body ? ' · ' + d.Body : ''}`,
    SupercruiseEntry: d => d.StarSystem || '',
    SupercruiseExit: d => `${d.Body || ''} ${d.StarSystem ? '· ' + d.StarSystem : ''}`.trim(),
    NpcCrewPaidWage: d => `${d.NpcCrewName || 'crew'} · -${compact(d.Amount)}`,
    EngineerCraft: d => `${d.Engineer || ''} · ${d.BlueprintName || ''} G${d.Level ?? '?'} · ${(d.Slot || '').replace(/_/g, ' ')}`,
    MaterialCollected: d => `${d.Count || 1} × ${d.Name_Localised || d.Name || ''}`,
    CrewHire: d => `${d.Name || ''} · -${compact(d.Cost)}`,
    CrewLaunchFighter: d => d.Crew || '',
    LaunchFighter: d => d.PlayerControlled ? 'you fly it' : 'crew flies it',
    FighterDestroyed: () => 'fighter lost',
    CommunityGoal: d => ((d.CurrentGoals || [])[0] || {}).Title || '',
    BuyTradeData: d => `${d.System || ''} · -${compact(d.Cost)}`,
    Docked: d => `${d.StationName || ''} · ${d.StarSystem || ''}`,
    Undocked: d => d.StationName || '',
    DockingRequested: d => d.StationName || '',
    DockingGranted: d => `${d.StationName || ''} · pad ${d.LandingPad ?? '?'}`,
    DockingDenied: d => `${d.StationName || ''} · ${d.Reason || ''}`,
    MarketSell: d => `${d.Count} × ${loc(d, 'Type')} · +${compact(d.TotalSale)}`,
    MarketBuy: d => `${d.Count} × ${loc(d, 'Type')} · −${compact(d.TotalCost)}`,
    MiningRefined: d => loc(d, 'Type'),
    CollectCargo: d => `${loc(d, 'Type')}${d.Stolen ? ' (stolen)' : ''}`,
    EjectCargo: d => `${d.Count} × ${loc(d, 'Type')}`,
    Died: d => d.KillerName ? `killed by ${d.KillerName}` : '',
    Resurrect: d => `rebuy ${compact(d.Cost)}`,
    UnderAttack: d => d.Target || '',
    HullDamage: d => `hull ${Math.round((d.Health ?? 0) * 100)}%`,
    Interdicted: d => `${d.Submitted ? 'submitted to' : 'evading'} ${d.Interdictor_Localised || d.Interdictor || ''}`,
    CommitCrime: d => `${d.CrimeType || ''}${d.Fine ? ' · fine ' + compact(d.Fine) : ''}${d.Bounty ? ' · bounty ' + compact(d.Bounty) : ''}`,
    RedeemVoucher: d => `${d.Type || ''} · +${compact(d.Amount)}`,
    PayFines: d => `−${compact(d.Amount)}`,
    PayBounties: d => `−${compact(d.Amount)}`,
    SellExplorationData: d => `+${compact(d.TotalEarnings)}`,
    RefuelAll: d => `${d.Amount != null ? d.Amount.toFixed(1) + ' t · ' : ''}−${compact(d.Cost)}`,
    Repair: d => `−${compact(d.Cost)}`,
    RepairAll: d => `−${compact(d.Cost)}`,
    FuelScoop: d => `+${(d.Scooped ?? 0).toFixed(1)} t · ${(d.Total ?? 0).toFixed(1)} t`,
    ShipyardBuy: d => `${loc(d, 'ShipType')} · ${compact(d.ShipPrice)}`,
    ShipyardSell: d => `${loc(d, 'ShipType')} · +${compact(d.ShipPrice)}`,
    ShipyardSwap: d => loc(d, 'ShipType'),
    Loadout: d => `${d.ShipName || ''} ${d.ShipIdent || ''} · ${d.Ship || ''}`.trim(),
    ModuleBuy: d => `${loc(d, 'BuyItem')} · −${compact(d.BuyPrice)}`,
    LoadGame: d => `${d.Commander || ''} · ${d.Ship_Localised || d.Ship || ''} · ${compact(d.Credits)} cr`,
    Commander: d => d.Name || '',
    Music: d => d.MusicTrack || '',
    ReceiveText: d => `${d.From_Localised || d.From || ''}: ${d.Message_Localised || d.Message || ''}`,
    SendText: d => `→ ${d.To || ''}: ${d.Message || ''}`,
    Scan: d => d.BodyName || '',
    FSSSignalDiscovered: d => d.SignalName_Localised || d.SignalName || '',
    FSSDiscoveryScan: d => `${d.BodyCount ?? '?'} bodies`,
    Cargo: d => `${d.Count ?? '?'} t`,
  };
  function summarize(ev, d) {
    try {
      const f = SUMMARY[ev];
      if (f) return String(f(d) ?? '').replace(/\s+/g, ' ').trim();
    } catch { /* fall through to the generic summary */ }
    const parts = [];
    for (const [k, v] of Object.entries(d)) {
      if (k === 'timestamp' || k === 'event' || k.endsWith('_Localised')) continue;
      if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') parts.push(`${k}: ${String(v).slice(0, 40)}`);
      if (parts.length >= 4) break;
    }
    return parts.join(' · ');
  }

  function lgClock(ts) {
    const d = date(ts); if (!d) return '';
    const t = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    return d.toDateString() === new Date().toDateString() ? t : d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + ' ' + t;
  }

  const lgGroupOf = ev => lg.groupOf[ev] || 'other';
  const lgIsHidden = r => lg.hidden.has(r.event) || (lgGroupOf(r.event) === 'other' && lg.hideOther);
  function lgVisible(r) {
    const temp = tab === 'log';                         // "only this type" and "show hidden" are views of the Log tab, not settings
    if (temp && lg.only) { if (r.event !== lg.only) return false; }
    else if (!(temp && lg.reveal) && lgIsHidden(r)) return false;
    const q = lg.text.trim().toLowerCase();
    if (q) {
      if (r._hay === undefined) r._hay = (r.event + ' ' + r._sum + ' ' + JSON.stringify(r.data)).toLowerCase();
      if (!r._hay.includes(q)) return false;
    }
    return true;
  }
  const lgFilterState = () => JSON.stringify({ h: [...lg.hidden].sort(), o: lg.hideOther, n: lg.maxLines });
  function lgBaseline() {
    const b = lg.saved || (lg.meta && lg.meta.defaults) || { hidden_events: [], hide_other: false };
    return JSON.stringify({ h: [...b.hidden_events].sort(), o: !!b.hide_other, n: b.max_lines || 300 });
  }
  function lgApply(f) { lg.hidden = new Set(f.hidden_events || []); lg.hideOther = !!f.hide_other; lg.maxLines = f.max_lines || 300; lg.cap = lg.maxLines; }

  async function lgEnsureMeta() {
    if (lg.meta) return;
    const m = await (await fetch('/api/log/meta')).json();
    lg.meta = m; lg.saved = m.saved || null;
    lg.groupOf = {};
    for (const g of m.groups) for (const e of g.events) lg.groupOf[e] = g.id;
    if (!lg.filtersReady) { lgApply(lg.saved || m.defaults); lg.filtersReady = true; }
  }

  function logShell() {
    return `<section class="card wide"><h2>Journal log
        <span class="chip good" id="lg-live">live</span> <span class="muted num" id="lg-count" style="text-transform:none;letter-spacing:0"></span></h2>
      <div class="lg-bar">
        <input type="search" id="lg-text" placeholder="Search the log…" value="${esc(lg.text)}" aria-label="Search the log">
        <button class="btn" id="lg-toggle" aria-expanded="false">Filters</button>
        <label class="muted lg-lines" title="How many lines that match your filters to keep on screen, reaching back into earlier sessions">Keep
          <select id="lg-max" aria-label="Lines to keep">${[100, 300, 500, 1000, 2000].map(n => `<option value="${n}" ${n === lg.maxLines ? 'selected' : ''}>${n}</option>`).join('')}</select> lines</label>
        <button class="btn" id="lg-reveal" aria-pressed="false" title="Also list the events your filters hide, dimmed, so you can unhide them from here">Show hidden</button>
        <button class="btn" id="lg-pause">Pause</button>
        <span class="chip warn" id="lg-only" hidden></span>
        <span class="chip warn" id="lg-dirty" hidden>unsaved filters</span>
        <span class="muted" id="lg-note"></span>
      </div>
      <div id="lg-panel" class="lg-panel" hidden></div>
      <div id="lg-list" class="scroll lg-list" tabindex="0" aria-label="Journal events, newest first"></div>
      <div class="row" style="margin-top:8px"><button class="btn" id="lg-more" hidden>Show older entries</button>
        <span class="sub muted">Shows the newest lines that match your filters, including earlier sessions. Loosen the filters or raise the line count to see further back.</span></div>
    </section>`;
  }

  function lgPanel() {
    const el = $('#lg-panel'); if (!el || !lg.meta) return;
    const counts = {};
    for (const r of lg.rows) counts[r.event] = (counts[r.event] || 0) + 1;
    const otherSeen = Object.keys(counts).filter(e => !lg.groupOf[e]).sort();
    const stateOf = evs => { const off = evs.filter(e => lg.hidden.has(e)).length; return off === 0 ? 'on' : off === evs.length ? 'off' : 'part'; };
    const groups = lg.meta.groups.map(g => ({ id: g.id, label: g.label, events: g.events }));
    const chips = groups.map(g => {
      const st = stateOf(g.events), shown = g.events.filter(e => !lg.hidden.has(e)).length;
      return `<button class="lg-group ${st}" data-lg-group="${esc(g.id)}" aria-pressed="${st !== 'off'}">${esc(g.label)} <span class="num muted">${shown}/${g.events.length}</span></button>`;
    }).join('') + `<button class="lg-group ${lg.hideOther ? 'off' : 'on'}" data-lg-group="other" aria-pressed="${!lg.hideOther}">${esc(lg.meta.other.label)}</button>`;
    const detail = (id, label, evs) => `<details class="lg-det" data-lg-det="${esc(id)}" ${lg.open.has(id) ? 'open' : ''}><summary>${esc(label)}</summary>
      <div class="lg-evlist">${evs.map(e => `<label class="lg-evopt"><input type="checkbox" data-lg-ev="${esc(e)}" ${lg.hidden.has(e) ? '' : 'checked'}> ${esc(e)}${counts[e] ? ` <span class="muted num">${counts[e]}</span>` : ''}</label>`).join('')}</div></details>`;
    const dets = groups.map(g => detail(g.id, g.label, g.events)).join('') + (otherSeen.length ? detail('other', 'Other events seen so far', otherSeen) : '');
    el.innerHTML = `<div class="lg-groups">${chips}</div>
      <div class="lg-detwrap">${dets}</div>
      <div class="row" style="margin-top:10px">
        <button class="btn" id="lg-save">Save as default</button>
        <button class="btn" id="lg-revert">Revert to saved</button>
        <button class="btn" id="lg-defaults">Built-in defaults</button>
        <button class="btn" id="lg-showall">Show everything</button>
        <span class="muted" style="font-size:12px">${lg.saved ? 'Your saved default loads every time you open ED Slipstream.' : 'No saved default yet. The built-in one hides chatty events like Music and ReceiveText.'}</span></div>`;
    lgDirty();
  }

  function lgDirty() {
    const dirty = lgFilterState() !== lgBaseline();
    const chip = $('#lg-dirty'); if (chip) chip.hidden = !dirty;
    const rv = $('#lg-revert'); if (rv) rv.disabled = !dirty;
  }

  function lgView() {                  // the temporary-view controls: Show hidden, Only <type>
    const rv = $('#lg-reveal'), on = $('#lg-only');
    if (rv) { rv.setAttribute('aria-pressed', String(lg.reveal)); rv.textContent = lg.reveal ? 'Hide the hidden again' : 'Show hidden'; }
    if (on) {
      on.hidden = !lg.only;
      on.innerHTML = lg.only ? `Only ${esc(lg.only)} <button class="btn lg-x" data-lg-act="unonly" aria-label="Show all types again">✕</button>` : '';
    }
  }

  function lgChip() {
    const c = $('#lg-live'), p = $('#lg-pause'); if (!c) return;
    const live = lg.isCurrent && !lg.paused;
    c.textContent = lg.paused ? 'paused' : lg.isCurrent ? 'live' : 'not playing';
    c.className = 'chip' + (live ? ' good' : '');
    if (p) p.textContent = lg.paused ? 'Resume' : 'Pause';
  }

  function lgRenderList({ anchor = false, fresh = null } = {}) {
    const list = $('#lg-list'); if (!list) return;
    const shown = []; let total = 0;
    for (let i = lg.rows.length - 1; i >= 0; i--) {
      const r = lg.rows[i];
      if (!lgVisible(r)) continue;
      total++;
      if (shown.length < lg.cap) shown.push(r);
    }
    const h0 = list.scrollHeight, t0 = list.scrollTop;
    list.innerHTML = shown.length ? shown.map(r => {
      const open = lg.expanded.has(r.id), hid = tab === 'log' && lgIsHidden(r);
      const acts = open && tab === 'log' ? `<div class="lg-acts">${hid
        ? `<button class="btn" data-lg-act="unhide" data-ev="${esc(r.event)}" title="Stop hiding ${esc(r.event)} (save it from Filters to keep it)">Unhide ${esc(r.event)}</button>`
        : `<button class="btn" data-lg-act="hide" data-ev="${esc(r.event)}" title="Hide ${esc(r.event)} (save it from Filters to keep it)">Hide ${esc(r.event)}</button>`}
        ${lg.only === r.event ? '<button class="btn" data-lg-act="unonly">Show all types again</button>' : `<button class="btn" data-lg-act="only" data-ev="${esc(r.event)}" title="Temporarily list only ${esc(r.event)} events">Only ${esc(r.event)}</button>`}</div>` : '';
      return `<div class="lg-row ${open ? 'open' : ''} ${hid ? 'lg-ishidden' : ''} ${fresh && fresh.has(r.id) ? 'new-row' : ''}" data-id="${r.id}" role="button" tabindex="0" aria-expanded="${open}">
        <span class="lg-time num muted">${esc(lgClock(r.ts))}</span><span class="lg-evn">${esc(r.event)}${hid ? ' <span class="muted">(hidden)</span>' : ''}</span><span class="lg-sum">${esc(r._sum)}</span></div>${acts}${open ? `<pre class="lg-json">${esc(JSON.stringify(r.data, null, 2))}</pre>` : ''}`;
    }).join('') : `<div class="empty">${lg.rows.length ? 'Everything here is filtered out. Open Filters to show more.'
      : lg.isCurrent ? 'Nothing logged yet. Events appear here as you play.' : 'No live log for this commander yet.'}</div>`;
    if (anchor && t0 > 20) list.scrollTop = t0 + (list.scrollHeight - h0);   // keep reading where you were
    const hidden = lg.rows.length - total;
    $('#lg-count').textContent = lg.rows.length ? `${total.toLocaleString()} shown${hidden ? ` · ${hidden.toLocaleString()} hidden` : ''}` : '';
    const more = $('#lg-more'); if (more) more.hidden = !(total > shown.length || lg.hasOlder);
    const mx = $('#lg-max'); if (mx && +mx.value !== lg.maxLines) mx.value = String(lg.maxLines);
  }

  async function lgFetch(path) {
    const r = await api(path);
    for (const row of r.rows) row._sum = summarize(row.event, row.data);
    return r;
  }

  // Returns the ids of rows that are new.
  async function logLoad(reset) {
    if (lg.busy) return new Set();
    lg.busy = true;
    const added = new Set();
    try {
      if (reset || !lg.loaded) {
        const r = await lgFetch('/api/log?limit=400');
        lg.rows = r.rows; lg.lastId = r.last_id; lg.hasOlder = r.has_older; lg.loaded = true;
        if (r.cmdr) lg.cmdr = r.cmdr;
        lg.expanded.clear(); lg.cap = lg.maxLines;
        return added;
      }
      for (let i = 0; i < 10; i++) {           // catching up after a long gap takes a few round trips
        const r = await lgFetch(`/api/log?after=${lg.lastId}&limit=500`);
        if (r.cmdr && r.cmdr !== lg.cmdr) {    // someone else logged in while "Auto" was selected: start over for them
          lg.cmdr = r.cmdr; lg.loaded = false; lg.rows = []; lg.lastId = 0; lg.busy = false;
          await logLoad(true); added.clear(); added.add(-1);
          return added;
        }
        for (const row of r.rows) { lg.rows.push(row); added.add(row.id); }
        if (r.rows.length) lg.lastId = r.rows[r.rows.length - 1].id; else lg.lastId = Math.max(lg.lastId, r.last_id);
        if (r.rows.length < 500) break;
      }
      if (lg.rows.length > LOG_MEMORY) { lg.rows = lg.rows.slice(-LOG_MEMORY); lg.hasOlder = true; }
    } finally { lg.busy = false; }
    return added;
  }

  // Keep loading older lines until `target` of them pass the filters (or the history runs out).
  async function lgFill(target) {
    for (let i = 0; i < 25 && lg.hasOlder; i++) {
      let n = 0;
      for (const r of lg.rows) if (lgVisible(r) && ++n >= target) break;
      if (n >= target) return;
      const r = await lgFetch(`/api/log?before=${lg.rows.length ? lg.rows[0].id : 0}&limit=400`);
      if (!r.rows.length) { lg.hasOlder = false; return; }
      lg.rows = r.rows.concat(lg.rows); lg.hasOlder = r.has_older;
    }
  }

  // Everything the Log tab and the Overview card need before drawing: filters, the right
  // commander's rows, and new lines since last time. Returns the ids of lines that are new.
  async function lgSync(live, target) {
    if (lg.cmdr !== live.cmdr) { lg.cmdr = live.cmdr; lg.loaded = false; lg.rows = []; lg.lastId = 0; }
    await lgEnsureMeta();
    lg.isCurrent = live.is_current;
    const wasLoaded = lg.loaded;
    const added = wasLoaded ? await logLoad(false) : (await logLoad(true), new Set());
    await lgFill(target);
    return { added, wasLoaded };
  }

  async function logRender(force, live) {
    const rebuilt = force || !$('#lg-list');
    if (rebuilt) { await lgEnsureMeta(); view.innerHTML = logShell(); view.dataset.html = ''; }
    const { added, wasLoaded } = await lgSync(live, lg.cap);
    if (rebuilt) { lgPanel(); const p = $('#lg-panel'); p.hidden = !lg.panelOpen; $('#lg-toggle').setAttribute('aria-expanded', String(!!lg.panelOpen)); }
    lgChip(); lgView();
    if (rebuilt || !wasLoaded || added.size) lgRenderList({ fresh: rebuilt || !wasLoaded ? null : added, anchor: !rebuilt && wasLoaded });
  }

  async function logPoll() {
    if (lg.paused || !lg.loaded || !$('#lg-list')) return;
    const added = await logLoad(false);
    if (!added.size) return;
    await lgFill(lg.cap);
    const reset = added.has(-1);
    lgRenderList({ anchor: !reset, fresh: reset ? null : added });
    const panel = $('#lg-panel');
    if (panel && !panel.hidden && !panel.contains(document.activeElement)) lgPanel();
    lgChip();
  }

  async function lgSave() {
    const body = { hidden_events: [...lg.hidden], hide_other: lg.hideOther, max_lines: lg.maxLines };
    try {
      const r = await fetch('/api/log/filters', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      if (!r.ok) throw new Error(r.status);
      lg.saved = (await r.json()).saved; lg.note = 'Saved';
    } catch { lg.note = 'Could not save'; }
    const n = $('#lg-note'); if (n) { n.textContent = lg.note; setTimeout(() => { if ($('#lg-note')) $('#lg-note').textContent = ''; }, 2500); }
    lgPanel();
  }

  // After a filter change: draw what we have right away, then reach back for more matching lines.
  async function lgRefilter() {
    lgRenderList();
    const before = lg.rows.length;
    await lgFill(lg.cap);
    if (lg.rows.length !== before) lgRenderList();
  }

  let lgTextTimer = null;
  document.addEventListener('input', ev => {
    if (ev.target.id !== 'lg-text') return;
    lg.text = ev.target.value; clearTimeout(lgTextTimer);
    lgTextTimer = setTimeout(() => lgRefilter(), 200);
  });
  document.addEventListener('click', async ev => {
    const t = ev.target.closest('[data-lg-act],#lg-reveal,#lg-toggle,#lg-pause,#lg-save,#lg-revert,#lg-defaults,#lg-showall,#lg-more,[data-lg-group],.lg-row');
    if (!t || tab !== 'log') return;
    if (t.dataset.lgAct) {
      const act = t.dataset.lgAct, evn = t.dataset.ev;
      if (act === 'hide') { lg.hidden.add(evn); }
      else if (act === 'unhide') { lg.hidden.delete(evn); if (lgGroupOf(evn) === 'other') { /* "Other" events follow the Other chip; unhide by showing them all */ lg.hideOther = false; } }
      else if (act === 'only') { lg.only = evn; }
      else if (act === 'unonly') { lg.only = null; }
      lgView(); lgDirty(); if ($('#lg-panel') && !$('#lg-panel').hidden) lgPanel(); return lgRefilter();
    }
    if (t.id === 'lg-reveal') { lg.reveal = !lg.reveal; lgView(); return lgRefilter(); }
    if (t.id === 'lg-toggle') {
      lg.panelOpen = $('#lg-panel').hidden; $('#lg-panel').hidden = !lg.panelOpen;
      t.setAttribute('aria-expanded', String(lg.panelOpen)); if (lg.panelOpen) lgPanel(); return;
    }
    if (t.id === 'lg-pause') {
      lg.paused = !lg.paused; lgChip();
      if (!lg.paused) { const added = await logLoad(false); lgRenderList({ fresh: added }); }
      return;
    }
    if (t.id === 'lg-save') return lgSave();
    if (t.id === 'lg-revert') { lgApply(lg.saved || lg.meta.defaults); lgPanel(); return lgRefilter(); }
    if (t.id === 'lg-defaults') { lgApply(lg.meta.defaults); lgPanel(); return lgRefilter(); }
    if (t.id === 'lg-showall') { lgApply({ hidden_events: [], hide_other: false, max_lines: lg.maxLines }); lgPanel(); return lgRefilter(); }
    if (t.id === 'lg-more') { lg.cap += lg.maxLines; await lgFill(lg.cap); return lgRenderList(); }
    if (t.dataset.lgGroup) {
      const id = t.dataset.lgGroup;
      if (id === 'other') lg.hideOther = !lg.hideOther;
      else {
        const evs = lg.meta.groups.find(g => g.id === id).events;
        const allOn = evs.every(e => !lg.hidden.has(e));
        for (const e of evs) allOn ? lg.hidden.add(e) : lg.hidden.delete(e);
      }
      lgPanel(); return lgRefilter();
    }
    if (t.classList.contains('lg-row')) {
      const id = +t.dataset.id;
      lg.expanded.has(id) ? lg.expanded.delete(id) : lg.expanded.add(id);
      lgRenderList();
    }
  });
  document.addEventListener('keydown', ev => {
    if ((ev.key === 'Enter' || ev.key === ' ') && ev.target.classList && ev.target.classList.contains('lg-row')) { ev.preventDefault(); ev.target.click(); }
  });
  document.addEventListener('change', ev => {
    if (ev.target.id === 'lg-max') { lg.maxLines = +ev.target.value; lg.cap = lg.maxLines; lgDirty(); lgRefilter(); return; }
    const cb = ev.target.closest && ev.target.closest('[data-lg-ev]'); if (!cb) return;
    cb.checked ? lg.hidden.delete(cb.dataset.lgEv) : lg.hidden.add(cb.dataset.lgEv);
    lgDirty(); lgRefilter();
    const det = cb.closest('details'); if (det) { /* keep it open */ lg.open.add(det.dataset.lgDet); }
    for (const g of document.querySelectorAll('.lg-group')) {          // refresh the group chips without rebuilding the open lists
      const id = g.dataset.lgGroup; if (id === 'other') continue;
      const evs = lg.meta.groups.find(x => x.id === id).events, off = evs.filter(e => lg.hidden.has(e)).length;
      g.className = 'lg-group ' + (off === 0 ? 'on' : off === evs.length ? 'off' : 'part');
      g.querySelector('.num').textContent = `${evs.length - off}/${evs.length}`;
    }
  });
  document.addEventListener('toggle', ev => {
    const d = ev.target; if (d.matches && d.matches('details.lg-det')) d.open ? lg.open.add(d.dataset.lgDet) : lg.open.delete(d.dataset.lgDet);
  }, true);

  // ------------------------------------------------------------ render loop
  // ------------------------------------------------------------ trade routes (solo freighting, from EDDN prices)
  const TR_FIELDS = ['near', 'ly', 'hop', 'cargo', 'range', 'sort', 'ship'];
  function tradeShell() {
    const v = (k, d) => esc(store.get('tr.' + k, d));
    return `<section class="card wide"><h2>Trade routes <span class="muted" style="text-transform:none;letter-spacing:0">buy here, sell there, bring something back: from prices other commanders' markets reported to EDDN</span></h2>
      <div class="ccf tr-form">
        <label>Ship <select class="tr-in" id="tr-ship"><option value="">Best hauler</option></select></label>
        <label>Start near <input class="tr-in" id="tr-near" value="${v('near', '')}" placeholder="where I am now"></label>
        <label>Buy within (ly) <input class="tr-in" id="tr-ly" value="${v('ly', 60)}" inputmode="numeric"></label>
        <label>Sell up to (ly) away <input class="tr-in" id="tr-hop" value="${v('hop', 40)}" inputmode="numeric"></label>
        <label>Cargo hold (t) <input class="tr-in" id="tr-cargo" value="${v('cargo', '')}" inputmode="numeric" placeholder="from the ship"></label>
        <label>Jump range (ly) <input class="tr-in" id="tr-range" value="${v('range', '')}" inputmode="decimal" placeholder="from the ship"></label>
        <label>Best by <select class="tr-in" id="tr-sort">${[['total', 'biggest haul'], ['per_jump', 'profit per jump'], ['round', 'there and back, per jump'], ['per_t', 'profit per tonne']].map(([k, t]) => `<option value="${k}" ${store.get('tr.sort', 'total') === k ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
      </div>
      <div class="cc-note" id="tr-note" style="margin-top:8px"></div></section>
      <div id="tr-out"><div class="empty">Looking…</div></div>`;
  }
  const trBox = (rows, cls = '') => `<div class="rt-box ${cls}">${rows.map(([k, v, extra]) => `<div class="rt-row"><span class="rt-k">${k}</span><span class="rt-v">${v}${extra ? ` <span class="rt-gain">${extra}</span>` : ''}</span></div>`).join('')}</div>`;
  let trRoutes = [], trTracked = null;
  const trIsTracked = r => trTracked && trTracked.commodity === r.commodity && trTracked.from_station === r.buy_station && trTracked.to_station === r.sell_station;
  function routeCard(r, i) {
    const gain = (p, base) => `+${M(p)} Cr (${Math.round(100 * p / base)}%)`;
    const st = (name, sys, type, lbl) => `<div class="rt-st"><span class="rt-lbl">${lbl}</span> <b>${esc(name)}</b> <span class="rt-bar">|</span> <span class="rt-sys">${esc(sys)}</span>${type ? ` <span class="chip">${esc(type)}</span>` : ''}</div>`;
    const b = r.back;
    return `<article class="rt${trIsTracked(r) ? ' tracked' : ''}"><div class="rt-main">
        <div class="rt-head">${st(r.buy_station, r.buy_system, r.buy_type, 'FROM')}${st(r.sell_station, r.sell_system, r.sell_type, 'TO')}</div>
        <div class="rt-leg">
          ${trBox([['BUY', `<b>${esc(r.commodity)}</b>`], ['BUY PRICE', M(r.buy) + ' Cr'], ['SUPPLY', M(r.buy_stock)]])}
          <div class="rt-arrow" title="carry it this way"></div>
          ${trBox([['SELL', esc(r.commodity)], ['SELL PRICE', M(r.sell) + ' Cr', gain(r.profit, r.buy)], ['DEMAND', M(r.sell_demand)]])}
        </div>
        ${b ? `<div class="rt-leg back">
          ${trBox([['SELL', esc(b.commodity)], ['SELL PRICE', M(b.sell) + ' Cr', gain(b.profit, b.buy)], ['DEMAND', M(b.demand)]])}
          <div class="rt-arrow left" title="and bring this back"></div>
          ${trBox([['BUY', `<b>${esc(b.commodity)}</b>`], ['BUY PRICE', M(b.buy) + ' Cr'], ['SUPPLY', M(b.stock)]])}
        </div>` : '<div class="rt-none muted">Nothing worth bringing back is known between these two stations.</div>'}
      </div>
      <aside class="rt-side">
        <div class="rt-row"><button class="btn" data-track="${i}" title="Show this trade in the overlay: destination, item, what to buy or sell where you are docked, and cargo loaded">${trIsTracked(r) ? 'Tracking: stop' : 'Track this trade'}</button></div>
        <div class="rt-row"><span class="rt-k">ROUTE DISTANCE</span><span class="rt-v">${r.ly} Ly</span></div>
        ${r.jumps ? `<div class="rt-row"><span class="rt-k">JUMPS</span><span class="rt-v">~${r.jumps}</span></div>` : ''}
        <div class="rt-row"><span class="rt-k">UPDATED</span><span class="rt-v">${esc(ago(r.ts))}</span></div>
        <div class="rt-money">
          <div class="rt-row"><span class="rt-k">PROFIT PER UNIT</span><span class="rt-v rt-big">${M(r.profit)} Cr</span></div>
          <div class="rt-row"><span class="rt-k">PER TRIP (${M(r.units)} t)</span><span class="rt-v">${M(r.total)} Cr</span></div>
          ${b ? `<div class="rt-row"><span class="rt-k">THERE AND BACK</span><span class="rt-v">${M(r.round_total)} Cr</span></div>` : ''}
          <div class="rt-row"><span class="rt-k">MARGIN</span><span class="rt-v">${r.margin}${b ? ` / ${b.margin}` : ''} %</span></div>
        </div></aside></article>`;
  }
  async function tradeLoad() {
    if (!document.getElementById('tr-out')) return;
    const q = new URLSearchParams();
    // Hold and jump range follow the chosen ship; only numbers you typed yourself are sent and kept.
    const typed = k => { const el = document.getElementById('tr-' + k); return el && el.value.trim() && el.dataset.auto !== '1' ? el.value.trim() : ''; };
    for (const k of TR_FIELDS) { const v = (k === 'cargo' || k === 'range') ? typed(k) : (document.getElementById('tr-' + k) || { value: '' }).value.trim(); if (v) q.set(k, v); }
    for (const k of TR_FIELDS) { const el = document.getElementById('tr-' + k); if (el) store.set('tr.' + k, (k === 'cargo' || k === 'range') ? typed(k) : el.value.trim()); }
    const d = await api('/api/trade/routes?' + q);
    if (!document.getElementById('tr-out')) return;
    const sel = $('#tr-ship'), want = store.get('tr.ship', '');
    sel.innerHTML = `<option value="">Best hauler${d.best_id ? ': ' + esc((d.ships.find(x => x.id === d.best_id) || {}).name || '') : ''}</option>` +
      d.ships.map(x => `<option value="${x.id}" ${String(x.id) === want ? 'selected' : ''}>${esc(x.name)}${x.type && x.type !== x.name ? ' (' + esc(x.type) + ')' : ''} · ${M(x.cargo)} t · ${x.pad === 'L' ? 'Large' : 'Medium'} pad</option>`).join('');
    const st = d.status || {};
    const ship = d.ships.find(x => x.id === d.ship_id);
    for (const [k, val] of [['cargo', d.cargo], ['range', d.jump_range]]) {
      const el = document.getElementById('tr-' + k);
      if (el && (!el.value.trim() || el.dataset.auto === '1') && document.activeElement !== el) { el.value = val || ''; el.dataset.auto = val ? '1' : ''; }
    }
    $('#tr-note').textContent = (ship ? `${ship.name}: ` : '') + (d.cargo ? `${M(d.cargo)} t hold` : 'hold unknown, so profit is shown per tonne') +
      `${d.jump_range ? `, ${d.jump_range} ly jump range with a full hold${d.empty_range && d.empty_range !== d.jump_range ? ` (${d.empty_range} ly empty)` : ''}` : ''}. ` +
      (d.pad === 'L' ? `This ship needs a Large pad, so only stations known to have one are used (${M(st.pads_known || 0)} of ${M(st.stations || 0)} stations heard so far have a known type). A Medium ship also opens up outposts. ` : 'A Medium pad fits this ship, so every station is used. ') +
      `Prices come from ${M(st.stations || 0)} stations, newest ${fmtTime(st.newest)}; nothing is requested from EDDN when you change these settings.`;
    const out = $('#tr-out');
    if (!d.known) { out.innerHTML = `<section class="card wide"><div class="empty">${d.near ? `ED Slipstream has not heard where <b>${esc(d.near)}</b> is yet.` : 'Your location is not known yet.'} Type a system you have visited, or fly somewhere and come back.</div></section>`; return; }
    if (!d.items.length) { out.innerHTML = `<section class="card wide"><div class="empty">No routes yet within ${esc(store.get('tr.ly', 60))} ly of ${esc(d.near || 'anywhere')}${d.pad === 'L' ? ' for a Large-pad ship' : ''}. Widen the distances${d.pad === 'L' ? ', pick a Medium ship,' : ''} or give it a while: prices arrive as other commanders visit markets, and only commonly traded goods with real stock and demand are kept.</div></section>`; return; }
    trRoutes = d.items; trTracked = d.tracked || null;
    out.innerHTML = d.items.map(routeCard).join('') + '<div class="cc-note" style="margin:8px 2px">Prices are what the last visitor saw, so check them when you dock. The amount carried is capped by your hold and by the buy station\'s supply and the sell station\'s demand.</div>';
  }
  document.addEventListener('change', async ev => {
    if (ev.target.id !== 'rate-scope') return;
    await stgPost('/api/settings/rate', { scope: ev.target.value });
    render(true);
  });
  document.addEventListener('click', async ev => {
    const b = ev.target.closest('[data-track]');
    if (!b) return;
    const r = trRoutes[+b.dataset.track];
    if (!r) return;
    const on = trIsTracked(r);
    const cargo = +(($('#tr-cargo') || {}).value) || 0;
    await stgPost('/api/trade/track', on ? { clear: true } : { track: { commodity: r.commodity, from_station: r.buy_station, from_system: r.buy_system,
      to_station: r.sell_station, to_system: r.sell_system, units: r.units, buy: r.buy, sell: r.sell } });
    tradeLoad().catch(() => {});
  });
  async function tradeRender(force) {
    if (force || !document.getElementById('tr-out')) view.innerHTML = tradeShell();
    await tradeLoad();
  }
  document.addEventListener('input', ev => { const t = ev.target; if (t.id === 'tr-cargo' || t.id === 'tr-range') t.dataset.auto = '0'; });
  document.addEventListener('change', ev => {
    const t = ev.target;
    if (!t.classList || !t.classList.contains('tr-in')) return;
    if (t.id === 'tr-ship') for (const k of ['cargo', 'range']) { const el = $('#tr-' + k); if (el) { el.value = ''; el.dataset.auto = ''; } }   // new ship: take its hold and range
    tradeLoad().catch(() => {});
  });
  document.addEventListener('keydown', ev => { if (ev.key === 'Enter' && ev.target.classList && ev.target.classList.contains('tr-in')) tradeLoad().catch(() => {}); });
  setInterval(() => { if (tab === 'trade' && !document.hidden && !(document.activeElement && document.activeElement.classList.contains('tr-in'))) tradeLoad().catch(() => {}); }, 60000);

  // ------------------------------------------------------------ colonisation
  let colonyData = null;

  function colonyView(d) {
    const opts = d.systems.map(x => `<option value="${esc(x)}" ${x === d.system ? 'selected' : ''}>${esc(x)}</option>`).join('');
    let html = `<section class="card wide"><h2>Colonisation <span class="muted" style="text-transform:none;letter-spacing:0">your construction sites, from the game's own journal</span></h2>
      <div class="sub">The game reports what a construction site still needs, counting every commander's deliveries, whenever you are at it. ED Slipstream keeps the latest of those. Coordinate the build itself on <a href="${esc(d.site)}" target="_blank" rel="noopener">Raven Colonial</a>.</div>
      <div class="ccf" style="margin-top:12px">
        <label>System <select id="co-sel"><option value="">${d.systems.length ? 'Choose a system' : 'No construction sites seen yet'}</option>${opts}</select></label>
        <label>Or type one <input id="co-in" value="" placeholder="${esc(d.here || 'system name')}"></label>
        <label>&nbsp;<button class="btn" id="co-here" ${d.here ? '' : 'disabled'}>Use ${esc(d.here || 'current system')}</button></label>
      </div>
      <label class="cc-note" style="display:block;margin-top:10px"><input type="checkbox" id="co-link" ${d.link ? 'checked' : ''}> Also look each site up on Raven Colonial. Read-only: when you open this tab it asks ravencolonial.com for the project at each site (sending only the system and station ID), keeps the answer for five minutes, and writes nothing there.</label>
      ${d.suggested ? '<div class="cc-note" style="margin-top:8px">Showing the system of your latest construction site. Choose one to keep it.</div>' : ''}</section>`;
    if (!d.depots.length) return html + `<section class="card wide"><div class="empty">${d.system ? `No construction site in ${esc(d.system)} has been seen in your journal yet.` : 'Fly to a construction site (or a colonisation ship). The game lists what it needs as soon as you are there.'}</div></section>`;
    for (const x of d.depots) {
      const pct = Math.round(x.progress * 100);
      const chip = x.complete ? '<span class="chip good">complete</span>' : x.failed ? '<span class="chip warn">failed</span>' : `<span class="chip">${pct}%</span>`;
      html += `<section class="card wide" style="margin-top:16px"><h2>${esc(x.station || 'Construction site')} <span class="muted" style="text-transform:none;letter-spacing:0">${esc(x.system || '')}</span> ${chip}</h2>
        <div class="stats" style="margin-top:0">
          <div class="stat"><div class="label">Still needed</div><div class="value num">${M(x.remaining)} t</div></div>
          <div class="stat"><div class="label">Of</div><div class="value num">${M(x.required)} t</div></div>
          ${x.trips ? `<div class="stat" title="With the ${M(d.cargo)} t hold of your current ship"><div class="label">Trips</div><div class="value num">${x.trips}</div></div>` : ''}
          <div class="stat" title="What the depot pays for what is still needed"><div class="label">Worth</div><div class="value num">${compact(x.cost_left)}</div></div>
          <div class="stat"><div class="label">You delivered</div><div class="value num">${M(x.given)} t</div></div>
        </div>
        <div class="sub muted" style="margin:6px 0">Last seen ${esc(ago(x.ts))}. It refreshes only while you are at the site.</div>
        ${d.link ? `<div class="co-rc cc-note" data-sys="${x.system_address || ''}" data-mkt="${x.market_id}">Asking Raven Colonial…</div>` : ''}
        ${x.resources.length ? `<div class="scroll"><table><thead><tr><th>Commodity</th><th class="r">Needed</th><th class="r">Delivered</th><th class="r">Remaining</th><th class="r co-rcol" hidden title="What Raven Colonial last heard is still needed">On Raven</th><th></th></tr></thead><tbody>
          ${x.resources.map(r => `<tr><td>${esc(r.name)}</td><td class="r num">${M(r.required)}</td><td class="r num muted">${M(r.provided)}</td><td class="r num ${r.remaining ? '' : 'muted'}">${r.remaining ? M(r.remaining) : '✓'}</td>
            <td class="r num muted co-rcol" data-rk="${esc(String(r.key || '').replace(/\$|_name;|;/g, '').toLowerCase())}" hidden></td>
            <td style="width:30%"><div style="height:8px;border-radius:4px;background:rgba(255,255,255,.1);overflow:hidden"><div style="height:100%;background:#3b82f6;width:${r.required ? Math.round(100 * r.provided / r.required) : 100}%"></div></div></td></tr>`).join('')}
          </tbody></table></div>` : ''}</section>`;
    }
    return html;
  }
  // Fill in each site's Raven Colonial project (the server keeps its own cache and holds back refreshes).
  async function colonyRaven(force) {
    for (const box of document.querySelectorAll('.co-rc')) {
      if (!box.dataset.sys) { box.textContent = 'No system address recorded for this site yet. Visit it once more.'; continue; }
      let r;
      try { r = await api(`/api/colony/raven?system=${box.dataset.sys}&market=${box.dataset.mkt}${force ? '&force=1' : ''}`); }
      catch { box.textContent = 'Could not ask Raven Colonial.'; continue; }
      if (r.state === 'none') box.innerHTML = 'No project for this site on Raven Colonial yet.';
      else if (r.state === 'error') box.textContent = r.error;
      else if (r.state === 'ok') {
        const p = r.project;
        box.innerHTML = `<b>${esc(p.buildName || 'Project')}</b>${p.buildType ? ` (${esc(p.buildType)})` : ''}${p.architect ? ` · architect ${esc(p.architect)}` : ''}${p.complete ? ' · marked complete' : ''}
          · <a href="${esc(p.url)}" target="_blank" rel="noopener">open on Raven Colonial</a>${/^https:\/\/(discord\.gg|discord\.com)\//.test(p.discordLink || '') ? ` · <a href="${esc(p.discordLink)}" target="_blank" rel="noopener">Discord</a>` : ''}`;
        if (p.needs) {
          const sec = box.closest('section');
          sec.querySelectorAll('.co-rcol').forEach(c => { c.hidden = false; if (c.dataset.rk) { const v = p.needs[c.dataset.rk]; c.textContent = v == null ? '' : (v > 0 ? M(v) : '✓'); } });
        }
      }
    }
  }
  // ---- planner: which nearby systems are worth building in
  const GOALS = [['all', 'Best all-round start'], ['mining', 'Mining'], ['hauling', 'Hauling and trade'], ['missions', 'Missions (wing mining)'], ['bounty', 'Bounty hunting and piracy'], ['population', 'Big population']];
  function planShell(edsmOn) {
    return `<section class="card wide" style="margin-bottom:16px"><h2>Where to build <span class="muted" style="text-transform:none;letter-spacing:0">ranks nearby systems for what you want from them, using the community colonisation guide's rules</span></h2>
      <div class="ccf">
        <label>Start from <input id="pl-start" value="${esc(store.get('co.start', ''))}" placeholder="where I am now"></label>
        <label>Within <select id="pl-ly">${[10, 15, 20, 30].map(n => `<option value="${n}" ${+store.get('co.ly', 15) === n ? 'selected' : ''}>${n} ly</option>`).join('')}</select></label>
        <label>I want <select id="pl-goal">${GOALS.map(([k, t]) => `<option value="${k}" ${store.get('co.goal', 'all') === k ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
        <label>&nbsp;<button class="btn" id="pl-go">Find systems</button></label>
      </div>
      <label class="cc-note" style="display:block;margin-top:10px"><input type="checkbox" id="pl-edsm" ${edsmOn ? 'checked' : ''}> Fill gaps from EDSM. Your own journals come first, then what other commanders' scans near the start system (heard from EDDN, nothing extra requested); only if systems are still blank, each search asks EDSM about at most 6 of them, spaced out and kept for a week.</label>
      <div id="pl-out" style="margin-top:12px"><div class="empty">Press Find systems.</div></div></section>`;
  }
  function planCard(r, i, goal) {
    const bar = v => `<div style="height:8px;border-radius:4px;background:rgba(255,255,255,.1);overflow:hidden"><div style="height:100%;background:#3b82f6;width:${v}%"></div></div>`;
    const cov = r.body_count ? `${r.bodies_known} of ${r.body_count} bodies known` : `${r.bodies_known} bodies known`;
    const gs = GOALS.filter(([k]) => k !== 'all').map(([k, t]) => `${t.split(' ')[0]} ${r.scores[k]}`).join(' · ');
    return `<article class="card" style="margin-top:10px"><div style="display:flex;gap:16px;align-items:center;flex-wrap:wrap">
        <div class="hero num" style="font-size:22px;min-width:32px">${i + 1}</div>
        <div style="flex:1;min-width:200px"><div style="font-size:17px;font-weight:600">${esc(r.system)} <span class="muted" style="font-size:13px;font-weight:400">${r.ly} ly away</span></div>
          <div class="sub">${r.star ? `${esc(r.star)}-class star · ` : ''}${r.slots} ground slots${r.unknown_size ? ` (+${r.unknown_size} not measured)` : ''}${r.elw ? ` · ${r.elw} Earth-like` : ''}${r.ww ? ` · ${r.ww} water world${r.ww > 1 ? 's' : ''}` : ''}${r.ringed ? ` · ${r.ringed} ringed` : ''} · <span style="${r.coverage < 0.6 ? 'color:#e0a030' : ''}">${cov}</span></div></div>
        <div style="width:140px"><div class="sub" style="text-align:right">${r.score} / 100</div>${bar(r.score)}</div></div>
      <ul class="sub" style="margin:8px 0 0 18px">${r.reasons.map(x => `<li>${esc(x)}</li>`).join('')}</ul>
      <div class="sub" style="margin-top:6px"><b>First build:</b> ${esc(r.hint)}</div>
      <div class="sub muted" style="margin-top:4px">${gs}</div></article>`;
  }
  async function planLoad(withEdsm) {
    const out = $('#pl-out'); if (!out) return;
    const start = $('#pl-start').value.trim(), ly = $('#pl-ly').value, goal = $('#pl-goal').value;
    store.set('co.start', start); store.set('co.ly', ly); store.set('co.goal', goal);
    out.innerHTML = `<div class="empty">${withEdsm ? 'Asking EDSM, a few seconds…' : 'Looking…'}</div>`;
    let r;
    try { r = await api(`/api/colony/plan?start=${encodeURIComponent(start)}&ly=${ly}&goal=${goal}${withEdsm ? '&edsm=1' : ''}`); }
    catch { out.innerHTML = '<div class="empty">The planner could not be reached.</div>'; return; }
    if (r.error === 'no_start') { out.innerHTML = '<div class="empty">Type a system to start from. Your current system is not known yet.</div>'; return; }
    if (r.error === 'unknown_start') { out.innerHTML = `<div class="empty">ED Slipstream does not know where <b>${esc(r.start)}</b> is yet. Visit it, or tick the EDSM option and press Find again to look it up.</div>`; return; }
    const src = r.sources || {};
    let html = r.results.length ? r.results.map((x, i) => planCard(x, i, r.goal)).join('') : `<div class="empty">No system within ${r.ly} ly of ${esc(r.start)} has body data yet.</div>`;
    html += `<div class="cc-note" style="margin-top:12px">${r.known_systems} systems known within ${r.ly} ly of ${esc(r.start)}: ${r.ranked} ranked${r.nodata_count ? `, ${r.nodata_count} with no body data (scan them with the FSS${r.edsm_on ? '' : ' or turn on EDSM'})` : ''}${r.inhabited_count ? `, ${r.inhabited_count} already inhabited and skipped` : ''}.
      Data held: ${src.journal || 0} systems from your journals, ${src.eddn || 0} from EDDN, ${src.edsm || 0} from EDSM.${r.asked ? ` Asked EDSM ${r.asked} time${r.asked > 1 ? 's' : ''}.` : ''}${r.edsm && r.wanting > (r.fetched || 0) ? ' Press Find again for more detail.' : ''}</div>
      <div class="cc-note">Not checked, so look in the galaxy map or on Raven Colonial before committing: whether a system is already claimed or blocked, its orbital slots, and the local factions. Scores are rules of thumb from a player-made guide, not Frontier's numbers.</div>`;
    out.innerHTML = html;
  }
  document.addEventListener('click', ev => { if (ev.target.id === 'pl-go') planLoad($('#pl-edsm') && $('#pl-edsm').checked); });
  document.addEventListener('keydown', ev => { if (ev.key === 'Enter' && ev.target.id === 'pl-start') planLoad($('#pl-edsm') && $('#pl-edsm').checked); });
  document.addEventListener('change', async ev => {
    if (ev.target.id === 'pl-edsm') { await stgPost('/api/settings/colony', { plan_edsm: ev.target.checked }); }
    else if (ev.target.id === 'pl-ly' || ev.target.id === 'pl-goal') planLoad(false);
  });

  async function colonyRender(force) {
    const d = await api('/api/colony'); colonyData = d;
    if (force || !document.getElementById('co-sites')) {
      view.innerHTML = planShell(!!d.edsm_on) + '<div id="co-sites"></div>'; view.dataset.html = '';
      planLoad(false);
    }
    const box = $('#co-sites'), html = colonyView(d);
    if (box.dataset.html !== html && !(document.activeElement && document.activeElement.id === 'co-in')) {
      box.innerHTML = html; box.dataset.html = html; colonyRaven(false);
    }
  }
  async function colonyPick(body) {
    await stgPost('/api/settings/colony', body);
    render();
  }
  document.addEventListener('change', ev => {
    if (ev.target.id === 'co-sel') colonyPick({ system: ev.target.value });
    if (ev.target.id === 'co-link') colonyPick({ link: ev.target.checked });
  });
  document.addEventListener('keydown', ev => { if (ev.key === 'Enter' && ev.target.id === 'co-in' && ev.target.value.trim()) colonyPick({ system: ev.target.value.trim() }); });
  document.addEventListener('click', ev => { const b = ev.target.closest('#co-here'); if (b && colonyData && colonyData.here) colonyPick({ system: colonyData.here }); });

  async function render(force = false) {
    if (editing) return;
    try {
      const live = await api('/api/live');
      lastVersion = live.version;
      banner(live); fillCmdrs(live);
      let html;
      if (tab === 'overview') { await Promise.all([                                                   // the log lines and the money graph are independent: fetch them together
          lgSync(live, OV_LINES).catch(() => { /* the card just shows what it has */ }),
          api('/api/money?hours=' + moneyHours).then(m => { money = m; }).catch(() => { /* keep the last graph */ })]);
        html = overview(live); }
      else if (tab === 'combat') { await combatRender(force); return; }
      else if (tab === 'missions') html = missions(await api('/api/missions' + (showEnded ? '?ended=1' : '')));
      else if (tab === 'ships') html = await ships();
      else if (tab === 'ledger') { await ledgerRender(force && !lchart, live); return; }
      else if (tab === 'trade') { await tradeRender(force); return; }
      else if (tab === 'colony') { await colonyRender(force); return; }
      else if (tab === 'carrier') { await carrierRender(force, live); return; }
      else if (tab === 'settings') { await settingsRender(force); return; }
      else if (tab === 'log') { await logRender(force, live); return; }
      if (force || view.dataset.html !== html) { view.innerHTML = html; view.dataset.html = html; }
    } catch (e) {
      $('#banner').hidden = false;
      $('#banner').textContent = 'Lost contact with ED Slipstream. Is it still running? (' + e.message + ')';
    }
  }

  async function poll() {
    try {
      const r = await fetch('/api/version'); const { version, journal_version, ledger_version, carrier_version } = await r.json();
      if (tab === 'ledger') {                 // refresh when money actually moved
        const first = lastLedgerVersion === '';
        if (ledger_version !== lastLedgerVersion) { lastLedgerVersion = ledger_version; if (!first) await render(); }
      } else if (tab === 'combat') {          // kills and money both move this view
        if (version !== lastVersion || ledger_version !== lastLedgerVersion) { lastLedgerVersion = ledger_version; await render(); }
      } else if (tab === 'carrier') {         // refresh when the carrier's money moved
        const first = lastCarrierVersion === -1;
        if (carrier_version !== lastCarrierVersion) { lastCarrierVersion = carrier_version; if (!first) await render(); }
      } else if (tab === 'log') {             // light-weight: just ask for lines newer than we have
        if (journal_version !== lastJournalVersion) { lastJournalVersion = journal_version; await logPoll(); }
      } else if (tab === 'trade') {           // keeps its own timer: the form should not be redrawn under your hands
      } else if (version !== lastVersion) await render();
    } catch { /* render() shows the error */ }
  }

  document.addEventListener('click', ev => {
    const t = ev.target.closest('[data-tab],[data-go],#padflip,[data-ship],[data-copy]');
    if (!t) return;
    if (t.dataset.ship) { shipSel = +t.dataset.ship; window.scrollTo({ top: 0 }); return render(true); }
    if (t.dataset.copy) return copyLoadout(t);
    if (t.id === 'padflip') { store.set('padFlip', !store.get('padFlip', false)); return render(true); }
    ev.preventDefault();
    setTab(t.dataset.tab || t.dataset.go);
  });
  function flash(btn, msg) { const old = btn.textContent; btn.textContent = msg; setTimeout(() => { if (btn.isConnected) btn.textContent = old; }, 1600); }
  async function copyLoadout(btn) {
    try {
      const text = await (await fetch(`/api/ships/${btn.dataset.copy}/loadout.json${q1()}`)).text();
      try { await navigator.clipboard.writeText(text); }
      catch {      // plain http on another device blocks the clipboard API; fall back to a hidden text box
        const ta = document.createElement('textarea'); ta.value = text; ta.style.cssText = 'position:fixed;opacity:0';
        document.body.appendChild(ta); ta.select(); const ok = document.execCommand('copy'); ta.remove(); if (!ok) throw new Error('copy');
      }
      flash(btn, 'Copied');
    } catch { flash(btn, 'Could not copy'); }
  }
  document.addEventListener('keydown', ev => {
    if (ev.key === 'Enter' && ev.target.classList && ev.target.classList.contains('ship-row')) ev.target.click();
  });
  document.addEventListener('toggle', ev => {
    const d = ev.target; if (d.matches && d.matches('details.missions')) store.set('open.' + d.dataset.faction, d.open);
  }, true);
  document.addEventListener('change', ev => {
    if (ev.target.id === 'cmdr') { cmdr = ev.target.value || null; lchart = null; cchart = null; kchart = null; render(true); }
    if (ev.target.id === 'ended') { showEnded = ev.target.checked; render(true); }
  });
  document.addEventListener('focusin', ev => { if (ev.target.classList.contains('calib')) editing = true; });
  document.addEventListener('focusout', ev => { if (ev.target.classList.contains('calib')) { editing = false; } });
  document.addEventListener('keydown', async ev => {
    const el = ev.target;
    if (!el.classList || !el.classList.contains('calib') || ev.key !== 'Enter') return;
    await fetch(`/api/missions/${el.dataset.mid}/progress`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ progress: +el.value }) });
    editing = false; el.blur(); render(true);
  });

  function setTab(name) {
    tab = name; store.set('tab', tab);
    document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
    view.dataset.html = '';
    lchart = null; cchart = null; kchart = null;
    render(true);
  }

  setTab(tab);
  setInterval(poll, 1500);
  setInterval(() => {
    if (tab === 'ledger') { if (Math.floor(Date.now() / 36e5) !== ledgerHour) render(); }   // roll the chart on into the new hour
    else if (tab === 'carrier') { if (carMode === 'ledger' && Math.floor(Date.now() / 36e5) !== ledgerHour) render(); }
    else render();                                                                           // clocks: per-hour, expiry; keeps the CMDR menu fresh
  }, 15000);
  api('/api/about').then(r => { const v = $('#app-ver'); if (v && r.version) v.textContent = 'v' + r.version + (r.mode === 'plugin' ? ' · EDMC' : ''); }).catch(() => {});
})();
