const inr = v => '₹' + Number(v || 0).toLocaleString('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2});
const cls = v => Number(v) > 0 ? 'pos' : Number(v) < 0 ? 'neg' : '';
const bdg = a => {
  const x = (a || 'HOLD').toUpperCase();
  const c = (x==='BUY'||x==='POSITIVE'||x==='BULLISH') ? 'b-buy'
    : (x==='SELL'||x==='NEGATIVE'||x==='BEARISH'||x==='HIGH') ? 'b-sell'
    : (x==='MEDIUM') ? 'b-med' : 'b-hold';
  return `<span class="badge ${c}">${x}</span>`;
};

const STATE = { data:null, sym:'RELIANCE.NS', period:'6mo', tab:'positions', side:'BUY', lastPrice:0, chart:null, candleS:null, ema20S:null, ema50S:null, volS:null, slLine:null, tgtLine:null };

function showPage(name, btn) {
  document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
  document.getElementById('page-' + name).classList.add('active');
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  if (name === 'news' && window.loadNewsPage) window.loadNewsPage();
  if (name === 'terminal' && STATE.chart) setTimeout(() => STATE.chart.timeScale().fitContent(), 50);
}

function initChart() {
  const el = document.getElementById('chart');
  STATE.chart = LightweightCharts.createChart(el, {
    layout:{ background:{ color:'#0a0e1a' }, textColor:'#8c9bb8' },
    grid:{ vertLines:{ color:'#131b30' }, horzLines:{ color:'#131b30' } },
    timeScale:{ borderColor:'#1e2942' }, rightPriceScale:{ borderColor:'#1e2942' },
    crosshair:{ mode:0 },
  });
  STATE.candleS = STATE.chart.addCandlestickSeries({ upColor:'#22c55e', downColor:'#ef4444', borderVisible:false, wickUpColor:'#22c55e', wickDownColor:'#ef4444' });
  STATE.ema20S = STATE.chart.addLineSeries({ color:'#38bdf8', lineWidth:1.5, title:'EMA20' });
  STATE.ema50S = STATE.chart.addLineSeries({ color:'#f59e0b', lineWidth:1.5, title:'EMA50' });
  STATE.volS = STATE.chart.addHistogramSeries({ priceFormat:{ type:'volume' }, priceScaleId:'' });
  STATE.volS.priceScale().applyOptions({ scaleMargins:{ top:0.82, bottom:0 } });
  new ResizeObserver(() => STATE.chart.applyOptions({ width:el.clientWidth })).observe(el);
}

async function loadChart(sym = STATE.sym, period = STATE.period) {
  STATE.sym = sym; STATE.period = period;
  document.getElementById('chartSym').textContent = sym.replace('.NS','');
  const btSym = document.getElementById('btSym'); if (btSym) btSym.value = sym.replace('.NS','');
  const simSym = document.getElementById('simSym'); if (simSym) simSym.value = sym.replace('.NS','');
  const r = await fetch(`/api/chart/${encodeURIComponent(sym)}?period=${period}`);
  if (!r.ok) return;
  const d = await r.json();
  STATE.lastPrice = d.indicators.price;
  document.getElementById('chartMeta').innerHTML =
    `  <b>${inr(d.indicators.price)}</b> • RSI ${d.indicators.rsi} • Vol ${d.indicators.vol_ratio}x • ${bdg(d.setup.action)} (${d.setup.score}) • R:R 1:${d.setup.risk_reward}`;
  STATE.candleS.setData(d.candles);
  STATE.ema20S.setData(d.ema20);
  STATE.ema50S.setData(d.ema50);
  STATE.volS.setData(d.volume);
  if (STATE.slLine) STATE.candleS.removePriceLine(STATE.slLine);
  if (STATE.tgtLine) STATE.candleS.removePriceLine(STATE.tgtLine);
  STATE.slLine = STATE.candleS.createPriceLine({ price:d.setup.stop_loss, color:'#ef4444', lineWidth:1, lineStyle:2, title:'SL' });
  STATE.tgtLine = STATE.candleS.createPriceLine({ price:d.setup.target, color:'#22c55e', lineWidth:1, lineStyle:2, title:'TGT' });
  STATE.chart.timeScale().fitContent();
  renderWatchlist();
}

function setPeriod(p) { loadChart(STATE.sym, p); }
function setSide(s) {
  STATE.side = s;
  document.getElementById('btnBuy').className = s==='BUY' ? 'buy' : 'ghost';
  document.getElementById('btnSell').className = s==='SELL' ? 'sell' : 'ghost';
  const pb = document.getElementById('placeBtn');
  pb.className = s==='BUY' ? 'buy' : 'sell';
  pb.textContent = `Place Mock ${s}`;
}
function sizeForBudget(b) {
  if (STATE.lastPrice > 0) document.getElementById('ordQty').value = Math.max(1, Math.floor(b / STATE.lastPrice));
}
async function quickBuyRec(sym, qty) {
  await loadChart(sym);
  setSide('BUY');
  document.getElementById('ordQty').value = qty || 1;
  placeOrder();
}
async function placeOrder() {
  const qty = parseInt(document.getElementById('ordQty').value || '1', 10);
  const msg = document.getElementById('ordMsg');
  msg.textContent = 'Placing mock order…';
  const r = await fetch('/api/orders', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ symbol:STATE.sym, side:STATE.side, qty }) });
  const d = await r.json();
  msg.textContent = r.ok ? `OK: ${STATE.side} ${qty} ${STATE.sym.replace('.NS','')}` : `Error: ${d.detail}`;
  loadDash();
}
async function closeTrade(id) { await fetch(`/api/trades/${id}/close`, { method:'POST' }); loadDash(); }
async function addTicker() {
  const inp = document.getElementById('wlInput');
  const v = inp.value.trim(); if (!v) return;
  await fetch('/api/watchlist', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ symbol:v }) });
  inp.value = ''; loadDash();
}
async function delTicker(ev, sym) {
  ev.stopPropagation();
  await fetch(`/api/watchlist/${encodeURIComponent(sym)}`, { method:'DELETE' });
  loadDash();
}
function setTab(t, el) {
  STATE.tab = t;
  document.querySelectorAll('.tab').forEach(x => x.classList.remove('active'));
  el.classList.add('active');
  renderTab();
}
function renderRecommendations() {
  const recs = STATE.data?.recommendations || [];
  const el = document.getElementById('recGrid');
  if (!recs.length) {
    el.innerHTML = `<div class="chart-meta">No strong BUY/SELL recommendations yet—auto-scanner is watching the market.</div>`;
    return;
  }
  el.innerHTML = recs.map(r => `
    <div class="rec-item">
      <div class="rec-top">
        <b style="cursor:pointer" onclick="loadChart('${r.symbol}')">${r.symbol.replace('.NS','')}</b>
        <span>${bdg(r.action)} <b>${r.score}</b></span>
      </div>
      <div class="rec-levels">Entry ${inr(r.price)} • SL ${inr(r.stop_loss)} • Tgt ${inr(r.target)} • R:R 1:${r.risk_reward}</div>
      <div class="rec-thesis">${r.thesis || ''}</div>
      <div class="rec-foot">
        <span class="chart-meta">${r.qty_1k > 0 ? `₹1K qty: ${r.qty_1k}` : 'Price > ₹1K'}</span>
        ${r.action === 'BUY' ? `<button class="buy" style="padding:3px 8px;font-size:.7rem;" onclick="quickBuyRec('${r.symbol}',${Math.max(1,r.qty_1k)})">Mock Buy</button>` : `<button class="ghost" style="padding:3px 8px;font-size:.7rem;" onclick="loadChart('${r.symbol}')">Inspect</button>`}
      </div>
    </div>`).join('');
}
function renderWatchlist() {
  const wl = STATE.data?.watchlist || [];
  document.getElementById('wlList').innerHTML = wl.map(w => `
    <div class="wl-item ${w.symbol===STATE.sym?'active':''}" onclick="loadChart('${w.symbol}')">
      <div><div class="wl-sym">${w.symbol.replace('.NS','')}</div><div class="wl-name">${w.name||''}</div></div>
      <div style="text-align:right">
        <div>${w.price ? inr(w.price) : '-'}</div>
        <div>${bdg(w.action)} <span class="del" onclick="delTicker(event,'${w.symbol}')">✕</span></div>
      </div>
    </div>`).join('');
}
function renderTab() {
  const d = STATE.data; if (!d) return;
  const el = document.getElementById('tabBody');
  if (STATE.tab === 'positions') {
    el.innerHTML = d.open_trades.length ? `<table><tr><th>Symbol</th><th>Qty</th><th>Entry</th><th>Current</th><th>SL / TGT</th><th>P&L</th><th>Src</th><th></th></tr>
      ${d.open_trades.map(t => `<tr><td><b>${t.symbol.replace('.NS','')}</b></td><td>${t.qty}</td><td>${inr(t.entry_price)}</td><td>${inr(t.current_price)}</td><td>${inr(t.stop_loss)} / ${inr(t.target)}</td><td class="${cls(t.unrealized_pnl)}">${inr(t.unrealized_pnl)} (${t.unrealized_pct}%)</td><td>${t.source||'AUTO'}</td><td><button class="sell" onclick="closeTrade(${t.id})">Close</button></td></tr>`).join('')}</table>`
      : `<div class="chart-meta">No open mock positions yet.</div>`;
  } else if (STATE.tab === 'signals') {
    el.innerHTML = `<table><tr><th>Symbol</th><th>Signal</th><th>Score</th><th>Price</th><th>RSI</th><th>SL / TGT</th><th>Thesis</th></tr>
      ${d.signals.map(s => `<tr style="cursor:pointer" onclick="loadChart('${s.symbol}')"><td><b>${s.symbol.replace('.NS','')}</b></td><td>${bdg(s.action)}</td><td>${s.score}</td><td>${inr(s.price)}</td><td>${s.rsi}</td><td>${inr(s.stop_loss)} / ${inr(s.target)}</td><td class="chart-meta">${s.thesis||''}</td></tr>`).join('')}</table>`;
  } else {
    el.innerHTML = d.closed_trades.length ? `<table><tr><th>Symbol</th><th>Qty</th><th>Entry → Exit</th><th>Fees</th><th>Net P&L</th><th>Reason</th></tr>
      ${d.closed_trades.map(t => `<tr><td><b>${t.symbol.replace('.NS','')}</b></td><td>${t.qty}</td><td>${inr(t.entry_price)} → ${inr(t.exit_price)}</td><td>${inr(t.fees)}</td><td class="${cls(t.pnl)}">${inr(t.pnl)} (${t.pnl_pct}%)</td><td>${t.exit_reason||''}</td></tr>`).join('')}</table>`
      : `<div class="chart-meta">No closed trades yet.</div>`;
  }
}
async function sendChat() {
  const inp = document.getElementById('chatInput');
  const msg = inp.value.trim(); if (!msg) return;
  inp.value = '';
  const box = document.getElementById('chatMsgs');
  box.innerHTML += `<div class="msg u">${msg}</div>`;
  const btn = document.getElementById('chatBtn'); btn.disabled = true;
  const deep = document.getElementById('deepThink').checked;
  const ph = document.createElement('div'); ph.className='msg a'; ph.textContent = deep ? 'Thinking deeply…' : 'Analyzing…';
  box.appendChild(ph); box.scrollTop = box.scrollHeight;
  try {
    const r = await fetch('/api/chat', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ message:msg, symbol:STATE.sym, deep_think:deep }) });
    const d = await r.json();
    ph.innerHTML = (d.thinking ? `<div class="think">${d.thinking.slice(0,400)}…</div>` : '') + (d.reply || 'No reply');
  } catch (e) { ph.textContent = 'Error: ' + e; }
  btn.disabled = false; box.scrollTop = box.scrollHeight;
}
async function loadDash() {
  const r = await fetch('/api/dashboard');
  const d = await r.json();
  STATE.data = d;
  const s = d.summary;
  const pill = document.getElementById('mktPill');
  pill.className = 'status-pill ' + (s.market_open ? 'pill-open' : 'pill-closed');
  pill.textContent = s.market_open ? '● NSE OPEN' : '● NSE CLOSED';
  document.getElementById('autoMeta').textContent = s.scanning
    ? `Auto-scan running (${s.scan_mode||'AUTO'})…`
    : `Auto-scan: Active • Last: ${s.last_scan ? new Date(s.last_scan).toLocaleTimeString() : 'pending'}`;
  document.getElementById('kpis').innerHTML = [
    ['Equity', inr(s.equity), ''],
    ['Total P&L', `${inr(s.total_pnl)} (${s.total_pnl_pct}%)`, cls(s.total_pnl)],
    ['₹1K Equiv', inr(s.inr_1000_equiv), cls(s.total_pnl)],
    ['Cash', inr(s.cash), ''],
    ['Win Rate', `${s.win_rate}%`, ''],
  ].map(([l,v,c]) => `<div class="kpi"><div class="l">${l}</div><div class="v ${c}">${v}</div></div>`).join('');
  renderRecommendations();
  renderWatchlist();
  renderTab();
}
initChart();
loadDash().then(() => loadChart(STATE.sym, STATE.period));
setInterval(loadDash, 30000);
