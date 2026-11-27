const $ = (id) => document.getElementById(id);
let lastJob = null;
let selectedCycle = null;
let refreshing = false;

const safe = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const hours = (value) => value == null ? '—' : `${Math.floor(value)} h ${String(Math.round((value % 1) * 60)).padStart(2, '0')} min`;
const dateText = (value) => value ? new Date(value).toLocaleString('es', {day:'numeric', month:'short', hour:'2-digit', minute:'2-digit'}) : '—';

async function request(path, options = {}) {
  const res = await fetch(path, {cache:'no-store', headers: {'X-Voltio-Request':'local'}, ...options});
  const json = await res.json();
  if (!res.ok) throw new Error(json.error || 'No se pudo completar la solicitud');
  return json;
}

function notice(text, kind = '') {
  const node = $('notice');
  node.textContent = text;
  node.className = `notice ${text ? 'visible' : ''} ${kind}`;
}

function renderStatus(data) {
  const {phone, active, completed, job} = data;
  const connected = phone.connected;
  const pill = $('connection-pill');
  pill.className = `connection-pill ${connected ? 'online' : 'offline'}`;
  pill.innerHTML = `<span class="indicator"></span> ${connected ? 'Teléfono conectado' : 'ADB sin dispositivo'}`;
  $('device-name').textContent = connected ? (phone.model || 'Android conectado') : (phone.devices.length ? 'Autoriza la depuración USB' : 'Conecta tu teléfono');
  $('device-detail').textContent = connected ? `${phone.serial} · ${phone.charging ? 'cargando por USB' : 'sin carga'}` : 'Comprueba adb devices y acepta el permiso en Android';
  $('battery-level').textContent = phone.level == null ? '—' : `${phone.level}%`;
  $('stage-label').textContent = active ? 'Ciclo en seguimiento' : completed.length ? 'Listo para otro ciclo' : 'Sin ciclo activo';
  $('step-one-tag').textContent = active ? 'COMPLETADO' : 'PENDIENTE';
  $('step-one-tag').classList.toggle('done', !!active);
  $('step-two-tag').textContent = active ? 'EN PROGRESO' : 'DESPUÉS';
  $('active-summary').innerHTML = active ? `<span class="waiting-mark">◷</span><div><strong>Iniciado al ${safe(active.level)} %</strong><small>${safe(dateText(active.started))} · Desconecta el cable hasta la captura final.</small></div>` : '<span class="waiting-mark">◷</span><div><strong>Esperando el primer registro</strong><small>Aquí aparecerá la fecha y el nivel inicial.</small></div>';
  const busy = job?.state === 'running';
  $('start-button').disabled = busy || !!active || !connected || phone.level == null || phone.level < 95;
  $('finish-button').disabled = busy || !active || !connected || phone.level == null || phone.level < 10 || phone.level > 25 || phone.serial !== active.serial;
  $('export-button').classList.toggle('hidden', !active || busy);
  $('import-label').classList.toggle('hidden', !!active || busy);
  $('discard-button').classList.toggle('hidden', !active || busy);
  if (busy) notice('Tomando la captura y procesando el historial. Puede tardar cerca de un minuto…', 'loading');
  else if (job?.state === 'error' && job.id !== lastJob) { notice(job.message, 'error'); lastJob = job.id; }
  else if (job?.state === 'done' && job.id !== lastJob) { notice(job.action === 'start' ? 'Captura inicial guardada. Retira el cable y usa el teléfono normalmente.' : 'Ciclo completado. Ya puedes explorar los resultados.', ''); lastJob = job.id; selectedCycle = job.cycleId; }
  if (!job && !active && !connected && !completed.length) notice('Conecta Android por USB, activa depuración USB y acepta la autorización ADB.', '');
  renderHistory(completed);
  renderTrends(completed);
  if (completed.length) {
    if (!selectedCycle || !completed.some(c => c.id === selectedCycle)) selectedCycle = completed[0].id;
    loadCycle(selectedCycle);
  } else $('results').classList.add('hidden');
}

