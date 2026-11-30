// Landing pad diagrams. Pad layout tables follow the EDMC LandingPad plugin by bgol
// (https://github.com/bgol/LandingPad) - thank you!
(function () {
  const NS = 'http://www.w3.org/2000/svg';
  const SIN15 = Math.sin(Math.PI / 12), COS15 = Math.cos(Math.PI / 12);
  const SHELLS = [1, 0.625, 0.455, 0.25];
  // 45 pads = 3 groups of 15. Each entry: [sector 0-11, ring 0=outer..2=inner]
  const GROUP = [[0,0],[0,0],[0,2],[0,2],[1,0],[1,0],[1,1],[1,2],[2,0],[2,2],[3,0],[3,0],[3,1],[3,2],[3,2]];
  const RING_NAMES = ['outer', 'middle', 'inner'];
  const STARPORTS = new Set(['bernal', 'coriolis', 'orbis', 'asteroidbase', 'ocellus', 'dodec']);
  const CARRIERS = new Set(['fleetcarrier']);

  function sectorVec(s) { const a = s * Math.PI / 6; return [-Math.sin(a), Math.cos(a)]; }

  function padSR(pad, flipped) {
    const i = (pad - 1) % 45;
    let [s, t] = GROUP[i % 15];
    s += Math.floor(i / 15) * 4;
    if (flipped) s = (s + 6) % 12;
    return [s, t];
  }

  function padXY(pad, R, flipped) {
    const [s, t] = padSR(pad, flipped);
    const [dx, dy] = sectorVec(s);
    const rt = R * COS15 * (SHELLS[t] + SHELLS[t + 1]) / 2;
    return { x: dx * rt, y: dy * rt, s, t };
  }

  function poly(r) {
    const pts = [];
    for (let k = 0; k < 12; k++) {
      const a = (15 + 30 * k) * Math.PI / 180;
      pts.push([Math.cos(a) * r, Math.sin(a) * r]);
    }
    return pts;
  }

  function starport(pad, { size = 240, flipped = false } = {}) {
    const R = size / 2 - 6, c = size / 2;
    const P = (x, y) => `${(c + x).toFixed(1)},${(c + y).toFixed(1)}`;
    let g = '';
    const shells = SHELLS.map(sc => poly(R * sc));
    shells.forEach((pts, i) => {
      g += `<polygon points="${pts.map(([x, y]) => P(x, y)).join(' ')}" fill="none" stroke="#4a4a45" stroke-width="${i === 0 || i === 3 ? 2 : 1}"/>`;
    });
    shells[0].forEach(([x, y], k) => {
      const [x2, y2] = shells[3][k];
      g += `<line x1="${c + x}" y1="${c + y}" x2="${c + x2}" y2="${c + y2}" stroke="#4a4a45" stroke-width="1.5"/>`;
    });
    // the mail slot: green lights on one side, red on the other
    const dy = R * SHELLS[3], dx = R * 0.75;
    const right = flipped ? '#e66767' : '#0ca30c', left = flipped ? '#0ca30c' : '#e66767';
    g += `<path d="M${P(0, -dy)} L${P(dx, -dy)} L${P(R - 4, -dy * .7)} L${P(R - 4, dy * .7)} L${P(dx, dy)} L${P(0, dy)}" fill="none" stroke="${right}" stroke-width="2.5" opacity=".85"/>`;
    g += `<path d="M${P(0, -dy)} L${P(-dx, -dy)} L${P(-R + 4, -dy * .7)} L${P(-R + 4, dy * .7)} L${P(-dx, dy)} L${P(0, dy)}" fill="none" stroke="${left}" stroke-width="2.5" opacity=".85"/>`;
    // all pads faint, ours bright
    const dot = R * (SHELLS[0] - SHELLS[1]) / 4;
    for (let p = 1; p <= 45; p++) {
      const q = padXY(p, R, flipped);
      const r = dot * (3 - q.t) / (4 - q.t);
      if (p === pad) continue;
      g += `<circle cx="${c + q.x}" cy="${c + q.y}" r="${(r * .55).toFixed(1)}" fill="#3a3a36"/>`;
    }
    let desc = '';
    if (pad >= 1 && pad <= 45) {
      const q = padXY(pad, R, flipped);
      const r = dot * (3 - q.t) / (4 - q.t);
      g += `<circle cx="${c + q.x}" cy="${c + q.y}" r="${r * 1.35}" fill="none" stroke="#ff8a1f" stroke-width="2" opacity=".5"/>`;
      g += `<circle cx="${c + q.x}" cy="${c + q.y}" r="${r}" fill="#ff8a1f"/>`;
      const hour = ((6 + q.s) % 12) || 12;
      desc = `${hour} o'clock, ${RING_NAMES[q.t]} ring`;
    }
    return { svg: `<svg xmlns="${NS}" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" role="img" aria-label="Pad ${pad}: ${desc}">${g}</svg>`, desc };
  }

  // Fleet carrier pads in "carrier units" relative to the deck centre: [x1, y1, x2, y2]
  function carrierPads(squadron) {
    const list = [];
    const offsets = squadron ? [26, -26] : [0];
    for (const o of offsets) {
      for (const y of [22, 2, -18, -38]) for (const x of [-12, 2]) list.push([x + o, y, x + o + 10, y + 16, 'L']);
      for (const x of [-22, 15]) for (const y of [25, 10]) list.push([x + o, y, x + o + 7, y + 11, 'M']);
      for (const x of (squadron ? [-24, -18, 14, 20] : [-24, 14, 20, -18])) list.push([x + o, 0, x + o + 4, 6, 'S']);
    }
    return list;
  }

  function carrier(pad, { size = 240, flipped = false, squadron = false } = {}) {
    const pads = carrierPads(squadron);
    const wUnits = squadron ? 52 + 48 : 48, hUnits = 76;
    const u = Math.min((size - 8) / wUnits, (size - 8) / hUnits) * (flipped ? -1 : 1);
    const c = size / 2;
    let g = '';
    pads.forEach(([x1, y1, x2, y2, sz], i) => {
      const ax = c + Math.min(x1, x2) * u, bx = c + Math.max(x1, x2) * u;
      const X = Math.min(ax, bx), W = Math.abs(bx - ax);
      const ay = c + y1 * u, by = c + y2 * u;
      const Y = Math.min(ay, by), H = Math.abs(by - ay);
      const mine = i + 1 === pad;
      g += `<rect x="${X.toFixed(1)}" y="${Y.toFixed(1)}" width="${W.toFixed(1)}" height="${H.toFixed(1)}" rx="2"
             fill="${mine ? '#ff8a1f' : 'none'}" stroke="${mine ? '#ff8a1f' : '#4a4a45'}" stroke-width="${mine ? 2 : 1.5}"/>`;
    });
    const k = (pad - 1) % 16;
    const size_ = k < 8 ? 'large' : k < 12 ? 'medium' : 'small';
    const desc = `${size_} pad`;
    return { svg: `<svg xmlns="${NS}" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" role="img" aria-label="Pad ${pad}: ${desc}">${g}</svg>`, desc };
  }

  function forStation(type, pad, stationName, opts) {
    const t = (type || '').toLowerCase();
    if (STARPORTS.has(t)) return starport(pad, opts);
    if (CARRIERS.has(t)) return carrier(pad, Object.assign({ squadron: (stationName || '').length === 4 }, opts));
    return null;   // outposts, settlements, megaships: just show the number
  }

  window.Pads = { starport, carrier, forStation };
})();
