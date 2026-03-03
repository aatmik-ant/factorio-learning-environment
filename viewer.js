// ── DOM refs ────────────────────────────────────────────────────────
const mapImg = document.getElementById('map');
const liveEl = document.getElementById('live');
const iterEl = document.getElementById('iter');
const entsEl = document.getElementById('ents');
const versionEl = document.getElementById('version');
const taskNameEl = document.getElementById('task-name');
const hdrThroughputEl = document.getElementById('hdr-throughput');
const hdrQuotaEl = document.getElementById('hdr-quota');
const hdrElapsedEl = document.getElementById('hdr-elapsed');
const rocketStatEl = document.getElementById('rocket-stat');
const rocketPartsEl = document.getElementById('rocket-parts');

const timelineEl = document.getElementById('timeline');

const codePanel = document.getElementById('code-panel');
const obsPanel = document.getElementById('obs-panel');
const codeIter = document.getElementById('code-iter');

const sTarget = document.getElementById('s-target');
const sThroughput = document.getElementById('s-throughput');
const sProgress = document.getElementById('s-progress');
const sProgressLabel = document.getElementById('s-progress-label');
const sPower = document.getElementById('s-power');
const tpChart = document.getElementById('tp-chart');
const healthBar = document.getElementById('health-bar');
const entityStatusesEl = document.getElementById('entity-statuses');
const prodOutEl = document.getElementById('prod-out');
const invItemsEl = document.getElementById('inv-items');

const tokInEl = document.getElementById('tok-in');
const tokOutEl = document.getElementById('tok-out');
const tokCacheREl = document.getElementById('tok-cache-r');
const tokCacheWEl = document.getElementById('tok-cache-w');
const tokCompactEl = document.getElementById('tok-compact');

const chainListEl = document.getElementById('chain-list');
const notesContentEl = document.getElementById('notes-content');

let frame = 0;

// ── Helpers ─────────────────────────────────────────────────────────
function esc(s) {
  const d = document.createElement('div');
  d.textContent = s;
  return d.innerHTML;
}

function fmtNum(n) {
  if (n >= 1e6) return (n/1e6).toFixed(1) + 'M';
  if (n >= 1e3) return (n/1e3).toFixed(1) + 'k';
  return String(n);
}