function renderHistory(cycles) {
  $('cycle-count').textContent = `${cycles.length} ${cycles.length === 1 ? 'ciclo' : 'ciclos'}`;
  $('history-list').innerHTML = cycles.length ? cycles.map((c) => {
    const d = new Date(c.started);
    return `<button type="button" class="card history-item" data-cycle="${safe(c.id)}"><span class="history-date"><strong>${safe(d.getDate())}</strong><small>${safe(d.toLocaleString('es', {month:'short'}))}</small></span><span class="history-detail"><strong>Del ${safe(c.level)}% al ${safe(c.endLevel)}%</strong><small>${safe(dateText(c.started))} → ${safe(dateText(c.finished))}</small></span><span class="history-stats"><span>DESCARGA<b>−${safe(c.level - c.endLevel)}%</b></span><span>ESTADO<b>Completado</b></span></span><span class="history-arrow">↗</span></button>`;
  }).join('') : '<div class="card empty-state">Todavía no hay ciclos completos. Tu primera medición aparecerá aquí.</div>';
  document.querySelectorAll('[data-cycle]').forEach((item) => item.addEventListener('click', () => {
    selectedCycle = item.dataset.cycle;
    loadCycle(selectedCycle);
    $('results').scrollIntoView({behavior:'smooth', block:'start'});
  }));
}

function renderTrends(cycles) {
  const usable = cycles.filter(c => c.summary && c.summary.onHours != null).slice().reverse().slice(-8);
  $('trends').classList.toggle('hidden', usable.length < 2);
  if (usable.length < 2) return;
  const max = Math.max(...usable.map(c => c.summary.onHours), 1);
  $('trend-bars').innerHTML = usable.map(c => `<div class="trend-row"><strong>${safe(dateText(c.started).split(',')[0])}</strong><div class="bar-track"><div class="bar-fill" style="width:${Math.max(2,c.summary.onHours/max*100)}%"></div></div><strong>${safe(hours(c.summary.onHours))}</strong><span class="trend-off">Reposo: ${c.summary.offRate == null ? '—' : safe(c.summary.offRate.toFixed(2))+'%/h'}</span></div>`).join('');
}

async function loadCycle(id) {
  try {
    const data = await request(`/api/cycles/${encodeURIComponent(id)}`);
    if (selectedCycle !== id) return;
    const m = data.metrics;
    $('results').classList.remove('hidden');
    $('result-range').textContent = `${dateText(data.started)} — ${dateText(data.finished)}`;
    $('metric-drop').textContent = `−${data.level - data.endLevel}%`;
    $('metric-on').textContent = hours(m.onHours);
    $('metric-off').textContent = m.offRate == null ? '—' : `${m.offRate.toFixed(2)} %/h`;
    $('metric-signal').textContent = hours(m.oosHours);
    $('recommendations').innerHTML = m && data.recommendations.map((r) => `<div class="insight ${safe(r.kind)}"><span class="insight-icon">${r.kind === 'alert' ? '!' : '↗'}</span><div><strong>${safe(r.title)}</strong><p>${safe(r.detail)}</p></div></div>`).join('');
    const max = m.topOff[0]?.mah || 1;
    $('app-bars').innerHTML = m.topOff.length ? m.topOff.slice(0,6).map(a => `<div class="bar-row"><span class="bar-label" title="${safe(a.name)}">${safe(a.name)}</span><div class="bar-track"><div class="bar-fill" style="width:${Math.max(2,a.mah/max*100)}%"></div></div><span class="bar-value">~${safe(a.mah)} mAh</span></div>`).join('') : '<p class="muted">No hay desglose por aplicación en este ciclo.</p>';
    $('report-link').href = `/api/cycles/${encodeURIComponent(id)}/report`;
    $('timeline-link').href = `/api/cycles/${encodeURIComponent(id)}/timeline.csv`;
    renderChart(data.timeline);
  } catch (error) { notice(error.message, 'error'); }
}

