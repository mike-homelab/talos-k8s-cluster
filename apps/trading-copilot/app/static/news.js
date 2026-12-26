window.loadNewsPage = async function () {
  const imp = document.getElementById('nImpact').value;
  const sent = document.getElementById('nSentiment').value;
  const sym = document.getElementById('nSymbol').value.trim();
  const q = new URLSearchParams();
  if (imp) q.set('impact', imp);
  if (sent) q.set('sentiment', sent);
  if (sym) q.set('symbol', sym);

  const r = await fetch('/api/news?' + q.toString());
  const d = await r.json();
  const st = d.stats || {};
  document.getElementById('newsStats').innerHTML = [
    ['Total Articles', st.total || 0, ''],
    ['High Impact', st.high || 0, 'neg'],
    ['Positive', st.pos || 0, 'pos'],
    ['Negative', st.neg || 0, 'neg'],
  ].map(([l, v, c]) => `<div class="stat-box"><div class="kpi l">${l}</div><div class="kpi v ${c}">${v}</div></div>`).join('');

  const grid = document.getElementById('newsGrid');
  if (!d.items.length) {
    grid.innerHTML = `<div class="chart-meta">No articles match this filter yet.</div>`;
    return;
  }
  grid.innerHTML = d.items.map(n => `
    <div class="news-card">
      <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
        ${bdg(n.impact || 'MEDIUM')}
        ${bdg(n.sentiment || 'NEUTRAL')}
        ${n.matched_symbol ? `<span class="badge b-hold" style="cursor:pointer" onclick="jumpToTicker('${n.matched_symbol}')">${n.matched_symbol.replace('.NS','')}</span>` : ''}
        <span class="chart-meta" style="margin-left:auto">${n.source}</span>
      </div>
      <a href="${n.link}" target="_blank" rel="noopener">${n.title}</a>
      ${n.recommendation ? `<div class="news-rec"><b>AI Idea:</b> ${n.recommendation}</div>` : ''}
    </div>
  `).join('');
};

function jumpToTicker(sym) {
  const termBtn = document.querySelectorAll('.nav-btn')[0];
  showPage('terminal', termBtn);
  loadChart(sym);
}
