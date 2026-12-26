let _btChart = null;

async function labScan(mode) {
  const msg = document.getElementById('labScanMsg');
  msg.textContent = `Starting ${mode} scan…`;
  const r = await fetch(`/api/scan?mode=${mode}`, { method: 'POST' });
  const d = await r.json();
  msg.textContent = r.ok ? `Started ${mode} scan. Watch the header auto-scan status.` : `Note: ${d.detail}`;
}

async function checkGpus() {
  const btn = document.getElementById('gpuBtn');
  const out = document.getElementById('gpuOut');
  btn.disabled = true;
  out.innerHTML = `<div class="chart-meta">Pinging all 4 models across 3 GPUs…</div>`;
  try {
    const r = await fetch('/api/gpu-health');
    const d = await r.json();
    out.innerHTML = `<table><tr><th>GPU</th><th>Model</th><th>Status</th><th>Latency</th><th>Output</th></tr>` +
      d.checks.map(c => `<tr>
        <td><b>${c.name}</b></td>
        <td>${c.model}</td>
        <td>${c.ok ? '<span class="pos">OK</span>' : '<span class="neg">FAIL</span>'}</td>
        <td>${c.latency_s}s</td>
        <td class="chart-meta">${c.detail}</td>
      </tr>`).join('') + `</table>`;
  } catch (e) {
    out.textContent = 'Error: ' + e;
  }
  btn.disabled = false;
}

async function runSimulate() {
  const sym = document.getElementById('simSym').value.trim() || 'NIFTYBEES';
  const budget = document.getElementById('simBudget').value || '1000';
  const sl = document.getElementById('simSL').value || '1.5';
  const tgt = document.getElementById('simTgt').value || '3.0';
  const out = document.getElementById('simOut');
  out.textContent = 'Simulating…';
  const r = await fetch(`/api/simulate/${encodeURIComponent(sym)}?budget=${budget}&sl_mult=${sl}&tgt_mult=${tgt}`);
  const d = await r.json();
  if (!r.ok) { out.textContent = d.detail || 'Error'; return; }
  if (d.qty === 0) { out.innerHTML = `<span class="warn">${d.note}</span>`; return; }
  out.innerHTML = `<div class="stat-grid">
    <div class="stat-box"><div class="kpi l">Qty (${d.symbol.replace('.NS','')})</div><div class="kpi v">${d.qty} @ ${inr(d.price)}</div></div>
    <div class="stat-box"><div class="kpi l">Invested / Unused</div><div class="kpi v">${inr(d.invested)} / ${inr(d.unused_cash)}</div></div>
    <div class="stat-box"><div class="kpi l">Stop-Loss / Target</div><div class="kpi v">${inr(d.stop_loss)} / ${inr(d.target)}</div></div>
    <div class="stat-box"><div class="kpi l">Net if Target Hit</div><div class="kpi v pos">${inr(d.net_profit_if_target)}</div></div>
    <div class="stat-box"><div class="kpi l">Net if SL Hit</div><div class="kpi v neg">${inr(d.net_loss_if_sl)}</div></div>
    <div class="stat-box"><div class="kpi l">Fee Drag (CNC)</div><div class="kpi v warn">${d.fee_drag_pct}% (${inr(d.fees_at_target)})</div></div>
  </div>`;
}

async function runLabBacktest() {
  const sym = document.getElementById('btSym').value.trim() || 'RELIANCE';
  const period = document.getElementById('btPeriod').value || '2y';
  const out = document.getElementById('btOut');
  out.textContent = 'Running backtest…';
  const r = await fetch(`/api/backtest/${encodeURIComponent(sym)}?period=${period}`);
  const b = await r.json();
  if (!r.ok) { out.textContent = b.detail || 'Backtest failed.'; return; }
  out.innerHTML = `<div class="stat-grid">
    <div class="stat-box"><div class="kpi l">Strategy</div><div class="kpi v ${cls(b.return_pct)}">${b.return_pct}%</div></div>
    <div class="stat-box"><div class="kpi l">Buy & Hold</div><div class="kpi v ${cls(b.buy_hold_return_pct)}">${b.buy_hold_return_pct}%</div></div>
    <div class="stat-box"><div class="kpi l">Win Rate</div><div class="kpi v">${b.win_rate}% (${b.trades_count})</div></div>
    <div class="stat-box"><div class="kpi l">Max Drawdown</div><div class="kpi v neg">${b.max_drawdown_pct}%</div></div>
    <div class="stat-box"><div class="kpi l">Profit Factor</div><div class="kpi v">${b.profit_factor}</div></div>
    <div class="stat-box"><div class="kpi l">₹1,000 Equiv</div><div class="kpi v">${inr(b.inr_1000_equiv)}</div></div>
    <div class="stat-box"><div class="kpi l">Total Fees</div><div class="kpi v">${inr(b.total_fees)}</div></div>
  </div><div id="btChart"></div>`;
  _btChart = LightweightCharts.createChart(document.getElementById('btChart'), {
    layout:{ background:{ color:'#0a0e1a' }, textColor:'#8c9bb8' },
    grid:{ vertLines:{ color:'#131b30' }, horzLines:{ color:'#131b30' } },
  });
  _btChart.addLineSeries({ color:'#22c55e', lineWidth:2, title:'Strategy' }).setData(b.curve.map(x => ({ time:x.time, value:x.strategy })));
  _btChart.addLineSeries({ color:'#64748b', lineWidth:1.5, title:'Buy&Hold' }).setData(b.curve.map(x => ({ time:x.time, value:x.buy_hold })));
  _btChart.timeScale().fitContent();
}