function renderChart(points) {
  const holder = $('chart');
  if (!points || points.length < 2) {
    holder.innerHTML = '<div class="empty-state">La historia detallada no está disponible para este ciclo.</div>';
    return;
  }
  const width = 700, height = 212, left = 35, right = 13, top = 14, bottom = 29;
  const times = points.map(p => new Date(p.time.replace(' ', 'T')).getTime());
  const min = times[0], max = times[times.length-1] || min + 1;
  const x = i => left + (times[i]-min)/(max-min || 1)*(width-left-right);
  const y = p => top + (100-p.level)/100*(height-top-bottom);
  const coords = points.map((p,i) => [x(i), y(p)]);
  const line = coords.map((p,i) => `${i ? 'L':'M'} ${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(' ');
  const area = `${line} L ${coords.at(-1)[0].toFixed(1)} ${height-bottom} L ${left} ${height-bottom} Z`;
  const ticks = [100,75,50,25,0].map(n => `<line x1="${left}" y1="${y({level:n})}" x2="${width-right}" y2="${y({level:n})}" stroke="#edf1e9"/><text x="0" y="${y({level:n})+3}" fill="#aab6aa" font-size="10">${n}%</text>`).join('');
  const marks = [0,.25,.5,.75,1].map(f => `<text x="${left+f*(width-left-right)}" y="${height-5}" fill="#aab6aa" font-size="10" text-anchor="${f===0?'start':f===1?'end':'middle'}">${safe(new Date(min+f*(max-min)).toLocaleString('es',{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}))}</text>`).join('');
  const circles = coords.map((p,i) => `<circle class="chart-point" data-index="${i}" cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="${points.length>120?3.5:4.5}" fill="#a6da60" stroke="#fff" stroke-width="1" opacity=".8"/>`).join('');
  holder.innerHTML = `<svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" role="img" aria-label="Porcentaje de batería a lo largo del ciclo"><defs><linearGradient id="chartFill" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#b9ed70" stop-opacity=".35"/><stop offset="1" stop-color="#b9ed70" stop-opacity="0"/></linearGradient></defs>${ticks}<path d="${area}" fill="url(#chartFill)"/><path d="${line}" fill="none" stroke="#8cc64e" stroke-width="3" vector-effect="non-scaling-stroke"/>${circles}${marks}</svg><div class="chart-tooltip hidden"></div>`;
  const tip = holder.querySelector('.chart-tooltip');
  holder.querySelectorAll('.chart-point').forEach(node => {
    const show = () => {
      const p = points[Number(node.dataset.index)];
      const rect = holder.getBoundingClientRect();
      tip.textContent = `${dateText(p.time)} · ${p.level}% · pantalla ${p.screen}`;
      tip.style.left = `${Number(node.getAttribute('cx'))/width*rect.width}px`;
      tip.style.top = `${Number(node.getAttribute('cy'))/height*rect.height}px`;
      tip.classList.remove('hidden');
    };
    node.addEventListener('mouseenter', show);
    node.addEventListener('click', show);
    node.addEventListener('mouseleave', () => tip.classList.add('hidden'));
  });
}

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try { renderStatus(await request('/api/status')); }
  catch (error) { notice(`No se puede contactar con el servidor: ${error.message}`, 'error'); }
  finally { refreshing = false; }
}

async function run(action) {
  try {
    await request(`/api/cycles/${action}`, {method:'POST'});
    notice('Iniciando captura…', 'loading');
    refresh();
  } catch (error) { notice(error.message, 'error'); }
}

async function importStart(file) {
  if (!file) return;
  try {
    if (file.size > 40 * 1024 * 1024) throw new Error('El archivo supera el máximo de 40 MB.');
    notice('Importando el ciclo inicial…', 'loading');
    const result = await request('/api/cycles/import', {method:'POST', headers:{'X-Voltio-Request':'local','Content-Type':'application/zip'}, body:file});
    notice(`Inicio al ${result.level}% importado. Conecta el mismo teléfono al 15–20% y pulsa registrar final.`, '');
    refresh();
  } catch (error) { notice(error.message, 'error'); }
  finally { $('import-file').value = ''; }
}

async function discardStart() {
  if (!confirm('¿Descartar el ciclo activo de esta PC? Las capturas originales seguirán guardadas.')) return;
  try {
    await request('/api/cycles/discard', {method:'POST'});
    notice('Ciclo retirado de esta PC. Puedes seguirlo en la otra si ya importaste el ZIP.', '');
    refresh();
  } catch (error) { notice(error.message, 'error'); }
}

$('start-button').addEventListener('click', () => run('start'));
$('finish-button').addEventListener('click', () => run('finish'));
$('import-file').addEventListener('change', (event) => importStart(event.target.files[0]));
$('discard-button').addEventListener('click', discardStart);
refresh();
setInterval(refresh, 12000);