function highlightCode(code) {
  return esc(code)
    .replace(/(#[^\n]*)/g, '<span class="comment">$1</span>')
    .replace(/(^|\s)(import|from|def|class|if|else|elif|for|while|return|try|except|with|as|in|not|and|or|True|False|None|assert|print|raise)(?=\s|$|\(|\))/gm,
             '$1<span class="keyword">$2</span>');
}

function highlightObs(text) {
  return esc(text).split('\n').map(function(line) {
    if (/error|exception|traceback|failed|could not/i.test(line))
      return '<span class="error-line">' + line + '</span>';
    if (/SHORTAGE|NO_POWER|NO_FUEL|LOW_POWER|FULL_OUTPUT/i.test(line))
      return '<span class="warn-line">' + line + '</span>';
    if (/success|WORKING|completed|placed|connected|crafted|created|Launched/i.test(line))
      return '<span class="success-line">' + line + '</span>';
    return line;
  }).join('\n');
}

function formatThinking(response, program) {
  if (response && response.length > 0) {
    var parts = response.split('```python');
    var result = '';
    for (var i = 0; i < parts.length; i++) {
      if (i === 0) {
        var t = parts[i].trim();
        if (t) result += '<div class="thinking">' + esc(t) + '</div>\n\n';
      } else {
        var idx = parts[i].indexOf('```');
        var code = idx >= 0 ? parts[i].substring(0, idx) : parts[i];
        var after = idx >= 0 ? parts[i].substring(idx + 3).trim() : '';
        result += highlightCode(code.trim()) + '\n';
        if (after) result += '\n<div class="thinking">' + esc(after) + '</div>\n';
      }
    }
    return result;
  }
  if (program && program.length > 0) return highlightCode(program);
  return '<span class="comment">Waiting...</span>';
}

function renderStatRows(obj, limit, classifier) {
  if (!obj || Object.keys(obj).length === 0) return '<span class="k">nothing</span>';
  var keys = Object.keys(obj);
  keys.sort(function(a, b) { return (obj[b] || 0) - (obj[a] || 0); });
  if (limit) keys = keys.slice(0, limit);
  var html = '';
  for (var i = 0; i < keys.length; i++) {
    var k = keys[i], v = obj[k];
    var cls = classifier ? classifier(k, v) : '';
    var vStr = typeof v === 'number' ? (v % 1 === 0 ? v : v.toFixed(1)) : v;
    html += '<div class="stat-row"><span class="k">' + esc(k) + '</span>' +
            '<span class="v ' + cls + '">' + vStr + '</span></div>';
  }
  return html;
}

function classifyStatus(k, v) {
  if (k === 'working') return 'good';
  if (k === 'no_power' || k === 'no_fuel' || k === 'low_power') return 'bad';
  return 'warn';
}

// ── Timeline bar ────────────────────────────────────────────────────
function renderTimeline(history, quota) {
  var recent = history.slice(-60);
  var html = '';
  var maxTp = Math.max(quota || 1, 1);
  for (var i = 0; i < recent.length; i++) {
    if (recent[i].throughput > maxTp) maxTp = recent[i].throughput;
  }
  for (var i = 0; i < recent.length; i++) {
    var h = recent[i];
    var cls = h.had_error ? 'error' : (h.throughput > 0 ? 'produced' : 'ok');
    // Height proportional to throughput (min 25%)
    var hgt = h.throughput > 0 ? Math.max(30, (h.throughput / maxTp) * 100) :
              h.had_error ? 100 : 25;
    html += '<div class="tick ' + cls + '" style="height:' + hgt + '%" ' +
            'title="iter ' + h.iter + ': tp=' + h.throughput +
            (h.had_error ? ' (ERROR)' : '') + '"></div>';
  }
  timelineEl.innerHTML = html;
}

// ── Throughput chart ────────────────────────────────────────────────
function drawThroughputChart(history, quota, hasRocketParts) {
  const ctx = tpChart.getContext('2d');
  const w = tpChart.width, h = tpChart.height;
  ctx.clearRect(0, 0, w, h);

  if (!history || history.length < 2) {
    ctx.fillStyle = '#8b949e';
    ctx.font = '9px monospace';
    ctx.fillText('waiting...', 6, h/2);
    return;
  }

  // Use rocket_parts if task tracks it (0-100), otherwise throughput
  var useRocket = hasRocketParts;
  var field = useRocket ? 'rocket_parts' : 'throughput';
  var maxY = useRocket ? 100 : Math.max(quota || 1, 1);
  for (var i = 0; i < history.length; i++) {
    if (history[i][field] > maxY) maxY = history[i][field];
  }
  maxY = maxY * 1.1;

  var minIter = history[0].iter;
  var maxIter = history[history.length-1].iter;
  var iterRange = Math.max(maxIter - minIter, 1);

  // quota line
  var qy = h - ((useRocket ? 100 : quota) / maxY) * h;
  ctx.strokeStyle = '#d29922';
  ctx.setLineDash([2, 3]);
  ctx.beginPath();
  ctx.moveTo(0, qy);
  ctx.lineTo(w, qy);
  ctx.stroke();
  ctx.setLineDash([]);

  // main line
  ctx.strokeStyle = '#3fb950';
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  for (var i = 0; i < history.length; i++) {
    var x = ((history[i].iter - minIter) / iterRange) * w;
    var y = h - (history[i][field] / maxY) * h;
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  }
  ctx.stroke();
  ctx.lineTo(w, h); ctx.lineTo(0, h); ctx.closePath();
  ctx.fillStyle = 'rgba(63,185,80,0.1)';
  ctx.fill();
}

// ── Health bar: working/warn/bad ratio ──────────────────────────────
function renderHealthBar(statuses) {
  var good = statuses.working || 0;
  var warn = 0, bad = 0;
  for (var k in statuses) {
    if (k === 'working') continue;
    if (k === 'no_power' || k === 'no_fuel' || k === 'low_power') bad += statuses[k];
    else warn += statuses[k];
  }
  var total = good + warn + bad;
  if (total === 0) {
    healthBar.innerHTML = '<div class="health-seg" style="flex:1;background:#30363d"></div>';
    return;
  }
  healthBar.innerHTML =
    '<div class="health-seg health-good" style="flex:' + good + '" title="working: ' + good + '"></div>' +
    '<div class="health-seg health-warn" style="flex:' + warn + '" title="blocked: ' + warn + '"></div>' +
    '<div class="health-seg health-bad"  style="flex:' + bad  + '" title="no power/fuel: ' + bad + '"></div>';
}

// ── Production chain ────────────────────────────────────────────
// Display order: base materials → intermediates → rocket parts
const CHAIN_ORDER = [
  // Base
  'iron-plate', 'copper-plate', 'steel-plate',
  // Oil chain
  'plastic-bar', 'sulfur', 'solid-fuel',
  // Circuits
  'electronic-circuit', 'advanced-circuit', 'processing-unit',
  // Intermediates
  'battery', 'engine-unit', 'electric-engine-unit',
  'speed-module', 'flying-robot-frame',
  // Rocket parts
  'low-density-structure', 'rocket-fuel', 'rocket-control-unit',
  // Satellite parts
  'solar-panel', 'accumulator', 'radar', 'satellite',
  // Science
  'utility-science-pack', 'space-science-pack',
];

function renderChain(totals, activeRecipes) {
  totals = totals || {};
  activeRecipes = activeRecipes || {};
  var html = '';
  for (var i = 0; i < CHAIN_ORDER.length; i++) {
    var k = CHAIN_ORDER[i];
    var count = totals[k] || 0;
    var automated = activeRecipes[k] || 0;
    var cls = count > 0 ? 'made' : 'zero';
    html += '<div class="chain-item ' + cls + '">' +
            '<span class="name">' + esc(k) + '</span>' +
            '<span><span class="count">' + fmtNum(count) + '</span>' +
            (automated > 0 ? '<span class="auto-badge">' + automated + 'x auto</span>' : '') +
            '</span></div>';
  }
  chainListEl.innerHTML = html;
}

// ── Main refresh ────────────────────────────────────────────────────
function refresh() {
  mapImg.src = '/snapshot.png?t=' + Date.now();
  frame++;
  liveEl.textContent = 'live (' + frame + ')';

  fetch('/api/state').then(r => r.json()).then(function(data) {
    var st = data.status;
    var hist = data.history || [];
    var hasRocket = st.rocket_parts !== undefined && st.task_entity === 'space-science-pack';

    // Header
    iterEl.textContent = st.iteration || '?';
    entsEl.textContent = String(st.entities);
    if (st.version) versionEl.textContent = st.version;
    taskNameEl.textContent = st.task_entity || '?';
    hdrThroughputEl.textContent = st.throughput || 0;
    hdrQuotaEl.textContent = st.quota || '?';
    hdrElapsedEl.textContent = st.elapsed || '?';

    if (hasRocket) {
      rocketStatEl.style.display = 'inline';
      rocketPartsEl.textContent = st.rocket_parts || 0;
    }

    // Timeline
    renderTimeline(hist, st.quota);

    // Progress
    sTarget.textContent = st.task_entity || '?';
    var tp = hasRocket ? (st.rocket_parts || 0) : (st.throughput || 0);
    var q = hasRocket ? 100 : (st.quota || 1);
    sThroughput.textContent = tp + ' / ' + q;
    sThroughput.className = 'v ' + (tp >= q ? 'good' : tp > 0 ? 'warn' : '');
    var pct = Math.min(100, Math.round((tp / q) * 100));
    sProgress.style.width = pct + '%';
    sProgressLabel.textContent = pct + '%';
    drawThroughputChart(hist, st.quota, hasRocket);

    // Health
    renderHealthBar(st.entity_statuses || {});
    entityStatusesEl.innerHTML = renderStatRows(st.entity_statuses, 6, classifyStatus);

    // Production
    prodOutEl.innerHTML = renderStatRows(st.production_out, 8);

    // Inventory
    invItemsEl.innerHTML = renderStatRows(st.inventory, 8);

    // Power
    if (st.power_gen !== undefined && st.power_gen !== null) {
      sPower.textContent = st.power_gen + ' kW';
      sPower.className = 'v ' + (st.power_gen > 0 ? 'good' : 'bad');
    }

    // Tokens
    var tok = data.tokens || {};
    tokInEl.textContent = fmtNum(tok.total_in || 0);
    tokOutEl.textContent = fmtNum(tok.total_out || 0);
    tokCacheREl.textContent = fmtNum(tok.cache_read || 0);
    tokCacheWEl.textContent = fmtNum(tok.cache_write || 0);
    tokCompactEl.textContent = tok.compactions || 0;

    // Code
    codeIter.textContent = 'step ' + (st.iteration || '?');
    codePanel.innerHTML = formatThinking(data.response, data.program);

    // Output
    obsPanel.innerHTML = highlightObs(data.raw_output || '...');

    // Production chain
    renderChain(st.production_totals, st.active_recipes);

    // Notes
    if (data.notes && data.notes.trim()) {
      notesContentEl.innerHTML = esc(data.notes);
      notesContentEl.className = 'notes-content';
    } else {
      notesContentEl.innerHTML = '<span class="notes-empty">agent has not written any notes</span>';
    }
  }).catch(e => console.error(e));
}

setTimeout(refresh, 1000);
setInterval(refresh, 3000);
