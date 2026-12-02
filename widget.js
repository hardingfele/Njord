/* Njord Weather - home-screen widget painter (app build 29).

   The Android widget can't run this page, so the app loads it off-screen as
   index.html?widget=1&goto=<place>&L=<layout>&d=<density>, waits for the
   forecast, terrain and alerts, paints ONE still frame of the real scene,
   draws the widget's text on top, and hands the picture back as a PNG.
   Nothing here runs in the app or on the web (NJ_WIDGET is false there).

   Layouts (L): s21 (2x1), s41 (4x1), s42 (4x2), s52 (5x2). Sizes below are
   in dp; the picture is drawn at the phone's own density (d) so text stays
   sharp. */
(function(){
"use strict";
if(typeof NJ_WIDGET === "undefined" || !NJ_WIDGET) return;
const BR = window.NjordWidget || null;
const L = ["s21","s41","s42","s52"].includes(NJ_Q.get("L")) ? NJ_Q.get("L") : "s42";
const D = Math.max(1, Math.min(4, +NJ_Q.get("d") || 2));
const HERE = NJ_Q.get("here") === "1";
/* app build 30: Android lays its own live clock over the top centre when this is on */
const CLOCK = NJ_Q.get("clock") !== "0";
/* the bottom row: the next days (default since app build 59) or the next hours */
const DAYS = NJ_Q.get("row") !== "hours";
/* build 64: "Large text" in the widget's settings - a plain, bigger layout
   for reading glasses (composeBig below) */
const BIG = NJ_Q.get("big") === "1";
/* build 64: the large layout's sizes (px) and fonts, from Aaran's widget tuner
   (Dec 2; Lato and the serif clock tried and dropped). The clock's size here;
   Android draws it in Roboto. */
const BIG_M = { place: { size: 17, font: "Figtree" }, temp: { size: 38, font: "Inter" }, clock: { size: 45, font: "Roboto" },
  hilo: { size: 19, font: "Figtree" }, cond: { size: 18, font: "Figtree" }, wind: { size: 17, font: "Figtree" },
  lab: { size: 17, font: "Figtree" }, dt: { size: 22, font: "Figtree" }, rain: { size: 16, font: "Figtree" } };
const BIG_FONTS = () => [...new Set(Object.values(BIG_M).filter(m => m.font !== "Roboto").map(m => "500 " + m.size + "px '" + m.font + "'"))];
const T0 = Date.now(), MAX_WAIT = 28000;

/* only the scene: no clock, cards, timeline, banners or rain on the glass */
for(const f of ["drawNow","drawMoonDial","drawAuroraNote","drawWarnBanner","drawBadge","drawDays","drawDaysWide","drawTimeline"])
  try { window[f] = () => 0; } catch(e){}
CONFIG.showCards = false; CONFIG.showHourly = false; CONFIG.showMoon = false; CONFIG.rainOnGlass = false;

function done(obj){ try { BR && BR.done(JSON.stringify(obj)); } catch(e){} }
function fail(why){ done({ ok: false, why: String(why || "unknown") }); }

/* My location: the app passes the coordinates; the town name comes from the
   same lookup the app uses. Only the label and country change - the place
   itself (and so the forecast) is already set from ?goto=. */
let nameDone = !HERE;
if(HERE){
  fetch("https://api.bigdatacloud.net/data/reverse-geocode-client?localityLanguage=en&latitude=" + PLACE.lat + "&longitude=" + PLACE.lng)
    .then(r => r.ok ? r.json() : Promise.reject(0))
    .then(j => {
      const town = String(j.city || j.locality || j.principalSubdivision || "")
        .replace(/^Township of (.+)$/i, "$1 Township").replace(/^(City|Town|Village|Borough) of /i, "");
      if(town){ PLACE.short = town; PLACE.name = town; }
      const cc = j.countryCode ? String(j.countryCode).toUpperCase() : null;
      if(cc && cc !== PLACE.cc){ PLACE.cc = cc; try { loadAlerts(); } catch(e){} }
    })
    .catch(() => {})
    .then(() => { nameDone = true; });
}

const busy = s => /loading|waiting|^none$/.test(String(s || ""));
function ready(){
  if(!WX) return false;
  if(!nameDone) return false;
  /* build 64: large text draws no scene and no alert chip, so it needn't wait for them */
  if(BIG) return true;
  if(busy(TERRAIN_STATE) || busy(BIOME_STATE) || busy(SETTLE_STATE)) return false;
  if(typeof ALERT_STATE !== "undefined" && ALERT_STATE === "loading") return false;
  return true;
}
const iv = setInterval(() => {
  const age = Date.now() - T0;
  if(ready() || age > MAX_WAIT){
    clearInterval(iv);
    if(!WX){ fail(WX_STATE === "offline" ? "offline" : "no forecast"); return; }
    paintSoon();
  }
}, 250);

function paintSoon(){
  /* a few frames so the scene settles (clouds placed, town built, sun lit) */
  let n = 0;
  const step = () => {
    try { SCENE_AT = -1e9; frame(performance.now()/1000); } catch(e){}
    if(++n < 4) setTimeout(step, 120);
    else (document.fonts && document.fonts.ready ? document.fonts.ready : Promise.resolve())
      /* build 64: canvas text doesn't make the browser fetch a font, so the
         large layout's fonts are asked for by name first (2 s at most) */
      .then(() => BIG && document.fonts && document.fonts.load
        ? Promise.race([Promise.all(BIG_FONTS().map(f => document.fonts.load(f).catch(() => null))), new Promise(r => setTimeout(r, 2000))])
        : null)
      .then(compose).catch(e => fail(e && e.message));
  };
  step();
}

/* ---- text helpers ---------------------------------------------------------- */
const FT = "Figtree, 'Segoe UI', system-ui, sans-serif";
const pad2 = n => String(n).padStart(2, "0");
function nameOf(p){
  return String((p && (p.short || p.name)) || "").split(",")[0]
    .replace(/^Township of (.+)$/i, "$1 Township").replace(/^(City|Town|Village|Borough) of /i, "");
}
function hm(min){
  /* "7:38a" / "16:51" - the widget's short clock */
  if(min == null) return "–";
  min = ((Math.round(min) % 1440) + 1440) % 1440;
  const h = Math.floor(min/60), m = min % 60;
  if(CONFIG.clock24) return pad2(h) + ":" + pad2(m);
  return (h % 12 || 12) + ":" + pad2(m) + (h < 12 ? "a" : "p");
}
function hourLabel(h){ return CONFIG.clock24 ? pad2(h) : (h % 12 || 12) + (h < 12 ? "a" : "p"); }
const COMP = ["N","NNE","NE","ENE","E","ESE","SE","SSE","S","SSW","SW","WSW","W","WNW","NW","NNW"];
function windLine(withGust){
  if(WX.wind == null || WX.wind < 1) return { txt: "Calm", dir: null };
  const dir = WX.dir != null ? COMP[Math.round(norm360(WX.dir)/22.5) % 16] + " " : "";
  let t = dir + WX.wind + " " + spdUnit();
  if(withGust && isGusty(WX.wind, WX.gust)) t += " · gusts " + WX.gust;
  return { txt: t, dir: WX.dir };
}
function nowMin(){ const p = zonedParts(new Date(), PLACE.tz); return p.hour*60 + p.minute; }
function tomorrow(body){
  try { return localEvents(PLACE, new Date(Date.now() + 86400e3), body); } catch(e){ return null; }
}
/* lower-left: the sun. By day today's sunrise to sunset; for an hour after
   sunset, when it set; otherwise the next sunrise. */
const SET_GRACE_MIN = 60;
function sunText(){
  const ev = SUNEV || {}, m = nowMin();
  if(ev.alwaysUp) return "Midnight sun";
  if(ev.alwaysDown) return "Polar night";
  if(ev.rise != null && ev.set != null && m >= ev.rise && m < ev.set) return hm(ev.rise) + " – " + hm(ev.set);
  if(ev.set != null && m >= ev.set && m < ev.set + SET_GRACE_MIN) return "Set " + hm(ev.set);
  if(ev.rise != null && m < ev.rise) return "Rises " + hm(ev.rise);
  const t = tomorrow("sun");
  return t && t.rise != null ? "Rises " + hm(t.rise) : (ev.set != null ? "Set " + hm(ev.set) : "");
}
/* lower-right: the moon. By day its phase; at night when it next rises or sets. */
function moonText(wide){
  const ph = SCENE && SCENE.phase;
  const name = ph ? sentence(ph.name) + (wide ? " · " + Math.round(ph.illum*100) + "%" : "") : "";
  const ev = SUNEV || {}, m = nowMin();
  const day = ev.alwaysUp || (ev.rise != null && ev.set != null && m >= ev.rise && m < ev.set);
  if(day || !ph) return name;
  let up = false; try { up = moonSky(PLACE, new Date()).alt > 0; } catch(e){}
  const mv = MOONEV || {}, nx = tomorrow("moon") || {};
  if(up){
    if(mv.set != null && mv.set > m) return "Sets " + hm(mv.set);
    if(nx.set != null) return "Sets " + hm(nx.set);
  } else {
    if(mv.rise != null && mv.rise > m) return "Rises " + hm(mv.rise);
    if(nx.rise != null) return "Rises " + hm(nx.rise);
  }
  return name;
}
function isNightAt(min){
  const ev = SUNEV;
  if(!ev) return false;
  if(ev.alwaysUp) return false;
  if(ev.alwaysDown) return true;
  const r = ev.rise != null ? ev.rise : 360, st = ev.set != null ? ev.set : 1140;
  return min < r || min > st;
}
function nextHours(n){
  const hs = WX.hours || [];
  const p = zonedParts(new Date(), PLACE.tz);
  const key = p.year + "-" + pad2(p.month) + "-" + pad2(p.day) + "T" + pad2(p.hour);
  let i0 = hs.findIndex(h => String(h.time).slice(0, 13) === key);
  if(i0 < 0) i0 = 0;
  return hs.slice(i0 + 1, i0 + 1 + n).map(h => {
    const hr = +String(h.time).slice(11, 13);
    return { lab: hourLabel(hr), code: h.code, temp: h.temp, night: isNightAt(hr*60 + 30),
             pop: h.pop != null && h.pop >= 20 ? Math.round(h.pop/10)*10 + "%" : "" };
  });
}
/* the next days from today, in the same shape as nextHours: label, icon,
   the high where the hour's temperature goes and the low under it */
function nextDays(n){
  const p = zonedParts(new Date(), PLACE.tz);
  const today = p.year + "-" + pad2(p.month) + "-" + pad2(p.day);
  const NAMES = ["Sun","Mon","Tue","Wed","Thu","Fri","Sat"];
  return (WX.days || []).filter(d => String(d.date) >= today).slice(0, n).map(d => {
    const dn = NAMES[new Date(String(d.date).slice(0, 10) + "T12:00:00Z").getUTCDay()];
    /* build 64: rain = the day's chance, worded as on the app's day cards (10% and up); large text only */
    return { lab: d.date === today ? "Today" : dn, code: d.code, temp: d.hi, lo: d.lo, night: false, pop: "",
             rain: d.pop != null && d.pop >= 10 ? Math.round(d.pop) + "%" : "" };
  });
}
function topAlert(){
  const a = (ALERTS || [])[0];
  if(!a) return null;
  const ev = String(a.event || "");
  const col = /warning$|emergency$/i.test(ev) ? "rgba(214,60,45,.94)" : /watch$/i.test(ev) ? "rgba(214,140,40,.94)" : "rgba(120,130,150,.9)";
  return { txt: "⚠ " + ev, col, more: ALERTS.length - 1 };
}

/* ---- compose --------------------------------------------------------------- */
function compose(){
  const Wd = window.innerWidth, Hd = window.innerHeight;     // dp
  const cv = document.createElement("canvas");
  cv.width = Math.round(Wd*D); cv.height = Math.round(Hd*D);
  const c = cv.getContext("2d");
  /* build 64: large text has a plain dark card instead of the scene, for full
     contrast; same colour and 22 dp corners as the widget's own background */
  if(BIG){
    c.fillStyle = "#1b2230"; c.beginPath();
    c.roundRect ? c.roundRect(0, 0, cv.width, cv.height, 22*D) : c.rect(0, 0, cv.width, cv.height); c.fill();
  } else c.drawImage(canvas, 0, 0, cv.width, cv.height);
  /* app build 30: shade the sky behind the top text and the ground behind the
     hours, so white text reads on a pale overcast sky too */
  if(!BIG){
    const W2 = cv.width, H2 = cv.height;
    let g = c.createLinearGradient(0, 0, 0, H2*0.62);
    g.addColorStop(0, "rgba(8,12,22,.55)"); g.addColorStop(0.55, "rgba(8,12,22,.28)"); g.addColorStop(1, "rgba(8,12,22,0)");
    c.fillStyle = g; c.fillRect(0, 0, W2, H2*0.62);
    g = c.createLinearGradient(0, H2*0.48, 0, H2);
    g.addColorStop(0, "rgba(8,12,22,0)"); g.addColorStop(0.4, "rgba(8,12,22,.45)"); g.addColorStop(1, "rgba(8,12,22,.7)");
    c.fillStyle = g; c.fillRect(0, H2*0.48, W2, H2*0.52);
  }
  c.scale(D, D);
  const night = SCENE && SCENE.dayness < 0.35;
  const cond = SCENE && SCENE.cls ? SCENE.cls.label : "";
  const d0 = WX.days && WX.days[0];
  const P = 14, place = nameOf(PLACE);
  let pill = null;

  const txt = (s, x, y, size, wt, align, alpha) => {
    c.save();
    c.font = (wt || 400) + " " + size + "px " + FT;
    c.textAlign = align || "left"; c.textBaseline = "alphabetic";
    c.fillStyle = "rgba(255,255,255," + (alpha == null ? 1 : alpha) + ")";
    c.shadowColor = "rgba(0,0,0,.75)"; c.shadowBlur = 6; c.shadowOffsetY = 1;
    c.fillText(s, x, y);
    c.restore();
    c.font = (wt || 400) + " " + size + "px " + FT;
    return c.measureText(s).width;
  };
  const fit = (s, size, wt, maxW) => {
    c.font = (wt || 400) + " " + size + "px " + FT;
    if(c.measureText(s).width <= maxW) return s;
    while(s.length > 1 && c.measureText(s + "…").width > maxW) s = s.slice(0, -1);
    return s + "…";
  };
  const glyph = (code, cx, cy, s, nt) => {
    /* clear and mainly clear: the widget's own sun, or a crescent moon the same
       size at night (the app's glyphs are much smaller at this scale) */
    if(code === 0 || code === 1){ if(nt) moonMark(cx, cy, s/5); else sunMark(cx, cy, s/5); return; }
    c.save(); c.shadowColor = "rgba(0,0,0,.35)"; c.shadowBlur = 3;
    try { paintGlyph(c, code, cx, cy, s, nt); } catch(e){}
    c.restore();
  };
  /* "Updated: 12:09p" and a refresh arrow; the app puts its tap target over it */
  /* a circular arrow: open at the top right, arrowhead pointing on round
     (build 30's hooked line read as a "G"); k scales it (build 51: big, top right) */
  const refreshMark = (cx, cy, k) => {
    k = k || 1;
    const r = 4*k, a0 = -Math.PI*0.42, a1 = a0 + Math.PI*1.62, A = 2.3*k, F = 2.4*k, Bk = 1.1*k;
    c.save(); c.strokeStyle = c.fillStyle = "rgba(255,255,255,.92)"; c.lineWidth = 1.4*Math.sqrt(k); c.lineCap = "round";
    c.shadowColor = "rgba(0,0,0,.75)"; c.shadowBlur = 5;
    c.beginPath(); c.arc(cx, cy, r, a0, a1); c.stroke();
    const ex = cx + r*Math.cos(a1), ey = cy + r*Math.sin(a1), tx = -Math.sin(a1), ty = Math.cos(a1), nx = Math.cos(a1), ny = Math.sin(a1);
    c.beginPath(); c.moveTo(ex + tx*F, ey + ty*F);
    c.lineTo(ex - tx*Bk + nx*A, ey - ty*Bk + ny*A); c.lineTo(ex - tx*Bk - nx*A, ey - ty*Bk - ny*A);
    c.closePath(); c.fill();
    c.restore();
    /* the tap target sits on the arrow (56 x 40 dp, as in the layout file) */
    pill = { x: cx - 28, y: cy - 20, w: 56, h: 40 };
  };
  /* "Updated: 12:09p", with the refresh arrow after it unless noArrow */
  const updatedLine = (x, yBase, size, noArrow) => {
    const t = (() => { const p = zonedParts(new Date(), PLACE.tz); return hm(p.hour*60 + p.minute); })();
    const uw = txt("Updated: " + t, x, yBase, size, 400, "left", .85);
    if(!noArrow) refreshMark(x + uw + 10, yBase - 3.5, 1);
  };
  /* the footer's sun: a disc with short rays, as big as the moon on the right
     (the app's own weather glyph read as a flower at this size). Widget only. */
  const sunMark = (cx, cy, k) => {
    k = k || 1;
    c.save(); c.shadowColor = "rgba(0,0,0,.6)"; c.shadowBlur = 4;
    c.fillStyle = "#ffd36a"; c.strokeStyle = "#ffd36a"; c.lineWidth = 1.3*Math.sqrt(k); c.lineCap = "round";
    c.beginPath(); c.arc(cx, cy, 3.6*k, 0, Math.PI*2); c.fill();
    c.beginPath();
    for(let i = 0; i < 8; i++){
      const a = i*Math.PI/4, ca = Math.cos(a), sa = Math.sin(a);
      c.moveTo(cx + ca*5*k, cy + sa*5*k); c.lineTo(cx + ca*6.6*k, cy + sa*6.6*k);
    }
    c.stroke(); c.restore();
  };
  const moonMark = (cx, cy, k) => {
    k = k || 1;
    const R = 5.4*k, pad = 4, n = Math.ceil((R + pad)*2*D);
    const m = document.createElement("canvas"); m.width = m.height = n;
    const g = m.getContext("2d"); g.scale(D, D);
    const o = R + pad;
    g.fillStyle = "#ece6d2"; g.beginPath(); g.arc(o, o, R, 0, Math.PI*2); g.fill();
    g.globalCompositeOperation = "destination-out";
    g.beginPath(); g.arc(o + R*0.55, o - R*0.38, R*0.86, 0, Math.PI*2); g.fill();
    c.save(); c.shadowColor = "rgba(0,0,0,.6)"; c.shadowBlur = 4;
    c.drawImage(m, cx - o, cy - o, 2*o, 2*o); c.restore();
  };
  const pin = (cx, cy) => {
    c.save(); c.fillStyle = "#fff"; c.shadowColor = "rgba(0,0,0,.75)"; c.shadowBlur = 5;
    c.beginPath(); c.arc(cx, cy - 1.2, 3.8, Math.PI*0.8, Math.PI*2.2); c.lineTo(cx, cy + 5); c.closePath(); c.fill();
    c.shadowBlur = 0; c.globalCompositeOperation = "destination-out";
    c.beginPath(); c.arc(cx, cy - 1.3, 1.4, 0, Math.PI*2); c.fill();
    c.restore();
  };
  const windArrow = (dir, x, y) => {
    if(dir == null) return 0;
    c.save(); c.translate(x + 5, y - 4); c.rotate((dir + 180)*Math.PI/180);
    c.strokeStyle = "#fff"; c.lineWidth = 1.5; c.lineCap = "round"; c.lineJoin = "round";
    c.shadowColor = "rgba(0,0,0,.5)"; c.shadowBlur = 3;
    c.beginPath(); c.moveTo(0, 4.5); c.lineTo(0, -4.5); c.moveTo(-3, -1.5); c.lineTo(0, -4.5); c.lineTo(3, -1.5); c.stroke();
    c.restore();
    return 13;
  };
  const rightWind = (y, gust) => {
    const w = windLine(gust);
    c.font = "400 11.5px " + FT;
    const tw = c.measureText(w.txt).width;
    txt(w.txt, Wd - P, y, 11.5, 400, "right", .93);
    windArrow(w.dir, Wd - P - tw - 14, y);
  };
  const hiLo = d0 ? "H " + d0.hi + "° · L " + d0.lo + "°" : "";

  /* ---- build 64: large text ------------------------------------------------
     For reading glasses: place, the temperature at about twice the usual size
     with its icon, the condition, "High / Low" spelled out, the wind and three
     days, plain white on the dark card. No sun and moon, "Updated" or refresh
     button. Nothing shrinks below these sizes: when the card is too small the
     days go first, then the wind, then the clock. Returns whether Android's
     large clock (wClockBig) has room; NjordWidget hides it when not. */
  function big(){
    const F = { place: 19, temp: 60, cond: 21, hilo: 21, wind: 19, lab: 18, dt: 24 };
    const SOFT = "rgba(255,255,255,.8)", BLUE = "#9fd0ff";
    const wOf = (s, size, wt) => { c.font = wt + " " + size + "px " + FT; return c.measureText(s).width; };
    const put = (s, x, y, size, wt, align, col) => {
      c.font = wt + " " + size + "px " + FT; c.textAlign = align || "left"; c.textBaseline = "alphabetic";
      c.fillStyle = col || "#fff"; c.fillText(s, x, y);
    };
    /* the icon: the clear-sky sun and moon are drawn bigger for their size
       than the other glyphs, so they get a smaller one; both reach about 23 dp
       either side of the centre */
    const GS = WX.code === 0 || WX.code === 1 ? 17 : 22, gx = P + 23;
    /* a "102°" on the smallest card: the icon goes first, and only then does
       the temperature give a little (never under 44 px, still twice the usual) */
    const ts = WX.temp + "°", tw0 = wOf(ts, F.temp, 400);
    const icon = P + 54 + tw0 <= Wd - P, tx = icon ? P + 54 : P;
    const TS = tx + tw0 <= Wd - P ? F.temp : Math.max(44, F.temp*(Wd - P - tx)/tw0);
    const tR = tx + wOf(ts, TS, 400);
    /* icon and temperature, on the temperature's baseline */
    const tempAt = yT => { if(icon) glyph(WX.code, gx, yT - 21, GS, night); put(ts, tx, yT, TS, 400); };
    const hi = d0 ? "High " + d0.hi + "°" : "", lo = d0 ? "Low " + d0.lo + "°" : "";
    const hlW = d0 ? Math.max(wOf(hi, F.hilo, 600), wOf(lo, F.hilo, 600)) : 0;
    /* "Wind S 10 mph, gusts 14": the app's units, and gusts only when isGusty
       says they're well above the wind */
    const windTxt = gust => {
      if(WX.wind == null) return "";
      if(WX.wind < 1) return "Wind calm";
      const dir = WX.dir != null ? COMP[Math.round(norm360(WX.dir)/22.5) % 16] + " " : "";
      return "Wind " + dir + WX.wind + " " + spdUnit() + (gust && isGusty(WX.wind, WX.gust) ? ", gusts " + WX.gust : "");
    };
    const windFit = maxW => {
      let t = windTxt(true);
      if(t && wOf(t, F.wind, 500) > maxW) t = windTxt(false);
      return t && wOf(t, F.wind, 500) <= maxW ? t : "";
    };
    /* the days: label (and the chance, light blue) over high and low, each
       column centred in an equal slot; null when they don't fit */
    const dayCols = n => {
      const ds = nextDays(n);
      if(ds.length < 2) return null;
      const slot = (Wd - 2*P)/ds.length;
      for(const d of ds){
        const top = wOf(d.lab, F.lab, 500) + (d.rain ? 7 + wOf(d.rain, F.lab, 600) : 0);
        const bot = wOf(d.temp + "°", F.dt, 700) + 8 + wOf(d.lo + "°", F.dt, 700);
        if(Math.max(top, bot) > slot - 8) return null;
      }
      return ds;
    };
    const drawCols = (ds, yL, yD) => ds.forEach((d, i) => {
      const cx = P + (Wd - 2*P)*(i + 0.5)/ds.length;
      const lw = wOf(d.lab, F.lab, 500), rw = d.rain ? 7 + wOf(d.rain, F.lab, 600) : 0, x0 = cx - (lw + rw)/2;
      put(d.lab, x0, yL, F.lab, 500);
      if(d.rain) put(d.rain, x0 + lw + 7, yL, F.lab, 600, "left", BLUE);
      const hs = d.temp + "°", ls = d.lo + "°", hw = wOf(hs, F.dt, 700), x1 = cx - (hw + 8 + wOf(ls, F.dt, 700))/2;
      put(hs, x1, yD, F.dt, 700);
      put(ls, x1 + hw + 8, yD, F.dt, 700, "left", SOFT);
    });

    /* build 64: one row - icon + temperature, then a stack beside them: place,
       High / Low, condition, wind, as many as there's height for (wind last).
       Too narrow for the stack: the 2x1 layout instead. */
    const mx = tR + 16, mw = Wd - P - mx;
    if(L === "s41" && mw >= 80){
      const hl = hi + "   " + lo, lines = [[place, F.place, 600]];
      if(d0){ if(wOf(hl, F.hilo, 600) <= mw) lines.push([hl, F.hilo, 600]); else lines.push([hi, F.hilo, 600], [lo, F.hilo, 600]); }
      lines.push([cond, F.cond, 500]);
      const wt = windFit(mw);
      if(wt) lines.push([wt, F.wind, 500]);
      const n = Math.max(1, Math.min(lines.length, Math.floor((Hd - 31)/26) + 1));
      const cy = Hd/2, y0 = cy + 7 - 13*(n - 1);
      tempAt(cy + 21);
      lines.slice(0, n).forEach(([s, size, wt], i) => put(fit(s, size, wt, mw), mx, y0 + 26*i, size, wt));
      return false;
    }
    if(L === "s21" || L === "s41"){
      /* 2x1: place over icon + temperature, then the condition if there's height;
         High / Low beside the temperature only if the card is wide enough */
      const side = d0 && tR + 14 + hlW <= Wd - P;
      const tall = (pl, cd) => (pl ? 64 : 43) + (cd ? 27 : 0) + 5;
      const r = [[true, true], [true, false], [false, false]].find(([pl, cd]) => tall(pl, cd) <= Hd - 12) || [false, false];
      const top = Math.max(4, (Hd - tall(r[0], r[1]))/2);
      const yT = r[0] ? top + 64 : top + 43;
      if(r[0]) put(fit(place, F.place, 600, Wd - 2*P), P, top + 14, F.place, 600);
      tempAt(yT);
      if(side){ put(hi, Wd - P, yT - 23, F.hilo, 600, "right"); put(lo, Wd - P, yT + 3, F.hilo, 600, "right"); }
      if(r[1]) put(fit(cond, F.cond, 500, Wd - 2*P), P, yT + 27, F.cond, 500);
      return false;
    }
    /* 2-row sizes (build 64): Aaran's mockup, Dec 1 - its sizes and places,
       drawn at full size when the widget is big enough (about 3 rows tall)
       and scaled down as one piece when it isn't, so nothing moves around:
         left   place; icon + temperature; condition; wind
         top    the clock, centred (Android's wClockBig; its size is sent back)
         right  High / Low
         bottom a thin line, then 4 days (or hours): label, "53° / 28°", and
                the chance of rain/snow under it */
    /* build 64, Dec 1 second pass ("still busy and squished"): the temperature is
       the only loud thing - the clock, wind, labels, lows and chances are
       smaller and softer, the chance is just "60%", and the lines get air */
    /* build 64, Dec 1: Aaran's tuned sizes and fonts (from the widget tuner) -
       place at the top left; a row of icon + temperature | the clock (level
       with it) | High / Low; the condition left and the wind right; a faint
       line and 4 days (or hours) as "41° / 30°", the chance under it. The
       rows stack from the sizes, the same way the tuner draws them. */
    const M = BIG_M;
    const ff = n => "'" + M[n].font + "', " + FT;
    const wOn = (s, n, wt) => { c.font = wt + " " + M[n].size + "px " + ff(n); return c.measureText(s).width; };
    const putN = (s, x, y, n, wt, align, col) => {
      c.font = wt + " " + M[n].size + "px " + ff(n); c.textAlign = align || "left"; c.textBaseline = "alphabetic";
      c.fillStyle = col || "#fff"; c.fillText(s, x, y);
    };
    const MUTE = "#8f9bb0", pd = 20;
    const ROW = DAYS ? (() => { let d = nextDays(5); if(d.length && d[0].lab === "Today") d = d.slice(1); return d.slice(0, 4); })()
                     : nextHours(4);
    /* Dec 2 (Aaran): a small drop or snowflake before the chance, by the day's (hour's) weather code */
    const snowy = code => (code >= 71 && code <= 77) || code === 85 || code === 86;
    const cells = ROW.map(d => ({ lab: d.lab, hi: d.temp + "°", snow: snowy(d.code),
      lo: DAYS && d.lo != null ? " / " + d.lo + "°" : "", rain: DAYS ? (d.rain || "") : (d.pop || "") }));
    const anyRain = cells.some(x => x.rain);
    const tsV = WX.temp + "°", tempW = wOn(tsV, "temp", 500);
    /* Dec 2 (Aaran): no word "Wind" - a soft wind mark goes in front instead */
    const noW = t => t.replace(/^Wind calm$/, "Calm").replace(/^Wind /, "");
    /* gusts as a range, "SSW 10–17 mph" (Aaran, Dec 2: shorter than ", gusts 17") */
    const windV = WX.wind != null && WX.wind >= 1 && isGusty(WX.wind, WX.gust)
      ? noW(windTxt(false)).replace(/^(.*?)(\d+) (\S+)$/, (m, a, v, u) => a + v + "–" + WX.gust + " " + u)
      : noW(windTxt(true)), windV0 = noW(windTxt(false));
    const hiV = d0 ? "High " + d0.hi + "°" : "", loV = d0 ? "Low " + d0.lo + "°" : "";
    const rightV = d0 ? Math.max(wOn(hiV, "hilo", 400), wOn(loV, "hilo", 400)) : 0;
    /* Dec 2: the icon a little bigger, to sit with the temperature */
    const leftV = 44 + tempW;
    /* the clock's width (Android draws it in Roboto) */
    c.font = "400 " + M.clock.size + "px Roboto, sans-serif";
    const clockV = Math.max(c.measureText("12:59").width, c.measureText("00:00").width) + 4;
    const colV = Math.max(0, ...cells.map(x => Math.max(wOn(x.lab, "lab", 400), wOn(x.hi, "dt", 600) + wOn(x.lo, "dt", 400), wOn(x.rain, "rain", 500)))) + 18;
    const S = n => M[n].size;
    const rowT = Math.max(S("temp"), S("clock"), S("hilo")*2.2);
    const yP = 12 + S("place"), mid = yP + 10 + rowT/2, yT = mid + S("temp")*0.36;
    const yC = Math.max(yT, mid + S("hilo")*1.2) + 10 + Math.max(S("cond"), S("wind"));
    const y0 = yC + 14; let yL = y0 + 8 + S("lab"), yD = yL + 6 + S("dt"), yR = yD + 4 + S("rain");
    const H0 = (anyRain ? yR : yD) + 12;
    const topV = 2*pd + 2*Math.max(leftV, rightV) + (CLOCK ? clockV + 32 : 24);
    const W0 = Math.max(topV, 2*pd + colV*Math.max(1, cells.length));
    const k = Math.min(1, Wd/W0, Hd/H0), VW = Wd/k;
    /* build 64, Dec 2 (Aaran): the days move down into the spare height, a bit
       above the centre of the space under the line, not packed under it */
    const sh = Math.max(0, Math.max(0, Hd/k - H0)*0.4 - 5); yL += sh; yD += sh; yR += sh;
    c.save(); c.scale(k, k);
    /* build 64, Dec 2: refresh at the top right, on the place line (Aaran:
       "add a refresh button ... so it has a nice layout still") - the place
       stops short of it */
    putN(fit(place, S("place"), 500, VW - 2*pd - 44), pd, yP, "place", 500, "left", "#dfe6f0");
    /* Dec 2 (Aaran): overcast is the Njord Sky widget's cloud (ic_sky_cloud.xml,
       a 34-unit box; the cloud spans x 10-29.5, y 9-31) */
    if(WX.code === 3){
      const q = S("temp")*0.66/19.5;
      c.save(); c.translate(pd + 17 - 19.75*q, mid - 20*q); c.scale(q, q);
      c.fillStyle = "#8FA0BC"; c.fill(new Path2D("M12,15a6,6 0,0 1,11.4 -2.2a5,5 0,0 1,5.6 4.9a4.3,4.3 0,0 1,-0.6 8.6h-15.8a5.6,5.6 0,0 1,-0.6 -11.3z"));
      c.fillStyle = "#D5DEEC"; c.fill(new Path2D("M10.5,19.5a6.5,6.5 0,0 1,12.4 -2.6a5.2,5.2 0,0 1,6.4 5a4.6,4.6 0,0 1,-1.6 8.9h-16.4a5.7,5.7 0,0 1,-0.8 -11.3z"));
      c.restore();
    } else glyph(WX.code, pd + 17, mid, Math.max(10, S("temp")*0.42), night);
    putN(tsV, pd + 44, yT, "temp", 500);
    if(d0){ putN(hiV, VW - pd, mid - S("hilo")*0.2, "hilo", 400, "right"); putN(loV, VW - pd, mid + S("hilo"), "hilo", 400, "right", "#b9c3d2"); }
    let wv = windV, condRoom = VW - 2*pd;
    const IW = S("wind")*1.15 + 6;   /* the wind mark and its gap */
    if(wv && wOn(cond, "cond", 400) + 16 + IW + wOn(wv, "wind", 400) > condRoom) wv = windV0;
    const wvW = wv ? IW + wOn(wv, "wind", 400) : 0;
    putN(fit(cond, S("cond"), 400, condRoom - (wv ? wvW + 16 : 0)), pd, yC, "cond", 400);
    if(wv){
      putN(wv, VW - pd, yC, "wind", 400, "right", MUTE);
      /* three breezy lines in the wind text's grey, about as tall as its
         capitals: the top one curls up, the middle runs straight, the bottom curls down */
      const u = S("wind"), x0 = VW - pd - wvW, cy = yC - u*0.36, w = u*1.1, h = u*0.3, r = h*0.55;
      c.save(); c.strokeStyle = MUTE; c.lineWidth = Math.max(1.3, u*0.085); c.lineCap = "round";
      c.beginPath(); c.moveTo(x0 + w*0.1, cy - h); c.lineTo(x0 + w*0.62, cy - h); c.arc(x0 + w*0.62, cy - h - r, r, Math.PI/2, -Math.PI*0.85, true); c.stroke();
      c.beginPath(); c.moveTo(x0, cy); c.lineTo(x0 + w*0.92, cy); c.stroke();
      c.beginPath(); c.moveTo(x0 + w*0.1, cy + h); c.lineTo(x0 + w*0.72, cy + h); c.arc(x0 + w*0.72, cy + h + r, r, -Math.PI/2, Math.PI*0.85, false); c.stroke();
      c.restore();
    }
    if(cells.length){
      c.save(); c.strokeStyle = "rgba(255,255,255,.12)"; c.lineWidth = 1;
      c.beginPath(); c.moveTo(pd, y0); c.lineTo(VW - pd, y0); c.stroke(); c.restore();
      cells.forEach((x, n) => {
        const cx = pd + (VW - 2*pd)*(n + 0.5)/cells.length;
        putN(x.lab, cx, yL, "lab", 400, "center", MUTE);
        const hw = wOn(x.hi, "dt", 600), lw = wOn(x.lo, "dt", 400), x0 = cx - (hw + lw)/2;
        putN(x.hi, x0, yD, "dt", 600);
        if(x.lo) putN(x.lo, x0 + hw, yD, "dt", 400);
        if(x.rain){
          /* the mark and the chance centred together; the mark is about the digits' height */
          const r = S("rain")*0.36, gap = 4, tw = wOn(x.rain, "rain", 500), xs = cx - (2*r + gap + tw)/2, my = yR - S("rain")*0.36;
          c.save(); c.fillStyle = c.strokeStyle = BLUE;
          if(x.snow){
            c.lineWidth = Math.max(1.2, r*0.28); c.lineCap = "round";
            for(let i = 0; i < 3; i++){ const a = i*Math.PI/3 + Math.PI/2, dx = Math.cos(a)*r, dy = Math.sin(a)*r;
              c.beginPath(); c.moveTo(xs + r - dx, my - dy); c.lineTo(xs + r + dx, my + dy); c.stroke(); }
          } else {
            /* a raindrop: point up, round bottom */
            const bx = xs + r, by = my + r*0.35, br = r*0.72;
            c.beginPath(); c.moveTo(bx, my - r*1.05);
            c.bezierCurveTo(bx + br*0.35, by - br*1.1, bx + br, by - br*0.4, bx + br, by);
            c.arc(bx, by, br, 0, Math.PI);
            c.bezierCurveTo(bx - br, by - br*0.4, bx - br*0.35, by - br*1.1, bx, my - r*1.05);
            c.fill();
          }
          c.restore();
          putN(x.rain, xs + 2*r + gap, yR, "rain", 500, "left", BLUE);
        }
      });
    }
    c.restore();
    /* drawn unscaled so the tap target (in widget dp) lands on it; centred on
       the place name's capitals, its right edge on the text margin */
    refreshMark(Wd - pd*k - 8, (yP - S("place")*0.36)*k, 1.6);
    /* the clock (Android's, it ticks): sized like the rest, its digits on the
       temperature's baseline */
    const clockOK = CLOCK && pd + leftV + 12 <= VW/2 - clockV/2 && VW/2 + clockV/2 + 12 <= VW - pd - rightV;
    BIG_CLOCK_DP = Math.round(S("clock")*k*10)/10;
    /* Dec 2 (Aaran): the clock's digits sit on the temperature's baseline.
       With no font padding the view's top is Roboto's ascent, about 0.93 of
       the size above its baseline */
    BIG_CLOCK_TOP = Math.round((yT - 0.93*S("clock"))*k*10)/10;
    return clockOK;
  }

  let bigClock = false, BIG_CLOCK_DP = 40, BIG_CLOCK_TOP = 14;
  if(BIG) bigClock = big();
  else if(L === "s21"){
    glyph(WX.code, P + 16, Hd*0.42, 13, night);
    const tx = P + 38;
    txt(WX.temp + "°", tx, Hd*0.42 + 13, 34, 300);
    txt(fit(place, 12, 600, Wd - tx - 8), tx + 2, Hd*0.42 + 30, 12, 600);
  } else if(L === "s41"){
    const cy = Hd*0.42;
    glyph(WX.code, P + 18, cy, 14, night);
    const tw = txt(WX.temp + "°", P + 42, cy + 13, 36, 300);
    const mx = P + 42 + tw + 10;
    c.font = "600 15.5px " + FT;
    const rw = Math.max(c.measureText(hiLo).width, 90);
    const maxMid = Wd - P - rw - mx - 8;
    /* right: high · low and the wind, centred top to bottom; an alert's chip goes
       under the wind and the three are centred together (build 35) */
    const al = topAlert();
    let chipW = 0, label = "";
    if(al){
      c.font = "700 10.5px " + FT;
      label = fit(al.txt + (al.more > 0 ? "  +" + al.more : ""), 10.5, 700, Wd*0.42);
      chipW = c.measureText(label).width + 16;
    }
    const mid = maxMid;
    const mpx = HERE ? mx + 11 : mx;
    if(HERE) pin(mx + 4, cy - 13.5);
    txt(fit(place, 12, 600, Math.max(30, mid - (mpx - mx))), mpx, cy - 9, 12, 600);
    txt(fit(cond, 12, 400, mid), mx, cy + 5, 12, 400, "left", .92);
    if(mid > 100) updatedLine(mx, cy + 19, 10);
    const blockH = 16 + 5 + 12 + (al ? 6 + 16 : 0);
    /* centred; with an alert, low enough that the chip clears the "Updated" line */
    const top = al ? Math.max(Hd/2 - blockH/2, cy + 24 - 39) : Hd/2 - blockH/2;
    txt(hiLo, Wd - P, top + 13, 15.5, 600, "right");
    rightWind(top + 31, false);
    if(al){
      const ax = Wd - P - chipW, ay = top + 39;
      c.save(); c.fillStyle = al.col; c.beginPath();
      c.roundRect ? c.roundRect(ax, ay, chipW, 16, 8) : c.rect(ax, ay, chipW, 16); c.fill();
      c.fillStyle = "#fff"; c.font = "700 10.5px " + FT; c.textBaseline = "middle"; c.fillText(label, ax + 8, ay + 8.5); c.restore();
    }
  } else {
    const wide = Wd >= 360;   // 5x2 and a full-width 4x2 are about the same size on a phone
    /* top left: place, refresh, temperature, condition, alert */
    /* My location: a small pin before the name (the app's My location chip uses
       the same mark) instead of " · My location", which the clock cut off */
    const px = HERE ? P + 11 : P;
    if(HERE) pin(P + 4, 16.5);
    const nm = fit(place, 12, 600, (CLOCK ? Wd*0.6 - P : Wd*0.55 - 40) - (px - P));
    txt(nm, px, 21, 12, 600);
    /* build 51: the weather icon sits behind the temperature, which moves over to fit */
    glyph(WX.code, P + 15, 44, 13.5, night);
    /* a three-digit or below-zero temperature grows to the right, away from the
       icon; on a narrow widget it shrinks rather than run under Android's clock */
    { const ts = WX.temp + "°", room = (CLOCK ? Wd/2 - 42 : Wd*0.55) - (P + 33);
      c.font = "300 40px " + FT; const tw0 = c.measureText(ts).width;
      txt(ts, P + 33, 60, tw0 > room ? Math.max(30, 40*room/tw0) : 40, 300); }
    txt(fit(cond, 12, 400, Wd*0.5), P, 77, 12, 400, "left", .92);
    updatedLine(P, 93, 10.5, true);
    const al = topAlert();
    if(al){
      c.font = "700 10.5px " + FT;
      const label = fit(al.txt + (al.more > 0 ? "  +" + al.more : ""), 10.5, 700, Wd*0.45);
      const w = c.measureText(label).width + 16;
      c.save(); c.fillStyle = al.col; c.beginPath();
      /* top right, beside the refresh button (build 51) */
      const ax = Wd - P - w - 34; c.roundRect ? c.roundRect(ax, 6, w, 17, 8.5) : c.rect(ax, 6, w, 17); c.fill();
      c.fillStyle = "#fff"; c.textBaseline = "middle"; c.fillText(label, ax + 8, 15); c.restore();
    }
    /* top right: refresh (build 51: where the icon was, bigger), high / low, wind */
    refreshMark(Wd - P - 11, 20, 2.1);
    /* high over low, then the wind on the same line as "Updated" */
    if(d0){ txt("H " + d0.hi + "°", Wd - P, 60, 15.5, 600, "right"); txt("L " + d0.lo + "°", Wd - P, 78, 15.5, 600, "right"); }
    rightWind(93, true);
    /* footer: sun and moon in the lower corners */
    const fy = Hd - 9;
    sunMark(P + 6.5, fy - 4);
    txt(sunText(), P + 17, fy, 11, 400, "left", .95);
    const mt = moonText(wide);
    c.font = "400 11px " + FT;
    const mw = c.measureText(mt).width;
    txt(mt, Wd - P, fy, 11, 400, "right", .95);
    try {
      const ph = SCENE.phase, R = 6.5, spr = moonSprite(R, ph.elong, false);
      const flip = (!ph.waxing) !== (PLACE.lat < 0);
      c.save(); c.translate(Wd - P - mw - 6 - R, fy - 4);
      if(flip) c.scale(-1, 1);
      c.drawImage(spr, -R, -R, 2*R, 2*R); c.restore();
    } catch(e){}
    /* the next hours, evenly across, just above the footer */
    const cols = Math.max(4, Math.min(7, Math.floor((Wd - 2*P)/50) + 1));
    const hrs = DAYS ? nextDays(cols) : nextHours(cols), n = hrs.length;
    /* build 51: on a short widget the rows tighten so the chance of rain/snow
       clears the sun and moon line instead of running into it */
    const tight = fy - 92 < 100;
    const top = tight ? 96 : fy - 92, span = Wd - 2*P;
    const O = tight ? [13, 29, 54, 67] : [13, 31, 58, 73];
    /* build 64: each column centred in an equal slot. The end columns used
       to sit 12 px in from the edges, which squeezed the first and last gaps
       (Aaran, Dec 1: "the days/hours spacing is a little off"). */
    hrs.forEach((h, i) => {
      const gx = P + span*(i + 0.5)/n;
      txt(h.lab, gx, top + O[0], 14, 400, "center", .95);
      glyph(h.code, gx, top + O[1], 9.6, h.night);
      txt(h.temp + "°", gx, top + O[2], 16, 600, "center");
      if(h.lo != null) txt(h.lo + "°", gx, top + O[3], 13, 500, "center", .72);
      else if(h.pop) { c.save(); c.font = "500 12.5px " + FT; c.fillStyle = "#9fd0ff"; c.textAlign = "center";
                  c.shadowColor = "rgba(0,0,0,.5)"; c.shadowBlur = 3; c.fillText(h.pop, gx, top + O[3]); c.restore(); }
    });
  }
  let png = "";
  try { png = cv.toDataURL("image/png"); } catch(e){ fail("toDataURL: " + (e && e.message)); return; }
  done({
    ok: true, png, w: Wd, h: Hd, d: D, pill,
    /* build 64: large text - NjordWidget shows its large clock, if this picture left room for it */
    big: BIG, clock: BIG ? bigClock : true, clockDp: BIG ? BIG_CLOCK_DP : null, clockTop: BIG ? BIG_CLOCK_TOP : null,
    place: { name: PLACE.name, short: PLACE.short, lat: PLACE.lat, lng: PLACE.lng, tz: PLACE.tz, cc: PLACE.cc },
    desc: place + ", " + WX.temp + "°, " + cond + (hiLo ? ", " + hiLo.replace(/·/g, "") : "")
  });
}
})();
